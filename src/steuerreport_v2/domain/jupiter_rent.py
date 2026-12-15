"""Paarung der rückzahlbaren SOL-Kontomiete für belegte Jupiter-Aufträge.

Einrichtung und Schließung müssen beide Programm-Konten einzeln belegen.
Netzwerkentgelte und weitere Kontoeinrichtungen gehören nicht zur Rückgabe.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
import json

from steuerreport_v2.domain.jupiter_executions import (
    Settlement, _NATIVE, _SOURCE_ERRORS, _SYSTEM_PROGRAM, _TOKEN_PROGRAM, _moment,
    _require, active_settlements,
)
from steuerreport_v2.domain.jupiter_order_returns import OrderReturn, _leg, order_positions, reserve_name
from steuerreport_v2.domain.solana_receipts import receipt_transaction


@dataclass(frozen=True)
class AccountRent:
    deposit_event_id: str
    withdrawal_event_id: str
    quantity: Decimal
    wallet: str
    mirrors: tuple[str, ...]
    additional: Decimal = Decimal()
    asset: str = "SOL"


@dataclass(frozen=True)
class OrderPortfolio:
    returns: tuple[OrderReturn, ...]
    executed: tuple[Settlement, ...]
    rents: tuple[AccountRent, ...]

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
        return {eid for item in self.rents for eid in item.mirrors}


def _extra_account(tx, owner, excluded, amount):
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
    )
    i = keys.index(created)
    leg, = (r for r in meta["postTokenBalances"] if r["accountIndex"] == i)
    _require(
        leg["owner"] == owner and leg["uiTokenAmount"]["amount"] == "0"
        and meta["preBalances"][i] == 0 and meta["postBalances"][i] == amount
    )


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
    if additional:
        _extra_account(tx, owner, addresses, additional)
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
    return movement.event_id, locked, mirrors, additional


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
    start, amounts, mirrors, extra = _rent_side(
        opening, groups[opening.tx_id], originals, book.wallet, addresses, opening=True,
    )
    end, paid, offsets, _ = _rent_side(
        close, groups[close.tx_id], originals, book.wallet, addresses, opening=False, trade=fill,
    )
    _require(amounts == paid and start != end)
    return AccountRent(start, end, sum(amounts) * _NATIVE, book.wallet, mirrors + offsets, extra * _NATIVE)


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


def order_portfolio(store, events) -> OrderPortfolio:
    """Gemeinsame Reihenfolge und derselbe Belegtest für Salden, Flüsse und beide FIFO-Verfahren."""
    returns = order_positions(store, events)
    filled = active_settlements(store, events)
    rents = _rent_positions(store, events, (*returns, *filled))
    return OrderPortfolio(returns, filled, rents)
