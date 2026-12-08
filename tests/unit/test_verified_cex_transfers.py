"""Synthetische Originalbelege im regulaeren History-Import und FIFO-Aufbau."""

import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from steuerreport_v2.contracts.admin import AdminSettingWrite
from steuerreport_v2.contracts.events import CanonicalEvent, CanonicalEventCreate
from steuerreport_v2.contracts.history import HistoryApprove
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.admin import AdminService
from steuerreport_v2.domain.history_cex import CexHistoryCollector
from steuerreport_v2.domain.history_preview import HistoryPreview
from steuerreport_v2.domain.history_storage import HistoryStorage
from steuerreport_v2.domain.history_types import (
    HistoryFetchError,
    HistoryOptions,
    HistoryRecord,
    HistoryTarget,
)
from steuerreport_v2.domain.pipeline import PipelineService
from steuerreport_v2.domain.tax_wallet_fifo import WalletFifoPreviewService
from steuerreport_v2.domain.verified_cex_transfers import verified_cex_transfers
from steuerreport_v2.importers.csv_raw_importer import CsvRawImporter

BINANCE_WITHDRAWAL = "/sapi/v1/capital/withdraw/history"
BITGET_DEPOSIT = "/api/v2/spot/wallet/deposit-records"
TX_ID = "0x" + "ab" * 32
DESTINATION = "0x" + "12" * 20
START = datetime(2025, 2, 10, 0, tzinfo=UTC)
INITIATED = START + timedelta(hours=12)
CREDITED = INITIATED + timedelta(seconds=40)
COMPLETED = INITIATED + timedelta(seconds=60)
BUY_DATES = (datetime(2025, 1, 2, tzinfo=UTC), datetime(2025, 1, 3, tzinfo=UTC))


@dataclass(frozen=True)
class SeededTransfer:
    source: HistoryTarget
    target: HistoryTarget
    outbound_record: HistoryRecord
    inbound_record: HistoryRecord
    acquisitions: tuple[CanonicalEvent, ...]

    @property
    def bitget_spot_account(self):
        return f"{self.target.account}:bitget:spot"


def _named_target(provider):
    connection = str(uuid4())
    return HistoryTarget(
        source_ref=f"synthetic-{provider}", label=f"Synthetic {provider}", provider=provider,
        account=f"connection:{connection}", connection_id=connection,
    )


def _funding_record(store, target, endpoint, payload):
    collector = CexHistoryCollector(
        store, target, HistoryOptions(START, START + timedelta(days=1), ("BTCUSDT",)),
    )
    timestamp = collector._timestamp(endpoint, payload)
    return collector._funding(endpoint, payload, [], timestamp)


def _seed_records(store):
    if store.list_canonical_events():
        raise ValueError("Nur fuer leere synthetische Testdatenbanken.")
    source = _named_target("binance")
    target = _named_target("bitget")
    purchases = store.add_canonical_events([
        CanonicalEventCreate(source="binance", account=source.account, event_type="trade", asset="USDT",
                             event_time=when, quantity=quantity, quote_asset="EUR", quote_quantity=cost)
        for when, quantity, cost in zip(BUY_DATES, (50, 70), (45, 56), strict=True)
    ])
    withdrawal_payload = {
        "id": "synthetic-withdrawal-1", "coin": "USDT", "amount": "80.00", "transactionFee": "0",
        "network": "BSC", "address": DESTINATION, "txId": TX_ID,
        "status": 6, "walletType": 0, "transferType": 0,
        "applyTime": INITIATED.strftime("%Y-%m-%d %H:%M:%S"),
        "completeTime": COMPLETED.strftime("%Y-%m-%d %H:%M:%S"),
    }
    deposit_payload = {
        "orderId": "synthetic-deposit-1", "coin": "USDT", "size": "80", "fee": "0",
        "chain": "BEP20", "toAddress": "0X" + DESTINATION[2:], "tradeId": "0X" + TX_ID[2:].upper(),
        "type": "deposit", "dest": "on_chain", "status": "success",
        "cTime": str(int(CREDITED.timestamp() * 1000)), "uTime": str(int(COMPLETED.timestamp() * 1000)),
    }
    return SeededTransfer(
        source, target,
        _funding_record(store, source, BINANCE_WITHDRAWAL, withdrawal_payload),
        _funding_record(store, target, BITGET_DEPOSIT, deposit_payload),
        tuple(purchases),
    )


def _prepare_history(store, target, record):
    storage = HistoryStorage(store)
    job_id = str(uuid4())
    digest = storage.write_record(job_id, record)
    job = {
        "id": job_id, "source_ref": target.source_ref, "provider": target.provider, "status": "ready",
        "_target": asdict(target), "_options": {"start": START.isoformat(), "end": (START + timedelta(days=1)).isoformat()},
        "_records": {record.identity: digest},
    }
    storage.save(job)
    job["_preview"] = HistoryPreview(store).prepare(job, target)
    storage.save(job)
    return job


def _approve_history(store, job):
    return HistoryPreview(store).apply(job, HistoryApprove(
        actor="Synthetische Pruefung", preview_sha256=job["_preview"]["preview_sha256"],
        confirm_import=True, confirm_recalculation=True,
    ))


def _apply_history(store, target, record):
    result = _approve_history(store, _prepare_history(store, target, record))
    assert result["status"] == "succeeded"
    return result["_preview"]


def seed_verified_cex_transfer(store: DuckDbStore) -> SeededTransfer:
    """Befuellt eine leere Testdatenbank ueber den regulären History-Import."""
    data = _seed_records(store)
    _apply_history(store, data.source, data.outbound_record)
    _apply_history(store, data.target, data.inbound_record)
    return data


def _transfer_projection(store, data):
    events = store.list_canonical_events()
    outgoing, = [event for event in events if event.source_ref == data.outbound_record.identity]
    incoming, = [event for event in events if event.source_ref == data.inbound_record.identity]
    with store.connect() as con:
        amount_legs = con.execute(
            "select event_id, account, delta_quantity from balance_ledger "
            "where event_id in (?, ?) and delta_quantity<>0 order by delta_quantity",
            [outgoing.event_id, incoming.event_id],
        ).fetchall()
        flows = con.execute(
            "select event_id, source_node, target_node, asset, quantity from flow_ledger where event_id in (?, ?)",
            [outgoing.event_id, incoming.event_id],
        ).fetchall()
    return outgoing, incoming, amount_legs, flows


def test_managed_funding_carries_each_posting_once_with_original_fifo_lots(tmp_path):
    store = DuckDbStore(tmp_path / "verified.duckdb")
    data = seed_verified_cex_transfer(store)
    outgoing, incoming, amount_legs, flows = _transfer_projection(store, data)

    assert amount_legs == [
        (outgoing.event_id, data.source.account, Decimal(-80)),
        (incoming.event_id, data.bitget_spot_account, Decimal(80)),
    ]
    assert flows == [(incoming.event_id, data.source.account, data.bitget_spot_account, "USDT", Decimal(80))]

    fifo = WalletFifoPreviewService(store, shared_preview_cache=False)
    replay = fifo.replay()
    trace, = [row for row in replay.transfer_traces if row.target_event_id == incoming.event_id]
    assert trace.status == "cross_cex_transfer_evidence_complete"
    assert (trace.quantity, trace.fee_quantity, trace.lots_moved, trace.carried_cost_basis_eur) == (80, 0, 2, 69)
    target_pool = f"bitget:{data.bitget_spot_account}"
    lots = [lot for lot in replay.open_lots if lot.pool_id == target_pool and lot.asset == "USDT"]
    assert [(lot.acquired_at, lot.quantity_remaining, lot.cost_basis_eur_total) for lot in lots] == [
        (BUY_DATES[0], Decimal(50), Decimal(45)),
        (BUY_DATES[1], Decimal(30), Decimal(24)),
    ]
    origins = {lot.lot_id: lot.source_event_id for lot in replay.all_lots}
    assert [origins[lot.origin_lot_id] for lot in lots] == [event.event_id for event in data.acquisitions]

    in_transit = fifo.replay(as_of=INITIATED + timedelta(seconds=20))
    source_pool = f"binance:{data.source.account}"
    assert sum(lot.quantity_remaining for lot in in_transit.open_lots
               if lot.asset == "USDT" and lot.pool_id == source_pool) == 40
    assert not any(lot.asset == "USDT" and lot.pool_id == target_pool for lot in in_transit.open_lots)

    for target, record in ((data.source, data.outbound_record), (data.target, data.inbound_record)):
        preview = _apply_history(store, target, record)
        assert preview["new_records"] == 0
        assert preview["duplicate_records"] == 1
    assert _transfer_projection(store, data) == (outgoing, incoming, amount_legs, flows)


def test_identical_bitget_cash_in_csv_is_not_managed_deposit_proof(tmp_path):
    store = DuckDbStore(tmp_path / "unverified_csv.duckdb")
    data = _seed_records(store)
    _apply_history(store, data.source, data.outbound_record)
    row, = data.inbound_record.rows
    # Exact economic values and an apparent original wrapper still lack an approved managed job.
    csv_batch = CsvRawImporter(store).import_rows(
        source="bitget", filename="synthetic-deposits.csv", file_hash="sha256:" + "a" * 64,
        connection_id=data.target.connection_id,
        import_context={"product_scope": "spot", "export_timezone": "UTC", "timezone_basis": "operator_selected"},
        rows=[{**row, "raw_history_record": json.dumps(data.inbound_record.raw)}],
    )
    PipelineService(store).rebuild_after_import(csv_batch.batch_id)

    outgoing, incoming, amount_legs, flows = _transfer_projection(store, data)
    assert not verified_cex_transfers(store, store.list_canonical_events())
    assert outgoing.quantity == 0
    assert amount_legs == [(incoming.event_id, data.bitget_spot_account, Decimal(80))]
    assert flows == [(incoming.event_id, "external", data.bitget_spot_account, "USDT", Decimal(80))]


def test_spot_movement_inside_settlement_window_withholds_pair(tmp_path):
    store = DuckDbStore(tmp_path / "competing_movement.duckdb")
    data = _seed_records(store)
    _apply_history(store, data.source, data.outbound_record)
    store.add_canonical_event(CanonicalEventCreate(
        source="binance", account=data.source.account, event_type="trade", asset="BTC", quantity=Decimal("0.1"),
        event_time=INITIATED + timedelta(seconds=20), quote_asset="USDT", quote_quantity=Decimal(10),
    ))
    _apply_history(store, data.target, data.inbound_record)

    outgoing, incoming, amount_legs, flows = _transfer_projection(store, data)
    assert not verified_cex_transfers(store, store.list_canonical_events())
    assert outgoing.quantity == 0
    assert amount_legs == [(incoming.event_id, data.bitget_spot_account, Decimal(80))]
    assert flows == [(incoming.event_id, "external", data.bitget_spot_account, "USDT", Decimal(80))]


def test_missing_original_of_previously_approved_counterpart_aborts_apply(tmp_path):
    store = DuckDbStore(tmp_path / "missing_counterpart.duckdb")
    data = _seed_records(store)
    first = _prepare_history(store, data.source, data.outbound_record)
    _approve_history(store, first)
    candidate = _prepare_history(store, data.target, data.inbound_record)
    before = store.list_canonical_events()
    digest, = first["_records"].values()
    review_file = HistoryStorage(store).directory(first["id"]) / "records" / f"{digest}.json"
    review_file.unlink()

    try:
        _approve_history(store, candidate)
    except HistoryFetchError as error:
        assert error.code == "history_transfer_evidence_changed"
    else:
        raise AssertionError("Der Import muss bei fehlendem Original abbrechen.")
    assert store.list_canonical_events() == before
    assert HistoryStorage(store).load(candidate["id"])["status"] == "ready"


def test_internal_history_job_cannot_be_edited_through_general_settings(tmp_path):
    store = DuckDbStore(tmp_path / "internal_history_job.duckdb")
    storage = HistoryStorage(store)
    job = {"id": str(uuid4()), "status": "succeeded"}
    storage.save(job)
    key = f"history.job.{job['id']}"
    settings = AdminService(store)
    with pytest.raises(ValueError, match="history_settings_use_history_api"):
        settings.upsert_setting(AdminSettingWrite(key=key, value_json="{}"))
    assert not settings.delete_setting(key)
    assert storage.load(job["id"]) == job
