"""Paarung der rückzahlbaren SOL-Kontomiete für belegte Jupiter-Aufträge.

Einrichtung und Schließung müssen beide Programm-Konten einzeln belegen.
Netzwerkentgelte und weitere Kontoeinrichtungen gehören nicht zur Rückgabe.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json

from steuerreport_v2.domain.jupiter_executions import (
    Settlement, _NATIVE, _SOURCE_ERRORS, _SYSTEM_PROGRAM, _TOKEN_PROGRAM, _moment,
    _require, active_settlements,
)
from steuerreport_v2.domain.jupiter_order_returns import OrderReturn, _WRAPPED_SOL, _leg, order_positions, reserve_name
from steuerreport_v2.domain.solana_receipts import decode_base58, receipt_transaction


@dataclass(frozen=True)
class AccountRent:
    deposit_event_id: str
    withdrawal_event_id: str
    quantity: Decimal
    wallet: str
    mirrors: tuple[str, ...]
    additional: Decimal = Decimal()
    asset: str = "SOL"
    token_account: str | None = None
    mint: str | None = None


@dataclass(frozen=True)
class TokenAccount:
    """Eigene SOL-Sicherheit. Ein späterer Kontoschluss braucht seinen eigenen Beleg."""

    deposit_event_id: str
    wallet: str
    quantity: Decimal
    withdrawal_event_id: str | None = None
    other_debit: Decimal = Decimal()
    other_at_close: Decimal = Decimal()
    mirrors: tuple[str, ...] = ()
    asset: str = "SOL"

    @property
    def pool_id(self) -> str:
        return f"solana_token_account:{self.deposit_event_id}"

    @property
    def account(self) -> str:
        return "Solana-Tokenkonto " + sha256(self.wallet.encode()).hexdigest()[:16]

    def adjustment(self, event_id: str) -> Decimal:
        return self.quantity if self.deposit_event_id == event_id else -self.quantity


@dataclass(frozen=True)
class OrderPortfolio:
    returns: tuple[OrderReturn, ...]
    executed: tuple[Settlement, ...]
    rents: tuple[AccountRent, ...]
    token_accounts: tuple[TokenAccount, ...] = ()

    @property
    def token_by_event(self) -> dict[str, TokenAccount]:
        return {
            k: item for item in self.token_accounts
            for k in (item.deposit_event_id, item.withdrawal_event_id) if k
        }

    @property
    def positions(self) -> tuple[OrderReturn | Settlement | AccountRent, ...]:
        return (*self.returns, *self.executed, *self.rents)

    @property
    def rent_by_id(self) -> dict[str, AccountRent]:
        return {
            k: item for item in self.rents
            for k in (item.deposit_event_id, item.withdrawal_event_id)
        }

    @property
    def accounts(self) -> dict[str, str]:
        return {
            key: reserve_name(item.wallet) for item in self.positions
            for key in (item.deposit_event_id, item.withdrawal_event_id) if key
        }

    @property
    def mirrors(self) -> set[str]:
        return {eid for item in (*self.rents, *self.token_accounts) for eid in item.mirrors}


def _extra_account(tx, owner, excluded, amount, *, expected=None):
    """Erkennt nur die separate Einrichtung eines leeren eigenen SPL-Kontos."""
    meta, message = tx["meta"], tx["transaction"]["message"]
    keys = [v["pubkey"] for v in message["accountKeys"]]
    inner = [ix for group in meta["innerInstructions"] for ix in group["instructions"]]
    created, = (
        ix["parsed"]["info"]["newAccount"] for ix in [*inner, *message["instructions"]]
        if ix.get("programId") == _SYSTEM_PROGRAM
        and ix.get("parsed", {}).get("type") == "createAccount"
        and ix["parsed"]["info"]["source"] == owner
        and ix["parsed"]["info"]["owner"] == _TOKEN_PROGRAM
        and ix["parsed"]["info"]["lamports"] == amount
        and ix["parsed"]["info"]["newAccount"] not in excluded
        and (expected is None or ix["parsed"]["info"]["newAccount"] == expected)
    )
    i = keys.index(created)
    leg, = (r for r in meta["postTokenBalances"] if r["accountIndex"] == i)
    _require(
        leg["owner"] == owner and leg["uiTokenAmount"]["amount"] == "0"
        and meta["preBalances"][i] == 0 and meta["postBalances"][i] == amount
        and not any(r["accountIndex"] == i for r in meta["preTokenBalances"])
        and len(decode_base58(created)) == 32 and len(decode_base58(leg["mint"])) == 32
    )
    return created, leg["mint"]


def _rent_side(event, grouped, originals, owner, addresses, *, opening, trade=None):
    tx = receipt_transaction(originals[event.raw_object_id])
    keys = [v["pubkey"] for v in tx["transaction"]["message"]["accountKeys"]]
    meta = tx["meta"]
    side = "postBalances" if opening else "preBalances"
    other = "preBalances" if opening else "postBalances"
    locked = tuple(meta[side][keys.index(k)] for k in addresses)
    _require(
        all(type(v) is int and v > 0 for v in locked)
        and all(meta[other][keys.index(k)] == 0 for k in addresses)
        and owner in keys and len(keys) == len(set(keys)) and tx["meta"]["err"] is None
    )
    rent = sum(locked)
    native = bool(trade and trade.asset == "SOL")
    fee = meta["fee"] if keys[0] == owner else 0
    delta = meta["postBalances"][keys.index(owner)] - meta["preBalances"][keys.index(owner)]
    additional = -delta - fee - rent if opening else 0
    _require(additional >= 0)
    token_account = _extra_account(tx, owner, addresses, additional) if additional else (None, None)
    net = trade.net if native else Decimal()
    _require((delta + fee) * _NATIVE == net + (-rent - additional if opening else rent) * _NATIVE)
    for row in grouped:
        _require(
            _moment(row.event_time) == _moment(event.event_time)
            and (row.account or row.wallet) == owner
            and receipt_transaction(originals[row.raw_object_id]) == tx
        )
    direct = originals[event.raw_object_id].get("history_mapper_version") == "2"
    transfers = [r for r in grouped if r.asset == "SOL" and r.event_type == "transfer"]
    # Im alten Mapper enthält der SOL-Saldo bereits die Transaktionsgebühr.
    # Eine separate Gegenbuchung neutralisiert dann die eingebettete Belastung.
    mirrors = ()
    if fee and not direct:
        charged, = (r for r in grouped if r.fee_quantity and r.fee_asset == "SOL")
        _require(charged.fee_quantity == fee * _NATIVE)
        mirror, = (r for r in transfers if r.raw_object_id == charged.raw_object_id
                   and r.quantity == charged.fee_quantity and r.confidence == Decimal("0.98")
                   and r.source_ref == event.tx_id and not r.fee_quantity)
        transfers.remove(mirror)
        mirrors = (mirror.event_id,)
    movement, = transfers
    _require(not movement.quote_asset and movement.event_id != event.event_id)
    if native:
        _require(movement.event_id == trade.rent_id and movement.quantity == rent * _NATIVE)
    else:
        _require(movement.quantity == (delta + (fee if direct else 0)) * _NATIVE)
    total = sum(
        (r.quantity if r.asset == "SOL" else Decimal())
        - (abs(r.fee_quantity) if r.fee_asset == "SOL" and r.fee_quantity else Decimal())
        for r in grouped
    )
    _require(total == delta * _NATIVE)
    return movement.event_id, locked, mirrors, additional, token_account


def _pair(book, by_id, groups, originals):
    opening = by_id[book.deposit_event_id]
    first = _leg(
        opening.event_id, opening.event_time, opening.event_type, opening.tx_id, book.wallet,
        opening.asset, opening.quantity, json.dumps(originals[opening.raw_object_id]),
    )
    _require(first is not None)
    addresses = first.order, first.reserve
    fill = None if book.withdrawal_event_id else book.executions[-1]
    close = by_id[book.withdrawal_event_id or fill.event_id]
    start, amounts, mirrors, extra, token = _rent_side(
        opening, groups[opening.tx_id], originals, book.wallet, addresses, opening=True,
    )
    end, paid, offsets, _, _ = _rent_side(
        close, groups[close.tx_id], originals, book.wallet, addresses, opening=False, trade=fill,
    )
    _require(amounts == paid and start != end)
    return AccountRent(
        start, end, sum(amounts) * _NATIVE, book.wallet, mirrors + offsets, extra * _NATIVE,
        token_account=token[0], mint=token[1],
    )


def _rent_positions(store, events, orders):
    required = {key for o in orders for key in (
        o.deposit_event_id, o.withdrawal_event_id or o.executions[-1].event_id,
    )}
    if not required:
        return ()
    by_id = {e.event_id: e for e in events if e.event_id in required}
    ids = {e.tx_id for e in by_id.values() if e.tx_id}
    groups = defaultdict(list)
    for e in events:
        if e.source == "solana_rpc" and e.tx_id in ids:
            groups[e.tx_id].append(e)
    with store.connect() as con:
        records = con.execute("""
            select raw_object_id,payload_json from raw_objects
            where raw_object_id in (select unnest(?::varchar[]))
        """, [[e.raw_object_id for rows in groups.values() for e in rows]]).fetchall()
        blocked = {r[0] for r in con.execute("""
            select target_id from ai_correction_overrides where kind='event' and corrected_json<>original_json
        """).fetchall()}
    originals = {}
    for key, raw in records:
        try:
            originals[key] = json.loads(raw)
        except _SOURCE_ERRORS:
            continue
    valid = []
    for order in orders:
        try:
            pair = _pair(order, by_id, groups, originals)
            valid.append(pair)
        except _SOURCE_ERRORS:
            continue

    def used(p):
        return p.deposit_event_id, p.withdrawal_event_id, *p.mirrors

    counts = Counter(k for pair in valid for k in used(pair))
    return tuple(p for p in valid if all(counts[k] == 1 and k not in blocked for k in used(p)))


def _funding_outflows(steps, keys, owner):
    changes = Counter()
    for ix in steps:
        if ix.get("programId") != _SYSTEM_PROGRAM:
            continue
        command = ix["parsed"]
        info = command["info"]
        _require(command["type"] in ("transfer", "createAccount") and info["source"] == owner)
        target = info["newAccount"] if command["type"] == "createAccount" else info["destination"]
        _require(target in keys and target != owner and type(info["lamports"]) is int and info["lamports"] > 0)
        changes[target] += info["lamports"]
    return changes


def _ordered_instructions(message, meta):
    instructions = message["instructions"]
    groups = {}
    for group in meta.get("innerInstructions") or []:
        pos = group["index"]
        _require(type(pos) is int and 0 <= pos < len(instructions) and pos not in groups)
        groups[pos] = group["instructions"]
    return [step for index, call in enumerate(instructions) for step in (call, *groups.get(index, ()))]


def _forward_native(rent, keys, steps, meta, changes):
    """Trennt direkt vor Kontoschluss weitergeleitetes WSOL von der Sicherheit."""
    account = rent.token_account
    _require(rent.mint == _WRAPPED_SOL)
    funded, = (i for i, ix in enumerate(steps)
               if ix.get("programId") == _SYSTEM_PROGRAM and ix["parsed"]["type"] == "transfer"
               and ix["parsed"]["info"]["destination"] == account)
    movements = [
        (i, ix["parsed"]["type"], ix["parsed"]["info"]) for i, ix in enumerate(steps)
        if ix.get("programId") == _TOKEN_PROGRAM and "parsed" in ix
    ]
    sync, = (i for i, kind, v in movements if kind == "syncNative" and v["account"] == account)
    sent, = ((i, v) for i, kind, v in movements if kind == "transfer" and v["source"] == account)
    closed, = (i for i, kind, v in movements if kind == "closeAccount" and v["account"] == account)
    pos, transfer = sent
    target = transfer["destination"]
    i = keys.index(target)
    received, = (r for r in meta["postTokenBalances"] if r["accountIndex"] == i)
    created, = (ix["parsed"]["info"] for ix in steps[:pos]
                if ix.get("programId") == _SYSTEM_PROGRAM and ix["parsed"]["type"] == "createAccount"
                and ix["parsed"]["info"]["newAccount"] == target)
    _require(
        funded < sync < pos < closed and transfer["authority"] == rent.wallet
        and target not in (account, rent.wallet) and created["owner"] == _TOKEN_PROGRAM
        and created["lamports"] == changes[target] and received["mint"] == rent.mint
        and received["uiTokenAmount"]["amount"] == transfer["amount"] == str(changes[account])
        and meta["preBalances"][i] == 0 and not any(r["accountIndex"] == i for r in meta["preTokenBalances"])
    )
    changes[target] += changes.pop(account)


def _follow_up(rent, tx, records, payloads, *, opening):
    """Prüft die getrennte Schließung oder die Neuanlage genau desselben SPL-Kontos."""
    owner, address = rent.wallet, rent.token_account
    message, meta = tx["transaction"]["message"], tx["meta"]
    keys = [v["pubkey"] for v in message["accountKeys"]]
    i = keys.index(address)
    before, after = meta["preBalances"], meta["postBalances"]
    sig = tx["transaction"]["signatures"][0]
    time = datetime.fromtimestamp(tx["blockTime"], timezone.utc)
    fee = meta["fee"]
    _require(
        len(set(keys)) == len(keys) == len(before) == len(after)
        and len(decode_base58(sig)) == 64 and meta["err"] is None
        and keys[0] == owner and message["accountKeys"][0]["signer"] is True
        and type(fee) is int and fee >= 0
        and all(type(value) is int and value >= 0 for value in (*before, *after))
    )
    for row in records:
        raw = payloads[row.raw_object_id]
        _require(
            _moment(row.event_time) == time == datetime.fromisoformat(raw["timestamp_utc"].replace("Z", "+00:00"))
            and row.tx_id == raw["tx_id"] == sig and (row.account or row.wallet) == owner == raw["wallet_address"]
            and row.asset == "SOL" and row.event_type in ("transfer", "fee") and not row.quote_asset
            and not row.quote_quantity and receipt_transaction(raw) == tx
        )
    steps = _ordered_instructions(message, meta)
    closures = [
        ix["parsed"]["info"] for ix in steps if ix.get("programId") == _TOKEN_PROGRAM
        and ix.get("parsed", {}).get("type") == "closeAccount"
    ]
    changes = _funding_outflows(steps, keys, owner)
    if opening:
        value = after[i]
        _require(before[i] == 0 and value > 0 and not closures)
        _require(_extra_account(tx, owner, (), value, expected=address) == (address, rent.mint))
        _require(changes[address] == value)
    else:
        value = before[i]
        if address in changes:
            _forward_native(rent, keys, steps, meta, changes)
        close, = closures
        token, = (r for r in meta["preTokenBalances"] if r["accountIndex"] == i)
        _require(
            after[i] == 0 and value > 0 and address not in changes
            and close["account"] == address and close["destination"] == owner
            and close.get("owner", close.get("authority")) == owner
            and token["owner"] == owner and token["mint"] == rent.mint
            and token["uiTokenAmount"]["amount"] == "0"
            and not any(r["accountIndex"] == i for r in meta["postTokenBalances"])
        )
        changes[address] = -value
    debit = sum(changes.values())
    _require(all(after[j] - before[j] == changes[k] for j, k in enumerate(keys) if j))
    _require(after[0] - before[0] == -debit - fee)
    rows = list(records)
    mirrors = ()
    direct, = {str(payloads[r.raw_object_id].get("history_mapper_version")) == "2" for r in rows}
    if direct:
        if fee:
            charge, = (r for r in rows if r.event_type == "fee")
            _require(charge.quantity == -fee * _NATIVE and not charge.fee_quantity)
            rows.remove(charge)
        movement, = rows
        _require(not movement.fee_quantity and movement.quantity == -debit * _NATIVE)
    else:
        if fee:
            charged, = (row for row in rows if row.fee_quantity)
            _require(charged.fee_quantity == fee * _NATIVE and charged.fee_asset == "SOL")
            mirror, = (row for row in rows if row.raw_object_id == charged.raw_object_id
                       and row.quantity == charged.fee_quantity and row.confidence == Decimal("0.98")
                       and row.source_ref == sig and not row.fee_quantity and row.event_type == "transfer")
            mirrors = (mirror.event_id,)
            rows.remove(mirror)
        movement, = rows
        _require((movement.fee_quantity or 0) == fee * _NATIVE)
        _require(movement.quantity == (-debit - fee) * _NATIVE)
    _require(movement.event_type == "transfer")
    residual = debit + (-value if opening else value)
    _require(residual >= 0)
    return movement.event_id, value * _NATIVE, residual * _NATIVE, mirrors


def _subsequent_transactions(rent, events, payloads, start, stop):
    """Jede geänderte Belegung zählt. Bei einer Lücke nicht zum nächsten passenden Betrag springen."""
    candidates = defaultdict(list)
    for row in events:
        when = _moment(row.event_time)
        if when <= start or (stop and when >= stop):
            continue
        candidates[when, row.tx_id].append(row)
    outstanding = True
    for (time, _), group in sorted(candidates.items()):
        matching = [payloads.get(v.raw_object_id) for v in group if v.raw_object_id in payloads]
        if not matching:
            continue
        tx = receipt_transaction(matching[0])
        meta = tx["meta"]
        if meta["err"] is not None:
            continue
        keys = [v["pubkey"] for v in tx["transaction"]["message"]["accountKeys"]]
        if rent.token_account not in keys:
            continue
        i = keys.index(rent.token_account)
        before, after = meta["preBalances"][i], meta["postBalances"][i]
        _require((before > 0) == outstanding)
        if before == after:
            # Ein nachweislich bereits geschlossenes Konto kann innerhalb
            # einer Transaktion temporär genutzt werden. Es hält dann weder
            # vorher noch nachher eine Sicherheit über diese Transaktion hinaus.
            if not outstanding:
                continue
            message = tx["transaction"]["message"]
            steps = [*message["instructions"], *(
                ix for g in meta.get("innerInstructions") or [] for ix in g["instructions"]
            )]
            _require(not any(
                ix.get("programId") == _TOKEN_PROGRAM and ix.get("parsed", {}).get("type") == "closeAccount"
                and ix["parsed"]["info"]["account"] == rent.token_account for ix in steps
            ))
            continue
        outstanding = after > 0
        yield time, tx, group


def _token_positions(store, events, rents, orders):
    initial = [r for r in rents if r.additional and r.token_account]
    if not initial:
        return ()
    by_id = {e.event_id: e for e in events}
    blocked = {k for p in (*rents, *orders) for k in (p.deposit_event_id, p.withdrawal_event_id) if k}
    with store.connect() as con:
        blocked.update(r[0] for r in con.execute("""
            select target_id from ai_correction_overrides where kind='event' and corrected_json<>original_json
        """).fetchall())
        raw = con.execute("""
            select raw_object_id,payload_json from raw_objects r
              where exists (select 1 from unnest(?::varchar[]) t(address) where contains(r.payload_json, t.address))
        """, [sorted({r.token_account for r in initial})]).fetchall()
    payloads = {}
    for key, text in raw:
        try:
            payloads[key] = json.loads(text)
        except _SOURCE_ERRORS:
            payloads[key] = None
    references = defaultdict(list)
    by_owner = defaultdict(list)
    for e in events:
        if e.source == "solana_rpc" and e.tx_id:
            by_owner[e.account or e.wallet].append(e)
    for r in initial:
        references[r.wallet, r.token_account].append((_moment(by_id[r.deposit_event_id].event_time), r))
    result = []
    for group in references.values():
        group.sort(key=lambda t: (t[0], t[1].deposit_event_id))
        for index, (start, rent) in enumerate(group):
            stop = group[index + 1][0] if index + 1 < len(group) else None
            result.append(TokenAccount(rent.deposit_event_id, rent.wallet, rent.additional))
            opening = False
            try:
                transactions = list(_subsequent_transactions(rent, by_owner[rent.wallet], payloads, start, stop))
                times = Counter(when for when, _, _ in transactions)
                for when, tx, rows in transactions:
                    _require(times[when] == 1 and not any(row.event_id in blocked for row in rows))
                    event, value, debit, mirrors = _follow_up(rent, tx, rows, payloads, opening=opening)
                    if opening:
                        result.append(TokenAccount(event, rent.wallet, value, other_debit=debit, mirrors=mirrors))
                    else:
                        _require(value == result[-1].quantity)
                        result[-1] = replace(
                            result[-1], withdrawal_event_id=event, other_at_close=debit,
                            mirrors=result[-1].mirrors + mirrors,
                        )
                    opening = not opening
            except _SOURCE_ERRORS:
                continue
    return tuple(result)


def order_portfolio(store, events) -> OrderPortfolio:
    """Gemeinsame Reihenfolge und derselbe Belegtest für Salden, Flüsse und beide FIFO-Verfahren."""
    returns = order_positions(store, events)
    filled = active_settlements(store, events)
    rents = _rent_positions(store, events, (*returns, *filled))
    tokens = _token_positions(store, events, rents, (*returns, *filled))
    return OrderPortfolio(returns, filled, rents, tokens)
