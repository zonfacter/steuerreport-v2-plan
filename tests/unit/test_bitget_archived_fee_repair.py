import csv
from datetime import date
from decimal import Decimal
from io import BytesIO, StringIO
import json
import runpy
import sys
from zipfile import ZipFile

import pytest

from steuerreport_v2.contracts.ai_changes import AiChangeApply, AiChangePreview
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.ai_changes import AiChangeService
from steuerreport_v2.domain.bitget_archived_fee_repair import fee_repair_draft, plan_archived_fees, read_statement, verify_archived_fee
from steuerreport_v2.domain.review import ReviewService
from steuerreport_v2.importers.csv_raw_importer import CsvRawImporter
from steuerreport_v2.importers.raw_normalizer import RawNormalizer
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder


def _case(tmp_path, *, successor_balance="4.75"):
    path = tmp_path / "synthetic-cross-margin.zip"
    statement_data = (
        "Time,Pair,Coin,Type,Amount,fee,Balance\n"
        "2025-03-08 11:03:00,--,TEST,transfer out,-4.75,0,0\n"
        f"2025-03-08 11:01:00,--,TEST,borrow,-2,0,{successor_balance}\n"
        "2025-03-08 11:01:00,TEST/USD,USD,sell,-28,0,72\n"
        "2025-03-08 11:01:00,TEST/USD,TEST,buy,4,-0.25,7\n"
        "2025-03-08 11:00:00,--,TEST,transfer in,3,0,3\n"
    )
    with ZipFile(path, "w") as archive:
        archive.writestr("Export cross margin transactions fixture.csv", statement_data)
    statement = read_statement(path)
    proof = {
        "source_zip_sha256": statement.archive_sha256,
        "documents": {"cross_margin_ledger": statement.document_sha256},
        "account_attribution": "archived_bitget_owner_product_pair_no_provider_uid",
        "original_rows": [
            {
                "document": "cross_margin_ledger", "line": line, "original": statement.rows[line],
                **({"role": "prior_same_asset_balance_reference_only"} if line == 6 else {}),
            }
            for line in (4, 5, 6)
        ],
        "economic_posting_evidence": {
            "received": "TEST", "received_quantity": "4", "outgoing": "USD", "outgoing_quantity": "-28",
        },
    }
    raw = {
        "Date": "2025-03-08T11:01:00Z", "Coin": "USD", "Type": "sell", "Quantity": "-28",
        "Quote Asset": "TEST", "Quote Quantity": "4", "Fee Asset": "TEST", "Account": "Bitget Archiv / Cross Margin",
        "receipt_fee_posting_treatment": "already_reflected_in_posted_balance",
        "receipt_fee_tax_role": "review_required", "receipt_fee_quantity": "0.25", "receipt_fee_asset": "TEST",
        "receipt_provenance_json": json.dumps(proof),
    }
    return statement, raw


def test_fee_is_proven_only_by_successor_and_reversed_native_ties(tmp_path):
    canonical = {"fee_asset": "TEST", "asset": "USD", "quantity": "-28", "quote_asset": "TEST", "quote_quantity": "4"}
    statement, raw = _case(tmp_path)
    assert read_statement(BytesIO((tmp_path / "synthetic-cross-margin.zip").read_bytes())) == statement
    verified = verify_archived_fee(statement, raw, canonical)
    assert (verified.quantity, verified.prior_line, verified.credit_line, verified.successor_line) == (Decimal("0.25"), 6, 5, 3)

    unproven_statement, unproven_raw = _case(tmp_path, successor_balance="5")
    with pytest.raises(ValueError, match="bitget_cross_margin_fee_not_reconciled"):
        verify_archived_fee(unproven_statement, unproven_raw, canonical)


def test_archive_repair_is_explicit_audited_idempotent_and_survives_replay(tmp_path):
    statement, raw = _case(tmp_path)
    content = StringIO()
    writer = csv.DictWriter(content, fieldnames=list(raw))
    writer.writeheader()
    writer.writerow(raw)
    store = DuckDbStore(tmp_path / "local-repair-fixture.duckdb")
    batch = CsvRawImporter(store).import_text(
        "bitget", "fixture.csv", content.getvalue(),
        import_context={"export_timezone": "UTC", "product_scope": "cross_margin", "archived_receipt_migration": "fixture"},
    )
    normalizer = RawNormalizer(store)
    event, = normalizer.normalize_batch(batch.batch_id)
    immutable_before, = store.list_raw_objects(batch.batch_id)
    day = date(2025, 3, 8)
    with store.connect() as con:
        plan = plan_archived_fees(con, statement, day)
    assert plan.verified == 1
    assert [change.patch for change in plan.changes] == [{"fee_quantity": "0.25"}]

    workflow = AiChangeService(store)
    draft = workflow.create(fee_repair_draft(plan), origin="manual")
    preview = workflow.preview(draft.change_set_id, AiChangePreview(selected_indices=[0]))
    applied = workflow.apply(draft.change_set_id, AiChangeApply(
        preview_sha256=preview.preview["preview_sha256"], actor="synthetic_fixture",
        rationale="Im Original belegten Gebührenabzug aus der Folgezeile nachvollzogen.",
        confirm=True, evidence_checked=True,
    ))
    assert applied.status == "applied"

    replayed, = normalizer.normalize_batch(batch.batch_id)
    assert replayed.event_id == event.event_id and replayed.fee_quantity == Decimal("0.25")
    assert store.list_raw_objects(batch.batch_id) == [immutable_before]
    with store.connect() as con:
        repeat = plan_archived_fees(con, statement, day)
    assert repeat.sha256 == plan.sha256 and repeat.verified == 1 and not repeat.changes

    ledger = BalanceLedgerBuilder(store)
    ledger.rebuild()
    assert {row.asset: row.quantity for row in ledger.positions() if row.quantity} == {"TEST": Decimal("3.75"), "USD": Decimal("-28")}
    assert any(issue.code == "swap_fee_allocation_review_required" for issue in ReviewService(store).gate().issues)


def test_host_volume_mode_cannot_apply(monkeypatch, capsys):
    cli = runpy.run_path("scripts/repair_bitget_cross_margin_receipt_fees.py")
    monkeypatch.setattr(sys, "argv", [
        "repair_bitget_cross_margin_receipt_fees.py", "--volume", "detached-fixture",
        "--archive", "-", "--date", "2025-03-08", "--apply-plan", "f" * 64,
    ])
    with pytest.raises(SystemExit) as exc:
        cli["main"]()
    assert exc.value.code == 2
    assert "--mounted-state" in capsys.readouterr().err
