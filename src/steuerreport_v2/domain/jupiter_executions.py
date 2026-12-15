"""Jupiter-Limitaufträge mit abgeschlossener, lückenloser Reservehistorie.

Ein Wallet-Eingang alleine liefert kein Verkaufsgegenbein. Für jede Ausführung
müssen die Entnahme aus der Reserve, die tatsächliche Weiterleitung an das
Wallet und die Gebühr aus demselben erfolgreichen Programmaufruf stammen.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from typing import NamedTuple
from uuid import NAMESPACE_URL, uuid5

from steuerreport_v2.contracts.review import ReviewIssue
from steuerreport_v2.domain.tax_time import reporting_tax_year
from steuerreport_v2.domain.jupiter_order_returns import (
    _CANCEL, _EXPIRED, _INIT, _V1, _V2, _WRAPPED_SOL,
    _Leg, _failed_without_tokens, _leg, _units,
)
from steuerreport_v2.domain.solana_receipts import decode_base58, receipt_transaction
from steuerreport_v2.importers.solana_history_mapper import transaction_rows


_PRE = sha256(b"global:pre_flash_fill_order").digest()[:8]
_PAY = sha256(b"global:flash_fill_order").digest()[:8]
_RENT = "jupiter-order-rent:v1:"
_NATIVE = Decimal("0.000000001")
_TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
_SYSTEM_PROGRAM = "11111111111111111111111111111111"
_SOURCE_ERRORS = (
    AttributeError, ArithmeticError, IndexError, KeyError, TypeError, ValueError,
    RecursionError, SyntaxError, OSError,
)


class _Row(NamedTuple):
    event_id: str
    time: datetime
    event_type: str
    signature: str
    owner: str
    asset: str
    quantity: Decimal
    payload: str
    quote: str | None
    quoted: Decimal | None
    fee: str | None
    charge: Decimal | None
    raw_id: str
    ref: str | None


@dataclass(frozen=True)
class Execution:
    event_id: str
    timestamp: datetime
    asset: str
    net: Decimal
    fee: Decimal
    debit: Decimal
    before: int
    after: int
    rent: Decimal
    instruction_remainder: int
    applied: bool

    @property
    def gross(self) -> Decimal:
        return self.net + self.fee

    @property
    def rent_id(self) -> str:
        return str(uuid5(NAMESPACE_URL, _RENT + self.event_id))


@dataclass(frozen=True)
class Settlement:
    deposit_event_id: str
    withdrawal_event_id: str | None
    asset: str
    quantity: Decimal
    wallet: str
    received_asset: str
    executions: tuple[Execution, ...]
    returned: Decimal
    applied: bool

    @property
    def execution_ids(self):
        return tuple(v.event_id for v in self.executions)

    @property
    def reserve_pool(self) -> str:
        return f"solana_program_escrow:{self.deposit_event_id}"


class _Format(NamedTuple):
    preparation: int
    settlement: int
    order: int
    reserve: int
    maker: int
    taker: int
    fee: int
    output_mint: int


_FORMATS = {_V1: _Format(8, 14, 0, 1, 2, 3, 7, 11), _V2: _Format(7, 13, 2, 3, 1, 0, 6, 8)}


def _require(condition: object):
    if not condition:
        raise ValueError("jupiter_order_evidence_mismatch")


def _moment(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _trace(messages, program: str):
    stack = []
    calls = []
    for msg in messages:
        words = msg.split()
        if len(words) == 4 and words[0] == "Program" and words[2] == "invoke":
            _require(words[3] == f"[{len(stack) + 1}]")
            stack.append(words[1])
        elif len(words) == 3 and words[0] == "Program" and words[2] == "success":
            _require(stack and stack.pop() == words[1])
        elif msg in ("Program log: Instruction: PreFlashFillOrder", "Program log: Instruction: FlashFillOrder"):
            _require(stack == [program])
            calls.append(msg.rsplit(" ", 1)[-1])
    _require(not stack and calls == ["PreFlashFillOrder", "FlashFillOrder"])


def _inner(meta, index: int):
    group, = (v for v in meta["innerInstructions"] if v["index"] == index)
    return group["instructions"]


def _payment(step, account, destination, mint, decimals):
    parsed = step["parsed"]
    data = parsed["info"]
    _require(data["source"] == account and data["destination"] == destination and account != destination)
    if mint == _WRAPPED_SOL:
        _require(step["programId"] == _SYSTEM_PROGRAM and parsed["type"] == "transfer")
        units = data["lamports"]
        _require(type(units) is int)
    else:
        _require(step["programId"] == _TOKEN_PROGRAM and parsed["type"] == "transferChecked")
        _require(data["mint"] == mint and data["tokenAmount"]["decimals"] == decimals)
        raw = data["tokenAmount"]["amount"]
        _require(isinstance(raw, str) and raw.isascii() and raw.isdigit())
        units = int(raw)
    _require(0 < units < 2 ** 64)
    return units


def _delta(meta, keys, address):
    i = keys.index(address)
    return meta["postBalances"][i] - meta["preBalances"][i]


def _bound_source(row, tx, owner):
    p = json.loads(row.payload)
    _require(
        p["tx_id"] == row.signature == tx["transaction"]["signatures"][0]
        and len(decode_base58(row.signature)) == 64
        and owner == p["wallet_address"] == row.owner
        and _moment(row.time) == datetime.fromisoformat(p["timestamp_utc"].replace("Z", "+00:00"))
        == datetime.fromtimestamp(tx["blockTime"], timezone.utc)
    )
    return p


def _execution(initial: _Leg, initial_accounts, rows: list[_Row]) -> Execution:
    native_rows = [r for r in rows if r.asset == "SOL" and not str(r.ref or "").startswith(_RENT)]
    if native_rows:
        source, = native_rows
        reference = source
    else:
        source = None
        reference, = rows
    tx = receipt_transaction(json.loads(reference.payload))
    meta = tx["meta"]
    message = tx["transaction"]["message"]
    keys = [v["pubkey"] for v in message["accountKeys"]]
    signers = {v["pubkey"] for v in message["accountKeys"] if v["signer"] is True}
    maker, program = initial.owner, initial.program
    _require(meta["err"] is None and len(keys) == len(set(keys)) and maker not in signers)
    native = _bound_source(source, tx, maker) if source else None
    if native:
        _require(native["asset"] == "SOL" and native["event_type"] == "sol_transfer")
    _trace(meta["logMessages"], program)
    (a, prep), (b, pay) = (
        (index, ix) for index, ix in enumerate(message["instructions"]) if ix.get("programId") in _FORMATS
    )
    fmt = _FORMATS[program]
    pre, post = prep["accounts"], pay["accounts"]
    p, q = decode_base58(prep["data"]), decode_base58(pay["data"])
    _require(
        prep["programId"] == program == pay["programId"] and a < b
        and len(p) == len(q) == 16 and p[:8] == _PRE and q[:8] == _PAY
        and len(pre) == fmt.preparation and len(post) == fmt.settlement
        and set(pre + post).issubset(keys)
    )
    payer = post[fmt.taker]
    token = initial_accounts[8]
    sol = token == _WRAPPED_SOL
    direct = False
    _require(
        payer == pre[2 if program == _V1 else 0] and payer in signers
        and maker == post[fmt.maker] and initial.order == post[fmt.order] == pre[0 if program == _V1 else 1]
        and initial.reserve == post[fmt.reserve] == pre[1 if program == _V1 else 2]
        and pre[4] == initial.mint and token == post[fmt.output_mint] and token != initial.mint
        and len(decode_base58(token)) == 32
        and (program == _V2 or (post[9] == initial.mint and post[4] == (maker if sol else initial_accounts[6])))
    )
    # Der Voraufruf belastet die Auftragsreserve. Die SOL-Bilanz allein
    # reicht nicht zur Bewertung, da bei der Auflösung Miete zurückfließt.
    send, = _inner(meta, a)
    spent = _payment(send, initial.reserve, pre[3], initial.mint, initial.decimals)
    before, dec = _units(meta["preTokenBalances"], keys, initial.reserve, initial.mint, initial.order)
    remaining = _units(meta["postTokenBalances"], keys, initial.reserve, initial.mint, initial.order)
    after = remaining[0] if remaining else 0
    _require(
        before - after == spent == int.from_bytes(p[8:], "little")
        and dec == initial.decimals and (not remaining or (after > 0 and remaining[1] == dec))
    )
    expenses = -sum(_delta(meta, keys, account) for account in (initial.order, initial.reserve))
    _require(expenses >= 0 and (not after or not expenses))
    if not after:
        _require(all(meta["postBalances"][keys.index(key)] == 0 for key in (initial.order, initial.reserve)))
    paid = _inner(meta, b)
    expected_steps = ["transfer", "transfer", "syncNative"] if sol else ["transferChecked"] * 2
    if not after:
        expected_steps.append("closeAccount")
    if program == _V2:
        # Der interne Anchor-Aufruf protokolliert die tatsächlich ausgeführten
        # Einheiten. Er folgt der Gutschrift vor dem eventuellen Kontoschluss.
        position = 3 if sol else 2
        emission = paid[position]
        record = decode_base58(emission["data"], event=True)
        _require(
            post[-1] == emission["programId"] == _V2 and emission["accounts"] == [post[-2]]
            and len(record) == 112 and record[:8] == bytes.fromhex("e445a52e51cb9a1d")
            and record[8:16] == sha256(b"event:TradeEvent").digest()[:8]
            and record[16:48] == decode_base58(initial.order) and record[48:80] == decode_base58(payer)
            and int.from_bytes(record[80:88], "little") == after
            and int.from_bytes(record[96:104], "little") == spent
        )
        paid = paid[:position] + paid[position + 1:]
    _require([i["parsed"]["type"] for i in paid] == expected_steps)
    if not after:
        closed = paid[-1]
        info = closed["parsed"]["info"]
        _require(
            closed["programId"] == _TOKEN_PROGRAM and info["destination"] == maker
            and info["account"] == initial.reserve
        )
    destination = maker if sol else post[4]
    fee_account = post[fmt.fee]
    _require(fee_account != destination)
    if sol:
        _require(paid[2]["programId"] == _TOKEN_PROGRAM and paid[2]["parsed"]["info"]["account"] == fee_account)
        decimals = 9
        _require(source and native)
        event, payload = source, native
    else:
        event, = (v for v in rows if v.asset != "SOL")
        payload = _bound_source(event, tx, maker)
        direct = payload.get("history_mapper_version") == "2"
        if source:
            _require(
                len(rows) == 2 and not source.charge and source.quoted is None and source.quote is None
                and source.event_type == "transfer" and source.quantity == expenses * _NATIVE
                and direct == (native.get("history_mapper_version") == "2")
            )
        else:
            # Bei Delta null erzeugt der direkte Mapper keine SOL-Zeile.
            _require(direct and not expenses and len(rows) == 1)
        _require(
            receipt_transaction(payload) == tx and payload["event_type"] == "token_transfer"
            and payload.get("asset") in (event.asset, token, token.upper())
            and (payload.get("asset_address") == token or payload.get("asset") in (token, token.upper())
                 or (direct and payload.get("mint") == token))
            and all(payload.get(key) in (None, "", token) for key in ("mint", "mint_address", "asset_address"))
        )
        end_amount, decimals = _units(meta["postTokenBalances"], keys, destination, token, maker)
        start = _units(meta["preTokenBalances"], keys, destination, token, maker) or (0, decimals)
        _require(start[1] == decimals)
    sender = payer if sol else post[5]
    net_units = _payment(paid[0], sender, destination, token, decimals)
    fee_units = _payment(paid[1], sender, fee_account, token, decimals)
    declared = int.from_bytes(q[8:], "little")
    difference = declared - net_units - fee_units
    # Bei der ganzzahligen Verteilung kann eine kleinste Einheit unverteilt
    # bleiben. Gebucht werden nur die beiden exakt ausgeführten Überweisungen.
    _require(
        fee_units == declared // 1000
        and (difference == 0 or (difference == 1 and net_units == declared * 999 // 1000))
    )
    if program == _V2:
        _require(int.from_bytes(record[104:112], "little") == net_units + fee_units)
    _require(sol or net_units == end_amount - start[0])
    _require(_delta(meta, keys, maker) == expenses + (net_units if sol else 0))
    scale = Decimal(1).scaleb(-decimals)
    net, fee = net_units * scale, fee_units * scale
    rent = expenses * _NATIVE if sol else Decimal()
    _require(
        payload["side"] == "in" and Decimal(str(payload["quantity"])) == net + rent
        and (not native or Decimal(str(native["quantity"])) == _delta(meta, keys, maker) * _NATIVE)
        and event.asset and event.asset != initial.asset and event.asset != "EUR"
    )
    mapped = [v for v in transaction_rows(maker, event.signature, tx, {token: event.asset}) if v.get("mint")]
    if sol:
        _require(not mapped)
    else:
        movement, = mapped
        _require(movement["mint"] == token and movement["side"] == "in" and Decimal(movement["quantity"]) == net)
    debit = Decimal(spent).scaleb(-initial.decimals)
    actual = Execution(event.event_id, _moment(event.time), event.asset, net, fee, debit,
                       before, after, rent, difference, event.event_type == "trade")
    if actual.applied:
        _require(
            event.quantity == actual.gross and event.fee == event.asset and event.charge == fee
            and event.quote == initial.asset and event.quoted == debit
        )
        if sol and rent:
            companion, = (v for v in rows if v.event_id != event.event_id)
            _require(
                companion.event_id == actual.rent_id and companion.ref == _RENT + event.event_id
                and companion.asset == "SOL" and companion.time == event.time and companion.owner == maker
                and companion.event_type == "transfer" and companion.raw_id == event.raw_id
                and companion.quantity == rent and not companion.charge and companion.quote is None
                and companion.quoted is None
            )
            _require(len(rows) == 2)
        elif sol:
            _require(len(rows) == 1)
    else:
        _require(
            event.event_type == ("transfer" if sol or direct else "income") and event.quantity == net + rent
            and not event.charge and event.quote is None and event.quoted is None
            and (not sol or len(rows) == 1)
        )
    return actual


def _book(opening: _Leg, related: list[_Leg], evidence, touched) -> Settlement | None:
    first = next(r for r in evidence[opening.signature] if r.event_id == opening.event_id)
    body = receipt_transaction(json.loads(first.payload))
    init_ix, = (i for i in body["transaction"]["message"]["instructions"]
                if i.get("programId") == opening.program)
    _require(opening.asset not in ("EUR", "USD", "SOL") and opening.asset)
    refund = None
    if len(related) > 1:
        refund, = (v for v in related if v.action in (_CANCEL, _EXPIRED))
        _require(
            opening.signature != refund.signature and opening.timestamp < refund.timestamp
            and opening.program == refund.program and opening.reserve == refund.reserve
            and opening.token_account == refund.token_account and opening.owner == refund.owner
            and (opening.mint, opening.asset, opening.decimals) == (refund.mint, refund.asset, refund.decimals)
            and 0 < refund.amount < opening.amount
        )
        if refund.action == _EXPIRED:
            _require(opening.expiration is not None and refund.timestamp.timestamp() >= opening.expiration)
    confirmed = {r.signature for r in related}
    _require(all(sum(v.asset != "SOL" for v in evidence[sig]) == 1 for sig in confirmed))
    candidates = []
    for sig in touched - confirmed:
        rows = evidence[sig]
        if all(_failed_without_tokens(r.signature, r.asset, r.quantity, r.payload) for r in rows):
            continue
        candidates.append(_execution(opening, init_ix["accounts"], rows))
    if not candidates:
        return None
    chain = tuple(sorted(candidates, key=lambda x: -x.before))
    previous = opening.timestamp
    balance = opening.amount
    for part in chain:
        _require(
            part.before == balance and part.before > part.after >= 0
            and opening.timestamp < part.timestamp and previous <= part.timestamp
            and (not refund or part.timestamp < refund.timestamp)
            and part.asset == chain[0].asset
        )
        previous, balance = part.timestamp, part.after
    residual = refund.quantity if refund else Decimal()
    _require(
        balance == (refund.amount if refund else 0)
        and sum((v.debit for v in chain), residual) == opening.quantity
    )
    return Settlement(
        opening.event_id, refund.event_id if refund else None, opening.asset,
        opening.quantity, opening.owner, chain[0].asset, chain, residual,
        all(e.applied for e in chain) and (not refund or refund.event_type == "transfer"),
    )


def settlements(con) -> tuple[Settlement, ...]:
    """An einer unklaren Reserve bleibt der ganze Auftrag unverändert."""
    result = []
    evidence = defaultdict(list)
    orders = defaultdict(list)
    raw = con.execute("""
        with relevant as (
            select distinct x.tx_id from canonical_events x join raw_objects o using (raw_object_id)
            where x.source='solana_rpc' and (contains(o.payload_json, ?) or contains(o.payload_json, ?))
        )
        select e.event_id,e.event_time,e.event_type,e.tx_id,coalesce(nullif(e.account,''),e.wallet),
               e.asset,e.quantity,r.payload_json,e.quote_asset,e.quote_quantity,
               e.fee_asset,e.fee_quantity,e.raw_object_id,e.source_ref
        from canonical_events e join raw_objects r using (raw_object_id)
        where e.source='solana_rpc' and e.tx_id in (select tx_id from relevant)
    """, [_V1, _V2]).fetchall()
    if not raw:
        return ()
    for values in raw:
        row = _Row(*values)
        evidence[row.signature].append(row)
        if (
            row.asset == "SOL" or row.quote is not None or row.quoted is not None or not row.quantity
            or (row.charge and (row.fee != "SOL" or row.charge < 0))
            or not any(name in row.payload for name in ("InitializeOrder", "CancelOrder", "CancelExpiredOrder"))
        ):
            continue
        leg = _leg(*row[:8])
        if leg:
            orders[leg.order].append(leg)
    for order, related in orders.items():
        try:
            opening, = [v for v in related if v.action == _INIT]
            if len(related) > 2 or any(
                v.action != _INIT and v.amount == opening.amount for v in related
            ):
                continue
            touched = {
                k for k, entries in evidence.items()
                if any(order in r.payload or opening.reserve in r.payload for r in entries)
            }
            if len(touched) < 2:
                continue
            contract = _book(opening, related, evidence, touched)
            if contract is not None:
                result.append(contract)
        except _SOURCE_ERRORS:
            continue
    def keys(book):
        return (
            book.deposit_event_id, book.withdrawal_event_id, *book.execution_ids,
            *(p.rent_id for p in book.executions if p.rent),
        )

    ids = Counter(eid for s in result for eid in keys(s) if eid)
    protected = {key for (key,) in con.execute("""
        select target_id from ai_correction_overrides where kind='event' and corrected_json<>original_json
    """).fetchall()} if result else set()
    return tuple(sorted((
        s for s in result if all(
            ids[eid] == 1 and eid not in protected
            for eid in keys(s) if eid
        )
    ), key=lambda x: x.deposit_event_id))



def apply_settlements(store) -> None:
    """Nur vollständige Aufträge buchen. Die Referenzen der Eingänge bleiben erhalten."""
    with store.connect() as con:
        con.execute("begin")
        try:
            for book in settlements(con):
                if book.applied:
                    continue
                for part in book.executions:
                    if part.applied:
                        continue
                    if part.rent:
                        con.execute("""
                            insert into canonical_events
                              (event_id, source, source_ref, event_time, event_type, asset, quantity,
                               tx_id, wallet, account, confidence, raw_object_id)
                            select ?, source, ?, event_time, 'transfer', 'SOL', ?,
                                   tx_id, wallet, account, confidence, raw_object_id
                            from canonical_events where event_id=? and source='solana_rpc'
                        """, [part.rent_id, _RENT + part.event_id, part.rent, part.event_id])
                    changed = con.execute("""
                        update canonical_events set event_type='trade', quantity=?,
                            quote_asset=?, quote_quantity=?, fee_asset=asset, fee_quantity=?
                        where event_id=? and source='solana_rpc' and event_type in ('income','transfer')
                              and quantity=? and asset=?
                        returning event_id
                    """, [
                        part.gross, book.asset, part.debit, part.fee, part.event_id,
                        part.net + part.rent, part.asset,
                    ]).fetchall()
                    _require(changed == [(part.event_id,)])
                if book.withdrawal_event_id:
                    changed = con.execute("""
                        update canonical_events set event_type='transfer'
                        where event_id=? and source='solana_rpc' and asset=? and quantity=?
                              and event_type in ('income','transfer')
                        returning event_id
                    """, [book.withdrawal_event_id, book.asset, book.returned]).fetchall()
                    _require(changed == [(book.withdrawal_event_id,)])
            con.execute("commit")
        except Exception:
            con.execute("rollback")
            raise


def active_settlements(store, events) -> tuple[Settlement, ...]:
    """Nur noch belegte Aufträge mit allen zugehörigen Buchungen für Salden und FIFO verwenden."""
    by_id = {
        event.event_id: event for event in events
        if event.source == "solana_rpc" and event.event_type in ("transfer", "trade")
    }
    if not any(event.event_type == "trade" and event.quantity > 0 for event in by_id.values()):
        return ()

    def matches(eid, wallet, asset, quantity, kind):
        e = by_id.get(eid)
        return bool(
            e and (e.account or e.wallet) == wallet and e.asset == asset
            and e.quantity == quantity and e.event_type == kind
        )

    def complete(book):
        if not book.applied or not matches(
            book.deposit_event_id, book.wallet, book.asset, -book.quantity, "transfer"
        ):
            return False
        if book.withdrawal_event_id and not matches(
            book.withdrawal_event_id, book.wallet, book.asset, book.returned, "transfer"
        ):
            return False
        for part in book.executions:
            if not matches(part.event_id, book.wallet, part.asset, part.gross, "trade"):
                return False
            e = by_id[part.event_id]
            if (
                _moment(e.event_time) != part.timestamp or e.quote_asset != book.asset
                or e.quote_quantity != part.debit or e.fee_asset != part.asset or e.fee_quantity != part.fee
            ):
                return False
            if part.rent and not matches(part.rent_id, book.wallet, "SOL", part.rent, "transfer"):
                return False
        return True

    with store.connect() as con:
        return tuple(book for book in settlements(con) if complete(book))


def pending_order_executions(con) -> list[ReviewIssue]:
    """Altstände bleiben unverändert, bis die Originale neu normalisiert werden."""
    if not con.execute("""
        select 1 from canonical_events e join raw_objects r using (raw_object_id)
        where e.source='solana_rpc' and e.event_type in ('transfer','income') and e.quantity>0
          and contains(r.payload_json,'FlashFillOrder')
          and not starts_with(coalesce(e.source_ref,''),?)
          and not exists (
              select 1 from canonical_events x where x.tx_id=e.tx_id
              and x.source='solana_rpc' and x.event_type='trade'
          )
        limit 1
    """, [_RENT]).fetchone():
        return []
    years = Counter(
        reporting_tax_year(part.timestamp) for book in settlements(con) if not book.applied
        for part in book.executions if not part.applied
    )
    return [
        ReviewIssue(
            code="jupiter_order_execution_rebuild_pending", severity="high", blocks_export=False,
            scope=f"jupiter:executions:year:{year}", tax_year=year,
            message=(
                f"Im Jahr {year} fehlen bei {count} belegten Jupiter-Ausführungen "
                "die Gegenbuchungen aus der Auftragsreserve. "
                "Im Dashboard unter „Technische Prüfdetails“ die bestehenden Daten neu berechnen "
                "und anschließend die Gebühren, FIFO-Lose und Folgejahre vergleichen."
            ),
        )
        for year, count in sorted(years.items())
    ]


def order_by_reserve(events, orders):
    """Ordnet nur gleichzeitige Ausführungen derselben Reserve in ihren bestehenden Plätzen."""
    if not orders:
        return events
    order_keys = {eid: p.deposit_event_id for p in orders for eid in p.execution_ids}
    ranking = {eid: rank for p in orders for rank, eid in enumerate(p.execution_ids)}
    slots = defaultdict(list)
    for position, event in enumerate(events):
        if event.event_id in ranking:
            slots[event.event_time, order_keys[event.event_id]].append(position)
    result = list(events)
    for positions in slots.values():
        if len(positions) > 1:
            block = sorted((events[pos] for pos in positions), key=lambda e: ranking[e.event_id])
            for index, event in zip(positions, block):
                result[index] = event
    return result
