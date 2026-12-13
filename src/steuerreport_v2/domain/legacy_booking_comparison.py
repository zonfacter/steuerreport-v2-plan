"""Reproduzierbarer, schreibfreier Buchungsabgleich zweier isolierter V2-Datenbanken."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from decimal import Context, Decimal, DecimalException, ROUND_HALF_EVEN, localcontext
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

import duckdb
from pydantic import TypeAdapter

from steuerreport_v2.contracts.tax_valuation import TaxValuationEntry
from steuerreport_v2.db.offline_snapshot import OfflineDatabaseCloneError, offline_database_stamp
from steuerreport_v2.domain.tax_time import as_utc, reporting_tax_year
from steuerreport_v2.paths import PROJECT_ROOT


_EVENT_FIELDS = (
    "source", "source_ref", "event_time", "event_type", "asset", "quantity",
    "quote_asset", "quote_quantity", "fee_asset", "fee_quantity", "tx_id", "wallet", "account",
)
_TAX_FIELDS = ("quantity", "acquisition_cost_eur", "disposal_proceeds_eur", "gain_loss_eur")
_LOT_FIELDS = ("quantity_total", "quantity_remaining", "cost_basis_eur_total")
_SHA = re.compile(r"[0-9a-f]{64}")
_VALUATION_ENTRIES = TypeAdapter(list[TaxValuationEntry])


class BookingComparisonError(ValueError):
    """Unklare oder unzureichend gebundene Eingabe."""


@dataclass(frozen=True)
class Booking:
    values: dict
    copied_raw_key: tuple | None
    original_key: tuple | None
    v1_copy_key: tuple | None = None


@dataclass(frozen=True)
class BookingSnapshot:
    sha256: str
    events: dict[str, Booking]
    lots: list[dict]
    tax_lines: list[dict]
    run: dict | None
    unmatched_disposals: int | None
    valuation_evidence_rows: int | None
    backend: str = "duckdb_v2"
    lots_available: bool = True
    trade_fees: dict[str, dict] | None = None


def _encoded(value):
    if isinstance(value, Decimal):
        if value == 0:
            return "0"
        fixed = format(value, "f")
        return fixed.rstrip("0").rstrip(".") if "." in fixed else fixed
    if isinstance(value, datetime):
        return as_utc(value).isoformat()
    raise TypeError("comparison_value_unsupported")


def _json(value):
    return json.dumps(value, default=_encoded, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def _hash_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _rows(con, query, required, params=()):
    cursor = con.execute(query, params)
    names = [col[0] for col in cursor.description]
    if not set(required).issubset(names):
        raise BookingComparisonError("comparison_schema_unsupported")
    while batch := cursor.fetchmany(1024):
        yield from (dict(zip(names, row, strict=True)) for row in batch)


def _unique_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate_payload_key")
    return result


def _raw_object(raw):
    try:
        value = json.loads(raw, parse_float=Decimal, object_pairs_hook=_unique_pairs)
    except (ValueError, TypeError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _v1_copy_key(event_id, row_index, payload):
    original = payload.get("raw_row")
    if (isinstance(event_id, str) and event_id and type(row_index) is int and row_index >= 0
            and payload.get("source") == "solana_rpc" and isinstance(original, dict) and original):
        try:
            return (event_id, row_index, hashlib.sha256(_json(original).encode()).hexdigest())
        except ValueError:
            return None
    return None


def _original_file_identity(file_hash):
    if not isinstance(file_hash, str):
        return None
    digest, separator, sheet = file_hash.partition("#sheet=")
    digest = digest.removeprefix("sha256:")
    if not _SHA.fullmatch(digest) or (separator and not sheet):
        return None
    return digest + separator + sheet


def _read_events(con):
    query = """select e.*, r.batch_id as original_batch_id, r.row_number as original_row_number,
        r.payload_json as original_payload_json, b.source as original_source, b.file_hash as original_file_sha
        from canonical_events e
        left join raw_objects r on r.raw_object_id=e.raw_object_id
        left join raw_import_batches b on b.batch_id=r.batch_id"""
    events = {}
    for row in _rows(con, query, ("event_id", "raw_object_id", *_EVENT_FIELDS)):
        payload = row["original_payload_json"]
        row_number = row["original_row_number"]
        source = row["original_source"]
        raw_key = original_key = v1_key = None
        if isinstance(payload, str) and payload and source and type(row_number) is int and row_number >= 0:
            payload_sha = hashlib.sha256(payload.encode()).hexdigest()
            raw_key = (row["raw_object_id"], row["original_batch_id"], source, row_number, payload_sha)
            file_sha = row["original_file_sha"]
            file_identity = _original_file_identity(file_sha)
            if file_identity and row["source"] == source and row["source_ref"] and row["account"]:
                original_key = (source, row["account"], file_identity, row_number, payload_sha, row["source_ref"])
            if source == row["source"] == "solana_rpc" and isinstance(file_sha, str) and file_sha.startswith("v1-sqlite:"):
                copied = _raw_object(payload)
                v1_key = _v1_copy_key(copied.get("v1_unique_event_id"), copied.get("v1_row_index"), copied)
        events[row["event_id"]] = Booking({name: row[name] for name in _EVENT_FIELDS}, raw_key, original_key, v1_key)
    return events


def _reported_run(con):
    rows = list(_rows(con, "select * from tax_run_summaries", ("run_id", "tax_lines_count")))
    if len(rows) > 1:
        raise BookingComparisonError("tax_run_unbound")
    if not rows:
        return None
    return {key: rows[0].get(key) for key in ("run_id", "tax_lines_count", "fifo_method", "swap_valuation_method")}


def _count_optional(con, tables, name, *, run_id=None):
    if name not in tables:
        return None
    if run_id is None:
        return con.execute(f"select count(*) from {name}").fetchone()[0]
    return con.execute(f"select count(*) from {name} where run_id=?", [run_id]).fetchone()[0]


def _valuation_evidence_columns(con):
    return {row[0] for row in con.execute("""
        select column_name from information_schema.columns
        where table_schema='main' and table_name='tax_event_valuation_evidence'
    """).fetchall()}


def _stored_fee_amount_matches(entry):
    # Check the stored value without replacing it. The calculator multiplies
    # the recorded quantity by the unit price in the Python Decimal context.
    try:
        with localcontext(Context(prec=100, rounding=ROUND_HALF_EVEN)):
            product = entry.quantity * entry.unit_price_eur
        with localcontext(Context(prec=28, rounding=ROUND_HALF_EVEN)):
            return entry.amount_eur in (product, +product)
    except DecimalException:
        return False


def _trade_fee_position(event_id, event, entries_json, *, evidence_available):
    asset = event["fee_asset"]
    quantity = event["fee_quantity"]
    event_time = as_utc(event["event_time"])
    position = {"event_id": event_id, "event_time": event_time, "year": reporting_tax_year(event_time),
                "asset": asset.upper() if asset else None, "quantity": quantity, "amount_eur": None, "valuation": None}
    if not asset or not isinstance(quantity, Decimal) or not quantity.is_finite() or not quantity:
        return {**position, "status": "fee_input_incomplete"}
    if entries_json is None:
        status = "fee_valuation_not_recorded" if evidence_available else "fee_valuation_unavailable"
        return {**position, "status": status}
    try:
        raw = json.loads(entries_json, parse_float=Decimal, object_pairs_hook=_unique_pairs)
        entries = _VALUATION_ENTRIES.validate_python(raw)
    except (TypeError, ValueError, RecursionError):
        return {**position, "status": "fee_valuation_conflicting"}
    unique_entries = {entry.model_dump_json(): entry for entry in entries
                      if entry.role == "fee" and entry.source_event_id == event_id}
    if not unique_entries:
        return {**position, "status": "fee_valuation_not_recorded"}
    if len(unique_entries) != 1:
        return {**position, "status": "fee_valuation_conflicting"}
    entry, = unique_entries.values()
    if (entry.asset != position["asset"] or entry.quantity != abs(quantity)
            or as_utc(entry.valuation_at) != event_time):
        return {**position, "status": "fee_valuation_conflicting"}
    position["valuation"] = {
        "method": entry.method, "allocation": entry.allocation, "unit_price_eur": entry.unit_price_eur,
        "price_id": entry.price_id, "price_source": entry.price_source, "price_reference_at": entry.price_reference_at,
        "source_sha256": entry.source_sha256, "fx_source": entry.fx_source,
        "fx_date": entry.fx_date.isoformat() if entry.fx_date else None,
    }
    if entry.amount_eur is None and entry.method in {"quantity_only", "missing_price"}:
        return {**position, "status": entry.method}
    has_amount = entry.amount_eur is not None and entry.amount_eur > 0
    eur_identity = (entry.method in {"booked_eur", "eur_identity"} and entry.asset == "EUR"
                    and entry.amount_eur == abs(quantity) and entry.unit_price_eur == 1)
    stored_price = (entry.method == "historical_price" and entry.asset != "EUR" and entry.price_id and entry.price_source
                    and entry.unit_price_eur is not None and entry.unit_price_eur > 0
                    and entry.price_reference_at is not None and as_utc(entry.price_reference_at) <= event_time
                    and _stored_fee_amount_matches(entry))
    if has_amount and (eur_identity or stored_price):
        return {**position, "status": "recorded_eur", "amount_eur": entry.amount_eur}
    return {**position, "status": "fee_valuation_conflicting"}


def _read_trade_fees(con, evidence_columns, run, events):
    candidates = {event_id: booking.values for event_id, booking in events.items()
                  if booking.values["event_type"] == "trade" and (
                      booking.values["fee_quantity"] not in (None, 0)
                      or (booking.values["fee_asset"] and booking.values["fee_quantity"] is None)
                  )}
    evidence_available = run is not None and {"run_id", "event_id", "entries_json"} <= evidence_columns
    evidence = {}
    if candidates and evidence_available:
        query = """select v.event_id, v.entries_json from tax_event_valuation_evidence v
            join canonical_events e on e.event_id = v.event_id
            where v.run_id = ? and e.event_type = 'trade' and (e.fee_asset is not null or e.fee_quantity != 0)"""
        evidence = {row["event_id"]: row["entries_json"]
                    for row in _rows(con, query, ("event_id", "entries_json"), [run["run_id"]])}
    return {event_id: _trade_fee_position(event_id, event, evidence.get(event_id), evidence_available=evidence_available)
            for event_id, event in candidates.items()}


def _lot_origin(lot, lot_index, events):
    origin_id = lot.get("origin_lot_id")
    if not origin_id:
        return None, False
    origin = lot_index.get(origin_id)
    if origin is None or origin.get("origin_lot_id") or origin["source_event_id"] not in events:
        return None, True
    return origin["source_event_id"], False


def _bind_tax_line_basis(line, lot, events):
    stored_source = line.get("acquisition_source_event_id")
    stored_date = line.get("acquired_at")
    issues = []
    conflicts = {}
    if lot is None:
        issues.append("lot_reference_missing")
        source, acquired = stored_source, stored_date
    else:
        source, acquired = lot["source_event_id"], lot["acquired_at"]
        for issue, stored, linked in (
            ("acquisition_event_mismatch", stored_source, source),
            ("acquisition_date_mismatch", stored_date, acquired),
            ("lot_asset_mismatch", line["asset"], lot["asset"]),
            ("lot_pool_mismatch", line.get("pool_id"), lot.get("pool_id")),
            ("origin_lot_mismatch", line.get("origin_lot_id"), lot.get("origin_lot_id")),
        ):
            if stored not in (None, "") and stored != linked:
                conflicts[issue] = {"stored": stored, "linked": linked}
        if lot["origin_reference_missing"]:
            issues.append("origin_lot_reference_missing")
    if source not in events:
        issues.append("acquisition_event_missing")
    if not isinstance(acquired, datetime):
        issues.append("acquisition_date_missing")
    line.update(
        acquisition_source_event_id=source, acquired_at=acquired,
        basis_reference_missing=bool(issues), basis_conflicts=conflicts,
        basis_evidence_issues=[*issues, *conflicts],
        origin_source_event_id=lot and lot["origin_source_event_id"],
        linked_lot=lot and {field: lot.get(field) for field in ("pool_id", "quantity_total", "cost_basis_eur_total")},
    )


def _read_snapshot(path, year):
    path = path.expanduser().absolute()
    stamp = offline_database_stamp(path)
    before = _hash_file(path)
    with duckdb.connect(str(path), read_only=True, config={"enable_external_access": False}) as con:
        con.execute("begin transaction read only")
        tables = {row[0] for row in con.execute("""
            select table_name from information_schema.tables
            where table_schema='main' and table_type='BASE TABLE'
        """).fetchall()}
        if not {"canonical_events", "raw_objects", "raw_import_batches", "tax_run_summaries", "tax_lots", "tax_lines"} <= tables:
            raise BookingComparisonError("comparison_schema_unsupported")
        events = _read_events(con)
        run = _reported_run(con)
        lots = list(_rows(con, "select * from tax_lots", ("lot_id", "source_event_id", "asset", "acquired_at", *_LOT_FIELDS)))
        lot_index = {lot["lot_id"]: lot for lot in lots}
        for lot in lots:
            lot["origin_source_event_id"], lot["origin_reference_missing"] = _lot_origin(lot, lot_index, events)
        tax_lines = []
        lines_count = 0
        required_tax_fields = ("source_event_id", "lot_id", "asset", "disposed_at", "holding_days", *_TAX_FIELDS)
        for line in _rows(con, "select * from tax_lines", required_tax_fields):
            lines_count += 1
            if not isinstance(line["disposed_at"], datetime):
                raise BookingComparisonError("tax_disposal_time_unavailable")
            if year is not None and reporting_tax_year(line["disposed_at"]) != year:
                continue
            _bind_tax_line_basis(line, lot_index.get(line["lot_id"]), events)
            tax_lines.append(line)
        if (run is None and (lines_count or lots)) or (run is not None and run["tax_lines_count"] != lines_count):
            raise BookingComparisonError("tax_run_unbound")
        unmatched = _count_optional(con, tables, "tax_unmatched_disposals")
        evidence_columns = _valuation_evidence_columns(con) if "tax_event_valuation_evidence" in tables else set()
        evidence = None
        if run is not None and "run_id" in evidence_columns:
            evidence = _count_optional(con, tables, "tax_event_valuation_evidence", run_id=run["run_id"])
        trade_fees = _read_trade_fees(con, evidence_columns, run, events)
        con.rollback()
    if stamp != offline_database_stamp(path) or before != _hash_file(path):
        raise BookingComparisonError("comparison_source_changed")
    return BookingSnapshot(before, events, lots, tax_lines, run, unmatched, evidence, trade_fees=trade_fees)


def _v1_stamp(path):
    if any(os.path.lexists(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal")):
        raise BookingComparisonError("source_pending_state")
    return offline_database_stamp(path)


def _v1_date(value):
    if isinstance(value, str) and value:
        try:
            return as_utc(datetime.fromisoformat(value))
        except ValueError:
            pass
    return None


def _v1_decimal(value):
    if isinstance(value, (str, Decimal)) or type(value) is int:
        try:
            parsed = Decimal(value)
            if (parsed.is_finite() and len(parsed.as_tuple().digits) <= 60
                    and (parsed == 0 or -35 <= parsed.adjusted() <= 38)):
                return parsed
        except ArithmeticError:
            pass
    return None


def _read_v1_events(con):
    query = """select r.unique_event_id, r.source_file_id, r.row_index, r.payload_json, f.source_name
        from raw_events r left join source_files f on f.source_file_id = r.source_file_id"""
    events = {}
    for row in _rows(con, query, ("unique_event_id", "row_index", "payload_json")):
        raw = row["payload_json"]
        payload = _raw_object(raw)
        values = {name: payload.get(name) for name in _EVENT_FIELDS}
        values["source"] = payload.get("source") or row["source_name"]
        values["event_time"] = _v1_date(payload.get("timestamp_utc"))
        for field in ("quantity", "quote_quantity", "fee_quantity"):
            values[field] = _v1_decimal(values[field])
        reference = (row["source_file_id"], row["row_index"], hashlib.sha256(raw.encode()).hexdigest()) if isinstance(raw, str) else None
        event_id = row["unique_event_id"]
        events[event_id] = Booking(values, reference, None, _v1_copy_key(event_id, row["row_index"], payload))
    return events


def _read_v1_snapshot(path, job_id, year):
    path = path.expanduser().absolute()
    stamp = _v1_stamp(path)
    before = _hash_file(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as con:
        con.execute("pragma query_only=on")
        con.execute("begin transaction")
        job = con.execute("""select job_id, tax_year, ruleset_id, ruleset_version, config_hash, status, result_json
            from processing_queue where job_id=?""", [job_id]).fetchone()
        if job is None or job[5] != "completed" or (year is not None and job[1] != year):
            raise BookingComparisonError("legacy_job_unbound")
        run = dict(zip(("run_id", "tax_year", "ruleset_id", "ruleset_version", "config_hash"), job[:5], strict=True))
        stored_result = _raw_object(job[6])
        if any(stored_result.get(key) != run[key] for key in ("tax_year", "ruleset_id", "ruleset_version")):
            raise BookingComparisonError("legacy_job_unbound")
        events = _read_v1_events(con)
        tax_lines = []
        cursor = con.execute("""select asset, qty, buy_timestamp_utc, sell_timestamp_utc, cost_basis_eur,
            proceeds_eur, gain_loss_eur, source_event_id, lot_source_event_id, tax_status, tax_domain, lot_domain
            from tax_lines where job_id=?""", [job_id])
        run["source_tax_domains"] = {}
        for asset, qty, bought, sold, cost, proceeds, gain, source_id, lot_source_id, tax_status, tax_domain, lot_domain in cursor:
            domain = tax_domain or "unclassified"
            run["source_tax_domains"][domain] = run["source_tax_domains"].get(domain, 0) + 1
            if (tax_domain, lot_domain) != ("private_veraeusserung", "private"):
                continue
            disposed_at, acquired_at = _v1_date(sold), _v1_date(bought)
            if disposed_at is None:
                raise BookingComparisonError("tax_disposal_time_unavailable")
            if reporting_tax_year(disposed_at) != job[1]:
                continue
            tax_lines.append({
                "asset": asset, "quantity": _v1_decimal(qty), "acquired_at": acquired_at, "disposed_at": disposed_at,
                "acquisition_cost_eur": _v1_decimal(cost), "disposal_proceeds_eur": _v1_decimal(proceeds),
                "gain_loss_eur": _v1_decimal(gain), "source_event_id": source_id,
                "acquisition_source_event_id": lot_source_id,
                "basis_reference_missing": lot_source_id not in events or acquired_at is None,
                "v1_classification": {"tax_status": tax_status, "tax_domain": tax_domain, "lot_domain": lot_domain},
            })
        stored_count = stored_result.get("tax_line_count")
        if type(stored_count) is not int or stored_count != sum(run["source_tax_domains"].values()):
            raise BookingComparisonError("legacy_job_unbound")
        con.rollback()
    if stamp != _v1_stamp(path) or before != _hash_file(path):
        raise BookingComparisonError("comparison_source_changed")
    return BookingSnapshot(before, events, [], tax_lines, run, None, None, "sqlite_v1", False)


def _verify_lineage(left, right, manifest_path, evidence_path):
    if manifest_path is None and evidence_path is None:
        return None
    if manifest_path is None or evidence_path is None:
        raise BookingComparisonError("lineage_evidence_required")
    if left.backend != "duckdb_v2":
        raise BookingComparisonError("lineage_requires_v2_sources")
    try:
        with manifest_path.open("rb") as stream:
            manifest = json.loads(stream.read(16 * 1024 + 1))
        proof_sha = _hash_file(evidence_path)
    except (OSError, ValueError):
        raise BookingComparisonError("lineage_evidence_invalid") from None
    expected = {"version": 1, "legacy_sha256": left.sha256, "docker_sha256": right.sha256, "evidence_sha256": proof_sha}
    if not isinstance(manifest, dict) or type(manifest.get("version")) is not int or manifest != expected:
        raise BookingComparisonError("lineage_evidence_mismatch")
    return proof_sha


def _group_origin(events, field):
    groups = defaultdict(list)
    for event_id, booking in events.items():
        key = getattr(booking, field)
        if key is not None:
            groups[key].append(event_id)
    return groups


def _match_events(left, right, lineage_sha, *, compare_v1=False):
    matches = {}
    used = set()
    if lineage_sha:
        for event_id in sorted(left.keys() & right.keys()):
            raw_key = left[event_id].copied_raw_key
            if raw_key is not None and raw_key == right[event_id].copied_raw_key:
                matches[event_id] = (event_id, "operator_bound_copy_lineage")
                used.add(event_id)
    legacy_origins, docker_origins = _group_origin(left, "original_key"), _group_origin(right, "original_key")
    bindings = [(legacy_origins, docker_origins, "original_key", "identical_raw_file_row_and_reference")]
    if compare_v1:
        bindings.append((_group_origin(left, "v1_copy_key"), _group_origin(right, "v1_copy_key"),
                         "v1_copy_key", "embedded_v1_original_reference"))
    for legacy_keys, docker_keys, _, basis in bindings:
        for origin in sorted(legacy_keys.keys() & docker_keys.keys()):
            if len(legacy_keys[origin]) != 1 or len(docker_keys[origin]) != 1:
                continue
            left_id, right_id = legacy_keys[origin][0], docker_keys[origin][0]
            if left_id not in matches and right_id not in used:
                matches[left_id] = (right_id, basis)
                used.add(right_id)

    def unmatched(events, used_ids, *, docker=False):
        result = []
        for event_id in sorted(events.keys() - used_ids):
            reason = "no_comparable_original_binding"
            for left_keys, right_keys, field, _ in bindings:
                own, other = (right_keys, left_keys) if docker else (left_keys, right_keys)
                key = getattr(events[event_id], field)
                if key is None:
                    continue
                if len(own[key]) != 1 or len(other.get(key, ())) > 1:
                    reason = "ambiguous_original_binding"
                    break
                reason = "no_exact_counterpart"
            result.append({
                "event_id": event_id, "reason": reason,
                "values": events[event_id].values, "raw_reference": events[event_id].copied_raw_key,
            })
        return result

    return matches, {
        "legacy": unmatched(left, matches.keys()),
        "docker": unmatched(right, used, docker=True),
    }


def _total(rows, field):
    values = [row[field] for row in rows if row[field] is not None]
    if any(not isinstance(value, Decimal) or not value.is_finite() for value in values):
        raise BookingComparisonError("comparison_amount_not_exact")
    return sum(values, Decimal("0")), len(rows) - len(values)


def _metrics(left, right, fields):
    result = {}
    for field in fields:
        left_sum, left_missing = _total(left, field)
        right_sum, right_missing = _total(right, field)
        result[field] = {
            "legacy_known": left_sum, "docker_known": right_sum,
            "legacy_missing": left_missing, "docker_missing": right_missing,
            "delta": None if left_missing or right_missing else right_sum - left_sum,
        }
    return result


def _event_changes(left, right, matches):
    pairs = []
    for left_id, (right_id, basis) in sorted(matches.items()):
        before, after = left[left_id].values, right[right_id].values
        changes = {field: {"legacy": before[field], "docker": after[field]}
                   for field in _EVENT_FIELDS if before[field] != after[field]}
        pairs.append({
            "legacy_event_id": left_id, "docker_event_id": right_id, "binding": basis, "changes": changes,
            "legacy_raw_reference": left[left_id].copied_raw_key, "docker_raw_reference": right[right_id].copied_raw_key,
            "common_original_reference": (
                left[left_id].v1_copy_key if basis == "embedded_v1_original_reference" else left[left_id].original_key
            ),
        })
    return pairs


def _comparison_groups(left, right, matches, *, tax, native_lots=True):
    fields = _TAX_FIELDS if tax else _LOT_FIELDS
    date_fields = ("acquired_at", "disposed_at") if tax else ("acquired_at",)
    detail_fields = (*fields, *date_fields, "pool_id", "fifo_method")
    groups = defaultdict(lambda: {"legacy": [], "docker": []})
    right_matched = {right_id for right_id, _ in matches.values()}

    def identity(side, event_id):
        if not event_id:
            return (side, "missing_reference")
        if side == "legacy" and event_id in matches:
            return ("bound", matches[event_id][0])
        if side == "docker" and event_id in right_matched:
            return ("bound", event_id)
        return (side, event_id)

    for side, rows in (("legacy", left), ("docker", right)):
        for row in rows:
            reference = identity(side, row["source_event_id"])
            key = (row["asset"], reference)
            if tax:
                key = (reporting_tax_year(row["disposed_at"]), *key, identity(side, row["acquisition_source_event_id"]))
            value = {field: row.get(field) for field in detail_fields}
            if tax:
                value["basis_reference_missing"] = row["basis_reference_missing"]
                value["basis_evidence_issues"] = row.get("basis_evidence_issues", [])
                value["basis_conflicts"] = row.get("basis_conflicts", {})
                if native_lots:
                    value["linked_lot"] = row["linked_lot"]
                    value["holding_days"] = row["holding_days"]
                if "v1_classification" in row:
                    value["v1_classification"] = row["v1_classification"]
            if native_lots:
                origin_source = row["origin_source_event_id"]
                value["origin_acquisition_identity"] = identity(side, origin_source) if origin_source else None
                if not tax:
                    value["origin_reference_missing"] = row["origin_reference_missing"]
            groups[key][side].append(value)

    result = []
    for key, sides in sorted(groups.items()):
        before, after = sorted(sides["legacy"], key=_json), sorted(sides["docker"], key=_json)
        complete_references = not any(
            row.get("basis_reference_missing") or row.get("basis_evidence_issues") or row.get("origin_reference_missing")
            for row in (*before, *after)
        )
        result.append({
            "identity": key, "legacy": before, "docker": after,
            "same": complete_references and [
                {name: value for name, value in row.items() if name != "v1_classification"} for row in before
            ] == after,
            "metrics": _metrics(before, after, fields),
        })
    return result


def _annual_reconciliation(left, right, groups):
    def totals(rows):
        grouped = defaultdict(list)
        for row in rows:
            grouped[(reporting_tax_year(row["disposed_at"]), row["asset"])].append(row)
        return grouped

    legacy, docker = totals(left), totals(right)
    aggregate = {key: _metrics(legacy.get(key, []), docker.get(key, []), _TAX_FIELDS)
                 for key in legacy.keys() | docker.keys()}
    from_details = defaultdict(Counter)
    for group in groups:
        year_asset = group["identity"][:2]
        for field, counts in group["metrics"].items():
            for name in ("legacy_known", "docker_known", "legacy_missing", "docker_missing"):
                from_details[year_asset][field, name] += counts[name]
    for key, fields in aggregate.items():
        for field, counts in fields.items():
            if any(from_details[key][field, name] != value for name, value in counts.items() if name != "delta"):
                raise BookingComparisonError("reconciliation_failed")
    return [{"year": year, "asset": asset, "metrics": aggregate[year, asset]} for year, asset in sorted(aggregate)]


def _trade_fee_status(before, after, binding):
    if binding is None:
        return "no_bound_counterpart"
    if before is None or after is None:
        return "fee_recording_changed"
    if any(before[field] != after[field] for field in ("event_time", "asset", "quantity")):
        return "fee_basis_changed"
    if before["amount_eur"] is None or after["amount_eur"] is None:
        return "fee_eur_unproven"
    if before["valuation"]["allocation"] != after["valuation"]["allocation"]:
        return "fee_allocation_changed"
    return "comparable"


def _trade_fee_comparisons(left, right, matches, year):
    details = []

    def append(before, after, binding):
        if not any(position is not None and (year is None or position["year"] == year) for position in (before, after)):
            return
        status = _trade_fee_status(before, after, binding)
        details.append({"legacy": before, "docker": after, "binding": binding, "status": status,
                        "delta_eur": after["amount_eur"] - before["amount_eur"] if status == "comparable" else None})

    for left_id, (right_id, basis) in sorted(matches.items()):
        append(left.get(left_id), right.get(right_id), basis)
    for event_id in sorted(left.keys() - matches.keys()):
        append(left[event_id], None, None)
    for event_id in sorted(right.keys() - {right_id for right_id, _ in matches.values()}):
        append(None, right[event_id], None)
    return details


def _annual_trade_fees(details, year):
    years = defaultdict(list)
    for row in details:
        for reporting_year in {position["year"] for position in (row["legacy"], row["docker"]) if position is not None}:
            if year is None or year == reporting_year:
                years[reporting_year].append(row)

    result = []
    for reporting_year, rows in sorted(years.items()):
        legacy = [row["legacy"] for row in rows if row["legacy"] is not None and row["legacy"]["year"] == reporting_year]
        docker = [row["docker"] for row in rows if row["docker"] is not None and row["docker"]["year"] == reporting_year]
        totals = _metrics(legacy, docker, ("amount_eur",))["amount_eur"]
        comparable = [row for row in rows if row["status"] == "comparable"]
        delta = sum((row["delta_eur"] for row in comparable), Decimal("0")) if comparable else None
        if len(comparable) != len(rows):
            totals["delta"] = None
        elif totals["delta"] != delta:
            raise BookingComparisonError("fee_reconciliation_failed")
        result.append({"year": reporting_year, "amount_eur": totals, "comparable_pairs": len(comparable),
                       "incomparable_rows": len(rows) - len(comparable), "comparable_delta_eur": delta})
    return result


def compare_bookings(legacy_db, docker_db, *, year=None, lineage_manifest=None, lineage_evidence=None, legacy_job=None):
    """Vergleicht gespeicherte Ergebnisse. Erstellt keine Preise, Lots oder Freigaben."""
    if legacy_job is not None:
        left = _read_v1_snapshot(legacy_db, legacy_job, year)
        year = left.run["tax_year"]
    else:
        left = _read_snapshot(legacy_db, year)
    right = _read_snapshot(docker_db, year)
    lineage_sha = _verify_lineage(left, right, lineage_manifest, lineage_evidence)
    matches, unresolved = _match_events(left.events, right.events, lineage_sha, compare_v1=legacy_job is not None)
    pairs = _event_changes(left.events, right.events, matches)
    tax_available = left.run is not None and right.run is not None
    lot_available = tax_available and left.lots_available and right.lots_available
    native_fee_scope = left.trade_fees is not None and right.trade_fees is not None
    with localcontext() as arithmetic:
        arithmetic.prec = 100
        lots = _comparison_groups(left.lots, right.lots, matches, tax=False) if lot_available else []
        tax = _comparison_groups(left.tax_lines, right.tax_lines, matches, tax=True, native_lots=lot_available) if tax_available else []
        annual = _annual_reconciliation(left.tax_lines, right.tax_lines, tax) if tax_available else []
        fees = _trade_fee_comparisons(left.trade_fees, right.trade_fees, matches, year) if native_fee_scope else []
        annual_fees = _annual_trade_fees(fees, year)
    fee_status = dict(Counter(row["status"] for row in fees)) if native_fee_scope else None
    summary = {
        "status": "comparison_completed", "same_method_verified": False, "tax_approval": False, "year": year,
        "legacy_backend": left.backend,
        "legacy_events": len(left.events), "docker_events": len(right.events),
        "matched_events": len(matches), "changed_matched_events": sum(bool(row["changes"]) for row in pairs),
        "unresolved": {side: dict(Counter(row["reason"] for row in rows)) for side, rows in unresolved.items()},
        "bindings": dict(Counter(basis for _, basis in matches.values())),
        "legacy_lots": len(left.lots) if left.lots_available else None, "docker_lots": len(right.lots),
        "legacy_tax_lines": len(left.tax_lines), "docker_tax_lines": len(right.tax_lines),
        "legacy_v1_tax_rows_outside_comparison": (
            sum(left.run["source_tax_domains"].values()) - len(left.tax_lines) if legacy_job is not None else None
        ),
        "lot_comparison_available": lot_available, "tax_comparison_available": tax_available,
        "lot_groups_with_deltas": sum(not row["same"] for row in lots) if lot_available else None,
        "tax_groups_with_deltas": sum(not row["same"] for row in tax) if tax_available else None,
        "legacy_tax_lines_with_missing_basis_evidence": sum(
            row["basis_reference_missing"] or row["acquisition_cost_eur"] is None for row in left.tax_lines
        ),
        "docker_tax_lines_with_missing_basis_evidence": sum(
            row["basis_reference_missing"] or row["acquisition_cost_eur"] is None for row in right.tax_lines
        ),
        "legacy_tax_lines_with_conflicting_basis_evidence": (
            sum(bool(row["basis_conflicts"]) for row in left.tax_lines) if left.lots_available else None
        ),
        "docker_tax_lines_with_conflicting_basis_evidence": sum(bool(row["basis_conflicts"]) for row in right.tax_lines),
        "legacy_unmatched_disposals_all_years": left.unmatched_disposals,
        "docker_unmatched_disposals_all_years": right.unmatched_disposals,
        "legacy_valuation_evidence_rows": left.valuation_evidence_rows,
        "docker_valuation_evidence_rows": right.valuation_evidence_rows,
        "reconciliation": "exact" if tax_available else "unavailable",
        "trade_fee_comparison_status_counts": fee_status,
    }
    return {
        "version": 1, "summary": summary,
        "legacy": {"database_sha256": left.sha256, "run": left.run},
        "docker": {"database_sha256": right.sha256, "run": right.run},
        "lineage_evidence_sha256": lineage_sha,
        "matched_booking_details": pairs, "unresolved_bookings": unresolved,
        "lot_comparisons_all_years": lots, "tax_line_comparisons": tax, "annual_asset_comparisons": annual,
        "trade_fee_comparisons": fees, "annual_trade_fee_comparisons": annual_fees,
        "comparison_limits": ["stored_results_only", "no_method_equivalence_test", "no_external_archive_comparison",
                              "no_independent_price_fx_evidence_comparison", "no_income_or_derivatives_comparison",
                              "fee_scope_explicit_trade_fields_and_bound_v2_evidence_only"],
    }


def _write_private_report(path, report):
    path = path.expanduser().absolute()
    parent = path.parent.resolve(strict=True)
    if (parent == PROJECT_ROOT or PROJECT_ROOT in parent.parents
            or any((entry / ".git").exists() for entry in (parent, *parent.parents))):
        raise BookingComparisonError("private_report_must_be_outside_repository")
    fd = os.open(parent / path.name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(_json(report) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--legacy-db", required=True, type=Path)
    parser.add_argument("--docker-db", required=True, type=Path)
    parser.add_argument("--legacy-job", help="Explizite abgeschlossene Job-ID nur für die Legacy-SQLite-Datei")
    parser.add_argument("--year", type=int, help="Berichtsjahr der Steuerzeilen. Ereignisse und Lots bleiben vollständig.")
    parser.add_argument("--private-report", type=Path, help="Neue private JSON-Datei außerhalb des Repositorys")
    parser.add_argument("--lineage-manifest", type=Path)
    parser.add_argument("--lineage-evidence", type=Path)
    args = parser.parse_args(argv)
    try:
        result = compare_bookings(args.legacy_db, args.docker_db, year=args.year,
                                  lineage_manifest=args.lineage_manifest, lineage_evidence=args.lineage_evidence,
                                  legacy_job=args.legacy_job)
        if args.private_report:
            _write_private_report(args.private_report, result)
    except BookingComparisonError as exc:
        print(_json({"status": "refused", "reason": str(exc)}))
        return 2
    except OfflineDatabaseCloneError as exc:
        print(_json({"status": "refused", "reason": exc.code}))
        return 2
    except (duckdb.Error, sqlite3.Error, OSError, TypeError, ValueError):
        print(_json({"status": "refused", "reason": "comparison_unavailable"}))
        return 2
    print(_json(result["summary"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
