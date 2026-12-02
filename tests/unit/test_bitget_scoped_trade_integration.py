from __future__ import annotations

import os
from collections import defaultdict
from decimal import Decimal

from steuerreport_v2.contracts.connections import ConnectionCreate
from steuerreport_v2.contracts.imports import ImportAssistantRequest
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.connections import ConnectionService
from steuerreport_v2.domain.import_assistant import ImportAssistantService
from steuerreport_v2.domain.secret_vault import KEY_FILE_ENV
from steuerreport_v2.importers.raw_normalizer import RawNormalizer
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder


def test_same_bitget_order_can_have_its_own_two_legs_in_each_bound_account(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "bitget-scoped-financial.duckdb")
    key = tmp_path / "vault.key"
    key.write_bytes(os.urandom(32))
    key.chmod(0o600)
    monkeypatch.setenv(KEY_FILE_ENV, str(key))
    connections = ConnectionService(store)
    first = connections.create(ConnectionCreate(provider="bitget", label="Demo", account="first")).id
    second = connections.create(ConnectionCreate(provider="bitget", label="Demo", account="second")).id
    csv = (
        "order,Date,Coin,Type,Amount,Fee,Available\n"
        "SYN-ORDER,2025-01-02T10:00:00Z,DEMOCOIN,order_dealt_in,4,0,9\n"
        "SYN-ORDER,2025-01-02T10:00:00Z,EUR,order_dealt_out,-28,0,55\n"
    )
    assistant = ImportAssistantService(store)
    batch_ids = []
    for connection_id in (first, second):
        request = ImportAssistantRequest(
            source="bitget",
            filename="financial.csv",
            content=csv,
            connection_id=connection_id,
            export_timezone="UTC",
            bitget_product_scope="spot",
        )
        assert assistant.preview(request).can_execute
        batch_ids.append(assistant.execute(request).batch.batch_id)
        assert not assistant.preview(request).can_execute

    for batch_id in batch_ids:
        RawNormalizer(store).normalize_batch_with_report(batch_id)

    accounts = {f"connection:{connection_id}:bitget:spot" for connection_id in (first, second)}
    trades = [event for event in store.list_canonical_events() if event.event_type == "trade" and event.quote_asset]
    assert len(trades) == 2
    assert {event.account for event in trades} == accounts
    assert all(
        (event.asset, event.quantity, event.quote_asset, abs(event.quote_quantity))
        == ("DEMOCOIN", Decimal("4"), "EUR", Decimal("28"))
        for event in trades
    )
    totals = defaultdict(Decimal)
    for row in BalanceLedgerBuilder(store).rebuild():
        totals[row.account, row.asset] += row.delta_quantity
    assert {key: value for key, value in totals.items() if value} == {
        (account, asset): quantity
        for account in accounts
        for asset, quantity in (("DEMOCOIN", Decimal("4")), ("EUR", Decimal("-28")))
    }
    assert store.table_counts(["raw_import_batches", "raw_objects"]) == {
        "raw_import_batches": 2,
        "raw_objects": 4,
    }
