"""Archivzeitpunkte bleiben unabhaengig von der DuckDB-Sessionzone UTC.

Neun feste Datum-/Sessionfaelle mit echten DB-Schreib- und API-Lesewegen.
Die unveraenderlichen Originalpakete werden dabei nicht nachtraeglich korrigiert.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from steuerreport_v2.api.app import create_app
from steuerreport_v2.contracts.tax_filing_snapshots import (
    TaxFilingSnapshotCaptureRequest,
)
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.tax_filing_snapshots import TaxFilingSnapshotService


def _package(generated_at: str) -> bytes:
    summary_name = "02_Steuerliche_CSVs/tax-year-2025-filing-summary.json"
    summary = json.dumps({
        "year": 2025,
        "generated_at": generated_at,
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
        "year": 2025,
        "generated_at": generated_at,
        "files": [{
            "path": summary_name,
            "size_bytes": len(summary),
            "sha256": hashlib.sha256(summary).hexdigest(),
            "source_endpoint": "/api/v1/tax-years/2025/filing-summary",
        }],
    }
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("00_Manifest/year-evidence-manifest.json", json.dumps(manifest))
        archive.writestr(summary_name, summary)
    return result.getvalue()


@pytest.mark.parametrize("session_zone", ["UTC", "Europe/Berlin", "America/New_York"])
@pytest.mark.parametrize(
    "input_time, expected_database, expected_utc, expected_berlin",
    [
        (
            "2026-07-05T10:31:21+00:00",
            datetime(2026, 7, 5, 10, 31, 21),
            "2026-07-05T10:31:21+00:00",
            "2026-07-05T12:31:21+02:00",
        ),
        (
            "2026-07-05T16:01:21+05:30",
            datetime(2026, 7, 5, 10, 31, 21),
            "2026-07-05T10:31:21+00:00",
            "2026-07-05T12:31:21+02:00",
        ),
        (
            "2026-01-05T05:31:21-05:00",
            datetime(2026, 1, 5, 10, 31, 21),
            "2026-01-05T10:31:21+00:00",
            "2026-01-05T11:31:21+01:00",
        ),
    ],
    ids=["utc-sommer", "offset-sommer", "offset-winter"],
)
def test_snapshot_timestamp_does_not_follow_session_timezone(
    tmp_path, monkeypatch, session_zone, input_time,
    expected_database, expected_utc, expected_berlin,
):
    store = DuckDbStore(tmp_path / "synthetic-snapshot-time.duckdb")
    original_connect = store.connect

    def zoned_connect():
        connection = original_connect()
        try:
            # Ausschliesslich feste Parameter aus der obigen Testliste.
            connection.execute(f"SET TimeZone = '{session_zone}'")
        except Exception:
            connection.close()
            raise
        return connection

    monkeypatch.setattr(store, "connect", zoned_connect)
    service = TaxFilingSnapshotService(store)
    old_package = _package("2025-12-01T03:04:05+00:00")
    previous = service.capture_package(
        year=2025,
        package_bytes=old_package,
        request=TaxFilingSnapshotCaptureRequest(state="reference"),
        source_kind="synthetic-time-test",
    ).snapshot
    with store.connect() as connection:
        previous_row = connection.execute(
            "select * from tax_filing_snapshots where snapshot_id = ?",
            [previous.snapshot_id],
        ).fetchone()
    original_archives = {
        path: path.read_bytes() for path in service.archive_root.rglob("*.zip")
    }
    assert original_archives

    package = _package(input_time)
    captured = service.capture_package(
        year=2025,
        package_bytes=package,
        request=TaxFilingSnapshotCaptureRequest(state="reference"),
        source_kind="synthetic-time-test",
    ).snapshot

    with store.connect() as connection:
        assert connection.execute("select current_setting('TimeZone')").fetchone()[0] == session_zone
        stored_time = connection.execute(
            "select package_generated_at from tax_filing_snapshots where snapshot_id = ?",
            [captured.snapshot_id],
        ).fetchone()[0]
        assert connection.execute(
            "select * from tax_filing_snapshots where snapshot_id = ?",
            [previous.snapshot_id],
        ).fetchone() == previous_row
    assert stored_time == expected_database
    assert stored_time.tzinfo is None
    assert captured.package_generated_at == expected_utc
    assert captured.package_generated_at_europe_berlin == expected_berlin

    response = TestClient(create_app(store)).get("/api/v1/tax-years/2025/filing-snapshots")
    assert response.status_code == 200
    listed = next(
        item for item in response.json()["data"]["snapshots"]
        if item["snapshot_id"] == captured.snapshot_id
    )
    assert listed["package_generated_at"] == expected_utc
    assert listed["package_generated_at_europe_berlin"] == expected_berlin
    assert listed["integrity_status"] == "verified"
    assert service.read_package(captured.snapshot_id) == package
    assert service.read_package(previous.snapshot_id) == old_package
    assert captured.package_sha256 == hashlib.sha256(package).hexdigest()
    assert all(path.read_bytes() == content for path, content in original_archives.items())
    with store.connect() as connection:
        assert connection.execute(
            "select * from tax_filing_snapshots where snapshot_id = ?",
            [previous.snapshot_id],
        ).fetchone() == previous_row
