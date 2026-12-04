"""Product checks backed by Bitget browser export formats."""

from collections.abc import Mapping

from steuerreport_v2.domain.import_context import BITGET_PRODUCT_SCOPES


_MARGIN_FINANCIAL_COLUMNS = frozenset({"time", "pair", "coin", "type", "amount", "fee", "balance"})


def bitget_margin_financial_row(row: Mapping[str, object]) -> bool:
    # Financial records for Cross and Isolated Margin use the same columns.
    return row.keys() == _MARGIN_FINANCIAL_COLUMNS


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
