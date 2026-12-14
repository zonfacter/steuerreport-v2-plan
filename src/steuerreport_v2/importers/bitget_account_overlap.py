"""Conservative overlap checks for Bitget's explicitly bound file imports."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime

from duckdb import DuckDBPyConnection

from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.import_context import bitget_scoped_account, timezone_from_name
from steuerreport_v2.importers.bitget_products import bitget_margin_financial_row, bitget_prior_product_movements
from steuerreport_v2.importers.bitget_support import is_support_execution, is_support_ledger, support_identity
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
        if not (scope == "cross_margin" and bitget_margin_financial_row(normalized_bitget_row(row))) and not any(
            value and value.strip() and normalize_column_name(key) in _REFERENCE_COLUMNS
            for key, value in row.items()
        ):
            continue
        payload = json.dumps(row, ensure_ascii=False, sort_keys=True)
        if payload in evidence:
            return "Dieselbe Bitget-Buchungszeile steht mehrfach in der Datei. Originalexport pruefen."
        evidence.add(payload)

    with store.connect() as con:
        if reason := _support_overlap(con, rows, connection_id):
            return reason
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
                    return ("Eine identische Bitget-Buchungszeile ist fuer dieses Konto bereits gespeichert "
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
        stored = bitget_prior_product_movements(con, connection_id, scope)

    if not stored:
        return None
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
                    "API-Historie oder Archivbelege und die Kontenzuordnung vor einer Übernahme prüfen.")
    return None


def _support_overlap(
    con: DuckDBPyConnection, rows: Sequence[Mapping[str, str | None]], connection_id: str | None,
) -> str | None:
    uid = None
    references: set[tuple[bool, str]] = set()
    for raw in rows:
        row = normalized_bitget_row(raw)
        if not is_support_ledger(row):
            continue
        try:
            current, ref = support_identity(row)
        except ValueError as exc:
            return str(exc)
        if uid is not None and current != uid:
            return "Das Bitget-Finanzbuch enthält mehrere Kontonummern. Konten getrennt importieren."
        uid = current
        if ref:
            key = is_support_execution(row), ref
            if key in references:
                return "Die Bitget-Buchungsnummer steht mehrfach im Finanzbuch. Originalexport prüfen."
            references.add(key)
    if uid is None:
        return None
    # Die UID gehört zum Börsenkonto. Ein neuer Dateiname oder Zugang darf
    # eine bestehende Kontozuordnung desselben Finanzbuchs nicht umgehen.
    existing = con.execute(
        """select b.connection_id, r.payload_json
           from raw_import_batches b join raw_objects r using (batch_id)
           where b.source='bitget' and contains(lower(r.payload_json), '"uid"')"""
    ).fetchall()
    for prior, payload in existing:
        row = normalized_bitget_row(json.loads(payload))
        if not is_support_ledger(row):
            continue
        try:
            previous_uid, ref = support_identity(row)
        except ValueError:
            continue  # Unvollständige Altbelege begründen keine Kontobindung.
        if prior is not None and (str(prior) == str(connection_id)) != (uid == previous_uid):
            return "Die Bitget-Kontonummer widerspricht der bisherigen Zuordnung des Finanzbuchs."
        if uid == previous_uid and ref and (is_support_execution(row), ref) in references:
            return "Diese Bitget-Buchungsnummer ist für das Börsenkonto bereits gespeichert."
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
