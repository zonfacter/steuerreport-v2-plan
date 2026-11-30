from datetime import datetime, timezone
import hashlib
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from steuerreport_v2.api.app import create_app
from steuerreport_v2.contracts.admin import AdminSettingWrite
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain import ai_changes, helium_fifo
from steuerreport_v2.domain.filing_binding import (
    BINDING_VERSION,
    current_filing_binding,
    snapshot_binding_status,
)
from steuerreport_v2.domain.review import ReviewService
from steuerreport_v2.domain.tax import TaxService
from steuerreport_v2.domain.tax_methodology import TaxMethodologyService
from steuerreport_v2.domain.wallet_fifo_runs import WalletFifoParallelRunService


@pytest.fixture(autouse=True)
def isolated_fingerprint_files(tmp_path, monkeypatch):
    monkeypatch.setattr(ai_changes, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("STEUERREPORT_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("STEUERREPORT_PRIVATE_CONFIG_DIR", str(tmp_path / "config"))


def _snapshot(store):
    binding, run_id = current_filing_binding(store)
    return SimpleNamespace(
        binding_version=BINDING_VERSION,
        input_binding_sha256=binding,
        latest_tax_run_id=run_id,
    )


def _record_run_binding(store, binding, run_id, *, funded=True):
    marker = {"input_binding_sha256": binding, "run_id": run_id}
    if not funded:
        marker["funding_complete"] = False
    store.upsert_admin_setting(AdminSettingWrite(
        key=helium_fifo.HELIUM_FIFO_RUN_BINDING_KEY,
        value_json=json.dumps(marker),
    ))


def test_helium_filing_needs_complete_proofs_and_the_latest_tax_run(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    state = (None, True)
    monkeypatch.setattr(helium_fifo, "helium_fifo_input_state", lambda: state)
    TaxService(store).rebuild_fifo()
    legacy = _snapshot(store)
    assert snapshot_binding_status(store, legacy) == "current"

    state = ("1" * 64, True)
    new_proof = _snapshot(store)
    assert new_proof.input_binding_sha256 != legacy.input_binding_sha256
    assert snapshot_binding_status(store, new_proof) == "stale"

    _record_run_binding(store, state[0], "different-run")
    assert snapshot_binding_status(store, _snapshot(store)) == "stale"
    _record_run_binding(store, state[0], new_proof.latest_tax_run_id)
    bound = _snapshot(store)
    assert snapshot_binding_status(store, bound) == "current"

    state = (state[0], False)
    assert snapshot_binding_status(store, bound) == "stale"
    issue = next(
        issue for issue in ReviewService(store).gate().issues
        if issue.code == "helium_fifo_recalculation_required"
    )
    assert issue.blocks_export
    assert issue.scope == "helium_fifo:calculation"

    state = (state[0], True)
    _record_run_binding(store, state[0], bound.latest_tax_run_id, funded=False)
    assert snapshot_binding_status(store, _snapshot(store)) == "current"
    issue = next(
        issue for issue in ReviewService(store).gate().issues
        if issue.code == "helium_fifo_source_inventory_incomplete"
    )
    assert issue.blocks_export
    assert issue.tax_year is None
    assert TaxMethodologyService(store).write_bmf_filing_readiness_snapshot(
        output_dir=tmp_path / "filing",
    ).is_file()

    state = ("2" * 64, True)
    assert snapshot_binding_status(store, _snapshot(store)) == "stale"
    state = (None, True)
    assert snapshot_binding_status(store, _snapshot(store)) == "stale"
    TaxService(store).rebuild_fifo()
    assert snapshot_binding_status(store, _snapshot(store)) == "current"


def test_helium_refresh_rejects_rebinding_an_old_run(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    output_dir = tmp_path / "filing"
    monkeypatch.setattr(TaxMethodologyService, "DEFAULT_BMF_FILING_READINESS_DIR", output_dir)
    TaxService(store).rebuild_fifo()
    monkeypatch.setattr(helium_fifo, "helium_fifo_input_state", lambda: ("3" * 64, False))
    current = _snapshot(store)

    response = TestClient(create_app(store)).post(
        "/api/v1/tax-methodology/bmf-filing-readiness-snapshot",
        json={
            "scope": "years_2021_2026",
            "expected_input_binding_sha256": current.input_binding_sha256,
            "expected_latest_tax_run_id": current.latest_tax_run_id,
        },
    )
    assert response.status_code == 409
    assert response.json()["errors"][0]["code"] == "helium_fifo_recalculation_required"
    assert not output_dir.exists()


def test_wallet_run_fingerprint_tracks_helium_inputs_not_the_tax_run_marker(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    state = (None, True)
    monkeypatch.setattr(helium_fifo, "helium_fifo_input_state", lambda: state)
    service = WalletFifoParallelRunService(store)
    cutoff = datetime(2025, 12, 31, tzinfo=timezone.utc)
    baseline = service.input_fingerprint(cutoff)

    state = ("4" * 64, True)
    with_proof = service.input_fingerprint(cutoff)
    assert with_proof.digest != baseline.digest
    assert with_proof.component_sha256["helium_fifo_proofs"] == state[0]
    _record_run_binding(store, state[0], "run-one")
    assert service.input_fingerprint(cutoff).digest == with_proof.digest

    state = ("5" * 64, False)
    assert service.input_fingerprint(cutoff).digest != with_proof.digest
    state = (None, True)
    assert service.input_fingerprint(cutoff).digest == baseline.digest


def test_filing_fingerprint_tracks_only_exact_helium_originals(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    manifest_name, originals_name = helium_fifo.HELIUM_FIFO_CONFIG_INPUTS
    manifest = tmp_path / "config" / manifest_name
    originals = manifest.parent / originals_name
    originals.mkdir(parents=True)
    baseline = current_filing_binding(store)

    original = json.dumps({"result": {
        "meta": {"err": None, "preTokenBalances": [], "postTokenBalances": []},
        "slot": 1,
        "blockTime": 1,
        "transaction": {
            "signatures": ["test"],
            "message": {"accountKeys": [], "instructions": []},
        },
    }}).encode()
    deposit_sha = hashlib.sha256(original).hexdigest()
    manifest.write_text(json.dumps({
        "version": 1,
        "positions": [{
            "deposit_event_id": "deposit",
            "withdrawal_event_id": "withdrawal",
            "asset": "IOT",
            "deposit_sha256": deposit_sha,
            "withdrawal_sha256": "6" * 64,
        }],
    }), encoding="utf-8")
    missing = current_filing_binding(store)
    assert missing != baseline

    (originals / f"{'9' * 64}.json").write_bytes(b"not referenced")
    assert current_filing_binding(store) == missing

    deposit_blob = originals / f"{deposit_sha}.json"
    deposit_blob.write_bytes(original)
    with_deposit = current_filing_binding(store)
    assert with_deposit != missing

    deposit_blob.write_bytes(b"tampered original")
    assert current_filing_binding(store) not in (with_deposit, missing)
    deposit_blob.unlink()
    assert current_filing_binding(store) == missing
