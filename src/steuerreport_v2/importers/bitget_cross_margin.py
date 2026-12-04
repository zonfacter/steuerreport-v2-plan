"""Reconcile native Cross Margin wallet records against completed original orders."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext

from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.import_context import bitget_market_symbol
from steuerreport_v2.domain.price_lookup import FIAT_EUR_ASSETS
from steuerreport_v2.importers.bitget_products import bitget_margin_financial_row, bitget_prior_product_movements
from steuerreport_v2.importers.bitget_trade_evidence import is_bitget_order_history, normalized_bitget_row


CROSS_MARGIN_TRADE_PREFIX = "bitget-cross-margin:v1:"
_ZERO = Decimal(0)


@dataclass(frozen=True)
class CashRecord:
    event_id: str
    batch_id: str
    line: int
    timestamp: datetime
    pair: str
    asset: str
    action: str
    amount: Decimal
    fee: Decimal
    balance: Decimal

    @property
    def movement_key(self) -> tuple:
        return (self.timestamp, self.pair, self.asset, self.action, self.amount, self.fee, self.balance)


@dataclass(frozen=True)
class Execution:
    order_id: str
    placed_at: datetime
    pair: str
    received_asset: str
    received_amount: Decimal
    paid_asset: str
    paid_amount: Decimal


@dataclass(frozen=True)
class Posting:
    asset: str
    quantity: Decimal = _ZERO
    event_type: str = "unknown"
    quote_asset: str | None = None
    quote_quantity: Decimal | None = None
    source_ref: str | None = None
    tx_id: str | None = None
    fee_asset: str | None = None
    fee_quantity: Decimal | None = None


def _text(row: dict, key: str) -> str:
    return str(row.get(key) or "").strip()


def _amount(raw: str) -> Decimal | None:
    try:
        value = Decimal(raw.replace(",", "."))
        if value.is_finite() and -18 <= value.as_tuple().exponent and value.adjusted() < 20:
            return value
    except InvalidOperation:
        pass
    return None


def _cash_record(event_id: str, batch_id: str, line: int, timestamp: datetime, row: dict) -> CashRecord | None:
    amount = _amount(_text(row, "amount"))
    fee = _amount(_text(row, "fee") or "0")
    balance = _amount(_text(row, "balance"))
    asset = _text(row, "coin").upper()
    if not asset or None in (amount, fee, balance):
        return None
    return CashRecord(
        event_id, batch_id, line, timestamp, bitget_market_symbol(_text(row, "pair")), asset,
        _text(row, "type").lower(), amount, fee, balance,
    )


def _completed_order(timestamp: datetime, row: dict) -> Execution | None:
    if _text(row, "status").lower() not in {"fully executed", "filled"}:
        return None
    reference = _text(row, "order id").removeprefix("'")
    base = _text(row, "base asset").upper()
    quote = _text(row, "quote asset").upper()
    pair = bitget_market_symbol(_text(row, "trading pair"))
    direction = _text(row, "direction").lower()
    executed = _amount(_text(row, "executed"))
    total = _amount(_text(row, "trading volume"))
    if (
        not reference or not base or not quote or base == quote or pair != base + quote
        or direction not in {"buy", "sell"} or not executed or not total or executed <= 0 or total <= 0
    ):
        return None
    if direction == "buy":
        return Execution(reference, timestamp, pair, base, executed, quote, total)
    return Execution(reference, timestamp, pair, quote, total, base, executed)


def _balance_movements(records: list[CashRecord]) -> tuple[dict[str, Decimal], dict[str, CashRecord]]:
    movements: dict[str, Decimal] = {}
    deferred_fees: dict[str, CashRecord] = {}
    by_statement_coin: dict[tuple[str, str], list[CashRecord]] = defaultdict(list)
    for row in records:
        by_statement_coin[row.batch_id, row.asset].append(row)
    for rows in by_statement_coin.values():
        # Native Bitget wallet exports list newest rows first, including ties.
        rows.sort(key=lambda row: (row.timestamp, -row.line))
        first = rows[0]
        if first.balance == first.amount and first.fee == 0:
            movements[first.event_id] = first.amount
        with localcontext() as context:
            context.prec = 80
            for index in range(1, len(rows)):
                previous, current = rows[index - 1], rows[index]
                difference = current.balance - previous.balance
                if difference == current.amount:
                    movements[current.event_id] = difference
                elif (
                    previous.action == "buy" and previous.amount > 0 and -previous.amount < previous.fee < 0
                    and movements.get(previous.event_id) == previous.amount and current.fee == 0
                    and difference == current.amount + previous.fee
                ):
                    movements[current.event_id] = difference
                    deferred_fees[previous.event_id] = current
    return movements, deferred_fees


def _trade_candidates(orders: set[Execution], records: list[CashRecord]) -> dict[Execution, tuple[CashRecord, CashRecord]]:
    by_amount: dict[tuple[str, str, str, Decimal], list[CashRecord]] = defaultdict(list)
    for record in records:
        by_amount[record.pair, record.asset, record.action, record.amount].append(record)
    candidates = {}
    claimed: Counter[str] = Counter()
    for order in orders:
        incoming = by_amount.get((order.pair, order.received_asset, "buy", order.received_amount), [])
        outgoing = by_amount.get((order.pair, order.paid_asset, "sell", -order.paid_amount), [])
        pairs = [
            (credit, debit) for credit in incoming for debit in outgoing
            if credit.batch_id == debit.batch_id and credit.timestamp == debit.timestamp
            and credit.timestamp >= order.placed_at
        ]
        claimed.update({leg.event_id for pair in pairs for leg in pair})
        if len(pairs) == 1:
            candidates[order] = pairs[0]
    return {
        order: pair for order, pair in candidates.items() if all(claimed[leg.event_id] == 1 for leg in pair)
    }


def _resolve(
    account: str, records: list[CashRecord], orders_by_ref: dict[str, set[Execution]],
    order_events: dict[Execution, list[str]], postings: dict[str, Posting],
) -> tuple[dict[str, Posting], list[set[str]]]:
    duplicates = Counter(row.movement_key for row in records)
    records = [row for row in records if duplicates[row.movement_key] == 1]
    movements, deferred_fees = _balance_movements(records)
    for row in records:
        postings[row.event_id] = Posting(row.asset, movements.get(row.event_id, _ZERO))
    orders = {next(iter(items)) for items in orders_by_ref.values() if len(items) == 1}
    pairs = _trade_candidates(orders, records)
    resolutions = {
        order: (credit, debit) for order, (credit, debit) in pairs.items()
        if debit.fee == 0 and (credit.fee == 0 or credit.event_id in deferred_fees)
    }
    for order, (credit, debit) in resolutions.items():
        evidence = json.dumps([account, order.order_id], ensure_ascii=True)
        tx_id = CROSS_MARGIN_TRADE_PREFIX + hashlib.sha256(evidence.encode()).hexdigest()
        primary_asset, primary_quantity, quote_asset, quote_quantity = (
            (credit.asset, credit.amount, debit.asset, -debit.amount) if debit.asset in FIAT_EUR_ASSETS else
            (debit.asset, debit.amount, credit.asset, credit.amount)
        )
        postings[debit.event_id] = Posting(
            asset=primary_asset, quantity=primary_quantity, event_type="trade", quote_asset=quote_asset,
            quote_quantity=quote_quantity, source_ref=order.order_id, tx_id=tx_id,
            fee_asset=credit.asset if credit.fee else None, fee_quantity=credit.fee or None,
        )
        # Keep the original receipt as evidence. The standard trade path
        # nets this fee once from both the balance and the acquired lot.
        postings[credit.event_id] = Posting(credit.asset, source_ref=order.order_id, tx_id=tx_id)
        for event_id in order_events[order]:
            original = postings[event_id]
            postings[event_id] = Posting(original.asset, source_ref=order.order_id, tx_id=tx_id)
    for credit, successor in deferred_fees.items():
        if postings[credit].tx_id and not postings[successor.event_id].tx_id:
            postings[successor.event_id] = Posting(successor.asset, successor.amount)
    dependencies = [{credit, successor.event_id} for credit, successor in deferred_fees.items()]
    return postings, dependencies


def refresh_cross_margin_account(store: DuckDbStore, connection_id: str) -> None:
    """Rebuild this scope in place so canonical IDs and review links survive new evidence."""
    account = f"connection:{connection_id}:bitget:cross_margin"
    with store.connect() as con:
        rows = con.execute(
            """select e.event_id, r.batch_id, r.row_number, e.event_time, r.payload_json,
                      e.tx_id, o.original_json
               from raw_import_batches b join raw_objects r using (batch_id)
               join canonical_events e using (raw_object_id)
               left join ai_correction_overrides o
                 on o.kind='event' and o.target_id=e.event_id and o.original_json<>o.corrected_json
               where b.source='bitget' and b.connection_id=? and e.source='bitget'
                 and json_extract_string(b.import_context_json, '$.product_scope')='cross_margin'
                 and json_extract_string(b.import_context_json, '$.account_scope_version')='1'
                 and coalesce(json_extract_string(b.import_context_json, '$.archived_receipt_migration'), '')=''""",
            [connection_id],
        ).fetchall()
        records: list[CashRecord] = []
        postings: dict[str, Posting] = {}
        orders_by_ref: dict[str, set[Execution]] = defaultdict(set)
        order_events: dict[Execution, list[str]] = defaultdict(list)
        prior_groups: dict[str, set[str]] = defaultdict(set)
        protected = set()
        for event_id, batch_id, line, timestamp, payload, old_tx_id, override in rows:
            if override:
                protected.add(event_id)
                original = json.loads(override)
                old_tx_id = original.get("tx_id") or old_tx_id
                timestamp = datetime.fromisoformat(original["event_time"])
                if timestamp.tzinfo is not None:
                    timestamp = timestamp.astimezone(timezone.utc).replace(tzinfo=None)
            if old_tx_id and old_tx_id.startswith(CROSS_MARGIN_TRADE_PREFIX):
                prior_groups[old_tx_id].add(event_id)
            row = normalized_bitget_row(json.loads(payload))
            if bitget_margin_financial_row(row):
                record = _cash_record(event_id, batch_id, line or 0, timestamp, row)
                if record:
                    records.append(record)
                    postings[event_id] = Posting(record.asset)
            elif is_bitget_order_history(row):
                reference = _text(row, "order id").removeprefix("'") or None
                postings[event_id] = Posting(_text(row, "base asset").upper(), source_ref=reference)
                order = _completed_order(timestamp, row)
                if order:
                    orders_by_ref[order.order_id].add(order)
                    order_events[order].append(event_id)
        if not postings:
            return
        # A restore may already contain the unposted native file alongside an
        # imported archive. Apply the same conservative product guard as intake.
        prior_movements = bitget_prior_product_movements(con, connection_id, "cross_margin")
        blocked_batches = {row.batch_id for row in records if (row.timestamp.date(), row.asset) in prior_movements}
        records = [row for row in records if row.batch_id not in blocked_batches]
        resolved, dependencies = _resolve(account, records, orders_by_ref, order_events, postings)
        if protected:
            proposed_groups: dict[str, set[str]] = defaultdict(set)
            for event_id, posting in resolved.items():
                if posting.tx_id:
                    proposed_groups[posting.tx_id].add(event_id)
            groups = [*prior_groups.values(), *proposed_groups.values(), *dependencies]
            # Do not recreate the other leg of a previously corrected trade,
            # or count a deferred fee through a protected group a second time.
            while True:
                before = len(protected)
                for group in groups:
                    if group & protected:
                        protected.update(group)
                if len(protected) == before:
                    break
            resolved = {event_id: row for event_id, row in resolved.items() if event_id not in protected}
        if not resolved:
            return
        con.execute("begin transaction")
        try:
            con.executemany(
                """update canonical_events set
                     source_ref=?, event_type=?, asset=?, quantity=?, quote_asset=?, quote_quantity=?,
                     fee_asset=?, fee_quantity=?, tx_id=?
                   where event_id=?""",
                [
                    (row.source_ref, row.event_type, row.asset, str(row.quantity), row.quote_asset,
                     str(row.quote_quantity) if row.quote_quantity is not None else None, row.fee_asset,
                     str(row.fee_quantity) if row.fee_quantity is not None else None, row.tx_id, event_id)
                    for event_id, row in resolved.items()
                ],
            )
            con.execute("commit")
        except Exception:
            con.execute("rollback")
            raise
