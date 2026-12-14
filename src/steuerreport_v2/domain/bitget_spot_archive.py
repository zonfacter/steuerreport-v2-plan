"""Prüfplan für ältere, noch nicht kontogebundene Bitget-Spot-Finanzbücher."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from duckdb import DuckDBPyConnection

from steuerreport_v2.contracts.ai_changes import AiChange, AiChangeDraft
from steuerreport_v2.db.ai_corrections import digest, record
from steuerreport_v2.importers.bitget_csv import validate_booking_columns
from steuerreport_v2.importers.bitget_support import (
    SpotExecution,
    SpotPosting,
    spot_execution,
    spot_posting,
    support_identity,
    support_time,
)
from steuerreport_v2.importers.bitget_trade_evidence import normalized_bitget_row


BOOK = "Spot Financial Record.csv"
FILLS = "Spot Trading History.csv"
_LIMIT = 32 * 1024**2
_ZERO = Decimal(0)


@dataclass(frozen=True)
class SpotPlan:
    sha256: str
    groups: int
    trades: int
    corrections: tuple[AiChangeDraft, ...]
    confirmed: int
    book_hash: str
    executions_hash: str
    account: str | None

    @property
    def changes(self) -> int:
        return sum(len(draft.changes) for draft in self.corrections)


def _require(ok: bool, code: str) -> None:
    if not ok:
        raise ValueError("bitget_spot_" + code)


def _rows(data: bytes, name: str) -> list[dict[str, str]]:
    _require(0 < len(data) <= _LIMIT, "file_size")
    reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), skipinitialspace=True, strict=True)
    title = next(reader, [])
    _require(bool(title) and title[0].strip() == Path(name).stem and not any(s.strip() for s in title[1:]), "title")
    fields = [v.strip() for v in next(reader, [])]
    validate_booking_columns(fields)
    _require(bool(fields) and len(set(fields)) == len(fields), "columns")
    result = []
    for line in reader:
        if not any(s.strip() for s in line):
            continue
        _require(len(line) == len(fields), "row_width")
        result.append(dict(zip(fields, line)))
    _require(bool(result), "empty")
    return result


def _check_original(original: dict, posting: SpotPosting, row: dict, timestamp: datetime) -> None:
    _require(
        original["source"] == "bitget" and original["asset"] == posting.coin
        and datetime.fromisoformat(original["event_time"]) == timestamp,
        "original_identity",
    )
    if posting.coin == "USDT":
        _require(
            original["event_type"] == "unknown" and Decimal(original["quantity"]) == 0
            and not original["quote_asset"] and not Decimal(original["quote_quantity"] or 0)
            and not Decimal(original["fee_quantity"] or 0),
            "shadow_changed",
        )
    else:
        _require(
            original["event_type"] == "trade" and Decimal(original["quantity"]) == posting.quantity
            and original["quote_asset"] == "USDT" and original["quote_quantity"] is not None
            and abs(Decimal(original["quote_quantity"])) == abs(Decimal(row["amount (usdt)"]))
            and original["fee_asset"] in (posting.coin, None)
            and Decimal(original["fee_quantity"] or 0) == posting.fee,
            "original_changed",
        )


@dataclass(frozen=True)
class _Record:
    number: int
    document: SpotPosting
    event: dict
    applied_ref: str | None


def _book(con: DuckDBPyConnection, book: bytes, book_hash: str) -> tuple[str, str, str | None, dict[datetime, list[_Record]]]:
    batches = con.execute(
        """select batch_id, connection_id, import_context_json from raw_import_batches
           where source='bitget' and file_hash=?""", ["sha256:" + book_hash],
    ).fetchall()
    _require(len(batches) == 1 and batches[0][1] is None, "missing_or_ambiguous_book")
    batch_id, _, context = batches[0]
    meta = json.loads(context or "{}")
    _require(not meta.get("account_scope_version") and meta.get("product_scope") in (None, "spot", "unspecified_legacy"),
             "not_legacy_spot")
    content = _rows(book, BOOK)
    stored = con.execute(
        """select r.row_number, r.payload_json, e.event_id, o.original_json, o.corrected_json, s.data_json
           from raw_objects r left join canonical_events e using (raw_object_id)
           left join ai_correction_overrides o on o.kind='event' and o.target_id=e.event_id
           left join ai_change_sets s on s.change_set_id=o.change_set_id
           where r.batch_id=? order by r.row_number""", [batch_id],
    ).fetchall()
    _require(len(stored) == len(content), "raw_count")
    groups = defaultdict(list)
    uids, accounts, references = set(), set(), set()
    for number, (raw, saved) in enumerate(zip(content, stored), 1):
        index, payload, event_id, before, after, applied = saved
        _require(number == index and json.loads(payload) == raw and event_id is not None, "raw_mismatch")
        row = normalized_bitget_row(raw)
        uid, reference = support_identity(row)
        uids.add(uid)
        _require(reference not in references, "duplicate_posting")
        references.add(reference)
        posting = spot_posting(row)
        if not posting.trading:
            continue  # Einzahlungen, Auszahlungen und ihre Korrekturen bleiben unverändert.
        stamp = support_time(row["creation timestamp (+8 utc)"].strip()).replace(tzinfo=None)
        current = record(con, "event", event_id)
        original = current
        evidence = None
        if before and before != after:
            change_set = json.loads(applied or "{}")
            targets = [c for c in change_set.get("draft", {}).get("changes", []) if c.get("target_id") == event_id]
            _require(
                change_set.get("status") == "applied" and len(targets) == 1
                and change_set.get("approval", {}).get("actor") == "bitget_spot_archive"
                and current == json.loads(after), "manual_correction",
            )
            original = json.loads(before)
            _require(targets[0]["before_sha256"] == digest(original), "correction_origin")
            evidence = targets[0]["evidence_ref"]
        accounts.add((original["account"], original["wallet"]))
        _check_original(original, posting, row, stamp)
        groups[stamp].append(_Record(number, posting, current, evidence))
    _require(len(uids) == len(accounts) == 1 and bool(groups), "ambiguous_account")
    return batch_id, uids.pop(), accounts.pop()[0], groups


def _legs(fill: SpotExecution) -> tuple[tuple, tuple]:
    return (
        (fill.spent, fill.amount.copy_negate(), _ZERO),
        (fill.received, fill.gross, fill.fee.copy_negate()),
    )


def _assign(records: list[_Record], fills: list[tuple[int, SpotExecution]]) -> dict[int, tuple[int, SpotExecution]]:
    actual = defaultdict(list)
    for entry in records:
        posting = entry.document
        actual[posting.coin, posting.quantity, posting.fee].append(entry)
    expected = Counter(leg for _, fill in fills for leg in _legs(fill))
    _require({k: len(v) for k, v in actual.items()} == expected, "incomplete_or_conflicting_group")
    assigned = {}
    for number, fill in fills:
        debit, credit = _legs(fill)
        # Behalte das bestehende wirtschaftliche Ereignis, wenn es eindeutig ist.
        # Bei gleichen Abbuchungen dient die eindeutig empfangene Menge als
        # Anker. Keine künstliche Zuordnung von Buchungsnummern nach Reihenfolge.
        token = debit if fill.received == "USDT" else credit
        anchor = actual[token] if len(actual[token]) == 1 else actual[credit]
        _require(len(anchor) == 1 and anchor[0].number not in assigned, "ambiguous_trade_anchor")
        assigned[anchor[0].number] = (number, fill)
    return assigned


def _patch(fill: SpotExecution | None) -> dict:
    if not fill:
        return dict(event_type="unknown", quantity="0", quote_asset=None, quote_quantity=None,
                    fee_asset=None, fee_quantity=None)
    asset, quantity, quote, volume = fill.trade_legs()
    return dict(
        event_type="trade", asset=asset, quantity=format(quantity, "f"),
        quote_asset=quote, quote_quantity=format(volume, "f"),
        fee_asset=fill.received if fill.fee else None,
        # Der Korrekturvertrag erwartet den positiven abgezogenen Betrag.
        fee_quantity=format(fill.fee, "f") if fill.fee else None,
    )


def _same(field: str, a, b) -> bool:
    if field in {"quantity", "fee_quantity", "quote_quantity"} and a is not None and b is not None:
        return Decimal(a) == Decimal(b)
    return a == b


def plan_spot_archive(con: DuckDBPyConnection, book: bytes, executions: bytes) -> SpotPlan:
    """Bindet jede Änderung an beide Originale, alle Buchungen der Gruppe und den aktuellen Datensatz."""
    book_hash, fills_hash = (hashlib.sha256(blob).hexdigest() for blob in (book, executions))
    batch_id, uid, account, groups = _book(con, book, book_hash)
    fills = _rows(executions, FILLS)
    by_stamp = defaultdict(list)
    references = set()
    for number, raw in enumerate(fills, 1):
        row = normalized_bitget_row(raw)
        doc = spot_execution(row)
        _require(support_identity(row)[0] == uid and doc.reference not in references, "foreign_or_duplicate_fill")
        _require(doc.trade_legs()[2] == "USDT", "requires_usdt_quote")
        references.add(doc.reference)
        stamp = support_time(row["timestamp utc+8 (created)"].strip()).replace(tzinfo=None)
        by_stamp[stamp].append((number, doc))
    _require(set(by_stamp) == set(groups), "different_account_times")
    conflicts = con.execute(
        """select 1 from raw_import_batches b left join raw_objects r using (batch_id)
           left join canonical_events e using (raw_object_id)
           where b.source='bitget' and b.batch_id<>? and (
             b.file_hash=? or (e.event_type='trade' and e.event_time in (select unnest(?)))
           ) limit 1""", [batch_id, "sha256:" + fills_hash, list(groups)],
    ).fetchone()
    _require(conflicts is None, "previous_trade_conflict")
    sections: list[list[AiChange]] = []
    confirmed = 0
    bindings = []
    for stamp in sorted(groups):
        records, trades = groups[stamp], by_stamp[stamp]
        assignments = _assign(records, trades)
        group_id = digest([book_hash, fills_hash, [entry.number for entry in records], [n for n, _ in trades]])
        changes = []
        for entry in records:
            number, fill = assignments.get(entry.number, (None, None))
            evidence = (
                f"sha256:{book_hash}#data={entry.number} / sha256:{fills_hash}#data={number or 'group'} "
                f"/ group={group_id}"
            )
            current = entry.event
            goal = _patch(fill)
            changed = any(not _same(field, current[field], value) for field, value in goal.items())
            bindings.append([digest(current), evidence, goal])
            if entry.applied_ref is not None:
                _require(not changed and entry.applied_ref == evidence, "previous_evidence_mismatch")
                confirmed += 1
            elif changed:
                changes.append(AiChange(
                    kind="event", target_id=current["event_id"], before_sha256=digest(current), patch=goal,
                    evidence_ref=evidence,
                    reason=(
                        "Spot-Ausführung und Finanzbuch belegen gemeinsam die tatsächlichen Mengen und die einmalige "
                        "Gebühr. Die USDT-Anzeigespalte ist kein separates Handelsbein."
                        if fill else
                        "Die Kontobewegung ist bereits in der vollständig belegten Ausführungsgruppe enthalten. "
                        "Die Rohzeile bleibt als Gegenbeleg erhalten."
                    ),
                ))
        if changes:
            _require(len(changes) <= 25, "group_too_large")
            if not sections or len(sections[-1]) + len(changes) > 25:
                sections.append([])
            sections[-1].extend(changes)
    fingerprint = digest(["bitget-spot-archive-v1", batch_id, book_hash, fills_hash, bindings])
    drafts = tuple(AiChangeDraft(summary="Bitget-Spot-Finanzbuch, geprüfte Ausführungen " + fingerprint,
                                  changes=changes) for changes in sections)
    return SpotPlan(fingerprint, len(groups), len(fills), drafts, confirmed, book_hash, fills_hash, account)
