"""Synthetische Jupiter-Aufträge. Keine privaten Adressen oder Signaturen."""

from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
import json

import pytest

from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.prices import PricePointCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.jupiter_order_returns import pending_order_returns, verified_order_returns
from steuerreport_v2.domain.pipeline import PipelineService
from steuerreport_v2.domain.tax_wallet_fifo import WalletFifoPreviewService
from steuerreport_v2.importers.csv_raw_importer import CsvRawImporter


ONE = "jupoNjAxXgZ4rjzxzPMP4oxduvQsQtZzyknqvzYNrNu"
TWO = "j1o2qRpjcyUwEvwtcfhEQefh773ZgjxcVRry7LDqg5X"
MINT = "iotEVVZLEywoTn1QdwNPddxPWszn3zFhEot3MfL9fns"


def _encode(data):
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    n = int.from_bytes(data, "big")
    out = ""
    while n:
        n, index = divmod(n, 58)
        out = alphabet[index] + out
    return "1" * (len(data) - len(data.lstrip(bytes([0])))) + out


def _address(label):
    return _encode(sha256(("fixture:" + label).encode()).digest())


WALLET = _address("maker")


def _make(action, program=ONE, *, key="order", amount=2, own=WALLET):
    init = action == "initialize_order"
    expired = action == "cancel_expired_order"
    stamp = "2024-02-02T10:00:00+00:00" if init else "2024-02-05T10:00:00+00:00"
    signature = _encode(sha256((key + action).encode()).digest() * 2)
    order = _address(key)
    reserve = _address(key + ":reserve")
    user_token = _address("maker-token")
    units = amount * 10**6
    acc = [_address(str(i)) for i in range(({True: 12, False: 7} if program == ONE else {True: 15, False: 9})[init])]
    if program == ONE:
        if init:
            acc[1:6] = [own, order, reserve, user_token, MINT]
        else:
            acc[:4] = [order, reserve, own, user_token]
            acc[6] = MINT
    else:
        acc[:5] = [own, own, order, reserve, user_token]
        acc[7 if init else 5] = MINT
    raw_data = sha256(f"global:{action}".encode()).digest()[:8]
    if init:
        if program == TWO:
            raw_data += (51).to_bytes(8, "little")
        raw_data += units.to_bytes(8, "little") + (5_000_000).to_bytes(8, "little")
        raw_data += bytes([1]) + (1707000000).to_bytes(8, "little") if program == ONE else bytes(2)
    signer = _address("executor") if expired else own
    keys = list(dict.fromkeys([signer, own, program, *acc]))
    label = "".join(p.title() for p in action.split("_"))
    logs = [f"Program {program} invoke [1]", f"Program log: Instruction: {label}", f"Program {program} success"]

    def token_balance(address, owner, quantity):
        return {
            "accountIndex": keys.index(address), "owner": owner, "mint": MINT,
            "uiTokenAmount": {"decimals": 6, "amount": str(quantity)},
        }

    free = [token_balance(user_token, own, 5_000_000)]
    locked = [token_balance(user_token, own, 5_000_000 - units), token_balance(reserve, order, units)]
    before, after = (free, locked) if init else (locked, free)
    tx = {
        "blockTime": int(datetime.fromisoformat(stamp).timestamp()),
        "transaction": {
            "signatures": [signature],
            "message": {
                "accountKeys": [{"pubkey": k, "signer": k == signer} for k in keys],
                "instructions": [{"programId": program, "data": _encode(raw_data), "accounts": acc}],
            },
        },
        "meta": {"err": None, "logMessages": logs, "fee": 0,
                 "preBalances": [1] * len(keys), "postBalances": [1] * len(keys),
                 "preTokenBalances": before, "postTokenBalances": after},
    }
    return {
        "asset": "IOT", "asset_address": MINT, "event_type": "token_transfer",
        "quantity": str(amount), "side": "out" if init else "in", "timestamp_utc": stamp,
        "wallet_address": own, "tx_id": signature, "raw_row": tx,
    }


def _load(store, tag, rows):
    return CsvRawImporter(store).import_rows(
        source="solana_rpc", filename=tag + ".json", file_hash=tag, rows=rows,
    ).batch_id


def _economics(store):
    with store.connect() as con:
        result = con.execute(
            "select event_type,asset,quantity,account from canonical_events order by event_time"
        ).fetchall()
        lots = con.execute(
            """select acquired_at, quantity_total, quantity_remaining, cost_basis_eur_total
            from tax_lots where asset='IOT' order by all"""
        ).fetchall()
        sales = con.execute(
            "select quantity,acquisition_cost_eur from tax_lines where asset='IOT' order by disposed_at"
        ).fetchall()
        ledger = con.execute("select sum(delta_quantity) from balance_ledger where asset='IOT'").fetchone()[0]
        raw = con.execute("select raw_object_id,payload_json from raw_objects order by 1").fetchall()
    return result, lots, sales, ledger, raw


def _purchase(day, qty, price):
    return {
        "event_type": "swap_in_aggregated" if qty > 0 else "swap_out_aggregated",
        "timestamp_utc": f"2024-02-{day:02d}T12:00:00+00:00", "wallet_address": WALLET,
        "tx_id": f"trade-{day}", "asset": "IOT", "quantity": str(abs(qty)),
        "side": "in" if qty > 0 else "out", "quote_asset": "EUR", "quote_quantity": str(price),
    }


@pytest.mark.parametrize("program,action", [
    (ONE, "cancel_order"), (ONE, "cancel_expired_order"), (TWO, "cancel_order"),
])
def test_closed_order_is_internal_and_preserves_original_lots(tmp_path, program, action):
    store = DuckDbStore(tmp_path / "fifo.duckdb")
    _load(store, "trades", [
        _purchase(1, 2, 20), _purchase(3, 1, 100), _purchase(4, -1, 80), _purchase(6, -1, 60),
    ])
    for day, point in [(1, "10"), (3, "100"), (4, "80"), (6, "60")]:
        store.add_price_point(PricePointCreate(
            asset="IOT", price_eur=Decimal(point), source="fixture",
            priced_at=datetime.fromisoformat(f"2024-02-{day:02d}T12:00:00+00:00"),
        ))
    opening = _load(store, "deposit", [_make("initialize_order", program)])
    refund = _load(store, "return", [_make(action, program)])
    service = PipelineService(store)
    service.rebuild_all()
    before = _economics(store)
    events, lots, sales, ledger, originals = before
    assert [r[0] for r in events] == ["trade", "transfer", "trade", "trade", "transfer", "trade"]
    assert len(lots) == 2 and len(originals) == 6 and ledger == 1
    assert sales == [(1, 100), (1, 10)]
    assert sum(v[2] for v in lots) == 1 and sum(v[3] for v in lots) == 120
    with store.connect() as con:
        entries = con.execute(
            """select account,delta_quantity,balance_quantity from balance_ledger
               where asset='IOT' and account like 'Jupiter-Reserve %' order by event_time"""
        ).fetchall()
        reserve = entries[0][0]
        assert entries == [(reserve, 2, 2), (reserve, -2, 0)]
        flows = con.execute(
            """select source_node,target_node from flow_ledger where asset='IOT' order by event_time"""
        ).fetchall()
        assert flows == [(WALLET, reserve), (reserve, WALLET)]
        assert pending_order_returns(con) == []
    replay = WalletFifoPreviewService(store).replay()
    assert replay.unmatched == []
    assert [(row.quantity, row.acquisition_cost_eur, row.acquired_at.day)
            for row in replay.tax_lines if row.asset == "IOT"] == [(1, 100, 3), (1, 10, 1)]
    assert sum(row.quantity_remaining for row in replay.open_lots if row.asset == "IOT") == 1
    for target in [refund, opening]:
        service.rebuild_after_import(target)
        assert _economics(store) == before
    service.rebuild_all()
    assert _economics(store) == before


def test_new_source_cannot_leave_a_stale_refund(tmp_path):
    store = DuckDbStore(tmp_path / "partial.duckdb")
    svc = PipelineService(store)
    first, second = _make("initialize_order"), _make("cancel_order")
    _load(store, "pair", [first, second])
    svc.rebuild_all()
    assert [r[0] for r in _economics(store)[0]] == ["transfer", "transfer"]
    other = deepcopy(second)
    other["tx_id"] = _encode(b"z" * 64)
    other["raw_row"]["transaction"]["signatures"] = [other["tx_id"]]
    other["raw_row"]["meta"]["logMessages"][1] = "Program log: Instruction: FlashFillOrder"
    added = _load(store, "unexpected", [other])
    svc.rebuild_after_import(added)
    assert [r[0] for r in _economics(store)[0]].count("income") == 2
    before = _economics(store)
    svc.rebuild_all()
    assert _economics(store) == before


def _source(record, **changes):
    out = record["side"] == "out"
    data = {
        "event_id": record["tx_id"][:12], "event_time": datetime.fromisoformat(record["timestamp_utc"]).replace(tzinfo=None),
        "event_type": "transfer" if out else "income", "tx_id": record["tx_id"],
        "account": record["wallet_address"], "asset": record["asset"],
        "quantity": Decimal(record["quantity"]) * (-1 if out else 1),
        "payload": json.dumps(record), "quote": None, "quote_quantity": None, "fee_asset": None, "fee_quantity": None,
    }
    assert changes.keys() <= data.keys()
    return tuple((data | changes).values())


def _checked(*rows):
    class Source:
        def execute(self, query, params):
            assert params == [ONE, TWO]
            return self

        def fetchall(self):
            return list(rows)

    return verified_order_returns(Source())


def test_same_size_orders_cannot_be_cross_matched_without_reserve():
    first = _source(_make("initialize_order"))
    second = _source(_make("initialize_order", key="different"))
    a = _source(_make("cancel_order"))
    b = _source(_make("cancel_order", key="different"))
    assert not _checked(first, b)
    assert not _checked(first, first, a)
    assert not _checked(first, a, a)
    assert not _checked(first)
    assert not _checked(b)
    got = _checked(b, first, a, second)
    assert {(p.deposit_event_id, p.withdrawal_event_id) for p in got} == {(first[0], a[0]), (second[0], b[0])}


@pytest.mark.parametrize("overrides", [
    {"event_time": datetime(2024, 2, 4, 10)}, {"account": _address("stranger")},
    {"fee_asset": "IOT", "fee_quantity": Decimal("0.01")},
    {"quantity": Decimal("1.99")}, {"asset": "USDT"}, {"event_type": "trade"},
    {"quote": "USDC"}, {"quote_quantity": Decimal("2")}, {"payload": "null"},
    {"tx_id": _encode(b"b" * 64)}, {"payload": "invalid"},
])
def test_changed_event_or_ambiguous_economics_rejected(overrides):
    assert not _checked(_source(_make("initialize_order")), _source(_make("cancel_order"), **overrides))


@pytest.mark.parametrize("case", [
    "error", "signed_by_stranger", "unrelated_program", "spoofed_log", "bad_mint", "partial_fill",
    "wrong_decimals", "remainder", "wrong_reserve", "double_token_index", "wrong_block",
    "wallet_delta", "incomplete_trace", "different_program", "fill", "wrong_expiry", "wrong_size",
    "wrong_asset_address", "counterpart_owner", "wrong_order", "malformed_raw",
])
def test_missing_or_inconsistent_evidence_is_never_an_internal_return(case):
    from steuerreport_v2.domain.solana_receipts import decode_base58

    opening = _make("initialize_order")
    refund = _make("cancel_expired_order" if case == "wrong_expiry" else "cancel_order")
    tx = refund["raw_row"]
    meta = tx["meta"]
    msg = tx["transaction"]["message"]
    ix = msg["instructions"][0]
    start_ix = opening["raw_row"]["transaction"]["message"]["instructions"][0]
    if case == "error":
        meta["err"] = {"InstructionError": [1, "Custom"]}
    elif case == "signed_by_stranger":
        for key in msg["accountKeys"]:
            key["signer"] = key["pubkey"] != WALLET
    elif case == "unrelated_program":
        ix["programId"] = _address("router")
    elif case == "spoofed_log":
        meta["logMessages"] = ["Program Fake invoke [1]", meta["logMessages"][1], "Program Fake success"]
    elif case == "bad_mint":
        meta["preTokenBalances"][1]["mint"] = _address("other")
    elif case == "partial_fill":
        refund = _make("cancel_order", amount=1)
    elif case == "wrong_decimals":
        meta["preTokenBalances"][1]["uiTokenAmount"]["decimals"] = 5
    elif case == "remainder":
        meta["postTokenBalances"].append(deepcopy(meta["preTokenBalances"][1]))
    elif case == "wrong_reserve":
        ix["accounts"][1] = ix["accounts"][2]
    elif case == "double_token_index":
        meta["preTokenBalances"].append(deepcopy(meta["preTokenBalances"][0]))
    elif case == "wrong_block":
        tx["blockTime"] += 1
    elif case == "wallet_delta":
        meta["postTokenBalances"][0]["uiTokenAmount"]["amount"] = "5000001"
    elif case == "incomplete_trace":
        meta["logMessages"].pop()
    elif case == "different_program":
        refund = _make("cancel_order", TWO)
    elif case == "fill":
        meta["logMessages"].insert(1, "Program log: Instruction: FlashFillOrder")
    elif case == "wrong_expiry":
        start_ix["data"] = _encode(decode_base58(start_ix["data"])[:25] + (tx["blockTime"] + 1).to_bytes(8, "little"))
    elif case == "wrong_size":
        data = decode_base58(start_ix["data"])
        start_ix["data"] = _encode(data[:8] + (1).to_bytes(8, "little") + data[16:])
    elif case == "wrong_asset_address":
        refund["asset_address"] = _address("other")
    elif case == "counterpart_owner":
        meta["preTokenBalances"][1]["owner"] = _address("different")
    elif case == "wrong_order":
        refund = _make("cancel_order", key="other")
    elif case == "malformed_raw":
        refund["raw_row"] = "not a transaction"
    else:
        raise AssertionError(case)
    assert not _checked(_source(opening), _source(refund))


def test_only_failed_attempts_with_identical_token_balances_may_be_ignored():
    pair = [_source(_make("initialize_order")), _source(_make("cancel_order"))]
    attempt = _make("cancel_order")
    raw = attempt["raw_row"]
    attempt["tx_id"] = _encode(b"f" * 64)
    raw["transaction"]["signatures"] = [attempt["tx_id"]]
    raw["meta"]["err"] = {"InstructionError": [2, "Custom"]}
    assert not _checked(*pair, _source(attempt, asset="SOL"))
    raw["meta"]["postTokenBalances"] = deepcopy(raw["meta"]["preTokenBalances"])
    assert not _checked(*pair, _source(attempt))
    assert len(_checked(*pair, _source(attempt, asset="SOL"))) == 1
    raw["meta"]["err"] = None
    assert not _checked(*pair, _source(attempt, asset="SOL"))


def test_updating_the_software_only_explains_pending_returns(tmp_path):
    store = DuckDbStore(tmp_path / "existing.duckdb")
    _load(store, "pair", [_make("initialize_order"), _make("cancel_order")])
    PipelineService(store).rebuild_all()
    with store.connect() as con:
        con.execute("update canonical_events set event_type='income' where quantity>0")
        before = con.execute("select * from canonical_events order by all").fetchall()
        pending, = pending_order_returns(con)
        assert pending.code == "jupiter_order_return_rebuild_pending"
        assert pending.tax_year == 2024 and not pending.blocks_export
        assert con.execute("select * from canonical_events order by all").fetchall() == before
    PipelineService(store).rebuild_all()
    with store.connect() as con:
        assert pending_order_returns(con) == []


def test_global_reserve_keeps_cost_after_a_transfer_into_the_order_wallet(tmp_path):
    store = DuckDbStore(tmp_path / "transferred.duckdb")
    _load(store, "pair", [_make("initialize_order"), _make("cancel_order")])
    service = PipelineService(store)
    service.rebuild_all()

    def event(day, hour, qty, account, euros=None):
        return CanonicalEventCreate(
            source="fixture", source_ref=f"{day}-{hour}-{qty}", account=account, asset="IOT",
            event_type="trade" if euros else "transfer", quantity=Decimal(qty),
            quote_asset="EUR" if euros else None, quote_quantity=Decimal(euros) if euros else None,
            event_time=datetime.fromisoformat(f"2024-02-{day:02d}T{hour:02d}:00:00+00:00"),
        )

    store.add_canonical_events([
        event(1, 8, 2, "exchange", 20),
        event(1, 9, -2, "exchange"),
        event(1, 10, 2, WALLET),
        event(3, 10, 1, WALLET, 100),
        event(4, 10, -1, WALLET, 80),
        event(6, 10, -1, WALLET, 60),
    ])
    for _ in range(2):
        service.rebuild_ledgers()
        with store.connect() as con:
            assert con.execute("select count(*) from tax_unmatched_disposals").fetchone()[0] == 0
            assert con.execute(
                "select quantity,acquisition_cost_eur from tax_lines order by disposed_at"
            ).fetchall() == [(1, 100), (1, 10)]
            assert con.execute(
                "select sum(quantity_remaining),sum(cost_basis_eur_total) from tax_lots"
            ).fetchone() == (1, 120)
