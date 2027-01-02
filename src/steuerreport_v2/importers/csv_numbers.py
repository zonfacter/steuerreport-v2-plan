"""Gemeinsame Mengenprüfung für Dateivorschau, Rohimport und Normalisierung."""
from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from functools import lru_cache
import re

from steuerreport_v2.importers.source_profiles import normalize_column_name, profile_for_source


class CsvNumberError(ValueError):
    """Lesbarer Zeilenfehler ohne Wiedergabe des privaten Buchungsinhalts."""

    def __init__(self, public_message: str) -> None:
        super().__init__(public_message)
        self.public_message = public_message


PIONEX_EXECUTION_COLUMNS = (
    "executed qty", "executed quantity", "executed amount", "filled amount",
    "filled quantity", "filled size",
)


def helium_number_text(value: str | None) -> str | None:
    # Alte Fairspot-Exporte enthalten z. B. 8,7e.7 für 8.7e-7.
    return re.sub(r"([eE])\.(\d+)$", r"\1-\2", value.strip()) if value else value


def csv_decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", ".")
    if "_" in text:
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def split_amount_asset(value: str | None) -> tuple[str | None, str | None]:
    if value is None:
        return None, None
    parts = value.split()
    # Eine zweite Zahl hinter einem Leerzeichen ist kein Assetkürzel.
    if (
        len(parts) == 2 and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,39}", parts[1])
        and any(c.isalpha() for c in parts[1]) and csv_decimal(parts[0]) is not None
    ):
        return parts[0], parts[1].upper()
    return value, None


def coinbase_numeric_text(value: str | None) -> str | None:
    """Nur Coinbase weist Geldbeträge in diesen Spalten mit Währungszeichen aus."""
    if value is None:
        return None
    text = value.strip()
    # Zeichen nur am Rand entfernen. Freitext wie „12abc34“ ist kein Betrag.
    sign = text[:1] if text.startswith(("-", "+")) else ""
    text = text[len(sign):]
    for symbol in ("€", "$", "£", "¥", "EUR", "USD", "GBP", "CHF"):
        if text.startswith(symbol):
            text = text.removeprefix(symbol).strip()
            break
        if text.endswith(symbol):
            text = text.removesuffix(symbol).strip()
            break
    text = sign + text
    if re.fullmatch(r"[+-]?[0-9]{1,3}(?:,[0-9]{3})+\.[0-9]+", text):
        return text.replace(",", "")
    if re.fullmatch(r"[+-]?[0-9]{1,3}(?:\.[0-9]{3})+,[0-9]+", text):
        return text.replace(".", "").replace(",", ".")
    return text


def binance_fiat_fee(row: Mapping[str, object], value: str) -> str | None:
    """Die separat angezeigte Fiat-Gebühr ist Teil der belegten Brutto-/Nettobeträge."""
    data = {normalize_column_name(str(key)): str(v or "") for key, v in row.items()}
    if not {"time", "method", "status", "transaction id", "receive amount"} <= data.keys():
        return None
    gross = [key for key in ("spend amount", "deposit amount", "withdraw amount") if key in data]
    if len(gross) != 1:
        return None
    amount, currency = split_amount_asset(data[gross[0]])
    fee, fee_currency = split_amount_asset(value)
    if currency != fee_currency or not currency or not re.fullmatch("[A-Z]{3}", currency):
        return None
    if csv_decimal(amount) is None:
        return None
    return fee


@lru_cache(maxsize=32)
def number_columns(source: str) -> dict[str, str]:
    profile = profile_for_source(source)
    columns = {
        normalize_column_name(alias): label
        for label, aliases in (
            ("Gegenmenge", profile.quote_quantity_columns),
            ("Menge", profile.quantity_columns),
            ("Gebühr", profile.fee_quantity_columns),
        )
        for alias in aliases
    }
    if source == "helium":
        columns["hnt fee"] = "Gebühr"
    if source == "pionex":
        columns.update(dict.fromkeys(PIONEX_EXECUTION_COLUMNS, "Menge"))
        columns["swap value"] = "Gegenmenge"
    return columns


def csv_number_errors(source: str, row: Mapping[str, object], row_number: int) -> list[str]:
    """Datenzeilen zählen ab 1. Leere Felder und eine echte Null bleiben unterscheidbar."""
    source = profile_for_source(source).source
    if source == "mexc" or source.endswith("_api"):
        return []  # Eigene native Belegparser.
    columns = number_columns(source)
    errors = []
    for key, raw in row.items():
        column = normalize_column_name(str(key))
        label = columns.get(column)
        if not label or raw is None or raw == "":
            continue
        value = str(raw)
        if source == "helium":
            value = helium_number_text(value)
        if source == "binance" and column == "fee" and len(value.split()) > 1:
            value = binance_fiat_fee(row, value)
            if value is None:
                errors.append(
                    f"Zeile {row_number} enthält keine eindeutige Binance-Gebühr. "
                    "Betrag und Währung mit der Fiat-Buchung abgleichen."
                )
                continue
        elif source == "coinbase" and label != "Menge":
            value = coinbase_numeric_text(value)
        elif label != "Gebühr":
            value, _ = split_amount_asset(value)
        if csv_decimal(value) is None:
            errors.append(
                f"Zeile {row_number} enthält einen ungültigen Wert für {label}. "
                "Punkt oder Komma als Dezimalzeichen verwenden und Tausendertrennzeichen entfernen."
            )
    return errors
