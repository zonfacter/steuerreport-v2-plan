"""Erhalte native Bitget-Handelsbelege und paarweise Geldbeine."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping
from decimal import Decimal, InvalidOperation, localcontext

from steuerreport_v2.contracts.events import CanonicalEvent, CanonicalEventCreate
from steuerreport_v2.contracts.review import ReviewIssue
from steuerreport_v2.domain.price_lookup import FIAT_EUR_ASSETS
from steuerreport_v2.domain.tax_time import reporting_tax_year
from steuerreport_v2.importers.bitget_products import bitget_margin_financial_row
from steuerreport_v2.importers.bitget_support import is_support_execution, is_support_spot
from steuerreport_v2.importers.source_profiles import normalize_column_name


_TX_PREFIX = "bitget-trade:v1:"
_DIRECTIONS = {"order_dealt_in": 1, "order_dealt_out": -1}
_ORDER_COLUMNS = ("order", "order no.", "order number", "order id", "orderid")
_FILL_COLUMNS = ("trade id", "tradeid", "fill id", "fillid", "execution id", "exec id", "execid")
_DETAIL_COLUMNS = frozenset({"pair", "base coin", "quote coin", "side", "amount", "total", "price"})
_BROWSER_DETAILS_COLUMNS = frozenset({"date", "trading pair", "base asset", "quote asset", "direction", "price", "amount", "total", "fee", "fee coin"})
_BROWSER_HISTORY_COLUMNS = frozenset({
    "date", "type", "order id", "trading pair", "base asset", "quote asset", "direction", "price",
    "order amount", "executed", "average price", "trading volume", "status",
})
_BROWSER_FINANCIAL_COLUMNS = frozenset({"order", "date", "coin", "type", "amount", "fee", "available"})
_BROWSER_LEG_DIRECTIONS = {"buy": 1, "sell": -1}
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


def is_bitget_spot_financial(row: Mapping[str, object]) -> bool:
    # Die Web-Finanzdatei hat die Währung der Bestandsbuchung und einen
    # laufenden Saldo, aber keine separate Gebührenspalte für die Währung.
    return (
        _BROWSER_FINANCIAL_COLUMNS <= row.keys()
        and not any(key in row for key in _FEE_ASSET_COLUMNS)
        and not _text(row, "type").lower().startswith("order_dealt")
    )


def bitget_financial_side(row: Mapping[str, object], *, isolated_margin: bool = False) -> int | None:
    if is_support_spot(row) and _text(row, "action").lower() == "order_dealt_frozen_out":
        return -1
    if is_bitget_spot_financial(row) or (isolated_margin and bitget_margin_financial_row(row)):
        return _BROWSER_LEG_DIRECTIONS.get(_text(row, "type").lower())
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
    return (
        not {"asset", "coin", "currency"}.intersection(row)
        and (_DETAIL_COLUMNS <= row.keys() or _BROWSER_DETAILS_COLUMNS <= row.keys())
    )


def is_bitget_order_history(row: Mapping[str, object]) -> bool:
    return _BROWSER_HISTORY_COLUMNS <= row.keys() and not {"asset", "coin", "currency"}.intersection(row)


def bitget_order_evidence_asset(row: Mapping[str, object], scope: str | None) -> str | None:
    if (scope == "spot" and is_bitget_order_detail(row)) or (
        scope in {"spot", "cross_margin", "isolated_margin"} and is_bitget_order_history(row)
    ):
        return _text(row, "base coin") or _text(row, "base asset") or None
    return None


def apply_bitget_trade_evidence_columns(
    columns: list[str], matched: dict[str, str | None], missing: list[str], context: Mapping[str, str],
) -> tuple[dict[str, str | None], list[str]]:
    headings = {normalize_column_name(column): column for column in columns}
    if context.get("account_scope_version") != "1" or not bitget_order_evidence_asset(headings, context.get("product_scope")):
        return matched, missing
    return {
        **matched,
        "asset": headings.get("base coin") or headings.get("base asset"),
        "quantity": headings.get("amount") or headings.get("executed"),
        "quote_asset": headings.get("quote coin") or headings.get("quote asset"),
        "quote_quantity": headings.get("total") or headings.get("trading volume"),
        "type": headings.get("side") or headings.get("direction"),
        "pair": headings.get("pair") or headings.get("trading pair"),
    }, [group for group in missing if group not in {"asset", "quantity"}]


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


def support_posting_id(account: str | None, reference: str) -> str:
    return _trade_id(account, reference, None, None)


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
    spot_cash = {}
    fee_orders: set[str] = set()
    for raw_id, raw in raw_rows.items():
        row = normalized_bitget_row(raw)
        if product_scope == "spot" and (is_support_spot(row) or is_support_execution(row)):
            # Die Buchungsnummer ist je Bein verschieden. Weder Zeitgleichheit
            # noch der USDT-Anzeigewert belegen eine gemeinsame Ausführung.
            continue
        if product_scope == "spot" and is_bitget_spot_financial(row):
            spot_cash[raw_id] = row
            continue
        side = bitget_financial_side(row, isolated_margin=product_scope == "isolated_margin")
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
    replacements = _normalize_bitget_spot_cash(event_rows, spot_cash)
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


def _normalize_bitget_spot_cash(
    event_rows: list[tuple[CanonicalEventCreate, dict[str, str | None]]],
    raw_rows: Mapping[str, dict[str, object]],
) -> dict[str, CanonicalEventCreate]:
    if not raw_rows:
        return {}
    cash_rows = [(event, raw_rows[event.raw_object_id]) for event, _ in event_rows if event.raw_object_id in raw_rows]
    times = [event.event_time for event, _ in cash_rows]
    chronology_known = len(set(times)) > 1 and len(cash_rows) == len(raw_rows)
    if times == sorted(times, reverse=True):
        cash_rows.reverse()
    elif times != sorted(times):
        chronology_known = False

    balances: dict[str, Decimal] = {}
    replacements = {}
    with localcontext() as context:
        context.prec = 80
        for event, raw in cash_rows:
            raw_id = event.raw_object_id
            assert raw_id is not None
            coin = _text(raw, "coin").upper()
            previous = balances.pop(coin, None)
            current = _decimal(_text(raw, "available"))
            if current is not None:
                balances[coin] = current
            amount = _decimal(_text(raw, "amount"))
            fee = _decimal(_text(raw, "fee"))
            fee_proven = (
                chronology_known and previous is not None and current is not None
                and amount is not None and amount == event.quantity and fee is not None and fee < 0
                and current - previous == amount + fee
            )
            order, _ = _reference(raw, _ORDER_COLUMNS)
            fields = {
                "fee_asset": event.asset if fee_proven else None, "fee_quantity": fee if fee_proven else None,
                "source_ref": order or event.source_ref,
                "tx_id": _trade_id(event.account, None, None, raw_id),
            }
            if bitget_financial_side(raw) is not None:
                # Die Web-Datei führt Buchungsreferenzen pro Zeile. Selbst
                # ein gleichlautender Bezeichner belegt hier keine Ausführung.
                fields.update({"event_type": "unknown", "quote_asset": None, "quote_quantity": None})
            replacements[raw_id] = event.model_copy(update=fields)
    return replacements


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
        account = event.account or ""
        isolated_margin = account.startswith("connection:") and ":bitget:isolated_margin:" in account
        if _review_migrated_margin_fee(event, row):
            result.append(ReviewIssue(
                code="bitget_cross_margin_fee_tax_treatment_unresolved", severity="high",
                scope=f"event:{event.event_id}", tax_year=reporting_tax_year(event.event_time), blocks_export=True,
                message="Bitget-Cross-Margin-Gebühr ist im Beleg ausgewiesen. Eine nachfolgende Saldenbuchung muss den Gebührenabzug belegen. Steuerliche Kostenrolle prüfen.",
            ))
        raw_fee = _text(row, "fee")
        if (
            _is_scoped(event) and is_bitget_spot_financial(row)
            and raw_fee and _decimal(raw_fee) != 0 and not event.fee_quantity
        ):
            result.append(ReviewIssue(
                code="bitget_spot_financial_fee_unresolved", severity="high", scope=f"event:{event.event_id}",
                tax_year=reporting_tax_year(event.event_time), blocks_export=True,
                message="Bitget-Gebühr konnte über den laufenden Bestand nicht eindeutig derselben Währung zugeordnet werden. Originalbeleg prüfen.",
            ))
        if is_support_execution(row) and _is_scoped(event):
            if event.event_type == "trade" and event.quote_asset and event.quote_quantity:
                continue
            code = "bitget_execution_evidence_unresolved"
            message = "Das Spot-Finanzbuch belegt diese Bitget-Ausführung noch nicht vollständig. Konto, Zeitpunkt, Mengen und Gebühren prüfen."
        elif (is_bitget_order_detail(row) or is_bitget_order_history(row)) and _is_scoped(event):
            trades = trades_by_ref[event.tx_id]
            if len(trades) == 1 and _detail_matches(event, row, trades[0]):
                continue
            code = "bitget_execution_evidence_unresolved"
            message = "Bitget-Ausführungsbeleg hat kein eindeutiges und widerspruchsfreies Finanzbuchungspaar. Mengen, Referenzen und Gebühren prüfen."
        elif bitget_financial_side(row, isolated_margin=isolated_margin) is not None and event.quantity != 0 and (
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


def _review_migrated_margin_fee(event: CanonicalEvent, row: Mapping[str, object]) -> bool:
    quantity = _decimal(_text(row, "receipt fee quantity"))
    if not (
        event.source == "bitget" and event.event_type == "trade" and event.fee_quantity is None
        and bool(event.fee_asset) and _text(row, "receipt fee asset").upper() == event.fee_asset
        and quantity is not None and quantity > 0
        and _text(row, "receipt fee tax role") == "review_required"
        and _text(row, "receipt fee posting treatment") == "already_reflected_in_posted_balance"
    ):
        return False
    try:
        provenance = json.loads(_text(row, "receipt provenance json"))
    except ValueError:
        return False
    return isinstance(provenance, dict) and bool(provenance)


def _is_scoped(event: CanonicalEvent) -> bool:
    return event.source == "bitget" and bool(event.tx_id and event.tx_id.startswith(_TX_PREFIX))


def _detail_matches(detail: CanonicalEvent, row: Mapping[str, object], trade: CanonicalEvent) -> bool:
    side = (_text(row, "side") or _text(row, "direction")).lower()
    base = (_text(row, "base coin") or _text(row, "base asset")).upper()
    quote = (_text(row, "quote coin") or _text(row, "quote asset")).upper()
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
