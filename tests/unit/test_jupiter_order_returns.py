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
            "select event_type,asset,quantity,account from canonical_events order by event_time,event_id"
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


OUTPUT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
WRAPPED = "So11111111111111111111111111111111111111112"
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
SYSTEM = "11111111111111111111111111111111"


def _order_open(program=ONE, native=False, *, amount=2):
    row = _make("initialize_order", program, amount=amount)
    msg = row["raw_row"]["transaction"]["message"]
    keys = msg["accountKeys"]
    accounts = msg["instructions"][0]["accounts"]
    mint = WRAPPED if native else OUTPUT
    keys[next(i for i, key in enumerate(keys) if key["pubkey"] == accounts[8])]["pubkey"] = mint
    accounts[8] = mint
    return row


def _fill(program=ONE, native=False, *, before=2, after=0, suffix="a", plus=0):
    """Die vorbereitende Entnahme und die beiden Auszahlungen sind getrennt belegt."""
    from steuerreport_v2.domain.solana_receipts import decode_base58

    order, vault = _address("order"), _address("order:reserve")
    sig = _encode(sha256(("fill:" + suffix).encode()).digest() * 2)
    stamp = "2024-02-04T16:00:00+00:00"
    taker = _address("taker")
    output = WRAPPED if native else OUTPUT
    payer_token = _address("taker-out")
    receiver = WALLET if native else _address("6")
    fee = _address("commission")
    gross = 5_000_000_000 if native else 5_000_000
    units = (before - after) * 10**6
    rent = 0 if after else 3_000_000
    k = gross // 1000
    net = gross - k
    pre = [order, vault, taker] if program == ONE else [taker, order, vault]
    pre.extend([_address("taker-from"), MINT, TOKEN_PROGRAM, SYSTEM])
    if program == ONE:
        pre += [_address("unused")]
        pay = [order, vault, WALLET, taker, receiver, payer_token, _address("unused"), fee,
               TOKEN_PROGRAM, MINT, SYSTEM, output, _address("event"), program]
    else:
        pay = [taker, WALLET, order, vault, _address("6"), payer_token, fee,
               TOKEN_PROGRAM, output, SYSTEM, _address("unused"), _address("event"), program]
    keys = list(dict.fromkeys([taker, program, *pre, *pay]))

    def ix(name, accounts, amount):
        data = sha256(("global:" + name).encode()).digest()[:8] + amount.to_bytes(8, "little")
        return {"programId": program, "data": _encode(data), "accounts": accounts}

    def token_balance(address, owner, mint, amount):
        return {
            "accountIndex": keys.index(address), "owner": owner, "mint": mint,
            "uiTokenAmount": {"decimals": 6, "amount": str(amount)},
        }

    def token_move(source, dest, mint, amount):
        return {
            "programId": TOKEN_PROGRAM,
            "parsed": {"type": "transferChecked", "info": {
                "source": source, "destination": dest, "mint": mint,
                "tokenAmount": {"amount": str(amount), "decimals": 6},
            }},
        }

    def payment(dest, amount):
        if not native:
            return token_move(payer_token, dest, output, amount)
        return {"programId": SYSTEM, "parsed": {"type": "transfer", "info": {
            "source": taker, "destination": dest, "lamports": amount,
        }}}

    tokens = [token_balance(vault, order, MINT, after * 10**6)] if after else []
    paid = [payment(receiver, net), payment(fee, k)]
    if native:
        paid.append({"programId": TOKEN_PROGRAM, "parsed": {"type": "syncNative", "info": {"account": fee}}})
    else:
        tokens.append(token_balance(receiver, WALLET, output, net))
    if program == TWO:
        payload = (
            bytes.fromhex("e445a52e51cb9a1d") + sha256(b"event:TradeEvent").digest()[:8]
            + decode_base58(order) + decode_base58(taker)
            + b"".join(v.to_bytes(8, "little") for v in (after * 10**6, after * gross, units, gross))
        )
        paid.append({"programId": program, "accounts": [pay[-2]], "data": _encode(payload)})
    if not after:
        paid.append({"programId": TOKEN_PROGRAM, "parsed": {"type": "closeAccount", "info": {
            "destination": WALLET, "account": vault,
        }}})
    pre_sol = [10_000_000_000] * len(keys)
    pre_sol[keys.index(vault)] = 2_000_000
    pre_sol[keys.index(order)] = 1_000_000
    post_sol = list(pre_sol)
    if not after:
        post_sol[keys.index(vault)] = post_sol[keys.index(order)] = 0
    if native:
        post_sol[keys.index(taker)] -= gross
        post_sol[keys.index(fee)] += k
    received = (net if native else 0) + rent
    post_sol[keys.index(WALLET)] += received
    logs = []
    for name in ("PreFlashFillOrder", "FlashFillOrder"):
        logs += [f"Program {program} invoke [1]", f"Program log: Instruction: {name}", f"Program {program} success"]
    tx = {
        "blockTime": int(datetime.fromisoformat(stamp).timestamp()),
        "transaction": {
            "signatures": [sig],
            "message": {
                "accountKeys": [{"pubkey": v, "signer": v == taker} for v in keys],
                "instructions": [ix("pre_flash_fill_order", pre, units), ix("flash_fill_order", pay, gross + plus)],
            },
        },
        "meta": {
            "err": None, "logMessages": logs, "fee": 0, "preBalances": pre_sol, "postBalances": post_sol,
            "preTokenBalances": [token_balance(vault, order, MINT, before * 10**6)], "postTokenBalances": tokens,
            "innerInstructions": [
                {"index": 0, "instructions": [token_move(vault, pre[3], MINT, units)]},
                {"index": 1, "instructions": paid},
            ],
        },
    }
    common = {"wallet_address": WALLET, "tx_id": sig, "timestamp_utc": stamp, "raw_row": tx, "side": "in"}
    rows = [dict(common, asset="SOL", quantity=str(Decimal(received).scaleb(-9)), event_type="sol_transfer")]
    if not native:
        rows.append(dict(common, asset="USDC", asset_address=OUTPUT, quantity="4.995", event_type="token_transfer"))
    return rows


def _priced_orders(store):
    _load(store, "trades", [_purchase(1, 2, 20), _purchase(3, 1, 100), _purchase(4, -1, 80)])
    for token, day, price in (("IOT", 1, "10"), ("IOT", 3, "100"), ("IOT", 4, "12"),
                              ("SOL", 4, "18"), ("USDC", 4, "0.91")):
        store.add_price_point(PricePointCreate(
            asset=token, price_eur=Decimal(price), source="fixture",
            priced_at=datetime.fromisoformat(f"2024-02-{day:02d}T12:00:00+00:00"),
        ))


@pytest.mark.parametrize("program", [ONE, TWO])
@pytest.mark.parametrize("native", [False, True])
def test_executed_order_consumes_reserved_lot_once_and_preserves_net(tmp_path, program, native):
    from steuerreport_v2.domain.jupiter_executions import apply_settlements, pending_order_executions, settlements

    store = DuckDbStore(tmp_path / "settlement.duckdb")
    _priced_orders(store)
    _load(store, "deposit", [_order_open(program, native)])
    completed = _load(store, "filling", _fill(program, native, plus=1))
    service = PipelineService(store)
    service.rebuild_all()
    token = "SOL" if native else "USDC"
    with store.connect() as con:
        book, = settlements(con)
        part, = book.executions
        assert book.applied and book.returned == 0 and book.received_asset == token
        assert part.net == Decimal("4.995") and part.fee == Decimal("0.005") and part.instruction_remainder == 1
        assert pending_order_executions(con) == []
        assert con.execute(
            "select sum(delta_quantity) from balance_ledger where account like 'Jupiter-Reserve %'"
        ).fetchone() == (0,)
        assert con.execute(
            "select sum(delta_quantity) from balance_ledger where account=? and asset='SOL'", [WALLET]
        ).fetchone() == (Decimal("4.998" if native else "0.003"),)
        assert con.execute("select sum(quantity_remaining) from tax_lots where asset=?", [token]).fetchone() == (part.net,)
        assert con.execute(
            "select sum(delta_quantity) from balance_ledger where asset='IOT' and account=?", [WALLET]
        ).fetchone() == (0,)
        assert con.execute(
            "select count(*) from flow_ledger where asset='IOT' and 'external' in (source_node,target_node)"
        ).fetchone() == (0,)
        assert con.execute("select count(*) from tax_unmatched_disposals").fetchone() == (0,)
    expected = [(1, 100), (2, 20)]
    initial = _economics(store)
    assert initial[2] == expected
    for split in (False, True):
        preview = WalletFifoPreviewService(store).replay(split_swap_values=split)
        assert preview.unmatched == []
        assert [(v.quantity, v.acquisition_cost_eur) for v in preview.tax_lines if v.asset == "IOT"] == expected
        assert sum(v.quantity_remaining for v in preview.open_lots if v.source_event_id == part.event_id) == part.net
    apply_settlements(store)
    service.rebuild_after_import(completed)
    assert _economics(store) == initial
    service.rebuild_all()
    assert _economics(store) == initial


def _direct(row, *, proof=True):
    from steuerreport_v2.domain.history_types import HistoryRecord, canonical_json, record_digest
    from steuerreport_v2.importers.solana_history_mapper import transaction_rows

    sig, tx = row["tx_id"], row["raw_row"]
    rows = transaction_rows(WALLET, sig, tx, {MINT: "IOT", OUTPUT: "USDC"})
    if not proof:
        return rows
    raw = {"wallet_address": WALLET, "signature": sig, "transaction": tx, "source_ref": "fixture",
           "signature_info": {"signature": sig}}
    rec = HistoryRecord(identity="solana:" + sig, source="solana_rpc", rows=rows, raw=raw)
    return [dict(
        item, history_record_id=rec.identity, history_payload_sha256=record_digest(rec),
        history_source_ref="fixture", raw_history_record=canonical_json(raw),
        history_scope_identity=sha256(canonical_json(["solana", WALLET, rec.identity]).encode()).hexdigest(),
    ) for item in rows]


@pytest.mark.parametrize("with_proof", [True, False])
def test_direct_jupiter_history_reserves_partial_fill_and_refunds_only_remainder(tmp_path, with_proof):
    from steuerreport_v2.domain.jupiter_executions import pending_order_executions, settlements
    from steuerreport_v2.importers.raw_normalizer import RawNormalizer

    store = DuckDbStore(tmp_path / "direct.duckdb")
    _priced_orders(store)
    # Der aktuelle Mapper erzeugt für eine Füllung ohne Kontoschluss keine leere SOL-Zeile.
    incoming, = _direct(_fill(TWO, after=1)[0], proof=with_proof)
    assert incoming["asset"] == "USDC"
    deposit = _load(store, "direct-in", _direct(_order_open(TWO), proof=with_proof))
    close = _load(store, "direct-close", _direct(_make("cancel_order", TWO, amount=1), proof=with_proof))
    trade = _load(store, "direct-trade", [incoming])
    for key in (trade, close, deposit):
        RawNormalizer(store).normalize_batch(key)
    with store.connect() as con:
        pending, = pending_order_executions(con)
        assert not pending.blocks_export and pending.tax_year == 2024
        assert pending.code == "jupiter_order_execution_rebuild_pending"
    svc = PipelineService(store)
    svc.rebuild_all()
    initial = _economics(store)
    assert initial[2] == [(1, 100), (1, 10)]
    assert initial[3] == 1
    with store.connect() as con:
        order, = settlements(con)
        assert order.applied and order.returned == 1 and order.quantity == 2
        assert pending_order_executions(con) == []
        assert con.execute("select sum(delta_quantity) from balance_ledger where account like 'Jupiter-Reserve %'").fetchone() == (0,)
    preview = WalletFifoPreviewService(store).replay(split_swap_values=True)
    assert not preview.unmatched
    assert [(v.quantity, v.acquisition_cost_eur) for v in preview.tax_lines] == [(1, 100), (1, 10)]
    assert sum(v.quantity_remaining for v in preview.open_lots if v.asset == "IOT" and v.acquired_at.day == 1) == 1
    for target in (trade, deposit, close):
        svc.rebuild_after_import(target)
        assert _economics(store) == initial


def test_direct_jupiter_cancel_accepted_but_conflicting_receipts_are_not():
    a, = _direct(_order_open())
    b, = _direct(_make("cancel_order"))
    assert _checked(_source(a), _source(b, event_type="transfer"))
    for changed in (
        {"history_record_id": "unrelated"}, {"history_source_ref": "other"},
        {"history_payload_sha256": "wrong"}, {"raw_transaction": "{}"},
        {"history_scope_identity": "another"}, {"raw_row": _order_open()["raw_row"]},
        {"mint": _address("typo")}, {"history_mapper_version": "1"}, {"asset": "JUP"},
    ):
        assert not _checked(_source({**a, **changed}), _source(b, event_type="transfer"))


def test_order_fills_share_timestamp_but_must_form_a_complete_chain(tmp_path):
    from steuerreport_v2.domain.jupiter_executions import order_by_reserve, settlements

    store = DuckDbStore(tmp_path / "sequence.duckdb")
    _priced_orders(store)
    _load(store, "deposit", _direct(_order_open(TWO)))
    second = _direct(_fill(TWO, before=1, suffix="last")[0])
    first = _direct(_fill(TWO, after=1, suffix="first")[0])
    _load(store, "last", second)
    svc = PipelineService(store)
    svc.rebuild_all()
    with store.connect() as con:
        assert not settlements(con)
    opening = _load(store, "first", first)
    svc.rebuild_after_import(opening)
    with store.connect() as con:
        order, = settlements(con)
        assert order.applied and order.returned == 0
        assert [x.before for x in order.executions] == [2_000_000, 1_000_000]
        assert [x.after for x in order.executions] == [1_000_000, 0]
    by_id = {e.event_id: e for e in store.list_canonical_events()}
    swap1, swap2 = (by_id[k] for k in order.execution_ids)
    neutral = by_id[order.deposit_event_id]
    assert order_by_reserve([swap2, neutral, swap1], [order]) == [swap1, neutral, swap2]
    base = _economics(store)
    svc.rebuild_all()
    assert _economics(store) == base
    svc.delete_import_and_rebuild(opening)
    with store.connect() as con:
        assert not settlements(con)
        assert con.execute("select count(*) from canonical_events where event_type='trade' and asset='USDC'").fetchone() == (0,)


def _funded_setup(program=ONE, native=False, *, fee=0):
    row = _order_open(program, native)
    tx = row["raw_row"]
    meta = tx["meta"]
    keys = [k["pubkey"] for k in tx["transaction"]["message"]["accountKeys"]]
    costs = {_address("order"): 1_000_000, _address("order:reserve"): 2_000_000}
    meta["fee"] = fee
    meta["preBalances"] = [5_000_000_000 if k == WALLET else 0 for k in keys]
    meta["postBalances"] = [5_000_000_000 - sum(costs.values()) - fee if k == WALLET else costs.get(k, 0) for k in keys]
    debit = dict(
        row, event_type="sol_transfer", asset="SOL", quantity=str(Decimal(sum(costs.values()) + fee).scaleb(-9)),
    )
    debit.pop("asset_address")
    return [row, debit]


@pytest.mark.parametrize("direct", [True, False])
@pytest.mark.parametrize("native", [True, False])
def test_executed_order_returns_only_proven_native_rent_to_original_lot(tmp_path, direct, native):
    from steuerreport_v2.domain.jupiter_rent import order_portfolio

    store = DuckDbStore(tmp_path / "rental.duckdb")
    _priced_orders(store)
    _load(store, "previous", [dict(_purchase(1, 1, 30), asset="SOL", tx_id="buy-sol")])
    store.add_price_point(PricePointCreate(
        asset="SOL", price_eur=Decimal("30"), source="fixture",
        priced_at=datetime.fromisoformat("2024-02-01T12:00:00+00:00"),
    ))
    setup = _funded_setup(TWO, native, fee=5000)
    fill = _fill(TWO, native)
    _load(store, "start", _direct(setup[0]) if direct else setup)
    last = _load(store, "complete", _direct(fill[0]) if direct else fill)
    pipeline = PipelineService(store)
    pipeline.rebuild_all()
    original = _economics(store)
    portfolio = order_portfolio(store, store.list_canonical_events())
    rent, = portfolio.rents
    assert rent.quantity == Decimal("0.003") and not rent.additional
    assert len(rent.mirrors) == (0 if direct else 1)
    with store.connect() as con:
        assert con.execute(
            """select delta_quantity, balance_quantity from balance_ledger where asset='SOL'
               and account like 'Jupiter-Reserve %' order by event_time"""
        ).fetchall() == [(rent.quantity, rent.quantity), (-rent.quantity, 0)]
        assert con.execute(
            "select sum(delta_quantity) from balance_ledger where account=? and asset='SOL'", [WALLET]
        ).fetchone() == (Decimal("5.994995" if native else "0.999995"),)
        assert con.execute(
            "select quantity from flow_ledger where event_id in (?,?)",
            [rent.deposit_event_id, rent.withdrawal_event_id],
        ).fetchall() == [(rent.quantity,), (rent.quantity,)]
        assert not con.execute(
            "select 1 from tax_lots where source_event_id=?", [rent.withdrawal_event_id]
        ).fetchall()
    wallet = WalletFifoPreviewService(store)
    as_of = wallet.replay(as_of=datetime.fromisoformat("2024-02-03T00:00:00+00:00"))
    held, = [v for v in as_of.open_lots if v.asset == "SOL" and v.pool_id.startswith("solana_program_escrow:")]
    assert held.quantity_remaining == rent.quantity and held.cost_basis_eur_total == Decimal("0.09")
    assert held.acquired_at.day == 1
    end = wallet.replay(split_swap_values=True)
    assert not end.unmatched
    assert not any(v.source_event_id in ({rent.withdrawal_event_id} | set(rent.mirrors)) for v in end.open_lots)
    assert not any(v.pool_id.startswith("solana_program_escrow:") and v.quantity_remaining for v in end.open_lots)
    assert sum(v.quantity_remaining for v in end.open_lots if v.asset == "SOL" and v.acquired_at.day == 1) == 1
    pipeline.rebuild_after_import(last)
    assert _economics(store) == original


@pytest.mark.parametrize("case", [
    "payer", "wrong_mint", "detached_event", "order", "wallet", "missing_closure", "different_debit",
    "bad_charge", "unmatched_fee", "reserve", "nonzero_remainder", "unknown_program", "failed", "duplicate",
    "missing_keys", "declared_rounding", "two_units", "corrupt_amount", "clock", "mixed_proof", "positive",
])
def test_invalid_order_fill_keeps_whole_order_unclassified(case):
    from steuerreport_v2.domain.jupiter_executions import settlements
    from steuerreport_v2.domain.solana_receipts import decode_base58

    setup = _order_open(TWO)
    fill = _fill(TWO)
    tx = fill[0]["raw_row"]
    msg = tx["transaction"]["message"]
    meta = tx["meta"]
    pay = msg["instructions"][1]
    actions = meta["innerInstructions"][1]["instructions"]
    if case == "payer":
        msg["accountKeys"][0]["signer"] = False
    elif case == "wrong_mint":
        actions[0]["parsed"]["info"]["mint"] = MINT
    elif case == "detached_event":
        actions[2]["accounts"] = [WALLET]
    elif case == "order":
        body = bytearray(decode_base58(actions[2]["data"], event=True))
        body[22] ^= 1
        actions[2]["data"] = _encode(body)
    elif case == "wallet":
        meta["postBalances"][1] = -1
    elif case == "missing_closure":
        actions.pop()
    elif case == "different_debit":
        meta["preTokenBalances"][0]["uiTokenAmount"]["amount"] = "1900000"
    elif case == "bad_charge":
        actions[1]["parsed"]["info"]["destination"] = actions[0]["parsed"]["info"]["destination"]
    elif case == "unmatched_fee":
        actions[1]["parsed"]["info"]["tokenAmount"]["amount"] = "4999"
    elif case == "reserve":
        pay["accounts"][3] = MINT
    elif case == "nonzero_remainder":
        key = pay["accounts"][3]
        meta["postBalances"][[x["pubkey"] for x in msg["accountKeys"]].index(key)] = 1
    elif case == "unknown_program":
        actions[1]["programId"] = SYSTEM
    elif case == "failed":
        meta["err"] = {"InstructionError": []}
    elif case == "duplicate":
        fill.append(deepcopy(fill[1]))
    elif case == "missing_keys":
        msg["accountKeys"].pop()
    elif case == "declared_rounding":
        body = decode_base58(pay["data"])
        pay["data"] = _encode(body[:8] + (4_999_999).to_bytes(8, "little"))
    elif case == "two_units":
        body = decode_base58(pay["data"])
        pay["data"] = _encode(body[:8] + (5_000_002).to_bytes(8, "little"))
    elif case == "corrupt_amount":
        fill[1]["quantity"] = "5.0"
    elif case == "clock":
        tx["blockTime"] += 1
    elif case == "mixed_proof":
        fill[1]["raw_transaction"] = "{}"
    elif case == "positive":
        pass
    else:
        raise AssertionError
    grouped = []
    for i, row in enumerate([setup, *fill]):
        src = _source(row, event_type="transfer" if row["asset"] in ("SOL", "IOT") else "income")
        grouped.append((str(i), *src[1:], "raw" + str(i), "ref" + str(i)))

    class Source:
        def execute(self, query, params=None):
            self.returns_rows = bool(params)
            return self

        def fetchall(self):
            return grouped if self.returns_rows else []

    assert len(settlements(Source())) == int(case == "positive")


def _funded_extra():
    setup = _funded_setup(TWO)
    tx = setup[0]["raw_row"]
    meta = tx["meta"]
    keys = tx["transaction"]["message"]["accountKeys"]
    authority = _address("new")
    keys.append({"pubkey": authority, "signer": False})
    meta["preBalances"].append(0)
    meta["postBalances"].append(2_000_000)
    meta["postBalances"][0] -= 2_000_000
    meta["postTokenBalances"].append({
        "accountIndex": len(keys) - 1, "mint": OUTPUT, "owner": WALLET,
        "uiTokenAmount": {"decimals": 6, "amount": "0"},
    })
    meta["innerInstructions"] = [{"index": 0, "instructions": [{
        "programId": SYSTEM, "parsed": {"type": "createAccount", "info": {
            "owner": TOKEN_PROGRAM, "newAccount": authority, "source": WALLET, "lamports": 2_000_000,
        }},
    }]}]
    setup[1]["quantity"] = "0.005"
    return setup


def _token_operation(day, *, create=False, debit=0, fee=0):
    timestamp = f"2024-02-{day:02d}T12:00:00+00:00"
    signature = _encode(sha256(("account" + str(day)).encode()).digest() * 2)
    extra = _address("new")
    other = _address(f"additional-{day}")
    value = 2_000_000
    amount = (-value if create else value) - debit - fee
    keys = [WALLET, extra, other, SYSTEM, TOKEN_PROGRAM]
    creation = {
        "programId": SYSTEM, "parsed": {"type": "createAccount", "info": {
            "owner": TOKEN_PROGRAM, "newAccount": extra, "source": WALLET, "lamports": value,
        }},
    }
    closing = {
        "programId": TOKEN_PROGRAM, "parsed": {"type": "closeAccount", "info": {
            "owner": WALLET, "account": extra, "destination": WALLET,
        }},
    }
    operations = [creation if create else closing]
    if debit:
        operations.append({
            "programId": SYSTEM, "parsed": {"type": "createAccount", "info": {
                "owner": TOKEN_PROGRAM, "newAccount": other, "source": WALLET, "lamports": debit,
            }},
        })
    leg = [{"accountIndex": 1, "mint": OUTPUT, "owner": WALLET, "uiTokenAmount": {"amount": "0", "decimals": 6}}]
    tx = {
        "blockTime": int(datetime.fromisoformat(timestamp).timestamp()),
        "transaction": {
            "signatures": [signature],
            "message": {
                "accountKeys": [{"pubkey": k, "signer": k == WALLET} for k in keys],
                "instructions": operations,
            },
        },
        "meta": {"err": None, "fee": fee, "logMessages": [], "innerInstructions": [],
                 "preBalances": [1_000_000_000, 0 if create else value, 0, 1, 1],
                 "postBalances": [1_000_000_000 + amount, value if create else 0, debit, 1, 1],
                 "preTokenBalances": [] if create else leg, "postTokenBalances": leg if create else []},
    }
    return {
        "asset": "SOL", "event_type": "sol_transfer", "quantity": str(Decimal(abs(amount)).scaleb(-9)),
        "side": "out" if amount < 0 else "in", "timestamp_utc": timestamp, "wallet_address": WALLET,
        "tx_id": signature, "raw_row": tx,
    }


@pytest.mark.parametrize("direct", [True, False])
def test_token_account_is_only_released_by_separate_receipt_and_may_reopen(tmp_path, direct):
    from steuerreport_v2.domain.jupiter_rent import order_portfolio

    store = DuckDbStore(tmp_path / "follow.duckdb")
    _priced_orders(store)
    store.add_price_point(PricePointCreate(
        asset="SOL", price_eur=Decimal("30"), source="fixture",
        priced_at=datetime.fromisoformat("2024-02-01T12:00:00+00:00"),
    ))
    _load(store, "previous", [dict(_purchase(1, 1, 30), asset="SOL", tx_id="buy-sol")])
    setup, settle = _funded_extra(), _fill(TWO)
    _load(store, "open", _direct(setup[0]) if direct else setup)
    _load(store, "settle", _direct(settle[0]) if direct else settle)
    if not direct:
        # Zwischen zwei dauerhaften Bindungen werden dieselben Kontoschlüssel
        # einmal nur innerhalb einer einzelnen Transaktion genutzt.
        short = _token_operation(7, create=True, fee=5_000, debit=2_000_000)
        tx = short["raw_row"]
        short["quantity"] = "0.002005"
        short["timestamp_utc"] = short["timestamp_utc"].replace("T12", "T11")
        tx["blockTime"] -= 3600
        short["tx_id"] = _encode(sha256(b"temporary").digest() * 2)
        tx["transaction"]["signatures"] = [short["tx_id"]]
        closing = _token_operation(7)["raw_row"]["transaction"]["message"]["instructions"][0]
        tx["transaction"]["message"]["instructions"].append(closing)
        tx["meta"]["postBalances"][0] += 2_000_000
        tx["meta"]["postBalances"][1] = 0
        tx["meta"]["postTokenBalances"] = []
        _load(store, "temporary", [short])
    operations = [
        _token_operation(6, debit=5_000_000, fee=5_000),
        _token_operation(7, create=True, debit=2_000_000, fee=5_000),
        _token_operation(8),
    ]
    for n in (2, 0, 1):
        row = operations[n]
        last = _load(store, f"next-{n}", _direct(row) if direct else [row])
    service = PipelineService(store)
    service.rebuild_all()
    book = order_portfolio(store, store.list_canonical_events())
    first, second = book.token_accounts
    assert first.withdrawal_event_id != second.withdrawal_event_id
    assert first.withdrawal_event_id and second.withdrawal_event_id
    assert first.other_at_close == Decimal("0.005") and second.other_debit == Decimal("0.002")
    assert first.pool_id != second.pool_id
    for day, expected in ((5, [first.pool_id]), (6, []), (7, [second.pool_id]), (8, [])):
        end = datetime.fromisoformat(f"2024-02-{day:02d}T23:00:00+00:00")
        view = WalletFifoPreviewService(store).replay(as_of=end, split_swap_values=True)
        assert not view.unmatched
        held = [v for v in view.open_lots if v.pool_id.startswith("solana_token_account:")]
        assert [v.pool_id for v in held] == expected
        assert all(v.quantity_remaining == first.quantity and v.acquired_at.day == 1 for v in held)
    def values():
        with store.connect() as con:
            assert con.execute(
                "select count(*),sum(delta_quantity) from balance_ledger where account like 'Solana-Tokenkonto %'"
            ).fetchone() == (4, 0)
            assert con.execute(
                "select source_node, target_node, quantity from flow_ledger where event_id=? order by quantity",
                [first.withdrawal_event_id],
            ).fetchall() == [(first.account, WALLET, first.quantity), (WALLET, "external", first.other_at_close)]
            assert con.execute(
                "select sum(quantity_remaining) from tax_lots where asset='SOL' and pool_id like 'solana_token_account:%'"
            ).fetchone() == (None,)
            return con.execute("select event_id,source_node,target_node,quantity from flow_ledger order by all").fetchall()
    result = values()
    service.rebuild_after_import(last)
    assert values() == result
    assert order_portfolio(store, store.list_canonical_events()).token_accounts == book.token_accounts


@pytest.mark.parametrize("mismatch", [None, "destination", "amount", "sync", "order", "mint"])
def test_wrapped_forward_does_not_inflate_refundable_security(tmp_path, mismatch):
    from steuerreport_v2.domain.jupiter_order_returns import _WRAPPED_SOL
    from steuerreport_v2.domain.jupiter_rent import order_portfolio

    store = DuckDbStore(tmp_path / "wrapped.duckdb")
    _priced_orders(store)
    setup = _funded_extra()
    setup[0]["raw_row"]["meta"]["postTokenBalances"][-1]["mint"] = _WRAPPED_SOL
    _load(store, "create", setup)
    _load(store, "fill", _fill(TWO))
    row = _token_operation(6, debit=3_000_000, fee=5_000)
    tx = row["raw_row"]
    meta = tx["meta"]
    meta["preTokenBalances"][0]["mint"] = _WRAPPED_SOL
    meta["postTokenBalances"] = [{
        "accountIndex": 2, "mint": OUTPUT if mismatch == "mint" else _WRAPPED_SOL, "owner": _address("vault"),
        "uiTokenAmount": {"amount": "500000000", "decimals": 9},
    }]
    meta["postBalances"][0] -= 500_000_000
    meta["postBalances"][2] += 500_000_000
    row["quantity"] = "0.501005"
    message = tx["transaction"]["message"]
    closed, opened = message["instructions"]
    account = _address("new")
    funded = {"programId": SYSTEM, "parsed": {"type": "transfer", "info": {
        "source": WALLET, "destination": account, "lamports": 500_000_000,
    }}}
    sync = {"programId": TOKEN_PROGRAM, "parsed": {"type": "syncNative", "info": {
        "account": _address("different") if mismatch == "sync" else account,
    }}}
    forwarded = {"programId": TOKEN_PROGRAM, "parsed": {"type": "transfer", "info": {
        "authority": WALLET, "source": account,
        "amount": "100000000" if mismatch == "amount" else "500000000",
        "destination": account if mismatch == "destination" else _address("additional-6"),
    }}}
    message["instructions"] = [opened, funded, sync, forwarded, closed]
    if mismatch == "order":
        message["instructions"][2:4] = [forwarded, sync]
    _load(store, "close", [row])
    PipelineService(store).rebuild_all()
    book = order_portfolio(store, store.list_canonical_events())
    token, = book.token_accounts
    if mismatch:
        assert not token.withdrawal_event_id
        return
    assert token.withdrawal_event_id and token.quantity == Decimal("0.002")
    assert token.other_at_close == Decimal("0.503")
    with store.connect() as con:
        assert con.execute(
            "select source_node, target_node, quantity from flow_ledger where event_id=? order by quantity",
            [token.withdrawal_event_id],
        ).fetchall() == [(token.account, WALLET, token.quantity), (WALLET, "external", token.other_at_close)]


@pytest.mark.parametrize("fault", ["owner", "mint", "value", "fee", "conflict", "earlier"])
def test_account_release_rejects_contradictory_later_originals(tmp_path, fault):
    from steuerreport_v2.domain.jupiter_rent import order_portfolio

    store = DuckDbStore(tmp_path / "blocked.duckdb")
    _priced_orders(store)
    _load(store, "setup", _funded_extra())
    _load(store, "done", _fill(TWO))
    row = _token_operation(6)
    tx = row["raw_row"]
    if fault == "owner":
        tx["transaction"]["message"]["instructions"][0]["parsed"]["info"]["destination"] = _address("alien")
    elif fault == "mint":
        tx["meta"]["preTokenBalances"][0]["mint"] = MINT
    elif fault == "value":
        tx["meta"]["preBalances"][1] -= 1
    elif fault == "fee":
        tx["meta"]["fee"] = 1
    elif fault == "conflict":
        _load(store, "conflict", [deepcopy(row)])
        tx["blockTime"] += 1
        row["quantity"] = "0.001"
    else:
        _load(store, "earlier", [_token_operation(5, create=True)])
    _load(store, "rejected", [row])
    PipelineService(store).rebuild_all()
    book = order_portfolio(store, store.list_canonical_events())
    only, = book.token_accounts
    assert only.withdrawal_event_id is None


def test_executed_order_distinguishes_an_extra_wallet_account_from_refundable_rent(tmp_path):
    from steuerreport_v2.domain.jupiter_rent import order_portfolio

    store = DuckDbStore(tmp_path / "separate.duckdb")
    _priced_orders(store)
    store.add_price_point(PricePointCreate(
        asset="SOL", price_eur=Decimal("30"), source="fixture",
        priced_at=datetime.fromisoformat("2024-02-01T12:00:00+00:00"),
    ))
    _load(store, "previous", [dict(_purchase(1, 1, 30), asset="SOL", tx_id="buy-sol")])
    setup = _funded_extra()
    _load(store, "setup", setup)
    _load(store, "done", _fill(TWO))
    PipelineService(store).rebuild_all()
    book = order_portfolio(store, store.list_canonical_events())
    rent, = book.rents
    assert rent.additional == Decimal("0.002") and rent.quantity == Decimal("0.003")
    with store.connect() as con:
        assert con.execute(
            "select quantity from flow_ledger where event_id=? order by quantity", [rent.deposit_event_id]
        ).fetchall() == [(rent.additional,), (rent.quantity,)]
        assert con.execute(
            "select sum(delta_quantity) from balance_ledger where account like 'Jupiter-Reserve %' and asset='SOL'"
        ).fetchone() == (0,)
        assert con.execute(
            "select sum(delta_quantity) from balance_ledger where account=? and asset='SOL'", [WALLET]
        ).fetchone() == (Decimal("0.998"),)
    view = WalletFifoPreviewService(store).replay(split_swap_values=True)
    pid = "solana_token_account:" + rent.deposit_event_id
    wallet = "solana_rpc:" + WALLET
    assert sum(
        v.quantity_remaining for v in view.open_lots if v.asset == "SOL" and v.pool_id == wallet
    ) == Decimal("0.998")
    held, = [v for v in view.open_lots if v.pool_id == pid]
    assert held.quantity_remaining == rent.additional
    assert held.acquired_at.day == 1 and held.asset == "SOL" and held.cost_basis_eur_total == Decimal("0.06")
    assert not view.unmatched
    moved, = [v for v in view.transfer_traces if v.target_pool_id == pid]
    assert moved.source_pool_id == wallet and moved.quantity == rent.additional
    assert moved.source_event_id == rent.deposit_event_id and moved.carried_cost_basis_eur == Decimal("0.06")
    assert not any(v.source_pool_id == pid for v in view.transfer_traces)
    with store.connect() as con:
        assert con.execute(
            "select quantity_remaining,cost_basis_eur_total from tax_lots where asset='SOL' and pool_id=?", [pid]
        ).fetchall() == [(rent.additional, Decimal("0.06"))]
    _load(store, "spend", [dict(_purchase(8, -1, 50), asset="SOL", tx_id="sell-sol")])
    PipelineService(store).rebuild_all()
    replayed = WalletFifoPreviewService(store).replay(split_swap_values=True)
    assert sum(v.missing_quantity for v in replayed.unmatched if v.asset == "SOL") == rent.additional
    assert sum(v.quantity_remaining for v in replayed.open_lots if v.pool_id == pid) == rent.additional
    with store.connect() as con:
        assert con.execute(
            "select sum(missing_quantity) from tax_unmatched_disposals where asset='SOL'"
        ).fetchone() == (rent.additional,)
        assert con.execute(
            "select sum(quantity),sum(acquisition_cost_eur) from tax_lines where asset='SOL'"
        ).fetchone() == (Decimal("0.998"), Decimal("29.94"))


def test_partial_reimport_cannot_keep_a_stale_execution_or_synthetic_rent(tmp_path):
    from steuerreport_v2.domain.jupiter_executions import settlements

    store = DuckDbStore(tmp_path / "stale.duckdb")
    _priced_orders(store)
    _load(store, "setup", [_order_open(TWO, True)])
    _load(store, "proof", _fill(TWO, True))
    svc = PipelineService(store)
    svc.rebuild_all()
    with store.connect() as con:
        proved, = settlements(con)
        part, = proved.executions
        assert part.applied and part.rent > 0
    other = _fill(TWO, True, suffix="ambiguous")
    added = _load(store, "second", other)
    svc.rebuild_after_import(added)
    with store.connect() as con:
        assert not settlements(con)
        assert not con.execute(
            "select 1 from canonical_events where event_id=? or (asset='SOL' and event_type='trade')", [part.rent_id]
        ).fetchone()
    base = _economics(store)
    svc.rebuild_all()
    assert _economics(store) == base
    svc.delete_import_and_rebuild(added)
    with store.connect() as con:
        assert settlements(con) == (proved,)


def test_execution_rollback_cannot_leave_one_side_or_a_duplicate_rent(tmp_path, monkeypatch):
    from dataclasses import replace
    from steuerreport_v2.domain import jupiter_executions as engine
    from steuerreport_v2.importers.raw_normalizer import RawNormalizer

    store = DuckDbStore(tmp_path / "atomic.duckdb")
    batch = _load(store, "pair", [_order_open(TWO, True), *_fill(TWO, True)])
    RawNormalizer(store).normalize_batch(batch)
    with store.connect() as con:
        order, = engine.settlements(con)
        part, = order.executions
        assert not part.applied
    before = _economics(store)
    # Der zweite Sollsatz beschreibt keine existierende Buchung.
    absent = replace(part, event_id="absent")
    broken = replace(order, executions=(part, absent))
    monkeypatch.setattr(engine, "settlements", lambda con: (broken,))
    with pytest.raises(ValueError, match="jupiter_order_evidence_mismatch"):
        engine.apply_settlements(store)
    assert _economics(store) == before
