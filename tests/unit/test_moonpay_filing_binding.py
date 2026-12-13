from decimal import Decimal
from io import BytesIO
import json
import os
from shutil import copy2
from unittest.mock import patch
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pytest

from steuerreport_v2.api.app import create_app
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.filing_binding import current_filing_binding, moonpay_fifo_tax_run_stale
from steuerreport_v2.domain.moonpay_receipts import MoonpayReceiptService
from steuerreport_v2.domain.tax import TaxService
from steuerreport_v2.domain.tax_year_pdf_reports import TaxYearPdfReportService
from test_moonpay_receipts import _fixture


YEAR_ZIP = "/api/v1/export/tax-years/2026/evidence-package.zip"
STALE = "moonpay_fifo_recalculation_required"


def _replace_quote(path):
    stored = path.stat()
    before = path.read_bytes()
    after = before.replace(b"210.50", b"220.50")
    assert before != after and len(before) == len(after)
    path.write_bytes(after)
    os.utime(path, ns=(stored.st_atime_ns, stored.st_mtime_ns))
    return after


def test_original_change_invalidates_2026_zip_and_marks_stale_run_without_rewriting_archives(
    tmp_path, monkeypatch
):
    store, original, sol_event, _ = _fixture(tmp_path, monkeypatch)
    service = TaxService(store)
    service.rebuild_fifo()
    assert not moonpay_fifo_tax_run_stale(store)
    client = TestClient(create_app(store))
    pdfs = TaxYearPdfReportService(store)
    pdf = pdfs.create(2026).manifest
    old_pdf = pdfs.get_pdf_bytes(2026, pdf.artifact_id, 1)[1]
    archive_path = "/api/v1/tax-years/2026/filing-snapshots"
    response = client.post(archive_path, json={})
    assert response.status_code == 200
    saved_zip_url = response.json()["data"]["snapshot"]["package_download_endpoint"]
    old_archive = client.get(saved_zip_url).content
    assert old_archive.startswith(b"PK")

    before = current_filing_binding(store)
    old_zip = client.get(YEAR_ZIP)
    stale_cache = client.get(YEAR_ZIP)
    assert stale_cache.headers["X-Steuerreport-Cache"] == "hit"
    assert stale_cache.content == old_zip.content
    changed_source = _replace_quote(original)
    after = current_filing_binding(store)
    assert before[0] != after[0] and before[1] == after[1]
    assert moonpay_fifo_tax_run_stale(store)
    issues = client.get("/api/v1/review/gates").json()["data"]["issues"]
    assert any(issue["code"] == STALE and issue["blocks_export"] for issue in issues)

    # Der technische Download bleibt möglich. Er weist die nötige Neuberechnung aus.
    changed_export = client.get(YEAR_ZIP)
    assert changed_export.status_code == 200
    assert changed_export.headers["X-Steuerreport-Cache"] == "miss"
    with ZipFile(BytesIO(changed_export.content)) as archive:
        manifest = json.loads(archive.read("00_Manifest/year-evidence-manifest.json"))
        member = next(name for name in archive.namelist() if name.endswith("/MoonPay_trade-history.csv"))
        assert archive.read(member) == changed_source
        assert STALE in {item["code"] for item in manifest["warnings"]}
    assert client.get(saved_zip_url).content == old_archive
    assert pdfs.get_pdf_bytes(2026, pdf.artifact_id, 1)[1] == old_pdf
    assert STALE in {
        row.code for row in pdfs.create(2026).manifest.technical_status.warnings
    }

    service.rebuild_fifo()
    assert not moonpay_fifo_tax_run_stale(store)
    lots = {lot.source_event_id: lot for lot in service.list_tax_lots()}
    assert lots[sol_event.event_id].cost_basis_eur_total == Decimal("226.00")
    assert client.get(saved_zip_url).content == old_archive


def test_mid_run_original_change_rolls_back_rebuilt_tax_tables(tmp_path, monkeypatch):
    store, original, sol_event, _ = _fixture(tmp_path, monkeypatch)
    service = TaxService(store)
    service.rebuild_fifo()
    previous_run = service.latest_summary().run_id
    rebuild = service._preview_global_fifo

    def change_original_while_calculating(*args, **kwargs):
        result = rebuild(*args, **kwargs)
        _replace_quote(original)
        return result

    monkeypatch.setattr(service, "_preview_global_fifo", change_original_while_calculating)
    with pytest.raises(ValueError, match="MoonPay-Originalbelege wurden"):
        service.rebuild_fifo()
    assert service.latest_summary().run_id == previous_run
    assert next(lot.cost_basis_eur_total for lot in service.list_tax_lots()
                if lot.source_event_id == sol_event.event_id) == Decimal("216.00")
    assert moonpay_fifo_tax_run_stale(store)


def test_explicit_camt_must_exist_and_portable_paths_preserve_original_binding(tmp_path, monkeypatch):
    store, original, _, _ = _fixture(tmp_path, monkeypatch)
    original_bank = tmp_path / "bank-original"
    original_bank.mkdir()
    xml = original_bank / "record.xml"
    xml.write_text("<Document/>", encoding="utf-8")
    monkeypatch.setenv("STEUERREPORT_SPARKASSE_CAMT_DIR", str(original_bank))
    original_state = MoonpayReceiptService(store).fifo_input_state()
    assert original_state[0] and original_state[1]

    restored_root = tmp_path / "restored"
    restored_root.mkdir()
    restored_bank = restored_root / "bank"
    restored_bank.mkdir()
    copy2(xml, restored_bank / xml.name)
    restored_history = restored_root / "same-original.csv"
    copy2(original, restored_history)
    monkeypatch.setenv("STEUERREPORT_SPARKASSE_CAMT_DIR", str(restored_bank))
    monkeypatch.setenv("STEUERREPORT_MOONPAY_TRADE_HISTORY_PATH", str(restored_history))
    restored_store = DuckDbStore(restored_root / "different-database-name.duckdb")
    assert MoonpayReceiptService(restored_store).fifo_input_state() == original_state

    monkeypatch.setenv("STEUERREPORT_SPARKASSE_CAMT_DIR", str(restored_root / "missing-bank"))
    missing = MoonpayReceiptService(store)
    assert missing.fifo_input_state()[1] is False
    assert not missing.report().strict_ready
    assert not missing.ready_cost_basis_by_event()


def test_filing_input_checks_receipt_documents_and_regular_files(tmp_path, monkeypatch):
    store, original, _, _ = _fixture(tmp_path, monkeypatch)
    service = MoonpayReceiptService(store)
    service.files_root.mkdir()
    receipt = service.files_root / "receipt.txt"
    receipt.write_text("original", encoding="utf-8")
    service.manifest_path.write_text(json.dumps({
        "schema_version": 1, "receipts": {"documented": {"document_filename": receipt.name}},
    }), encoding="utf-8")
    before = service.fifo_input_state()
    assert before[1]
    receipt.write_text("replaced", encoding="utf-8")
    assert service.fifo_input_state()[0] != before[0]
    # Eine Verzeichnisreferenz ist kein Original und darf nicht als Datei gelesen werden.
    unsafe_source = original.parent / "unexpected-dir.csv"
    unsafe_source.mkdir()
    monkeypatch.setenv("STEUERREPORT_MOONPAY_TRADE_HISTORY_PATH", str(unsafe_source))
    unsafe = MoonpayReceiptService(store)
    assert unsafe.fifo_input_state()[1] is False
    assert unsafe.trade_history_bytes("a" * 64) is None


def test_legacy_recorded_receipt_basis_with_missing_restored_inputs_is_stale(tmp_path, monkeypatch):
    store, original, _, _ = _fixture(tmp_path, monkeypatch)
    with patch.object(MoonpayReceiptService, "fifo_input_state", return_value=(None, True)):
        TaxService(store).rebuild_fifo()
    with store.connect() as con:
        assert con.execute(
            "select count(*) from tax_event_valuation_evidence where contains(entries_json, 'receipt_eur')"
        ).fetchone()[0] == 2
    original.unlink()
    assert MoonpayReceiptService(store).fifo_input_state() == (None, True)
    assert moonpay_fifo_tax_run_stale(store)
