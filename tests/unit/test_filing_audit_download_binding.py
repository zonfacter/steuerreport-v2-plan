"""Unabhaengige Downloadbindung mit echten isolierten DuckDB-/Archivdaten.

Keine steuerliche Gesamtprobe: Geprueft wird, dass ein Download den bewusst
angezeigten Bericht liefert oder den zwischenzeitlich geaenderten Stand sperrt.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from steuerreport_v2.api.app import create_app
from steuerreport_v2.contracts.admin import AdminSettingWrite
from steuerreport_v2.contracts.tax_filing_snapshots import (
    TaxFilingSnapshotCaptureRequest,
)
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.tax_filing_audit import TaxFilingAuditService

YEAR = 2025
ROOT = f"/api/v1/tax-years/{YEAR}/filing-audit-report"
ORIGIN = "http://localhost:5174"


def _reference_package() -> bytes:
    """Feste Null-Summary ist nur Archivfixture, kein erwartetes Steuerergebnis."""
    summary_name = f"02_Steuerliche_CSVs/tax-year-{YEAR}-filing-summary.json"
    summary = json.dumps({
        "year": YEAR,
        "generated_at": "2026-01-02T10:00:00+00:00",
        "export_ready": False,
        "taxable_private_disposals_eur": "0",
        "taxable_disposal_proceeds_eur": "0",
        "acquisition_cost_eur": "0",
        "rewards_mining_staking_income_eur": "0",
        "derivative_pnl_eur": "0",
        "tax_free_private_disposals_eur": "0",
        "tax_free_lines_count": 0,
    }).encode("utf-8")
    manifest = {
        "year": YEAR,
        "generated_at": "2026-01-02T10:00:00+00:00",
        "files": [{
            "path": summary_name,
            "source_endpoint": f"/api/v1/tax-years/{YEAR}/filing-summary",
            "size_bytes": len(summary),
            "sha256": hashlib.sha256(summary).hexdigest(),
        }],
    }
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("00_Manifest/year-evidence-manifest.json", json.dumps(manifest))
        archive.writestr(summary_name, summary)
    return result.getvalue()


def _files(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*") if path.is_file()
    } if root.exists() else {}


@pytest.fixture
def case(tmp_path, monkeypatch):
    monkeypatch.setenv("STEUERREPORT_CORS_ORIGINS", ORIGIN)
    store = DuckDbStore(tmp_path / "synthetic-download-binding.duckdb")
    service = TaxFilingAuditService(store)
    service.snapshots.capture_package(
        year=YEAR,
        package_bytes=_reference_package(),
        request=TaxFilingSnapshotCaptureRequest(state="reference"),
        source_kind="synthetic-download-test",
    )
    store.upsert_admin_setting(AdminSettingWrite(
        key="synthetic.download.input", value_json="1",
    ))
    client = TestClient(create_app(store))
    return store, service, client


@pytest.mark.parametrize("suffix", [".json", ".md"])
def test_bound_download_is_exactly_the_displayed_immutable_report(case, suffix):
    store, service, client = case
    displayed_response = client.get(ROOT, headers={"Origin": ORIGIN})
    assert displayed_response.status_code == 200
    assert displayed_response.headers["cache-control"] == "no-store"
    displayed = displayed_response.json()["data"]
    json_path = service.archive_root / str(YEAR) / (displayed["report_id"] + ".json")
    assert displayed_response.headers["x-steuerreport-audit-json-sha256"] == (
        hashlib.sha256(json_path.read_bytes()).hexdigest()
    )
    displayed_exposed = {
        value.strip().lower()
        for value in displayed_response.headers["access-control-expose-headers"].split(",")
    }
    assert {
        "x-steuerreport-audit-report-id", "x-steuerreport-audit-json-sha256",
    } <= displayed_exposed
    before_database = store.path.read_bytes()
    before_files = _files(service.archive_root)

    response = client.get(
        ROOT + suffix, params={"expected_report_id": displayed["report_id"]},
        headers={"Origin": ORIGIN},
    )

    assert response.status_code == 200
    assert response.headers["x-steuerreport-audit-immutable"] == "true"
    assert response.headers["x-steuerreport-audit-report-id"] == displayed["report_id"]
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["access-control-allow-origin"] == ORIGIN
    exposed = {
        value.strip().lower()
        for value in response.headers["access-control-expose-headers"].split(",")
    }
    assert {
        "x-steuerreport-audit-report-id", "x-steuerreport-audit-json-sha256",
    } <= exposed
    expected_path = service.archive_root / str(YEAR) / (displayed["report_id"] + suffix)
    assert response.content == expected_path.read_bytes()
    assert displayed["report_id"] + suffix in response.headers["content-disposition"]
    if suffix == ".json":
        assert response.json() == displayed
        assert response.headers["x-steuerreport-audit-sha256"] == displayed["report_content_sha256"]
    else:
        assert hashlib.sha256(response.content).hexdigest() == displayed["markdown_content_sha256"]
    assert store.path.read_bytes() == before_database
    assert _files(service.archive_root) == before_files


@pytest.mark.parametrize("suffix", [".json", ".md"])
def test_changed_input_rejects_old_id_without_publishing_another_report(case, suffix):
    store, service, client = case
    shown_response = client.get(ROOT)
    assert shown_response.status_code == 200
    shown_id = shown_response.json()["data"]["report_id"]
    with store.connect() as connection:
        original_count = connection.execute("select count(*) from admin_settings").fetchone()[0]
    store.upsert_admin_setting(AdminSettingWrite(
        key="synthetic.download.input", value_json="2",
    ))
    with store.connect() as connection:
        assert connection.execute("select count(*) from admin_settings").fetchone()[0] == original_count
    before_database = store.path.read_bytes()
    before_files = _files(service.archive_root)

    response = client.get(ROOT + suffix, params={"expected_report_id": shown_id})

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "filing_audit_report_changed"
    assert store.path.read_bytes() == before_database
    assert _files(service.archive_root) == before_files
    latest = service.build(YEAR, materialize=False)
    assert latest.report_id != shown_id
    assert not (service.archive_root / str(YEAR) / (latest.report_id + suffix)).exists()


@pytest.mark.parametrize("suffix", [".json", ".md"])
@pytest.mark.parametrize("foreign_kind", ["other_year", "unknown_same_year"])
def test_foreign_id_cannot_select_a_different_report(case, suffix, foreign_kind):
    store, service, client = case
    foreign_id = (
        service.build(2024, materialize=False).report_id
        if foreign_kind == "other_year" else "tax-filing-audit-2025-" + "0" * 24
    )
    before_database = store.path.read_bytes()
    assert not service.archive_root.exists()

    response = client.get(ROOT + suffix, params={"expected_report_id": foreign_id})

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "filing_audit_report_changed"
    assert store.path.read_bytes() == before_database
    assert not service.archive_root.exists()


@pytest.mark.parametrize("suffix", [".json", ".md"])
@pytest.mark.parametrize("expected_id", [
    "",
    "pending",
    "../tax-filing-audit-2025-" + "a" * 24,
    "tax-filing-audit-2025-" + "a" * 23,
    "tax-filing-audit-2025-" + "a" * 25,
    "tax-filing-audit-2025-" + "G" * 24,
    "tax-filing-audit-2025-" + "a" * 24 + "\n",
])
def test_malformed_binding_is_rejected_before_build_or_materialization(case, suffix, expected_id):
    store, service, client = case
    before_database = store.path.read_bytes()
    assert not service.archive_root.exists()

    response = client.get(ROOT + suffix, params={"expected_report_id": expected_id})

    assert response.status_code == 422
    assert store.path.read_bytes() == before_database
    assert not service.archive_root.exists()


@pytest.mark.parametrize("suffix", [".json", ".md"])
def test_legacy_download_without_binding_remains_available(case, suffix):
    store, service, client = case
    before_database = store.path.read_bytes()

    response = client.get(ROOT + suffix)

    assert response.status_code == 200
    assert response.headers["x-steuerreport-audit-immutable"] == "true"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-steuerreport-audit-report-id"].startswith(
        "tax-filing-audit-2025-",
    )
    assert store.path.read_bytes() == before_database
    assert len(list((service.archive_root / str(YEAR)).glob("*.json"))) == 2
    assert len(list((service.archive_root / str(YEAR)).glob("*.md"))) == 1


@pytest.mark.parametrize("suffix", [".json", ".md"])
def test_matching_id_does_not_bypass_existing_artifact_integrity_checks(case, suffix):
    store, service, client = case
    shown = client.get(ROOT).json()["data"]
    archive_file = service.archive_root / str(YEAR) / (shown["report_id"] + suffix)
    archive_file.chmod(0o644)
    damaged = archive_file.read_bytes() + b"\nsynthetic-tampering\n"
    archive_file.write_bytes(damaged)
    before_database = store.path.read_bytes()
    before_files = _files(service.archive_root)

    response = client.get(ROOT + suffix, params={"expected_report_id": shown["report_id"]})

    assert response.status_code == 409
    assert store.path.read_bytes() == before_database
    assert archive_file.read_bytes() == damaged
    assert _files(service.archive_root) == before_files


@pytest.mark.parametrize("suffix", [".json", ".md"])
def test_bound_download_does_not_initialize_a_missing_financial_database(tmp_path, suffix):
    path = tmp_path / "not-initialized" / "synthetic.duckdb"
    store = DuckDbStore(path)
    service = TaxFilingAuditService(store)
    client = TestClient(create_app(store))
    assert not path.exists()

    response = client.get(
        ROOT + suffix,
        params={"expected_report_id": "tax-filing-audit-2025-" + "a" * 24},
    )

    assert response.status_code in {404, 409}
    assert not path.exists()
    assert not path.with_suffix(path.suffix + ".wal").exists()
    assert not service.archive_root.exists()
