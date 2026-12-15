"""Rollen und Kontoabgleich für den originalen Bitget-Supportexport."""

from __future__ import annotations

import csv
import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, localcontext
from pathlib import Path

from steuerreport_v2.importers.bitget_csv import validate_booking_columns


SUPPORT_TIMEZONE = timezone(timedelta(hours=8))

# Schlüssel, Bestands- bzw. Cashflowbuch, Ausführungsbeleg.
BITGET_SUPPORT_FILES = {
    "Deposit-Withdrawal History.csv": ("transfer_evidence", False, False),
    "Spot Financial Record.csv": ("spot_balance_ledger", True, False),
    "Spot Trading History.csv": ("spot_execution_evidence", False, True),
    "Futures Financial Record.csv": (
        "derivative_cashflow_ledger",
        True,
        False,
    ),
    "Futures Trading History.csv": (
        "derivative_execution_evidence",
        False,
        True,
    ),
    "Strategy.csv": ("strategy_summary_evidence", False, False),
}

_LEDGER_COLUMNS = {
    "Spot Financial Record.csv": {
        "Order no.", "UID", "Coin", "Type", "Action", "Quantity", "Fee (Coin quantity)",
        "Balance before action (Coin quantity)", "Balance after action (Coin quantity)",
        "Creation timestamp (+8 UTC)",
    },
    "Futures Financial Record.csv": {
        "UID", "Coin", "Trading Pair", "Action (English)", "Balance before action",
        "Surplus/deduction (after fee)", "Surplus/deduction (before fee)", "Fee",
        "Timestamp UTC+8 (Order)",
    },
}


_SPOT_MONEY = (
    "quantity", "amount (usdt)", "fee (coin quantity)", "fee (usdt)",
    *(f"{name} ({unit})" for name in (
        "balance before action", "balance after action", "amount before freeze", "amount after freeze",
        "pre-lock amount", "amount locked",
    ) for unit in ("coin quantity", "usdt")),
)
_SPOT_HEADER = frozenset({"uid", "order no.", "type", "action", "coin", "creation timestamp (+8 utc)", *_SPOT_MONEY})
_FUTURES_HEADER = frozenset(name.lower() for name in _LEDGER_COLUMNS["Futures Financial Record.csv"])
_SPOT_TRANSFERS = {
    "recharge": ("deposit", 1),
    "new_fiat_recharge_user_in": ("deposit", 1),
    "strategy_transfer_in": ("fund transfer", 1),
    "strategy_transfer_out": ("fund transfer", -1),
    "transfer_in": ("fund transfer", 1),
    "transfer_out": ("fund transfer", -1),
}


def is_support_spot(row: Mapping[str, object]) -> bool:
    # Die Beträge nach der Aktion sind hier Bewegungen, keine laufenden Endsalden.
    return "amount after freeze (coin quantity)" in row or "amount locked (coin quantity)" in row


_EXECUTION_HEADER = frozenset({
    "id", "uid", "trading pair", "coin", "action", "type", "executed price", "quantity",
    "transacted amount", "fee deducted in", "fee", "fee (in usdt)",
    "timestamp utc+8 (created)", "timestamp utc+8 (updated)",
})


def is_support_execution(row: Mapping[str, object]) -> bool:
    # Auch ein beschädigter Supportbeleg darf nicht in den allgemeinen Trade-Import fallen.
    markers = {"transacted amount", "executed price", "fee (in usdt)", "timestamp utc+8 (updated)"}
    return len(markers.intersection(row)) >= 3


def is_support_reference(row: Mapping[str, object]) -> bool:
    return "uid" in row and (
        {"order number", "executed price (avg)", "realised pnl"} <= row.keys()
        or {"strategy id", "futures/spot", "strategy identifier"} <= row.keys()
    )


@dataclass(frozen=True)
class SpotExecution:
    reference: str
    spent: str
    amount: Decimal
    received: str
    gross: Decimal
    fee: Decimal
    buy: bool
    created_at: datetime

    def trade_legs(self) -> tuple[str, Decimal, str, Decimal]:
        """Das ausgewiesene Handelspaar bestimmt die Kurswährung, unabhängig von der Richtung."""
        if self.buy:
            return self.received, self.gross, self.spent, self.amount
        return self.spent, self.amount.copy_negate(), self.received, self.gross


def _stored(value: Decimal) -> Decimal:
    # Deterministisch vor dem Schreiben in DECIMAL(38,18) prüfen.
    with localcontext() as ctx:
        ctx.prec = 80
        if value.adjusted() >= 20 or value != value.quantize(Decimal("1e-18")):
            raise ValueError("Der Bitget-Originalbetrag ist nicht verlustfrei speicherbar.")
    return value


def support_time(text: str) -> datetime:
    """Ein Datum allein reicht für die gemeinsame Ausführungszeit nicht aus."""
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:\+08:?00)?", text):
        raise ValueError("Im Bitget-Finanzbuch fehlt eine eindeutige Uhrzeit mit dem erwarteten Offset.")
    try:
        return datetime.fromisoformat(text).replace(tzinfo=SUPPORT_TIMEZONE).astimezone(timezone.utc)
    except OverflowError:
        raise ValueError("Die Uhrzeit im Bitget-Finanzbuch liegt außerhalb des UTC-Zeitraums.") from None


def spot_execution(row: Mapping[str, object]) -> SpotExecution:
    """Ausführungen sind Vergleichsbelege. Der Geldfluss braucht das zugehörige Finanzbuch."""
    if row.keys() != _EXECUTION_HEADER:
        raise ValueError("Die Spalten des Bitget-Ausführungsbelegs sind unvollständig oder mehrdeutig.")
    _, reference = support_identity(row)
    pair, base = _value(row, "trading pair").upper(), _value(row, "coin").upper()
    quote = pair.removeprefix(base)
    action = _value(row, "action").lower()
    problem = "Bitget-Ausführung stimmt in Paar, Richtung, Mengen, Preis oder Gebührenwährung nicht überein."
    if (
        not reference or not pair.startswith(base) or base == quote
        or not all(re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{0,39}", coin) for coin in (base, quote))
        or action not in {"buy", "sell"} or _value(row, "type").lower() != "spot trade"
    ):
        raise ValueError(problem)
    try:
        created, updated = (
            support_time(_value(row, f"timestamp utc+8 ({field})")) for field in ("created", "updated")
        )
        if updated < created:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("Die Zeitangaben der Bitget-Ausführung sind widersprüchlich.") from None
    qty, notional, fee = (_stored(_number(_value(row, field))) for field in ("quantity", "transacted amount", "fee"))
    price = _number(_value(row, "executed price"))
    display = _number(_value(row, "fee (in usdt)"))
    spent, amount, received, gross = (quote, notional, base, qty) if action == "buy" else (base, qty, quote, notional)
    with localcontext() as ctx:
        ctx.prec = 160
        if (
            qty <= 0 or notional <= 0 or price * qty != notional or not 0 <= fee < gross
            or _value(row, "fee deducted in").upper() != received
            or display < 0 or (display == 0) != (fee == 0) or (received == "USDT" and display != fee)
        ):
            raise ValueError(problem)
    return SpotExecution(reference, spent, amount, received, gross, fee, buy=action == "buy", created_at=created)


def is_support_ledger(row: Mapping[str, object]) -> bool:
    return is_support_spot(row) or is_support_execution(row) or _FUTURES_HEADER <= row.keys()


def _value(row: Mapping[str, object], key: str) -> str:
    return str(row.get(key) or "").strip()


def support_identity(row: Mapping[str, object]) -> tuple[str, str | None]:
    uid = _value(row, "uid")
    if not re.fullmatch(r"[0-9]+", uid):
        raise ValueError("Die Bitget-Kontonummer fehlt oder ist ungültig.")
    if is_support_execution(row):
        fill = _value(row, "id").removeprefix("'")
        if not re.fullmatch(r"[0-9]+", fill):
            raise ValueError("Die Ausführungsnummer im Bitget-Beleg fehlt oder ist ungültig.")
        return uid, fill
    if not is_support_spot(row):
        return uid, None
    ref = _value(row, "order no.").removeprefix("'")
    if not re.fullmatch(r"[0-9]+", ref):
        raise ValueError("Die Bitget-Buchungsnummer fehlt oder ist ungültig.")
    return uid, ref


def _number(raw: str) -> Decimal:
    if re.fullmatch(r"[+-]?[0-9]{1,38}(?:\.[0-9]{1,38})?(?:[eE][+-]?[0-9]{1,2})?", raw):
        value = Decimal(raw)
        if value.adjusted() < 38 and value.as_tuple().exponent >= -38:
            return value
    raise ValueError("Bitget-Finanzbuch enthält einen fehlenden oder ungültigen Betrag.")


@dataclass(frozen=True)
class SpotPosting:
    reference: str
    coin: str
    quantity: Decimal
    fee: Decimal
    trading: bool
    created_at: datetime


def spot_posting(row: Mapping[str, object]) -> SpotPosting:
    """Prüft die signierten Bewegungen im Bitget-Supportformat in Originaleinheiten."""
    if row.keys() != _SPOT_HEADER:
        raise ValueError("Die Spalten des Bitget-Spot-Finanzbuchs sind unvollständig oder mehrdeutig.")
    _, reference = support_identity(row)
    coin = _value(row, "coin").upper()
    if not reference or not re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{0,39}", coin):
        raise ValueError("Die Buchungswährung im Bitget-Spot-Finanzbuch fehlt oder ist ungültig.")
    created = support_time(_value(row, "creation timestamp (+8 utc)"))
    action, kind = _value(row, "action").lower(), _value(row, "type").lower()
    values = {key: _number(_value(row, key)) for key in _SPOT_MONEY}
    quantity, fee = _stored(values["quantity"]), _stored(values["fee (coin quantity)"])
    available = values["balance after action (coin quantity)"]
    frozen = values["amount after freeze (coin quantity)"]
    locked = values["amount locked (coin quantity)"]
    problem = "Bitget-Bestand, Buchungsart und Gebühr ergeben keine eindeutige Kontobewegung."
    if locked or fee > 0 or values["fee (usdt)"] > 0 or (fee == 0) != (values["fee (usdt)"] == 0):
        raise ValueError(problem)
    # Der USDT-Gegenwert ist nie ein zusätzliches Handelsbein oder eine zweite Gebühr.
    if coin == "USDT" and (
        quantity != values["amount (usdt)"]
        or any(values[key] != values[key.replace("(coin quantity)", "(usdt)")]
               for key in _SPOT_MONEY if key.endswith("(coin quantity)"))
    ):
        raise ValueError(problem)
    with localcontext() as ctx:
        ctx.prec = 80
        net = quantity + fee
        if kind == "trading" and action == "order_dealt_in":
            # Nur die Saldenanzeige kann auf zehn signifikante Stellen gerundet sein.
            rounded = coin == "USDT" and fee < 0 and 0 < available < quantity and net > 0 and available == net.quantize(
                Decimal(1).scaleb(net.adjusted() - 9), rounding=ROUND_HALF_UP,
            )
            valid = net > 0 and frozen == 0 and (available == net or rounded)
        elif kind == "trading" and action == "order_dealt_frozen_out":
            valid = quantity < 0 and not fee and available == 0 and frozen == quantity
        elif kind == "withdrawal" and action == "withdraw_frozen":
            valid = quantity == fee == 0 and available < 0 and frozen == -available
        elif kind == "withdrawal" and action == "withdraw":
            valid = quantity < 0 and available == 0 and frozen == net and (not fee or coin == "USDT")
        elif action in _SPOT_TRANSFERS:
            expected, direction = _SPOT_TRANSFERS[action]
            valid = kind == expected and quantity * direction > 0 and not fee and not frozen and available == quantity
        else:
            valid = False
    if not valid:
        raise ValueError(problem)
    return SpotPosting(reference, coin, quantity, fee, kind == "trading", created_at=created)


def ledger_digest(path: Path, uid: str) -> str | None:
    """Prüft Titel, Spalten und jede Kontonummer in demselben Datenstrom."""
    required = _LEDGER_COLUMNS.get(path.name)
    if required is None:
        return None
    digest = hashlib.sha256()

    def lines(handle):
        for index, raw in enumerate(handle):
            digest.update(raw)
            yield raw.decode("utf-8-sig" if index == 0 else "utf-8")

    try:
        if path.resolve(strict=True) != path.absolute() or not path.is_file():
            return None
        with path.open("rb") as handle:
            rows = csv.reader(lines(handle), strict=True, skipinitialspace=True)
            title, header = next(rows), [column.strip() for column in next(rows)]
            if not title or title[0].strip() != path.stem or any(cell.strip() for cell in title[1:]):
                return None
            if not required.issubset(header) or len({key.casefold() for key in header}) != len(header):
                return None
            validate_booking_columns(header)
            index = header.index("UID")
            checked = [header.index(key) for key in required]
            references = set()
            found = False
            for row in rows:
                if not any(value.strip() for value in row):
                    continue
                if len(row) != len(header) or row[index].strip() != uid:
                    return None
                if any(not row[i].strip() for i in checked):
                    return None
                normalized = {key.lower(): cell for key, cell in zip(header, row)}
                if path.name == "Spot Financial Record.csv":
                    _, reference = support_identity(normalized)
                    if reference is None:
                        reference = _value(normalized, "order no.").removeprefix("'")
                    if not reference.isascii() or not reference.isdigit() or reference in references:
                        return None
                    references.add(reference)
                    if is_support_spot(normalized):
                        spot_posting(normalized)
                    else:
                        support_time(_value(normalized, "creation timestamp (+8 utc)"))
                        for key in ("quantity", "fee (coin quantity)", "balance after action (coin quantity)"):
                            _stored(_number(_value(normalized, key)))
                else:
                    support_time(_value(normalized, "timestamp utc+8 (order)"))
                    for key in ("fee", "surplus/deduction (after fee)", "surplus/deduction (before fee)"):
                        _stored(_number(_value(normalized, key)))
                found = True
    except (OSError, RuntimeError, StopIteration, ValueError, ArithmeticError, csv.Error):
        return None
    return "sha256:" + digest.hexdigest() if found else None
