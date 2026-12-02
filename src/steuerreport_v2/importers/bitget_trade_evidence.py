"""Erhalte native Bitget-Handelsbelege und paarweise Geldbeine."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping
from decimal import Decimal, InvalidOperation

from steuerreport_v2.contracts.events import CanonicalEvent, CanonicalEventCreate
from steuerreport_v2.contracts.review import ReviewIssue
from steuerreport_v2.domain.price_lookup import FIAT_EUR_ASSETS
from steuerreport_v2.domain.tax_time import reporting_tax_year
from steuerreport_v2.importers.source_profiles import normalize_column_name


_TX_PREFIX = "bitget-trade:v1:"
_DIRECTIONS = {"order_dealt_in": 1, "order_dealt_out": -1}
_ORDER_COLUMNS = ("order", "order no.", "order number", "order id", "orderid")
_FILL_COLUMNS = ("trade id", "tradeid", "fill id", "fillid", "execution id", "exec id", "execid")
_DETAIL_COLUMNS = frozenset({"pair", "base coin", "quote coin", "side", "amount", "total", "price"})
_FEE_ASSET_COLUMNS = ("fee asset", "fee deducted in", "fee coin", "fee currency")
_FEE_QUANTITY_COLUMNS = ("fee quantity", "fee", "fee (coin quantity)")
_NO_FEE = (None, None)


def normalized_bitget_row(row: Mapping[str, object]) -> dict[str, object]:
    return {normalize_column_name(str(key)): value for key, value in row.items()}


def _text(row: Mapping[str, object], key: str) -> str:
    value = row.get(key)
    return "" if value is None else str(value).strip()


def _reference(row: Mapping[str, object], aliases: tuple[str, ...]) -> tuple[str | None, bool]:
    # XLS/CSV fuegt langen IDs mitunter einen Apostroph als Excel-Textpraefix hinzu.
    values = {value.removeprefix("'") for key in aliases if (value := _text(row, key))}
    values.discard("")
    return next(iter(values)) if len(values) == 1 else None, len(values) > 1


def bitget_financial_side(row: Mapping[str, object]) -> int | None:
    if not {"coin", "asset", "currency"}.intersection(row) or not {"amount", "quantity"}.intersection(row):
        return None
    actions = {_text(row, key).lower() for key in ("type", "action", "action (english)")}
    directions = {_DIRECTIONS[action] for action in actions & _DIRECTIONS.keys()}
    if not directions and "order_dealt" in actions:
        value = _decimal(_text(row, "amount") or _text(row, "quantity"))
        return int(value > 0) - int(value < 0) if value is not None else 0
    if len(directions) == 1:
        return next(iter(directions))
    return 0 if directions else None


def bitget_financial_keys(rows: Iterable[Mapping[str, object]]) -> dict[str, set[str | None]]:
    orders: dict[str, set[str | None]] = defaultdict(set)
    for raw in rows:
        row = normalized_bitget_row(raw)
        if bitget_financial_side(row) is None:
            continue
        order, _ = _reference(row, _ORDER_COLUMNS)
        fill, _ = _reference(row, _FILL_COLUMNS)
        if order:
            orders[order].add(fill)
    return dict(orders)


def is_bitget_order_detail(row: Mapping[str, object]) -> bool:
    return _DETAIL_COLUMNS <= row.keys() and "coin" not in row and "asset" not in row


def apply_bitget_trade_evidence_columns(
    columns: list[str], matched: dict[str, str | None], missing: list[str], context: Mapping[str, str],
) -> tuple[dict[str, str | None], list[str]]:
    headings = {normalize_column_name(column): column for column in columns}
    if context.get("account_scope_version") != "1" or context.get("product_scope") != "spot" or not is_bitget_order_detail(headings):
        return matched, missing
    return {
        **matched,
        "asset": headings["base coin"], "quote_asset": headings["quote coin"],
        "quote_quantity": headings["total"], "type": headings["side"], "pair": headings["pair"],
    }, [group for group in missing if group != "asset"]


def _trade_id(account: str | None, order: str | None, fill: str | None, raw_id: str | None) -> str:
    identity = [account, order, fill] if order else [account, None, raw_id]
    digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
    return _TX_PREFIX + digest


def _decimal(value: str) -> Decimal | None:
    try:
        result = Decimal(value.replace(",", "."))
    except InvalidOperation:
        return None
    return result if result.is_finite() else None


def _fee(row: Mapping[str, object]) -> tuple[str | None, Decimal | None] | None:
    quantity_values = [_decimal(value) for key in _FEE_QUANTITY_COLUMNS if (value := _text(row, key))]
    if not quantity_values:
        return _NO_FEE
    if None in quantity_values or len(set(quantity_values)) != 1:
        return None
    quantity = quantity_values[0]
    if not quantity:
        return _NO_FEE
    currencies = {_text(row, key).upper() for key in _FEE_ASSET_COLUMNS if _text(row, key)}
    if len(currencies) != 1:
        return None
    return next(iter(currencies)), quantity


def bitget_order_detail_event(
    event: CanonicalEventCreate, row: Mapping[str, object],
) -> CanonicalEventCreate:
    order, order_conflict = _reference(row, _ORDER_COLUMNS)
    fill, fill_conflict = _reference(row, _FILL_COLUMNS)
    tx_id = _trade_id(event.account, None if order_conflict or fill_conflict else order, fill, event.raw_object_id)
    return event.model_copy(update={
        "event_type": "unknown", "quantity": Decimal(0), "quote_asset": None,
        "quote_quantity": None, "fee_asset": None, "fee_quantity": None,
        "source_ref": order, "tx_id": tx_id,
    })


def normalize_bitget_financial_trades(
    event_rows: list[tuple[CanonicalEventCreate, dict[str, str | None]]],
    raw_rows: Mapping[str, dict[str, str | None]],
    *, product_scope: str | None, margin_pair: str | None,
) -> list[tuple[CanonicalEventCreate, dict[str, str | None]]]:
    orders: dict[tuple[str | None, str | None], list[tuple[str, str | None, int, dict[str, object]]]] = defaultdict(list)
    fee_orders: set[str] = set()
    for raw_id, raw in raw_rows.items():
        row = normalized_bitget_row(raw)
        side = bitget_financial_side(row)
        order, conflict = _reference(row, _ORDER_COLUMNS)
        fill, fill_conflict = _reference(row, _FILL_COLUMNS)
        if side is None:
            if order and any("fee" in _text(row, key).lower() for key in ("action", "type", "action (english)")):
                fee_orders.add(order)
            continue
        # Ohne eindeutige IDs bleiben die einzelnen gebuchten Mengen erhalten.
        if conflict or fill_conflict:
            order = None
        group = (order, None) if order else (None, raw_id)
        orders[group].append((raw_id, fill, side, row))

    event_by_raw_id = {event.raw_object_id: event for event, _ in event_rows}
    replacements: dict[str, CanonicalEventCreate] = {}
    for (order, _), items in orders.items():
        fill_rows: dict[str | None, list[tuple[CanonicalEventCreate, int, dict[str, object]]]] = defaultdict(list)
        has_all_rows = True
        for raw_id, fill, side, row in items:
            event = event_by_raw_id.get(raw_id)
            if event is None:
                has_all_rows = False
                continue
            pending = event.model_copy(update={
                "event_type": "unknown", "source_ref": order,
                "tx_id": _trade_id(event.account, order, fill, raw_id),
                "quote_asset": None, "quote_quantity": None, "fee_asset": None, "fee_quantity": None,
            })
            replacements[raw_id] = pending
            fill_rows[fill].append((event, side, row))
        if (
            product_scope not in {"spot", "isolated_margin"} or not has_all_rows or not order
            or (None in fill_rows and len(fill_rows) > 1)
        ):
            continue
        for legs in fill_rows.values():
            pair = _proven_two_legs(legs, separate_fee_row=order in fee_orders)
            if pair is None:
                continue
            incoming, outgoing, fee = pair
            if product_scope == "isolated_margin" and margin_pair not in {
                incoming.asset + outgoing.asset, outgoing.asset + incoming.asset,
                incoming.asset + "_" + outgoing.asset, outgoing.asset + "_" + incoming.asset,
            }:
                continue
            if product_scope == "isolated_margin" and fee != _NO_FEE:
                # Die Fremdwaehrungsgebuehr belegt kein Zahlkonto im Margin-Export.
                continue
            # EUR als primaeres Asset waere fuer den FIFO-Lauf steuerneutral. Bei
            # Krypto-Tausch traegt die abgegebene Menge die Verwertung, auch wenn
            # das urspruengliche Lot fehlt und die Abdeckung geprueft werden muss.
            primary, counterpart = (incoming, outgoing) if outgoing.asset in FIAT_EUR_ASSETS else (outgoing, incoming)
            primary_id, counterpart_id = primary.raw_object_id, counterpart.raw_object_id
            assert primary_id is not None and counterpart_id is not None
            replacements[primary_id] = replacements[primary_id].model_copy(update={
                "event_type": "trade", "quote_asset": counterpart.asset,
                "quote_quantity": abs(counterpart.quantity), "fee_asset": fee[0], "fee_quantity": fee[1],
            })
            # Das zweite Original ist ueber dieselbe kontogebundene Handels-ID abrufbar.
            # Sein Cashflow steckt genau einmal als Quote im wirtschaftlichen Ereignis.
            replacements[counterpart_id] = replacements[counterpart_id].model_copy(update={"quantity": Decimal(0)})
    return [(replacements.get(event.raw_object_id, event), row) for event, row in event_rows]


def _proven_two_legs(
    legs: list[tuple[CanonicalEventCreate, int, dict[str, object]]], *, separate_fee_row: bool,
) -> tuple[CanonicalEventCreate, CanonicalEventCreate, tuple[str | None, Decimal | None]] | None:
    if len(legs) != 2 or {side for _, side, _ in legs} != {1, -1}:
        return None
    (outgoing, _, out_raw), (incoming, _, in_raw) = sorted(legs, key=lambda row: row[1])
    if (
        not incoming.account or incoming.account != outgoing.account
        or incoming.event_time != outgoing.event_time or incoming.asset == outgoing.asset
        or incoming.quantity <= 0 or outgoing.quantity >= 0
    ):
        return None
    for event, raw, other in ((incoming, in_raw, outgoing), (outgoing, out_raw, incoming)):
        # Eine explizite Gegenmengenangabe muss zu der Gegenbuchung passen.
        # Amount (USDT) ist in nativen Finanzdateien auch ein Anzeigewert.
        if (_text(raw, "quote asset") or _text(raw, "quote quantity")) and (
            event.quote_asset != other.asset or event.quote_quantity is None
            or abs(event.quote_quantity) != abs(other.quantity)
        ):
            return None
    fees = [_fee(in_raw), _fee(out_raw)]
    if None in fees:
        return None
    paid = [fee for fee in fees if fee is not None and fee != _NO_FEE]
    if len(paid) > 1 or (paid and (separate_fee_row or paid[0][0] in {incoming.asset, outgoing.asset})):
        return None
    return incoming, outgoing, paid[0] if paid else _NO_FEE


def review_bitget_trade_evidence(
    events: list[CanonicalEvent], rows_by_event: Mapping[str, Mapping[str, object]],
) -> list[ReviewIssue]:
    trades_by_ref: dict[str, list[CanonicalEvent]] = defaultdict(list)
    for event in events:
        if _is_scoped(event) and event.event_type == "trade":
            trades_by_ref[event.tx_id].append(event)

    result = []
    for event in events:
        if event.source.lower() != "bitget" or not (row := rows_by_event.get(event.event_id)):
            continue
        if is_bitget_order_detail(row) and _is_scoped(event):
            trades = trades_by_ref[event.tx_id]
            if len(trades) == 1 and _detail_matches(event, row, trades[0]):
                continue
            code = "bitget_execution_evidence_unresolved"
            message = "Bitget-Ausführungsbeleg hat kein eindeutiges und widerspruchsfreies Finanzbuchungspaar. Mengen, Referenzen und Gebühren prüfen."
        elif bitget_financial_side(row) is not None and event.quantity != 0 and (
            event.event_type == "trade" and (not event.quote_asset or not event.quote_quantity)
            or event.event_type == "unknown" and _is_scoped(event)
        ):
            code = "bitget_trade_counterleg_unresolved"
            message = "Bitget-Finanzbuchung hat kein eindeutig belegtes Gegenbein. Kontosaldo, Order- und Ausführungsreferenzen sowie Gebührenbelege prüfen."
        else:
            continue
        result.append(ReviewIssue(code=code, severity="high", scope=f"event:{event.event_id}",
                                  tax_year=reporting_tax_year(event.event_time), blocks_export=True, message=message))
    return result


def _is_scoped(event: CanonicalEvent) -> bool:
    return event.source == "bitget" and bool(event.tx_id and event.tx_id.startswith(_TX_PREFIX))


def _detail_matches(detail: CanonicalEvent, row: Mapping[str, object], trade: CanonicalEvent) -> bool:
    side = _text(row, "side").lower()
    base = _text(row, "base coin").upper()
    quote = _text(row, "quote coin").upper()
    amount = _decimal(_text(row, "amount"))
    total = _decimal(_text(row, "total"))
    fee = _fee(row)
    if (
        detail.account != trade.account or detail.event_time != trade.event_time
        or amount is None or total is None or amount <= 0 or total <= 0 or fee is None
        or (fee[0], abs(fee[1] or 0)) != (trade.fee_asset, abs(trade.fee_quantity or 0))
    ):
        return False
    if side not in {"buy", "sell"}:
        return False
    actual = (trade.asset, trade.quantity, trade.quote_asset, trade.quote_quantity) if trade.quantity > 0 else (
        trade.quote_asset, trade.quote_quantity, trade.asset, -trade.quantity,
    )
    evidenced = (base, amount, quote, total) if side == "buy" else (quote, total, base, amount)
    return evidenced == actual
