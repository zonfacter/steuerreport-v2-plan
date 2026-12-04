"""Conservative overlap checks for Bitget's explicitly bound file imports."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime

from duckdb import DuckDBPyConnection

from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.import_context import bitget_scoped_account, timezone_from_name
from steuerreport_v2.importers.bitget_trade_evidence import (
    bitget_financial_keys,
    is_bitget_order_detail,
    is_bitget_order_history,
    normalized_bitget_row,
)
from steuerreport_v2.importers.raw_normalizer import RawNormalizer
from steuerreport_v2.importers.source_profiles import normalize_column_name, profile_for_source


_REFERENCE_COLUMNS = frozenset({
    "id", "order", "order id", "order no.", "order number", "fill id", "trade id",
    "transaction id", "transaction hash(txid)", "txid", "tx id",
})


def bitget_overlap_reason(
    store: DuckDbStore,
    rows: Sequence[Mapping[str, str | None]],
    connection_id: str | None,
    context: dict[str, str],
) -> str | None:
    account = bitget_scoped_account(connection_id, context)
    if account is None:
        return None
    scope = context["product_scope"]
    rows = [row for row in rows if not _is_order_evidence(normalized_bitget_row(row), scope)]
    if not rows:
        return None

    evidence: set[str] = set()
    for row in rows:
        if not any(
            value and value.strip() and normalize_column_name(key) in _REFERENCE_COLUMNS
            for key, value in row.items()
        ):
            continue
        payload = json.dumps(row, ensure_ascii=False, sort_keys=True)
        if payload in evidence:
            return "Dieselbe referenzierte Bitget-Buchungszeile steht mehrfach in der Datei. Originalexport pruefen."
        evidence.add(payload)

    with store.connect() as con:
        if evidence:
            existing = con.execute(
                """select distinct b.connection_id, b.import_context_json
                   from raw_import_batches b join raw_objects r using (batch_id)
                   where b.source='bitget' and (b.connection_id=? or b.connection_id is null)
                     and r.payload_json in (select unnest(?))""",
                [connection_id, list(evidence)],
            ).fetchall()
            for prior_connection, prior_context in existing:
                prior_account = bitget_scoped_account(
                    prior_connection, store._decode_import_context(prior_context),
                )
                if prior_account is None or prior_account == account:
                    return ("Eine referenzierte Bitget-Buchungszeile ist fuer dieses Konto bereits gespeichert "
                            "oder wurde frueher ohne eindeutigen Kontoscope importiert. Ueberlappung zuerst pruefen.")
        financial_keys = bitget_financial_keys(rows)
        if financial_keys and _has_financial_overlap(con, connection_id, account, financial_keys):
            return ("Eine Bitget-Ausfuehrung dieser Order ist fuer dieses Konto bereits gespeichert "
                    "oder laesst sich nicht eindeutig von vorhandenen Teilausfuehrungen trennen.")
        if scope not in {"spot", "cross_margin"}:
            return None
        # Historische Archivbelege haben keinen nachgewiesenen Bezug zu einem
        # heute hinterlegten Zugang. Im selben Produkt muss eine mögliche
        # Überschneidung deshalb vor dem Import geprüft werden.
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
            [connection_id, scope, scope],
        ).fetchall()

    if not history:
        return None
    stored = {(stamp.date(), asset.upper()) for stamp, base, quote in history for asset in (base, quote) if asset}
    normalizer = RawNormalizer(store)
    profile = profile_for_source("bitget")
    timezone = timezone_from_name(context["export_timezone"])
    for row in rows:
        normalized = {normalize_column_name(key): value for key, value in row.items()}
        asset = normalizer._first_value(normalized, list(profile.asset_columns))
        quote = normalizer._first_value(normalized, list(profile.quote_asset_columns))
        stamp = normalizer._first_value(normalized, list(profile.time_columns))
        if not stamp or not (asset or quote):
            continue
        try:
            event_time: datetime = normalizer._parse_event_datetime_for_row(
                stamp, profile, normalized, default_timezone=timezone,
            )
        except (ValueError, OverflowError, TypeError):
            continue  # The shared row validator reports malformed time values.
        if any((event_time.date(), coin.strip().upper()) in stored for coin in (asset, quote) if coin):
            return ("Für diesen Bitget-Produktbereich liegen bereits Buchungen zum selben Tag und Asset vor. "
                    "Vorhandene API- oder Archivbelege und die Kontenzuordnung vor einer Übernahme prüfen.")
    return None


def _is_order_evidence(row: Mapping[str, object], scope: str) -> bool:
    return (
        scope == "spot" and is_bitget_order_detail(row)
        or scope in {"spot", "cross_margin", "isolated_margin"} and is_bitget_order_history(row)
    )


def _has_financial_overlap(
    con: DuckDBPyConnection,
    connection_id: str | None,
    account: str,
    incoming_keys: dict[str, set[str | None]],
) -> bool:
    rows = con.execute(
        """select b.connection_id, b.import_context_json, r.payload_json
           from raw_import_batches b join raw_objects r using (batch_id)
           where b.source='bitget' and (b.connection_id=? or b.connection_id is null)
             and (contains(lower(r.payload_json), 'order_dealt')
                  or lower(coalesce(json_extract_string(r.payload_json, '$.Type'),
                                    json_extract_string(r.payload_json, '$.type'))) in ('buy','sell'))""",
        [connection_id],
    ).fetchall()
    candidates = []
    for prior_connection, prior_context, payload in rows:
        prior_account = bitget_scoped_account(
            prior_connection, DuckDbStore._decode_import_context(prior_context),
        )
        if prior_account is None or prior_account == account:
            candidates.append(json.loads(payload))
    for order, prior_fills in bitget_financial_keys(candidates).items():
        incoming_fills = incoming_keys.get(order)
        if incoming_fills and (None in prior_fills or None in incoming_fills or prior_fills & incoming_fills):
            return True
    return False
