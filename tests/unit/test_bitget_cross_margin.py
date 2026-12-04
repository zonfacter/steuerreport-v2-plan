from __future__ import annotations

import json
import os
from datetime import datetime
from decimal import Decimal

import pytest

from steuerreport_v2.contracts.connections import ConnectionCreate
from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.imports import ImportAssistantRequest, ImportBatchCreate, RawObjectCreate
from steuerreport_v2.db.ai_corrections import json_text, record, update
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.connections import ConnectionService
from steuerreport_v2.domain.import_assistant import ImportAssistantService
from steuerreport_v2.domain.pipeline import PipelineService
from steuerreport_v2.domain.review import ReviewService
from steuerreport_v2.domain.secret_vault import KEY_FILE_ENV
from steuerreport_v2.domain.tax import TaxService
from steuerreport_v2.importers.raw_normalizer import RawNormalizer
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder


_FINANCIAL = (
    "Time,Pair,Coin,Type,Amount,fee,Balance\n"
    "2025-07-11T11:07:00Z,,USDT,Borrow,-1,0,0\n"
    "2025-07-11T11:06:00Z,,DEMO,trans_to,-3,0,10.5\n"
    "2025-07-11T11:05:00Z,DEMOUSDT,DEMO,Buy,4,-0.5,14\n"
    "2025-07-11T11:05:00Z,DEMOUSDT,USDT,Sell,-7,0,1\n"
    "2025-07-11T11:00:00Z,,DEMO,trans_from,10,0,10\n"
    "2025-07-11T11:00:00Z,,USDT,Borrow,8,0,8\n"
)
_ORDER_HEADER = (
    "Date,Type,Business,Order ID,Trading Pair,Base Asset,Quote Asset,Direction,Price,Order amount,"
    "Average Price,Executed,Trading volume,Status\n"
)
_ORDER_ROW = (
    "2025-07-11T11:04:00Z,Limit,Cross Margin,SYN-ORDER,DEMOUSDT,DEMO,USDT,Buy,1.75,4,1.75,4,7,Fully executed\n"
)


@pytest.fixture
def application(tmp_path, monkeypatch):
    profile = tmp_path / "profile.json"
    profile.write_text("{}")
    key = tmp_path / "vault.key"
    key.write_bytes(os.urandom(32))
    key.chmod(0o600)
    monkeypatch.setenv(KEY_FILE_ENV, str(key))
    monkeypatch.setenv("STEUERREPORT_PRIVATE_PROFILE", str(profile))
    monkeypatch.setenv("STEUERREPORT_PRIVATE_CONFIG_DIR", str(tmp_path / "config"))
    store = DuckDbStore(tmp_path / "synthetic-cross-margin.duckdb")
    service = ImportAssistantService(store)
    connections = [str(ConnectionService(store).create(ConnectionCreate(
        provider="bitget", account="synthetic", label="Synthetic Bitget",
    )).id) for _ in range(2)]
    return store, service, *connections


def _request(content, connection):
    return ImportAssistantRequest(
        source="bitget", filename="native.csv", connection_id=connection, export_timezone="UTC",
        bitget_product_scope="cross_margin", content=content,
    )


def _trades(store):
    return [event for event in store.list_canonical_events() if event.event_type == "trade"]


def _positions(store):
    return {row.asset: row.quantity for row in BalanceLedgerBuilder(store).positions() if row.quantity}


@pytest.mark.parametrize("orders_first", [False, True])
def test_native_cross_margin_matches_gross_trade_and_posts_verified_deferred_fee_once(application, orders_first):
    store, service, connection, _ = application
    inputs = [_FINANCIAL, _ORDER_HEADER + _ORDER_ROW]
    if orders_first:
        inputs.reverse()
    initial = service.execute(_request(inputs[0], connection))
    initial_ids = {event.event_id for event in store.list_canonical_events(initial.batch.batch_id)}
    assert not _trades(store)
    service.execute(_request(inputs[1], connection))
    trade, = _trades(store)
    assert (trade.asset, trade.quantity, trade.quote_asset, trade.quote_quantity) == (
        "USDT", Decimal(-7), "DEMO", Decimal(4),
    )
    assert (trade.fee_asset, trade.fee_quantity) == ("DEMO", Decimal("-0.5"))
    assert trade.account == f"connection:{connection}:bitget:cross_margin"
    assert all(not event.quantity for event in store.list_canonical_events()
               if event.event_type == "unknown" and event.tx_id == trade.tx_id)
    assert _positions(store) == {"DEMO": Decimal("10.5")}
    acquired, = [lot for lot in TaxService(store).list_tax_lots() if lot.asset == "DEMO"]
    assert acquired.quantity_total == Decimal("3.5")
    issues = [issue for issue in ReviewService(store).gate().issues
              if issue.code == "swap_fee_allocation_review_required"]
    assert len(issues) == 1
    assert initial_ids == {event.event_id for event in store.list_canonical_events(initial.batch.batch_id)}
    before = store.list_canonical_events()
    PipelineService(store).rebuild_all()
    assert store.list_canonical_events() == before
    assert _positions(store) == {"DEMO": Decimal("10.5")}


def test_native_cross_margin_does_not_match_between_connections_or_reuse_duplicate_cash(application):
    store, service, connection, other = application
    finance = _request(_FINANCIAL, connection)
    service.execute(finance)
    service.execute(_request(_ORDER_HEADER + _ORDER_ROW, other))
    assert not _trades(store)
    assert _positions(store) == {"DEMO": Decimal("10.5")}

    overlapping = finance.model_copy(update={"content": "\n".join(_FINANCIAL.splitlines()[:-1]) + "\n"})
    assert not service.preview(overlapping).can_execute
    assert service.preview(overlapping.model_copy(update={"connection_id": other})).can_execute

    service.execute(_request(_ORDER_HEADER + _ORDER_ROW, connection))
    recorded, = _trades(store)
    assert recorded.account == f"connection:{connection}:bitget:cross_margin"
    assert len(store.list_import_batches()) == 3


@pytest.mark.parametrize("reason", ["ambiguous_orders", "missing_fee_posting", "unfilled_order"])
def test_incomplete_or_conflicting_cross_margin_proof_does_not_invent_trade(application, reason):
    store, service, connection, _ = application
    data = _FINANCIAL
    orders = _ORDER_HEADER + _ORDER_ROW
    if reason == "ambiguous_orders":
        orders += _ORDER_ROW.replace("SYN-ORDER", "SECOND-ORDER")
    elif reason == "missing_fee_posting":
        data = data.replace(",10.5\n", ",11\n")
    else:
        orders = orders.replace("Fully executed", "Canceled")
    service.execute(_request(data, connection))
    service.execute(_request(orders, connection))
    assert not _trades(store)
    assert any(issue.code == "bitget_cross_margin_evidence_unresolved" for issue in ReviewService(store).gate().issues)
    assert not any(event.fee_quantity for event in store.list_canonical_events())
    assert len(store.list_canonical_events()) == 6 + (2 if reason == "ambiguous_orders" else 1)


def test_removing_cross_margin_order_reopens_review_without_rebooking_cash(application):
    store, service, connection, _ = application
    financial = service.execute(_request(_FINANCIAL, connection)).batch
    orders = service.execute(_request(_ORDER_HEADER + _ORDER_ROW, connection)).batch
    assert len(_trades(store)) == 1
    original_ids = {event.event_id for event in store.list_canonical_events(financial.batch_id)}
    PipelineService(store).delete_import_and_rebuild(orders.batch_id)
    assert not _trades(store)
    assert _positions(store) == {"DEMO": Decimal("10.5")}
    assert {event.event_id for event in RawNormalizer(store).normalize_batch(financial.batch_id)} == original_ids


def test_existing_cross_margin_correction_and_associated_rows_survive_replay(application):
    store, service, connection, _ = application
    financial = service.execute(_request(_FINANCIAL, connection)).batch
    service.execute(_request(_ORDER_HEADER + _ORDER_ROW, connection))
    trade, = _trades(store)
    with store.connect() as con:
        original = record(con, "event", trade.event_id)
        update(con, "event", trade.event_id, {"fee_quantity": "-0.75"})
        corrected = record(con, "event", trade.event_id)
        con.execute("insert into ai_correction_overrides values (?, ?, ?, ?, ?)",
                    ["event", trade.event_id, json_text(original), json_text(corrected), "synthetic-override"])
    before = store.list_canonical_events()
    RawNormalizer(store).normalize_batch(financial.batch_id)
    PipelineService(store).rebuild_all()
    assert store.list_canonical_events() == before
    assert _positions(store) == {"DEMO": Decimal("10.25")}


def test_restored_archive_receipt_prevents_native_cross_margin_double_booking(application):
    store, service, connection, _ = application
    finance = service.execute(_request(_FINANCIAL, connection)).batch
    service.execute(_request(_ORDER_HEADER + _ORDER_ROW, connection))
    archive = store.create_import_batch_with_raw(
        ImportBatchCreate(source="bitget", filename="archived-receipts.csv", import_context={
            "archived_receipt_migration": "fixture",
            "product_scope": "cross_margin",
        }),
        [RawObjectCreate(row_number=1, payload_json=json.dumps({"receipt_provenance_json": "{}"}))],
    )
    raw, = store.list_raw_objects(archive.batch_id)
    persisted_archive = store.add_canonical_event(CanonicalEventCreate(
        source="bitget", event_time=datetime(2025, 7, 11, 11, 5), account="archive",
        event_type="trade", asset="USDT", quantity=Decimal(-7), quote_asset="DEMO",
        quote_quantity=Decimal("3.5"), raw_object_id=raw.raw_object_id,
    ))
    events = RawNormalizer(store).normalize_batch(finance.batch_id)
    assert all(event.quantity == 0 for event in events)
    assert [event.event_id for event in _trades(store)] == [persisted_archive.event_id]
    assert len(store.list_raw_objects(finance.batch_id)) == 6
