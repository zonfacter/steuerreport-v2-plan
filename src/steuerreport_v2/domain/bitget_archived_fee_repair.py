"""Belegte Gebühren bereits übernommener Bitget-Cross-Margin-Ausführungen."""

from __future__ import annotations

from contextlib import nullcontext
import csv
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, localcontext
import hashlib
from io import BytesIO, StringIO
import json
from pathlib import Path
from zipfile import ZipFile

from duckdb import DuckDBPyConnection

from steuerreport_v2.contracts.ai_changes import AiChange, AiChangeDraft
from steuerreport_v2.db.ai_corrections import digest, record


_HEADER = {"Time", "Pair", "Coin", "Type", "Amount", "fee", "Balance"}
_DOCUMENT = "cross_margin_ledger"


@dataclass(frozen=True)
class Statement:
    archive_sha256: str
    document_sha256: str
    rows: dict[int, dict[str, str]]


@dataclass(frozen=True)
class VerifiedFee:
    asset: str
    quantity: Decimal
    prior_line: int
    credit_line: int
    successor_line: int
    prior_balance: Decimal
    credit_balance: Decimal
    successor_amount: Decimal
    successor_balance: Decimal


@dataclass(frozen=True)
class RepairPlan:
    sha256: str
    verified: int
    changes: list[AiChange]


def read_statement(archive: Path | BytesIO) -> Statement:
    manager = archive.open("rb") if isinstance(archive, Path) else nullcontext(archive)
    with manager as stream:
        archive_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
        stream.seek(0)
        with ZipFile(stream) as original:
            members = [
                member for member in original.infolist()
                if Path(member.filename).name.lower().startswith("export cross margin transactions ")
                and member.filename.lower().endswith(".csv")
            ]
            if len(members) != 1 or not 0 < members[0].file_size < 32 * 1024**2:
                raise ValueError("bitget_cross_margin_statement_missing_or_ambiguous")
            content = original.read(members[0])
    text = content.decode("utf-8-sig")
    reader = csv.DictReader(StringIO(text, newline=""), delimiter=max(",;\t", key=text.partition("\n")[0].count))
    if len(reader.fieldnames or []) != len(_HEADER) or set(reader.fieldnames or []) != _HEADER:
        raise ValueError("bitget_cross_margin_statement_unexpected_columns")
    rows = {line: row for line, row in enumerate(reader, 2)}
    if not rows or any(None in row or None in row.values() for row in rows.values()):
        raise ValueError("bitget_cross_margin_statement_invalid_rows")
    stamps = [datetime.fromisoformat(row["Time"]) for row in rows.values()]
    if stamps != sorted(stamps, reverse=True) or len(set(stamps)) < 2:
        raise ValueError("bitget_cross_margin_statement_order_unproven")
    return Statement(archive_sha256, hashlib.sha256(content).hexdigest(), rows)


def _decimal(value: str) -> Decimal:
    try:
        result = Decimal(value)
    except (InvalidOperation, TypeError) as exc:
        raise ValueError("bitget_cross_margin_invalid_amount") from exc
    if not result.is_finite():
        raise ValueError("bitget_cross_margin_nonfinite_amount")
    return result


def _unique(values: list[dict], error: str) -> dict:
    if len(values) != 1:
        raise ValueError(error)
    return values[0]


def verify_archived_fee(statement: Statement, raw: dict, canonical: dict) -> VerifiedFee:
    """Liest das unveränderte Archiv und belegt genau eine Gebühr per Saldenkette."""
    if raw.get("receipt_fee_posting_treatment") != "already_reflected_in_posted_balance" or raw.get("receipt_fee_tax_role") != "review_required":
        raise ValueError("bitget_cross_margin_receipt_unexpected_state")
    proof = json.loads(raw["receipt_provenance_json"])
    if (
        proof["source_zip_sha256"] != statement.archive_sha256
        or proof["documents"][_DOCUMENT] != statement.document_sha256
        or proof.get("account_attribution") != "archived_bitget_owner_product_pair_no_provider_uid"
    ):
        raise ValueError("bitget_cross_margin_original_mismatch")
    economic = proof["economic_posting_evidence"]
    received, outgoing = economic["received"], economic["outgoing"]
    incoming_qty = _decimal(economic["received_quantity"])
    outgoing_qty = _decimal(economic["outgoing_quantity"])
    fee = _decimal(raw["receipt_fee_quantity"])
    if (
        received == outgoing or not 0 < fee < incoming_qty or not outgoing_qty < 0
        or raw["receipt_fee_asset"] != received or canonical["fee_asset"] != received
    ):
        raise ValueError("bitget_cross_margin_economics_mismatch")

    qty, quote = _decimal(canonical["quantity"]), abs(_decimal(canonical["quote_quantity"]))
    if qty > 0:
        actual = (canonical["asset"], qty, canonical["quote_asset"], -quote)
    else:
        actual = (canonical["quote_asset"], quote, canonical["asset"], qty)
    if actual != (received, incoming_qty, outgoing, outgoing_qty):
        raise ValueError("bitget_cross_margin_canonical_principal_mismatch")
    receipts = [row for row in proof["original_rows"] if row["document"] == _DOCUMENT]
    for receipt in receipts:
        if statement.rows.get(receipt["line"]) != receipt["original"]:
            raise ValueError("bitget_cross_margin_archived_receipt_mismatch")

    credit = _unique([row for row in receipts if (
        row["original"]["Coin"] == received and row["original"]["Type"].lower() == "buy"
        and _decimal(row["original"]["Amount"]) == incoming_qty and _decimal(row["original"]["fee"]) == -fee
    )], "bitget_cross_margin_credit_not_proven")
    credit_row = credit["original"]
    _unique([row for row in receipts if (
        row["original"]["Coin"] == outgoing and row["original"]["Type"].lower() == "sell"
        and row["original"]["Time"] == credit_row["Time"] and row["original"]["Pair"] == credit_row["Pair"]
        and _decimal(row["original"]["Amount"]) == outgoing_qty and _decimal(row["original"]["fee"]) == 0
    )], "bitget_cross_margin_debit_not_proven")
    prior = _unique([row for row in receipts if row.get("role") == "prior_same_asset_balance_reference_only"],
                    "bitget_cross_margin_prior_balance_missing")

    # Der native Export ist absteigend. Auch bei gleicher Uhrzeit gilt die
    # umgekehrte Dateizeilenfolge. Cross-Margin-Salden gelten pro Coin im Konto.
    asset_lines = [line for line, row in reversed(statement.rows.items()) if row["Coin"] == received]
    index = asset_lines.index(credit["line"])
    if index == 0 or index + 1 == len(asset_lines) or asset_lines[index - 1] != prior["line"]:
        raise ValueError("bitget_cross_margin_consecutive_balance_missing")
    successor_line = asset_lines[index + 1]
    successor = statement.rows[successor_line]
    prior_balance = _decimal(prior["original"]["Balance"])
    credit_balance = _decimal(credit_row["Balance"])
    next_amount = _decimal(successor["Amount"])
    next_balance = _decimal(successor["Balance"])
    with localcontext() as math:
        math.prec = 80
        if (
            credit_balance - prior_balance != incoming_qty
            or _decimal(prior["original"]["fee"]) != 0
            or not next_amount < 0 or _decimal(successor["fee"]) != 0
            or next_balance - credit_balance != next_amount - fee
        ):
            raise ValueError("bitget_cross_margin_fee_not_reconciled")
    return VerifiedFee(
        received, fee, prior["line"], credit["line"], successor_line,
        prior_balance, credit_balance, next_amount, next_balance,
    )


def plan_archived_fees(con: DuckDBPyConnection, statement: Statement, tax_date: date) -> RepairPlan:
    candidates = con.execute(
        """select e.event_id, r.payload_json
           from canonical_events e
           join raw_objects r using (raw_object_id)
           join raw_import_batches b on b.batch_id=r.batch_id
           where e.source='bitget' and b.source='bitget' and e.event_type='trade'
             and b.connection_id is null
             and json_extract_string(b.import_context_json, '$.product_scope')='cross_margin'
             and coalesce(json_extract_string(b.import_context_json, '$.archived_receipt_migration'), '')<>''
             and json_extract_string(r.payload_json, '$.receipt_fee_posting_treatment')='already_reflected_in_posted_balance'
             and cast((e.event_time at time zone 'UTC') at time zone 'Europe/Berlin' as date)=?
           order by e.event_id""",
        [tax_date],
    ).fetchall()
    if not 0 < len(candidates) <= 25:
        raise ValueError("bitget_cross_margin_no_or_too_many_archived_receipts")

    bindings = []
    changes = []
    used_credits = set()
    for event_id, payload in candidates:
        current = record(con, "event", event_id)
        fee = verify_archived_fee(statement, json.loads(payload), current)
        if fee.credit_line in used_credits:
            raise ValueError("bitget_cross_margin_credit_reused")
        used_credits.add(fee.credit_line)
        original = {**current, "fee_quantity": None}
        evidence_ref = f"sha256:{statement.document_sha256}#csv-lines={fee.prior_line},{fee.credit_line},{fee.successor_line}"
        bindings.append((digest(original), digest(payload), evidence_ref, str(fee.quantity)))
        if current["fee_quantity"] is not None:
            if _decimal(current["fee_quantity"]) != fee.quantity:
                raise ValueError("bitget_cross_margin_existing_fee_conflict")
            continue
        changes.append(AiChange(
            kind="event", target_id=event_id, before_sha256=digest(current),
            patch={"fee_quantity": format(fee.quantity, "f")},
            reason=(
                f"Der Zugangssaldo bestätigt den Bruttozugang. Folgesaldo in {fee.asset}: "
                f"{fee.credit_balance} + ({fee.successor_amount}) − {fee.quantity} = {fee.successor_balance}. "
                "Gebühr einmal mit der nachgewiesenen Menge erfassen. Steuerliche Kostenrolle bleibt offen."
            ),
            evidence_ref=evidence_ref,
        ))
    return RepairPlan(digest((statement.archive_sha256, tax_date.isoformat(), bindings)), len(candidates), changes)


def fee_repair_draft(plan: RepairPlan) -> AiChangeDraft:
    return AiChangeDraft(
        summary=f"Bitget Cross Margin: belegte Bestandsgebühren einmal erfassen. Prüfplan {plan.sha256}.",
        changes=plan.changes,
    )
