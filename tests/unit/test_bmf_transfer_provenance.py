from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json

from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
from steuerreport_v2.contracts.wallet_fifo_runs import WalletFifoParallelRunRequest
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.bmf_compliance import BmfComplianceMatrixService
from steuerreport_v2.domain.bmf_transfer_provenance import assess_transfer_provenance
from steuerreport_v2.domain.tax import TaxService
from steuerreport_v2.domain.tax_wallet_fifo import WalletFifoPreviewService
from steuerreport_v2.domain.wallet_fifo_acceptance import WalletFifoMethodAcceptanceService
from test_verified_cex_transfers import BUY_DATES, seed_verified_cex_transfer


START = datetime(2025, 1, 2, tzinfo=UTC)
AS_OF = datetime(2025, 12, 31, 22, 59, tzinfo=UTC)


def _raw(store, source, values):
    batch = store.create_import_batch(
        ImportBatchCreate(source=source, filename="synthetisches-original.csv", file_hash="a" * 64)
    )
    return store.add_raw_object(batch.batch_id, RawObjectCreate(row_number=1, payload_json=json.dumps(values)))


def _wallet_event(store, day, account, event_type, quantity, *, price=None, tx_id=None, original=True, asset="BTC"):
    source = "test_wallet"
    payload = {"asset": asset, "account": account, "quantity": quantity, "tx_id": tx_id, "eur": price}
    original_id = _raw(store, source, payload).raw_object_id if original else None
    return store.add_canonical_event(CanonicalEventCreate(
        source=source, account=account, event_type=event_type, event_time=START + timedelta(days=day),
        asset=asset, quantity=Decimal(quantity), quote_asset="EUR" if price else None, quote_quantity=price,
        raw_object_id=original_id, tx_id=tx_id,
    ))


def _registry_file(path):
    def wallet(name):
        return {
            "source_id": name, "label": name, "source_type": "wallet", "role": "deposit",
            "ownership": "owned", "portfolio_policy": "include", "fifo_policy": "owned_pool",
            "valid_from": "2024-01-01T00:00:00Z", "coverage_status": "complete",
            "identifiers": [{"kind": "wallet", "value": name}],
            "evidence_refs": ["fixture:wallet-ownership:" + name],
        }

    path.write_text(json.dumps({"registry_version": "fixture1", "entries": [wallet("alpha"), wallet("beta")]}))


def _run(store):
    acceptance = WalletFifoMethodAcceptanceService(store)
    run = acceptance.run_service.run(WalletFifoParallelRunRequest(years=[2025], as_of=AS_OF))
    return acceptance, run


def _matrix_row(store):
    return next(
        row for row in BmfComplianceMatrixService(store).matrix().requirements
        if row.requirement_id == "transfer_provenance"
    )


def test_original_wallet_transfer_maintains_purchase_basis_and_marks_only_evidenced_legs(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "tax.duckdb")
    config = tmp_path / "source_registry.json"
    _registry_file(config)
    monkeypatch.setattr(WalletFifoPreviewService, "DEFAULT_SOURCE_REGISTRY_CONFIG", config)
    original = _wallet_event(store, 0, "alpha", "trade", "2", price="200")
    _wallet_event(store, 1, "alpha", "transfer", "-1", tx_id="synthetic-tx")
    _wallet_event(store, 1, "beta", "transfer", "1", tx_id="synthetic-tx")
    _wallet_event(store, 2, "beta", "trade", "-1", price="170")
    _wallet_event(store, 3, "beta", "transfer", "10", asset="EUR")
    TaxService(store).rebuild_fifo()
    acceptance, _ = _run(store)
    coverage = assess_transfer_provenance(acceptance.run_service, acceptance.readiness())
    assert (coverage.event_count, coverage.fiat_events_count, coverage.documented_count, coverage.open_count) == (2, 1, 2, 0)
    assert coverage.years == [2025] and coverage.open_years == []

    replay = acceptance.run_service.preview_service.replay(as_of=AS_OF)
    line, = replay.tax_lines
    assert (line.acquisition_source_event_id, line.acquired_at, line.acquisition_cost_eur) == (
        original.event_id, original.event_time, Decimal("100"),
    )
    matrix = _matrix_row(store)
    assert matrix.implementation_status == "implemented"
    assert matrix.evidence_status == "review"
    assert matrix.strict_ready is False
    assert next(item for item in matrix.metrics if item.key == "transfer_open_events").value == 0

    # Ohne eine Wallet-Eigentumsakte genuegt selbst dieselbe TXID nicht.
    config.unlink()
    coverage = assess_transfer_provenance(acceptance.run_service, acceptance.readiness())
    assert coverage.documented_count == 0 and coverage.open_years == [2025]


def test_transfer_keeps_missing_acquisition_original_and_altered_trace_open(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "tax.duckdb")
    config = tmp_path / "source_registry.json"
    _registry_file(config)
    monkeypatch.setattr(WalletFifoPreviewService, "DEFAULT_SOURCE_REGISTRY_CONFIG", config)
    _wallet_event(store, 0, "alpha", "trade", "1", price="100", original=False)
    _wallet_event(store, 1, "alpha", "trade", "1", price="120")
    _wallet_event(store, 2, "alpha", "transfer", "-2", tx_id="synthetic-tx")
    _wallet_event(store, 2, "beta", "transfer", "2", tx_id="synthetic-tx")
    acceptance, run = _run(store)
    current = acceptance.readiness()
    coverage = assess_transfer_provenance(acceptance.run_service, current)
    assert coverage.run_status == "current" and coverage.open_count == 2
    trace, = acceptance.run_service.preview_service.replay(as_of=AS_OF).transfer_traces
    assert trace.status == "ok" and trace.carried_cost_basis_eur == 220
    assert (trace.basis_covered_quantity, trace.basis_missing_quantity) == (1, 1)

    path = acceptance.run_service.evidence_path(run.run_id, "wallet_fifo_transfer_traces.csv.gz")
    assert path is not None
    path.write_bytes(path.read_bytes() + b"tampered")
    assert assess_transfer_provenance(acceptance.run_service, current).run_status == "invalid"
    assert _matrix_row(store).evidence_status == "blocked"

    _wallet_event(store, 3, "alpha", "transfer", "-1", tx_id="another-tx")
    stale = assess_transfer_provenance(acceptance.run_service, acceptance.readiness())
    assert stale.run_status == "stale" and stale.documented_count == 0 and stale.open_count == 3


def test_revalidated_cex_originals_bind_original_fifo_lots_and_settlement_legs(tmp_path):
    store = DuckDbStore(tmp_path / "tax.duckdb")
    data = seed_verified_cex_transfer(store)
    for acquisition in data.acquisitions:
        raw = _raw(store, acquisition.source, {
            "quantity": str(acquisition.quantity), "eur": str(acquisition.quote_quantity),
            "timestamp": acquisition.event_time.isoformat(), "asset": acquisition.asset,
        })
        with store.connect() as con:
            con.execute(
                "update canonical_events set raw_object_id = ? where event_id = ?",
                [raw.raw_object_id, acquisition.event_id],
            )
    acceptance, _ = _run(store)
    coverage = assess_transfer_provenance(acceptance.run_service, acceptance.readiness())
    assert (coverage.event_count, coverage.documented_count, coverage.open_count) == (2, 2, 0)
    replay = acceptance.run_service.preview_service.replay(as_of=AS_OF)
    trace, = replay.transfer_traces
    assert (trace.lots_moved, trace.basis_lots_count, trace.basis_covered_quantity, trace.carried_cost_basis_eur) == (2, 2, 80, 69)
    target_lots = [lot for lot in replay.open_lots if lot.pool_id == trace.target_pool_id]
    assert [lot.acquired_at for lot in target_lots] == list(BUY_DATES)
