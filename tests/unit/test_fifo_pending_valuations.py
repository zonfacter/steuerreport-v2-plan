"""Reproduzierbare Buchungsketten ohne echte Konten oder Marktdaten."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.prices import PricePointCreate
from steuerreport_v2.contracts.wallet_fifo_runs import WalletFifoParallelRunRequest
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.bitget_spot_fifo import BitgetSpotFifoChain, BitgetSpotFifoEntry
from steuerreport_v2.domain.bitget_spot_fifo_scope import (
    BookedBitgetSpotSale,
    allocate_bitget_spot_fifo,
    release_replaced_spot_allocations,
)
from steuerreport_v2.domain.cockpit import CockpitService
from steuerreport_v2.domain.exports import ExportService
from steuerreport_v2.domain.fifo_methods import WALLET_DEPOT_FIFO_SCOPE
from steuerreport_v2.domain.tax import TaxService
from steuerreport_v2.domain.tax_valuation import read_tax_valuation
from steuerreport_v2.domain.tax_wallet_fifo import WalletFifoPreviewService
from steuerreport_v2.domain.tax_year_pdf_reports import TaxYearPdfReportService
from steuerreport_v2.domain.tax_years import TaxYearService
from steuerreport_v2.domain.wallet_fifo_runs import WalletFifoParallelRunService
from steuerreport_v2.importers.csv_raw_importer import CsvRawImporter
from steuerreport_v2.importers.raw_normalizer import RawNormalizer


D = Decimal


def _trade(store, date, asset, amount, counter, received, fee_asset=None, fee=None):
    return store.add_canonical_events([CanonicalEventCreate(
        source="binance", account="Synthetic Spot", event_type="trade",
        event_time=datetime.fromisoformat(date).replace(hour=12, tzinfo=timezone.utc),
        asset=asset, quantity=D(amount), quote_asset=counter, quote_quantity=D(received),
        fee_asset=fee_asset, fee_quantity=None if fee is None else D(fee),
    )])[0]


def _quote(store, asset, value, date="2024-12-01"):
    store.add_price_point(PricePointCreate(
        priced_at=datetime.fromisoformat(date).replace(hour=10, tzinfo=timezone.utc),
        asset=asset, price_eur=D(value), source="synthetic:historical",
    ))


@pytest.fixture(params=["global", "wallet"])
def store(request, tmp_path, monkeypatch):
    if request.param == "wallet":
        monkeypatch.setattr("steuerreport_v2.domain.tax.active_fifo_scope", lambda _: WALLET_DEPOT_FIFO_SCOPE)
    return DuckDbStore(tmp_path / "synthetic.duckdb")


def test_unpriced_basis_survives_partial_sale_and_new_price_repairs_chain(store):
    _trade(store, "2024-11-30", "JUP", 2, "EUR", 6)
    swap = _trade(store, "2024-12-01", "JUP", -2, "SOL", 10)
    _quote(store, "SOL", "0.9")
    _trade(store, "2024-12-02", "SOL", 4, "EUR", 12)
    sale = _trade(store, "2025-01-03", "SOL", -6, "EUR", 24)
    later = _trade(store, "2025-01-04", "SOL", -5, "EUR", 20)
    tax = TaxService(store)
    result = tax.rebuild_fifo()
    received = next(lot for lot in result.lots if lot.source_event_id == swap.event_id)
    assert received.cost_basis_eur_total is None
    assert received.quantity_total == 10 and received.quantity_remaining == 0
    assert [lot.quantity_remaining for lot in result.lots if lot.asset == "SOL"] == [0, 3]
    assert [line.disposal_proceeds_eur for line in result.tax_lines if line.asset == "JUP"] == [9]
    assert [line.quantity for line in result.tax_lines if line.asset == "SOL"] == [1]
    pending = tax.list_unmatched_disposals()
    assert {row.source_event_id for row in pending} == {sale.event_id, later.event_id}
    assert all(row.reason == "missing_acquisition_cost" and row.lot_id == received.lot_id for row in pending)
    assert all(row.missing_quantity == 0 and row.acquisition_source_event_id == swap.event_id for row in pending)
    assert sum(row.proceeds_total_eur for row in pending) == 40
    with store.connect() as con:
        assert con.execute(
            "select cost_basis_eur_total from tax_lots where lot_id = ?", [received.lot_id]
        ).fetchone() == (None,)
    status = TaxYearService(store).detail(2025)
    assert status.realized_gain_loss_eur == 1
    assert status.unmatched_disposals == 2
    assert any("Teilsumme" in item.message for item in status.issues)
    _quote(store, "JUP", 5)
    repaired = tax.rebuild_fifo()
    assert repaired.unmatched == []
    assert sum(line.gain_loss_eur for line in repaired.tax_lines if line.asset == "SOL") == 31
    assert TaxYearService(store).detail(2025).realized_gain_loss_eur == 31
    assert len(TaxService(store).rebuild_fifo().lots) == 3


def test_both_swap_prices_missing_preserves_quantities_without_zero_proceeds(store):
    _trade(store, "2024-11-30", "JUP", 2, "EUR", 6)
    swap = _trade(store, "2024-12-01", "SOL", 10, "JUP", 2)
    result = TaxService(store).rebuild_fifo()
    assert [(lot.asset, lot.quantity_remaining, lot.cost_basis_eur_total) for lot in result.lots] == [
        ("JUP", 0, 6), ("SOL", 10, None),
    ]
    assert not result.tax_lines
    [pending] = TaxService(store).list_unmatched_disposals()
    assert pending.source_event_id == swap.event_id and pending.proceeds_total_eur is None
    assert pending.reason == "missing_disposal_proceeds"
    assert TaxService(store)._eur_value(swap) is None
    assert all(item.amount_eur is None for item in read_tax_valuation(store, swap.event_id).entries)


@pytest.mark.parametrize("direction", ["buy", "sell"])
@pytest.mark.parametrize("fee", [9, 10, 11, 50])
def test_received_asset_fee_must_leave_positive_quantity(store, fee, direction):
    _trade(store, "2024-11-30", "BTC", 1, "EUR", 100)
    args = ("BTC", -1, "USDC", 10) if direction == "sell" else ("USDC", 10, "BTC", 1)
    event = _trade(store, "2024-12-01", *args, "USDC", fee)
    _quote(store, "USDC", 1)
    _quote(store, "BTC", 10)
    result = TaxService(store).rebuild_fifo()
    assert next(lot for lot in result.lots if lot.asset == "BTC").quantity_remaining == 0
    received = [lot for lot in result.lots if lot.asset == "USDC"]
    if fee < 10:
        assert len(received) == 1 and received[0].quantity_total == 1
        assert received[0].cost_basis_eur_total == 10
        assert result.unmatched == []
        assert len(result.tax_lines) == 1
        return
    assert received == []
    assert result.tax_lines == []
    [pending] = TaxService(store).list_unmatched_disposals()
    assert pending.reason == "fee_at_or_above_receipt"
    assert pending.source_event_id == event.event_id and pending.proceeds_total_eur is None
    assert pending.matched_quantity == 1 and pending.missing_quantity == 0
    assert any(entry.role == "fee" and entry.allocation == "review_required"
               for entry in read_tax_valuation(store, event.event_id).entries)


def test_documented_zero_is_not_an_unknown_price(store):
    _trade(store, "2024-12-01", "SOL", 10, "EUR", 0)
    _trade(store, "2025-01-03", "SOL", -6, "EUR", 24)
    tax = TaxService(store)
    result = tax.rebuild_fifo()
    assert tax.list_tax_lots()[0].cost_basis_eur_total == 0
    assert result.tax_lines[0].acquisition_cost_eur == 0
    assert result.tax_lines[0].gain_loss_eur == 24
    assert tax.pending_valuations_by_year() == {}


def test_fiat_buy_conflict_and_signed_fee_do_not_create_phantom_lots(store):
    equal = _trade(store, "2024-12-01", "SOL", 10, "EUR", 100, "SOL", -10)
    above = _trade(store, "2024-12-02", "SOL", 10, "EUR", 100, "SOL", 11)
    valid = _trade(store, "2024-12-03", "SOL", 10, "EUR", 100, "SOL", "-9.9999")
    tax = TaxService(store)
    result = tax.rebuild_fifo()
    [lot] = result.lots
    assert lot.source_event_id == valid.event_id
    assert lot.quantity_total == D("0.0001") and lot.cost_basis_eur_total == 100
    assert {row.source_event_id for row in result.unmatched} == {equal.event_id, above.event_id}
    assert all(row.reason == "fee_at_or_above_receipt" for row in result.unmatched)
    assert tax.pending_valuations_by_year() == {2024: 2}
    assert tax.rebuild_fifo().unmatched_disposals == 2


def test_open_costs_are_visible_in_reports_without_fictitious_profit(tmp_path):
    store = DuckDbStore(tmp_path / "reports.duckdb")
    _trade(store, "2024-11-30", "JUP", 2, "EUR", 6)
    _trade(store, "2024-12-01", "JUP", -2, "SOL", 10)
    _quote(store, "SOL", "0.9")
    tax = TaxService(store)
    tax.rebuild_fifo()
    assert tax.pending_valuations_by_year() == {2024: 1}
    [holding] = tax.holding_period_report().lots
    assert holding.cost_basis_eur_remaining is None and holding.unrealized_gain_loss_eur is None
    assert CockpitService(store)._open_cost_basis_eur() is None
    years = TaxYearService(store)
    [loss] = years.loss_realization_planner().rows
    assert loss.status == "valuation_pending" and loss.unrealized_gain_loss_eur is None
    reality = years.gain_loss_reality_check(2024)
    assert reality.open_cost_basis_eur is None and reality.open_unrealized_gain_loss_eur is None
    assert years.filing_summary(2024).fifo_valuation_pending == 1
    assert years.payment_overview(years=[2024]).rows[0].fifo_valuation_pending == 1
    readiness = ExportService(store).readiness(year=2024)
    assert readiness.allow_export and readiness.technical_export_allowed
    assert any(item.code == "fifo_valuation_pending" for item in readiness.warnings)
    report = TaxYearPdfReportService(store).create(2024)
    assert report.manifest.fifo_valuation_pending == 1


def test_preview_does_not_conflate_missing_values_with_missing_transfers(tmp_path):
    store = DuckDbStore(tmp_path / "preview.duckdb")
    _trade(store, "2024-11-30", "JUP", 2, "EUR", 6)
    swap = _trade(store, "2024-12-01", "JUP", -2, "SOL", 10)
    _trade(store, "2025-01-03", "SOL", -6, "EUR", 24)
    preview = WalletFifoPreviewService(store).preview()
    assert preview.unmatched_count == 0 and preview.unmatched == []
    assert preview.status == "blocked" and preview.fifo_valuation_pending == 2
    assert [row.fifo_valuation_pending for row in preview.year_summaries] == [1, 1]
    assert [lot.source_event_id for lot in preview.pending_lots] == [swap.event_id]
    assert {row.reason for row in preview.pending_valuations} == {
        "missing_disposal_proceeds", "missing_acquisition_cost",
    }


def test_legacy_not_null_upgrade_only_on_successful_rebuild(tmp_path):
    path = tmp_path / "legacy.duckdb"
    store = DuckDbStore(path)
    _trade(store, "2024-11-30", "JUP", 2, "EUR", 6)
    tax = TaxService(store)
    tax.rebuild_fifo()
    original_lots = tax.list_tax_lots()
    original_summary = tax.latest_summary()
    with store.connect() as con:
        con.execute("alter table tax_lots alter column cost_basis_eur_total set not null")
        con.execute("alter table tax_unmatched_disposals alter column proceeds_total_eur set not null")
        for column in ("reason", "lot_id", "acquisition_source_event_id"):
            con.execute(f"alter table tax_unmatched_disposals drop column {column}")

    def schema():
        with store.connect() as con:
            return con.execute("""
                select column_name, is_nullable from information_schema.columns
                where (table_name = 'tax_lots' and column_name = 'cost_basis_eur_total')
                    or (table_name = 'tax_unmatched_disposals'
                        and column_name in ('proceeds_total_eur', 'reason', 'lot_id', 'acquisition_source_event_id'))
                order by column_name
            """).fetchall()

    legacy = [("cost_basis_eur_total", "NO"), ("proceeds_total_eur", "NO")]
    store = DuckDbStore(path)
    tax = TaxService(store)
    assert tax.list_unmatched_disposals() == [] and tax.pending_valuations_by_year() == {}
    assert schema() == legacy
    # Der Integritätsabgleich schlägt erst nach DDL und Schreiben des neuen Laufs fehl.
    with pytest.raises(ValueError, match="Helium-FIFO"):
        tax._replace_tax_tables([], [], [], helium_binding="changed")
    assert schema() == legacy
    assert tax.latest_summary() == original_summary and tax.list_tax_lots() == original_lots
    _trade(store, "2024-12-01", "JUP", -2, "SOL", 10)
    tax.rebuild_fifo()
    assert len(schema()) == 5 and all(nullable == "YES" for _, nullable in schema())
    reopened = TaxService(DuckDbStore(path))
    assert reopened.list_tax_lots()[-1].cost_basis_eur_total is None
    assert reopened.list_unmatched_disposals()[0].proceeds_total_eur is None
    assert reopened.pending_valuations_by_year() == {2024: 1}


def test_wallet_transfer_preserves_unknown_basis_and_original_reference(tmp_path):
    store = DuckDbStore(tmp_path / "wallet.duckdb")
    _trade(store, "2024-11-30", "JUP", 2, "EUR", 6)
    swap = _trade(store, "2024-12-01", "JUP", -2, "SOL", 10)
    _quote(store, "SOL", 1)
    store.add_canonical_events([
        CanonicalEventCreate(
            source="binance", account="Synthetic Spot", event_type="transfer",
            event_time=datetime(2024, 12, 4, tzinfo=timezone.utc), asset="SOL",
            quantity=D("-4"), tx_id="synthetic-transfer",
        ),
        CanonicalEventCreate(
            source="solana_rpc", account="Synthetic Wallet", event_type="transfer",
            event_time=datetime(2024, 12, 4, 0, 5, tzinfo=timezone.utc), asset="SOL",
            quantity=D("4"), tx_id="synthetic-transfer",
        ),
        CanonicalEventCreate(
            source="solana_rpc", account="Synthetic Wallet", event_type="trade",
            event_time=datetime(2025, 1, 3, tzinfo=timezone.utc), asset="SOL",
            quantity=D("-3"), quote_asset="EUR", quote_quantity=D("12"),
        ),
    ])
    state = WalletFifoPreviewService(store).replay(split_swap_values=True)
    [trace] = state.transfer_traces
    assert trace.basis_valuation_pending
    [pending] = state.unmatched
    assert pending.acquisition_source_event_id == swap.event_id
    assert pending.reason == "missing_acquisition_cost"
    assert sorted(lot.quantity_remaining for lot in state.open_lots) == [1, 6]
    assert all(lot.cost_basis_eur_total is None for lot in state.open_lots)


def test_spot_reallocation_releases_pending_lot_exactly_once(tmp_path):
    store = DuckDbStore(tmp_path / "spot.duckdb")
    _trade(store, "2024-11-30", "JUP", 2, "EUR", 6)
    swap = _trade(store, "2024-12-01", "JUP", -2, "SOL", 10)
    _quote(store, "SOL", 1)
    sale = _trade(store, "2025-01-03", "SOL", -6, "EUR", 24)
    tax = TaxService(store)
    result = tax.rebuild_fifo()
    lot = next(item for item in result.lots if item.asset == "SOL")
    assert lot.quantity_remaining == 4 and len(result.unmatched) == 1
    acquisitions = {swap.event_id: lot}
    sales = {sale.event_id: BookedBitgetSpotSale(sale, D("6"), D("24"))}
    _, pending = release_replaced_spot_allocations(
        acquisitions, sales, result.lots, result.tax_lines, result.unmatched,
    )
    assert not pending and lot.quantity_remaining == 10
    chain = BitgetSpotFifoChain((
        BitgetSpotFifoEntry(swap.event_id, swap.event_time, 1, D("10"), D("0"), D("10")),
        BitgetSpotFifoEntry(sale.event_id, sale.event_time, 2, D("-6"), D("0"), D("4")),
    ), D("0"), D("4"), "a" * 64)
    lines, pending = allocate_bitget_spot_fifo(
        [("Synthetic Spot", "SOL", chain)], acquisitions, sales, tax._consume_fifo_asset,
    )
    assert not lines and len(pending) == 1 and lot.quantity_remaining == 4
    assert pending[0].reason == "missing_acquisition_cost"
    assert pending[0].lot_id == lot.lot_id and pending[0].matched_quantity == 6


@pytest.mark.parametrize("historical", [True, False])
def test_original_unpriced_quote_leg_cannot_create_a_gain_or_loss(tmp_path, historical):
    store = DuckDbStore(tmp_path / "quote.duckdb")
    if historical:
        rows = (
            "2024-01-01T00:00:00Z,BTC,0.01,buy,EUR,100\n"
            "2024-02-01T00:00:00Z,BTC,-0.01,sell,USDT,150\n"
            "2025-01-01T00:00:00Z,TRUMP,10,buy,USDT,150\n"
        )
    else:
        rows = (
            "2025-01-01T00:00:00Z,USDT,100,buy,EUR,100\n"
            "2025-01-02T00:00:00Z,TRUMP,10,buy,USDT,100\n"
            "2025-01-03T00:00:00Z,USDT,150,buy,EUR,150\n"
            "2025-01-04T00:00:00Z,TRUMP,-10,sell,USDT,150\n"
        )
    batch = CsvRawImporter(store).import_text(
        source="binance", filename="synthetic-quote.csv",
        content="time,asset,amount,type,quote_asset,quote_quantity\n" + rows,
    )
    RawNormalizer(store).normalize_batch(batch.batch_id)
    if historical:
        store.add_price_point(PricePointCreate(
            asset="USDT", price_eur=D("1.20"), source="unit",
            priced_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
        ))
    tax = TaxService(store)
    result = tax.rebuild_fifo()
    assert result.tax_lines == [] and len(result.unmatched) == 2
    expected = {2024: 1, 2025: 1} if historical else {2025: 2}
    assert tax.pending_valuations_by_year() == expected
    assert result.unmatched[0].reason == "missing_disposal_proceeds"
    if historical:
        assert result.unmatched[1].reason == "missing_acquisition_cost"
        assert result.unmatched[1].proceeds_total_eur == 180
    else:
        assert result.unmatched[1].reason == "missing_cost_and_proceeds"
    years = TaxYearService(store)
    assert years.detail(2025).fifo_valuation_pending == expected[2025]
    assert years.filing_summary(2025).lines[0].amount_eur is None
    assert years.asset_fifo_correction_review(2025, min_abs_gain_eur=D("10")).rows == []


def test_pending_wallet_review_is_reproducible_before_and_after_sale(tmp_path):
    store = DuckDbStore(tmp_path / "runs.duckdb")
    _trade(store, "2024-11-30", "JUP", 2, "EUR", 6)
    _trade(store, "2024-12-01", "JUP", -2, "SOL", 10)
    _quote(store, "SOL", "0.9")
    _trade(store, "2025-01-03", "SOL", -6, "EUR", 24)
    TaxService(store).rebuild_fifo()
    service = WalletFifoParallelRunService(store, artifact_root=tmp_path / "wallet-runs")
    request = WalletFifoParallelRunRequest(
        years=[2024, 2025], as_of=datetime(2025, 2, 1, tzinfo=timezone.utc),
    )
    report = service.run(request)
    assert report.acquisition_cost_evidence_review_count == 1
    assert report.unmatched_count == 0 and report.fifo_valuation_pending == 2
    assert report.provider_basis_gap_count == report.unexplained_unmatched_count == 0
    assert all(year.status == "blocked" for year in report.year_results)
    assert report.year_results[1].wallet_tax_lines_count == 0
    [asset] = report.year_results[1].asset_reconciliations
    assert asset.global_quantity == asset.wallet_quantity == 6 and asset.quantity_parity
    assert asset.valuation_pending and not asset.proceeds_parity
    delta = service.method_delta_explanation(run_id=report.run_id)
    group = next(row for row in delta.groups if row.asset == "SOL")
    assert group.event_set_parity and group.quantity_parity
    assert group.valuation_pending and not group.proceeds_reconciliation_ready
    assert group.top_events[0].global_tax_lines_count == group.top_events[0].wallet_tax_lines_count == 0
    repeated = service.run(request)
    assert repeated.semantic_sha256 == report.semantic_sha256


def test_wallet_comparison_counts_only_matched_lots_not_the_remaining_gap_summary(tmp_path):
    store = DuckDbStore(tmp_path / "partial.duckdb")
    store.add_canonical_events([CanonicalEventCreate(
        source="pionex", account="Independent", event_type="trade",
        event_time=datetime(2023, 12, 1, tzinfo=timezone.utc),
        asset="HNT", quantity=D("10"), quote_asset="EUR", quote_quantity=D("10"),
    )])
    _trade(store, "2024-01-01", "HNT", 4, "EUR", 20)
    _trade(store, "2024-02-02", "HNT", 1, "EUR", 5)
    _trade(store, "2024-03-01", "HNT", "-10.999", "USDT", 60)
    assert TaxService(store).rebuild_fifo().tax_lines == []
    service = WalletFifoParallelRunService(store, artifact_root=tmp_path / "wallet-runs")
    report = service.run(WalletFifoParallelRunRequest(
        years=[2024], as_of=datetime(2024, 4, 1, tzinfo=timezone.utc),
    ))
    assert report.unmatched_count == report.fifo_valuation_pending == 1
    [asset] = report.year_results[0].asset_reconciliations
    assert asset.valuation_pending and not asset.quantity_parity
    assert asset.global_quantity == D("10.999") and asset.wallet_quantity == 5
    [group] = service.method_delta_explanation(run_id=report.run_id).groups
    assert group.event_set_parity and group.valuation_pending
    assert group.quantity_delta == D("-5.999") and group.quantity_gap_events_count == 1
    assert group.top_events[0].global_tax_lines_count == group.top_events[0].wallet_tax_lines_count == 0
