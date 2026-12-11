import json
from decimal import Decimal

import pytest

from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.pipeline import PipelineService
from steuerreport_v2.domain.tax_wallet_fifo import WalletFifoPreviewService
from steuerreport_v2.domain.verified_cex_transfers import (
    approve_legacy_binance_bitget_transfer, correction_transfer_evidence, verified_cex_transfers,
)
from test_verified_cex_transfers import BUY_DATES, COMPLETED, CREDITED, DESTINATION, INITIATED, TX_ID


def existing_rows(store):
    purchases = store.add_canonical_events([
        CanonicalEventCreate(
            source="binance", account="Spot", event_type="trade", asset="USDT",
            event_time=at, quantity=quantity, quote_asset="EUR", quote_quantity=cost,
        ) for at, quantity, cost in zip(BUY_DATES, (50, 70), (45, 56), strict=True)
    ])
    original_rows = {
        "binance": {"Account": "Spot", "Coin": "USDT", "Operation": "Withdraw", "Change": "-80"},
        "blockpit": {"Integration Name": "bitget", "Label": "Deposit", "Network": "BSC",
                     "Incoming Amount": "80", "Incoming Asset": "USDT", "Trx. ID (optional)": TX_ID,
                     "Address": DESTINATION},
    }
    ids = []
    for source, account, time, quantity, tx_id in (
        ("binance", "Spot", COMPLETED, -80, None),
        ("blockpit", "bitget", CREDITED, 80, TX_ID),
    ):
        batch = store.create_import_batch(ImportBatchCreate(source=source, filename=source+".csv", file_hash=source))
        raw = store.add_raw_object(batch.batch_id, RawObjectCreate(payload_json=json.dumps(original_rows[source])))
        ids.append(store.add_canonical_event(CanonicalEventCreate(
            source=source, account=account, event_type="transfer", asset="USDT",
            event_time=time, quantity=quantity, raw_object_id=raw.raw_object_id, tx_id=tx_id,
        )))
    receipt = [{
        "id": "test-original-receipt", "coin": "USDT", "amount": "80.00", "transactionFee": "0",
        "network": "BSC", "address": DESTINATION, "txId": TX_ID, "status": 6,
        "walletType": 0, "transferType": 0, "applyTime": INITIATED.strftime("%Y-%m-%d %H:%M:%S"),
        "completeTime": COMPLETED.strftime("%Y-%m-%d %H:%M:%S"),
    }]
    return (*ids, purchases, receipt)


def test_proven_legacy_deposit_reuses_bookings_and_carries_fifo_before_reported_completion(tmp_path):
    store = DuckDbStore(tmp_path / "legacy.duckdb")
    source, target, purchases, receipt = existing_rows(store)
    canonical = store.list_canonical_events()
    assert not verified_cex_transfers(store, canonical)
    arguments = {
        "source_event_id": source.event_id, "target_event_id": target.event_id,
        "response_body": json.dumps(receipt).encode(), "actor": "Testperson",
    }
    assert approve_legacy_binance_bitget_transfer(store, **arguments).replay_source_at == INITIATED
    approve_legacy_binance_bitget_transfer(store, **arguments)
    assert len(store.list_review_decisions()) == 1
    assert store.list_canonical_events() == canonical
    PipelineService(store).rebuild_ledgers()
    with store.connect() as con:
        assert con.execute(
            "select account, delta_quantity from balance_ledger where event_id in (?, ?) order by delta_quantity",
            [source.event_id, target.event_id],
        ).fetchall() == [("Spot", Decimal(-80)), ("bitget", Decimal(80))]
        assert con.execute(
            "select event_id, source_node, target_node, quantity from flow_ledger where event_id in (?, ?)",
            [source.event_id, target.event_id],
        ).fetchall() == [(target.event_id, "Spot", "bitget", Decimal(80))]

    state = WalletFifoPreviewService(store, shared_preview_cache=False).replay(as_of=CREDITED)
    trace, = [trace for trace in state.transfer_traces if trace.target_event_id == target.event_id]
    assert (trace.status, trace.lots_moved, trace.carried_cost_basis_eur) == (
        "cross_cex_transfer_evidence_complete", 2, Decimal(69),
    )
    bitget = [lot for lot in state.open_lots if lot.pool_id == "bitget:bitget" and lot.asset == "USDT"]
    assert [(lot.acquired_at, lot.quantity_remaining, lot.cost_basis_eur_total, lot.source_event_id)
            for lot in bitget] == [
        (BUY_DATES[0], Decimal(50), Decimal(45), purchases[0].event_id),
        (BUY_DATES[1], Decimal(30), Decimal(24), purchases[1].event_id),
    ]
    assert correction_transfer_evidence(store)["sha256"]
    with store.connect() as con:
        con.execute("update raw_objects set payload_json = concat(payload_json, ' ') where raw_object_id=?",
                    [target.raw_object_id])
    assert correction_transfer_evidence(store) is None


def test_legacy_transfer_rejects_recipient_mismatch_even_when_amount_and_txid_match(tmp_path):
    store = DuckDbStore(tmp_path / "legacy.duckdb")
    source, target, _, receipt = existing_rows(store)
    receipt[0]["address"] = "0x" + "ab" * 20
    with pytest.raises(ValueError, match="legacy_cex_transfer_import_mismatch"):
        approve_legacy_binance_bitget_transfer(
            store, source_event_id=source.event_id, target_event_id=target.event_id,
            response_body=json.dumps(receipt).encode(), actor="Testperson",
        )
    assert not store.list_review_decisions()
