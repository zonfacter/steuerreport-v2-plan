from datetime import datetime, timezone
from decimal import Decimal
import hashlib
from io import BytesIO
import json
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pytest

from steuerreport_v2.api.app import create_app
from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.prices import PricePointCreate
from steuerreport_v2.contracts.tax_valuation import TaxPriceOrigin
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.fifo_methods import WALLET_DEPOT_FIFO_SCOPE
from steuerreport_v2.domain.price_evidence import price_point_fingerprint
from steuerreport_v2.domain.tax import TaxService
from steuerreport_v2.domain.tax_valuation import read_tax_valuation


def trade(store, day, asset, quantity, quote_asset, quote_quantity, fee=None):
    return store.add_canonical_events([CanonicalEventCreate(
        source="binance", account="Synthetic Spot", event_type="trade",
        event_time=datetime(2024, 1, day, 12), asset=asset,
        quantity=Decimal(quantity), quote_asset=quote_asset, quote_quantity=Decimal(quote_quantity),
        fee_asset=fee[0] if fee else None, fee_quantity=Decimal(fee[1]) if fee else None,
    )])[0]


def price(store, day, hour, asset, value, source):
    return store.add_price_point(PricePointCreate(
        asset=asset, price_eur=Decimal(value), priced_at=datetime(2024, 1, day, hour), source=source,
    ))


@pytest.mark.parametrize("wallet", [False, True], ids=["global", "wallet"])
def test_rebuild_records_only_applied_trade_prices_and_fee_roles(tmp_path, monkeypatch, wallet):
    store = DuckDbStore(tmp_path / "synthetic-valuation.duckdb")
    trade(store, 1, "BNB", "1", "EUR", "8")
    buy = trade(store, 2, "BTC", "4", "EUR", "80", fee=("EUR", "1.20"))
    sale = trade(store, 3, "BTC", "-1", "EUR", "45", fee=("BNB", "0.1"))
    swap = trade(store, 4, "USDC", "30", "BTC", "1", fee=("USDC", "1"))
    point = price(store, 3, 9, "BNB", "14.20", "synthetic:fee")
    selected = price(store, 4, 9, "USDC", "0.91", "synthetic:selected")
    rejected = price(store, 4, 13, "USDC", "500", "synthetic:after-event")
    alternative = price(store, 4, 9, "BTC", "99", "synthetic:alternative")
    assert read_tax_valuation(store, buy.event_id).status == "not_recorded"
    if wallet:
        monkeypatch.setattr("steuerreport_v2.domain.tax.active_fifo_scope", lambda _store: WALLET_DEPOT_FIFO_SCOPE)
    tax = TaxService(store)
    run = tax.rebuild_fifo()
    client = TestClient(create_app(store))

    def evidence(event):
        response = client.get(f"/api/v1/activity/events/{event.event_id}/tax-valuation-evidence")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        result = response.json()["data"]
        assert result["run_id"] == tax.latest_summary().run_id
        assert result["status"] == "recorded"
        return {item.get("swap_effect") or item["role"]: item for item in result["entries"]}

    bought = evidence(buy)
    assert bought["trade_buy"]["method"] == "booked_eur"
    assert Decimal(bought["trade_buy"]["transaction_unit_price_eur"]) == 20
    assert Decimal(bought["fee"]["amount_eur"]) == Decimal("1.20")
    assert bought["fee"]["allocation"] == "acquisition_cost"
    assert next(lot for lot in run.lots if lot.source_event_id == buy.event_id).cost_basis_eur_total == Decimal("81.20")

    sold = evidence(sale)
    assert Decimal(sold["trade_sell"]["amount_eur"]) == 45
    assert sold["fee"]["price_id"] == point.price_id
    assert Decimal(sold["fee"]["amount_eur"]) == Decimal("1.42")
    assert next(line for line in run.tax_lines if line.source_event_id == sale.event_id and line.asset == "BTC").disposal_proceeds_eur == Decimal("43.58")

    swapped = evidence(swap)
    assert tax.latest_summary().swap_valuation_method == "bmf_split_swap_v1"
    proceeds, basis = swapped["disposal_proceeds"], swapped["acquisition_cost"]
    assert (proceeds["asset"], proceeds["transaction_asset"], proceeds["swap_price_basis"]) == ("USDC", "BTC", "received")
    assert (basis["asset"], basis["transaction_asset"], basis["swap_price_basis"]) == ("BTC", "USDC", "given")
    assert proceeds["price_id"] == selected.price_id and proceeds["price_id"] != rejected.price_id
    assert basis["price_id"] == alternative.price_id
    assert Decimal(proceeds["amount_eur"]) == Decimal("27.30")
    assert Decimal(basis["amount_eur"]) == Decimal("99")
    assert next(lot for lot in run.lots if lot.source_event_id == swap.event_id).cost_basis_eur_total == Decimal("99")
    assert next(line for line in run.tax_lines if line.source_event_id == swap.event_id).disposal_proceeds_eur == Decimal("27.30")
    assert swapped["fee"]["method"] == "quantity_only"
    assert swapped["fee"]["amount_eur"] is None
    assert swapped["fee"]["allocation"] == "review_required"
    assert Decimal(swapped["fee"]["reference_amount_eur"]) == Decimal("0.91")
    assert swapped["fee"]["price_id"] == proceeds["price_id"] == selected.price_id
    assert swapped["fee"]["unit_price_eur"] == proceeds["unit_price_eur"]
    assert swapped["fee"]["price_reference_at"] == proceeds["price_reference_at"]
    assert next(lot for lot in run.lots if lot.source_event_id == swap.event_id).quantity_total == 29
    assert [line.asset for line in run.tax_lines if line.source_event_id == swap.event_id] == ["BTC"]
    old = read_tax_valuation(store, swap.event_id)
    orphaned = run.tax_lines[0].model_copy(update={"lot_id": "orphan"})
    with pytest.raises(ValueError, match="Tabellentausch"):
        tax._replace_tax_tables(
            run.lots, [orphaned, *run.tax_lines[1:]], run.unmatched,
            fifo_method=tax.latest_summary().fifo_method,
        )
    assert read_tax_valuation(store, swap.event_id) == old
    price(store, 4, 11, "USDC", "1.20", "synthetic:later-import")
    TaxService(store).preview_global_fifo()
    assert read_tax_valuation(store, swap.event_id) == old


def test_missing_swap_prices_do_not_show_future_price_or_provisional_zero_as_evidence(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic-missing-valuation.duckdb")
    buy = trade(store, 2, "BTC", "2", "USDC", "50")
    price(store, 2, 13, "USDC", "0.9", "synthetic:after-event")
    TaxService(store).rebuild_fifo()
    entries = read_tax_valuation(store, buy.event_id).entries
    assert {entry.swap_effect for entry in entries} == {"disposal_proceeds", "acquisition_cost"}
    for entry in entries:
        assert entry.method == "missing_price"
        assert entry.amount_eur is None
        assert entry.price_id is None
        assert entry.transaction_unit_price_eur is None


def test_swap_sale_and_fee_in_received_asset_use_same_price(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic-swap-valuation.duckdb")
    trade(store, 1, "BTC", "2", "EUR", "60")
    swap = trade(store, 2, "BTC", "-1", "USDC", "50", fee=("USDC", "1"))
    selected = price(store, 2, 9, "USDC", "0.80", "synthetic:received-asset")
    basis_price = price(store, 2, 9, "BTC", "200", "synthetic:given-asset")
    run = TaxService(store).rebuild_fifo()
    principal, basis, fee = read_tax_valuation(store, swap.event_id).entries
    assert principal.swap_effect == "disposal_proceeds" and fee.role == "fee"
    assert basis.swap_effect == "acquisition_cost" and basis.price_id == basis_price.price_id
    assert basis.amount_eur == 200
    assert principal.price_id == fee.price_id == selected.price_id
    assert principal.amount_eur == 40 and fee.amount_eur == Decimal("0.80")
    assert fee.allocation == "net_quote_deduction"
    [sale] = run.tax_lines
    assert sale.disposal_proceeds_eur == Decimal("39.20")
    [received_lot] = [lot for lot in run.lots if lot.source_event_id == swap.event_id]
    assert received_lot.quantity_total == 49 and received_lot.cost_basis_eur_total == 200


@pytest.mark.parametrize("available", ["given", "received"])
def test_swap_fallback_is_only_for_proceeds(tmp_path, available):
    store = DuckDbStore(tmp_path / "synthetic-swap-fallback.duckdb")
    trade(store, 1, "SOL", "2", "EUR", "100")
    swap = trade(store, 2, "JUP", "10", "SOL", "1", fee=("JUP", "0.01"))
    point = price(store, 2, 11, "SOL" if available == "given" else "JUP", "30", "synthetic:market")
    TaxService(store).rebuild_fifo()
    proceeds, basis, fee = read_tax_valuation(store, swap.event_id).entries
    assert fee.amount_eur is None and fee.allocation == "review_required"
    assert fee.reference_amount_eur == (None if available == "given" else Decimal("0.30"))
    assert fee.price_id == (None if available == "given" else point.price_id)
    assert proceeds.price_id == point.price_id
    assert proceeds.swap_price_basis == ("given_fallback" if available == "given" else "received")
    assert basis.swap_price_basis == "given"
    assert basis.method == ("historical_price" if available == "given" else "missing_price")
    assert basis.amount_eur == (Decimal(30) if available == "given" else None)


def test_positive_nonstable_swap_rebuild_splits_proceeds_and_later_cost_basis(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic-nonstable-swap.duckdb")
    trade(store, 1, "SOL", "2", "EUR", "200")
    swap = trade(store, 2, "JUP", "10", "SOL", "2")
    price(store, 2, 9, "SOL", "120", "synthetic:given")
    price(store, 2, 9, "JUP", "30", "synthetic:received")
    [sale] = store.add_canonical_events([CanonicalEventCreate(
        source="binance", account="Synthetic Spot", event_type="trade",
        event_time=datetime(2025, 2, 3, 12), asset="JUP", quantity=Decimal("-10"),
        quote_asset="EUR", quote_quantity=Decimal("400"),
    )])
    run = TaxService(store).rebuild_fifo()
    assert next(line for line in run.tax_lines if line.source_event_id == swap.event_id).disposal_proceeds_eur == 300
    assert next(line for line in run.tax_lines if line.source_event_id == sale.event_id).acquisition_cost_eur == 240


def test_year_package_hashes_the_exact_applied_valuations(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic-year-valuations.duckdb")

    def book(at, asset, quantity, counter_asset, counter_quantity, fee_asset=None, fee_quantity=None):
        return store.add_canonical_events([CanonicalEventCreate(
            source="binance", account="Synthetic Spot", event_type="trade",
            event_time=datetime.fromisoformat(at), asset=asset, quantity=Decimal(quantity),
            quote_asset=counter_asset, quote_quantity=Decimal(counter_quantity), fee_asset=fee_asset,
            fee_quantity=Decimal(fee_quantity) if fee_quantity is not None else None,
        )])[0]

    prior = book("2024-12-29T12:00:00+00:00", "BTC", "3", "EUR", "60")
    buy = book("2024-12-31T23:30:00+00:00", "BTC", "2", "EUR", "80", "EUR", "1.20")
    sale = book("2025-01-03T12:00:00+00:00", "BTC", "-1", "EUR", "65", "EUR", "2")
    swap = book("2025-01-04T12:00:00+00:00", "BTC", "-1", "USDC", "50", "USDC", "1")
    unlinked = book("2024-12-29T13:00:00+00:00", "SOL", "1", "EUR", "5")
    next_year = book("2025-12-31T23:30:00+00:00", "ETH", "1", "EUR", "120")
    point = store.add_price_point(PricePointCreate(
        asset="USDC", price_eur=Decimal("0.90"), source="synthetic:historical",
        priced_at=datetime(2025, 1, 4, 9, tzinfo=timezone.utc),
    ))
    store.add_price_point(PricePointCreate(
        asset="BTC", price_eur=Decimal("90"), source="synthetic:other-leg",
        priced_at=datetime(2025, 1, 4, 9, tzinfo=timezone.utc),
    ))
    origin = TaxPriceOrigin(
        price_observed_at=datetime(2025, 1, 4, 8, 57, tzinfo=timezone.utc),
        price_original_currency="USD", price_original_value=Decimal("1"),
        fx_rate_to_eur=Decimal("0.90"), fx_source="synthetic:fx",
        fx_date=datetime(2025, 1, 3).date(), import_preview_id="synthetic-import",
        source_sha256=["a" * 64, "b" * 64],
    )
    with store.connect() as con:
        con.execute("insert into historical_price_origins values (?, ?, ?)",
                    [point.price_id, price_point_fingerprint(point), origin.model_dump_json()])
    tax = TaxService(store)
    tax.rebuild_fifo()
    latest = tax.latest_summary()
    # A later import of a nearer rate cannot rewrite evidence from a completed calculation.
    store.add_price_point(PricePointCreate(
        asset="USDC", price_eur=Decimal("0.98"), source="synthetic:after-tax-run",
        priced_at=datetime(2025, 1, 4, 11, tzinfo=timezone.utc),
    ))
    missing = book("2025-05-01T10:00:00+00:00", "ADA", "2", "EUR", "7")
    client = TestClient(create_app(store))
    path = "/api/v1/export/tax-years/2025/evidence-package.zip"
    response = client.get(path)
    assert response.status_code == 200 and response.headers["x-steuerreport-cache"] == "miss"
    archived = client.get(path)
    assert archived.headers["x-steuerreport-cache"] == "hit" and archived.content == response.content
    member = "04_Preise_Paritaet/tax-year-2025-applied-valuations.json"
    with ZipFile(BytesIO(response.content)) as package:
        manifest = json.loads(package.read("00_Manifest/year-evidence-manifest.json"))
        raw = package.read(member)
        expected = next(row for row in manifest["files"] if row["path"] == member)
        assert expected["size_bytes"] == len(raw) and expected["sha256"] == hashlib.sha256(raw).hexdigest()
    evidence = json.loads(raw)
    assert evidence["schema_version"] == "tax-year-applied-valuations-v1"
    assert evidence["reporting_timezone"] == "Europe/Berlin"
    assert evidence["run_id"] == manifest["calculation_run_id"] == latest.run_id
    events = {event["event_id"]: event for event in evidence["events"]}
    assert set(events) == {event.event_id for event in (prior, buy, sale, swap, missing)}
    assert next_year.event_id not in events and unlinked.event_id not in events
    assert events[missing.event_id]["status"] == "not_recorded"
    assert events[missing.event_id]["entries"] == []
    assert events[prior.event_id]["scope"] == "fifo_link"
    assert events[buy.event_id]["scope"] == "reporting_year"
    for event in (prior, buy, sale, swap):
        current = read_tax_valuation(store, event.event_id)
        entries = [item.model_dump(mode="json", exclude_none=True) for item in current.entries]
        assert events[event.event_id]["status"] == "recorded"
        assert events[event.event_id]["entries"] == entries
    selected, basis, fee = events[swap.event_id]["entries"]
    assert selected["price_id"] == fee["price_id"] == point.price_id
    assert selected["swap_price_basis"] == "received" and basis["swap_price_basis"] == "given"
    assert selected["price_origin"] == "import_snapshot" and selected["source_sha256"] == origin.source_sha256
    assert Decimal(selected["fx_rate_to_eur"]) == origin.fx_rate_to_eur
    assert selected["fx_date"] == "2025-01-03" and selected["price_observed_at"] == "2025-01-04T08:57:00Z"
    assert Decimal(selected["amount_eur"]) == 45 and Decimal(basis["amount_eur"]) == 90
    assert fee["allocation"] == "net_quote_deduction" and Decimal(fee["amount_eur"]) == Decimal("0.90")
