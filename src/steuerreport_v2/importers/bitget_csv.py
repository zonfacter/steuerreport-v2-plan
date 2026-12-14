from __future__ import annotations

import csv
from collections import Counter
from collections.abc import Iterable
from io import StringIO

from steuerreport_v2.importers.source_profiles import normalize_column_name, profile_for_source


_PROFILE = profile_for_source("bitget")
_BOOKING_COLUMNS = frozenset(map(normalize_column_name, (
    *_PROFILE.time_columns, *_PROFILE.asset_columns, *_PROFILE.quantity_columns, *_PROFILE.type_columns,
    *_PROFILE.pair_columns, *_PROFILE.quote_asset_columns, *_PROFILE.quote_quantity_columns,
    *_PROFILE.fee_asset_columns, *_PROFILE.fee_quantity_columns, *_PROFILE.tx_id_columns,
    *_PROFILE.account_columns, *_PROFILE.source_ref_columns,
    # Zusaetzliche Felder nativer Finanz- und Orderbelege.
    "pair", "symbol", "futures", "margin mode", "balance", "available", "wallet balance",
    "order", "order id", "orderid", "trade id", "tradeid", "fill id", "fillid", "execution id", "exec id", "execid",
    "base asset", "base coin", "quote coin", "direction", "side", "price", "total", "trading volume",
    "fee coin", "fee currency", "uid", "order no.", "amount (usdt)", "fee (usdt)",
    "executed price", "transacted amount", "fee (in usdt)", "timestamp utc+8 (updated)",
    *(f"{name} ({unit})" for name in (
        "balance before action", "balance after action", "amount before freeze", "amount after freeze",
        "pre-lock amount", "amount locked",
    ) for unit in ("coin quantity", "usdt")),
)))


class BitgetCsvStructureError(ValueError):
    """Raised when a Bitget CSV cannot be mapped to unambiguous rows."""


def validate_booking_columns(columns: Iterable[str]) -> None:
    counts = Counter(map(normalize_column_name, columns))
    duplicate_columns = sorted(column for column in _BOOKING_COLUMNS if counts[column] > 1)
    if duplicate_columns:
        raise BitgetCsvStructureError(
            "Mehrdeutige Bitget-Buchungsspalte in der Kopfzeile: " + ", ".join(duplicate_columns) + "."
        )


def validate_extra_values(values: list[str | None], row_number: int) -> None:
    if any(value is not None and str(value).strip() for value in values):
        raise BitgetCsvStructureError(
            f"Bitget CSV-Zeile {row_number} enthaelt nichtleere "
            "Felder hinter der Kopfzeile."
        )


def validate_missing_columns(columns: Iterable[str | None], row_number: int) -> None:
    if any(column and column.strip() for column in columns):
        raise BitgetCsvStructureError(f"In Bitget CSV-Zeile {row_number} fehlen Werte für benannte Spalten.")


class BitgetCsvDictReader(csv.DictReader):
    def __next__(self) -> dict[str | None, str | list[str] | None]:
        row = super().__next__()
        extra_values = row.pop(None, None)
        if extra_values is not None:
            values = extra_values if isinstance(extra_values, list) else [extra_values]
            validate_extra_values(values, self.reader.line_num)
        validate_missing_columns((column for column, value in row.items() if value is None), self.reader.line_num)
        return row


def dict_reader(content: str, dialect: csv.Dialect) -> BitgetCsvDictReader:
    reader = BitgetCsvDictReader(
        StringIO(content.removeprefix("\ufeff")),
        dialect=dialect,
        skipinitialspace=True,
    )
    header = reader.fieldnames or []
    if header and header[0].strip() in {"Spot Financial Record", "Spot Trading History", "Futures Financial Record"}:
        if any(value.strip() for value in header[1:]):
            raise BitgetCsvStructureError("Mehrdeutige Titelzeile im Bitget-Finanzexport.")
        reader.fieldnames = next(reader.reader, [])
    validate_booking_columns(reader.fieldnames or [])
    return reader
