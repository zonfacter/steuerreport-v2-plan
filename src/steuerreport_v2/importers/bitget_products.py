"""Product checks backed by Bitget browser export formats."""

from collections.abc import Mapping
from datetime import date

from duckdb import DuckDBPyConnection

from steuerreport_v2.domain.import_context import BITGET_PRODUCT_SCOPES


_MARGIN_FINANCIAL_COLUMNS = frozenset({"time", "pair", "coin", "type", "amount", "fee", "balance"})


def bitget_margin_financial_row(row: Mapping[str, object]) -> bool:
    # Cross and Isolated Margin share this format. A blank heading after the
    # exported columns does not change the required account assignment.
    return row.keys() - {""} == _MARGIN_FINANCIAL_COLUMNS


def bitget_prior_product_movements(
    con: DuckDBPyConnection, connection_id: str | None, product_scope: str,
) -> set[tuple[date, str]]:
    """Booked API and archive proof that an overlapping file must not book again."""
    history = con.execute(
        """select e.event_time, e.asset, e.quote_asset
           from raw_import_batches b join raw_objects r using (batch_id)
           join canonical_events e using (raw_object_id)
           where b.source='bitget' and (b.connection_id=? or b.connection_id is null)
             and e.quantity<>0
             and (
                (?='spot' and coalesce(json_extract_string(r.payload_json, '$.history_scope_identity'), '')<>'')
                or (
                   coalesce(json_extract_string(b.import_context_json, '$.archived_receipt_migration'), '')<>''
                   and json_extract_string(b.import_context_json, '$.product_scope')=?
                   and coalesce(json_extract_string(r.payload_json, '$.receipt_provenance_json'), '')<>''
                )
             )""",
        [connection_id, product_scope, product_scope],
    ).fetchall()
    return {(stamp.date(), asset.upper()) for stamp, base, quote in history for asset in (base, quote) if asset}


def bitget_filename_scope_error(filename: str, context: Mapping[str, str]) -> str | None:
    scope = context.get("product_scope")
    if scope not in BITGET_PRODUCT_SCOPES:
        return None
    name = filename.replace("\\", "/").rsplit("/", 1)[-1].strip().lower()
    if name.startswith((
        "exported coin-m futures ", "export coin-m futures ", "exported usdc-m futures ", "export usdc-m futures ",
    )):
        return "Coin-M- und USDC-M-Futures-Exporte werden vom Bitget-Dateiimport derzeit nicht unterstuetzt."
    for prefix, expected in (
        ("export spot ", "spot"), ("export cross margin ", "cross_margin"),
        ("export isolated margin ", "isolated_margin"), ("exported usdt-m futures ", "usdt_futures"),
    ):
        if name.startswith(prefix) and scope != expected:
            return "Die im Bitget-Originaldateinamen angegebene Produktart widerspricht dem ausgewaehlten Konto."
    return None
