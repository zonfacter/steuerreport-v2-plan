from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "scripts/test_run_storage_v2.py"
HEADER = b"\x00" * 8 + b"DUCK" + b"test-fixture"


def _call(*args: str | Path):
    env = os.environ.copy()
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    return subprocess.run(
        [sys.executable, str(RUNNER), *map(str, args)],
        cwd=ROOT, env=env, text=True, capture_output=True, check=False,
    )


def _test_file(tmp_path: Path, label: str, action: str) -> Path:
    path = tmp_path / f"test_{label}.py"
    path.write_text(
        f"""def test_with_databases(tmp_path):
    header = {HEADER!r}
    for filename in ('fixture-private.duckdb', 'calculation.prepared', 'rollback.duckdb'):
        (tmp_path / filename).write_bytes(header)
    evidence = tmp_path / 'audit'
    evidence.mkdir()
    (evidence / 'saved.duckdb').write_bytes(header)
    (evidence / 'original-junit.xml').write_text('<saved />')
    (tmp_path / 'unrelated.duckdb').write_text('not a database')
    {action}
""",
        encoding="utf-8",
    )
    return path


def _run(test_root: Path, generated_test: Path, expected_code: int) -> Path:
    proc = _call("run", "--root", test_root, "--", "-q", generated_test)
    assert proc.returncode == expected_code, proc.stdout + proc.stderr
    identifier = proc.stdout.splitlines()[0].removeprefix("test_run_id=")
    return test_root / identifier


def _inspect(test_root: Path):
    proc = _call("dry-run", "--root", test_root)
    assert proc.returncode == 0, proc.stderr
    assert str(test_root) not in proc.stdout
    assert "fixture-private.duckdb" not in proc.stdout
    assert "unrelated" not in proc.stdout
    return json.loads(proc.stdout)


def test_separate_successful_interrupted_failed_and_unowned_runs_preserve_evidence(tmp_path):
    test_root = tmp_path / "runs"
    passed = _test_file(tmp_path, "yes", "assert True")
    first = _run(test_root, passed, 0)
    second = _run(test_root, passed, 0)
    assert first != second
    interrupted = _run(test_root, _test_file(tmp_path, "interrupted", "raise KeyboardInterrupt"), 2)
    failed = _run(test_root, _test_file(tmp_path, "failed", "assert False"), 1)
    foreign = test_root / "foreign-existing"
    foreign.mkdir()
    (foreign / "rollback.duckdb").write_bytes(HEADER)
    original = {
        path: hashlib.sha256(path.read_bytes()).digest()
        for folder in test_root.iterdir()
        for path in folder.rglob("*")
        if path.is_file()
    }

    report = _inspect(test_root)
    assert report["mode"] == "read_only"
    assert report["unowned_entries"] == 1
    assert report["candidate_bytes"] == 4 * len(HEADER)
    by_id = {row["run_id"]: row for row in report["runs"]}
    assert by_id[interrupted.name]["status"] == "interrupted"
    assert by_id[interrupted.name]["candidates"] == []
    assert by_id[failed.name]["status"] == "failed"
    assert by_id[failed.name]["candidates"] == []
    for path in (first, second):
        item = by_id[path.name]
        assert item["status"] == "passed_with_preserved_junit"
        assert {candidate["purpose"] for candidate in item["candidates"]} == {
            "fixture_database", "prepared_calculation_database",
        }
        manifest = json.loads((path / "test-run.json").read_text())
        assert manifest["state"] == "passed"
        junit = path / "evidence" / "junit.xml"
        assert manifest["junit"]["sha256"] == hashlib.sha256(junit.read_bytes()).hexdigest()

    assert set(original) == {path for path in test_root.rglob("*") if path.is_file()}
    assert all(hashlib.sha256(path.read_bytes()).digest() == digest for path, digest in original.items())


def test_changed_artifact_extra_files_and_missing_junit_are_retained(tmp_path):
    test_root = tmp_path / "runs"
    ok = _run(test_root, _test_file(tmp_path, "ok", "assert True"), 0)
    prepared = next(ok.rglob("calculation.prepared"))
    prepared.write_bytes(HEADER + b" replacement")
    (prepared.parent / "later.duckdb").write_bytes(HEADER)
    report = _inspect(test_root)["runs"][0]
    assert report["status"] == "passed_with_preserved_junit"
    assert [item["purpose"] for item in report["candidates"]] == ["fixture_database"]
    assert [item["reason"] for item in report["retained"]] == ["changed_or_unavailable"]
    (ok / "evidence" / "junit.xml").write_text("<modified />", encoding="utf-8")
    report = _inspect(test_root)["runs"][0]
    assert report["status"] == "junit_changed_or_missing"
    assert report["candidates"] == []


def test_dry_run_does_not_follow_links_or_trust_unfinished_manifest(tmp_path):
    test_root = tmp_path / "runs"
    ok = _run(test_root, _test_file(tmp_path, "unchanged", "assert True"), 0)
    manifest_path = ok / "test-run.json"
    prepared = next(ok.rglob("calculation.prepared"))
    other = tmp_path / "outside.duckdb"
    other.write_bytes(HEADER)
    prepared.unlink()
    try:
        prepared.symlink_to(other)
    except OSError:
        # Manche Windows-Hosts erlauben keine Dateilinks. Dort bleibt der
        # ursprünglich erfasste, inzwischen fehlende Kandidat erhalten.
        assert not prepared.exists()
    report = _inspect(test_root)["runs"][0]
    assert [item["purpose"] for item in report["candidates"]] == ["fixture_database"]
    assert [item["reason"] for item in report["retained"]] == ["changed_or_unavailable"]
    assert other.read_bytes() == HEADER

    manifest = json.loads(manifest_path.read_text())
    manifest["state"] = "running_or_aborted"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    report = _inspect(test_root)["runs"][0]
    assert report["status"] == "running_or_aborted"
    assert report["candidates"] == []


def test_runner_uses_fixture_environment_and_overrides_configured_pytest_storage(tmp_path, monkeypatch):
    test_root = tmp_path / "runs"
    foreign = tmp_path / "foreign-existing"
    foreign.mkdir()
    capture = foreign / "original.xml"
    capture.write_text("<original />")
    config = tmp_path / "pytest.ini"
    config.write_text(
        f'[pytest]\naddopts = --basetemp="{foreign.as_posix()}" --junitxml="{capture.as_posix()}"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTEST_ADDOPTS", "--unknown-option-must-not-be-inherited")
    inherited = (
        "STEUERREPORT_V2_SECRET_VAULT_KEY_FILE", "STEUERREPORT_IMPORT_ROOT",
        "STEUERREPORT_TEST_PRUNE_PASSED_DBS", "STEUERREPORT_ENABLE_PRIVATE_REFERENCE_TESTS",
        "OPENAI_API_KEY", "BINANCE_API_SECRET", "UNKNOWN_PROVIDER_API_TOKEN",
    )
    for key in inherited:
        monkeypatch.setenv(key, "private-fixture-must-not-be-inherited")
    for key in ("STEUERREPORT_V2_DB", "STEUERREPORT_STATE_DIR", "STEUERREPORT_USERTRANSFER_ROOT",
                "STEUERREPORT_PRIVATE_PROFILE", "STEUERREPORT_PRIVATE_CONFIG_DIR"):
        monkeypatch.setenv(key, str(foreign))

    test = tmp_path / "test_env.py"
    test.write_text(f"""import os
from pathlib import Path

def test_fixture_environment(tmp_path):
    for key in {inherited!r}:
        assert key not in os.environ
    assert Path.home().is_absolute()
    runtime = Path(os.environ["TMPDIR"])
    assert tmp_path.is_relative_to(runtime)
    assert Path(os.environ["STEUERREPORT_USERTRANSFER_ROOT"]) == runtime / "imports"
    assert Path(os.environ["STEUERREPORT_PRIVATE_CONFIG_DIR"]) == runtime / "configs"
    assert Path(os.environ["STEUERREPORT_STATE_DIR"]) == runtime / "state"
    assert Path(os.environ["STEUERREPORT_V2_DB"]) == runtime / "fixture.duckdb"
    assert Path(os.environ["STEUERREPORT_PRIVATE_PROFILE"]).name == "fixture_profile.json"
""", encoding="utf-8")
    proc = _call("run", "--root", test_root, "--", "-c", config, "-q", test)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert list(foreign.iterdir()) == [capture]
    assert capture.read_text() == "<original />"
    assert _inspect(test_root)["runs"][0]["status"] == "passed_with_preserved_junit"


@pytest.mark.parametrize("argument", ["--basetemp=outside", "--junitxml=outside", "--junit-xml=outside"])
def test_storage_arguments_cannot_override_owned_paths(tmp_path, argument):
    path = tmp_path / "must-not-be-created"
    proc = _call("run", "--root", path, "--", argument)
    assert proc.returncode == 2
    assert not path.exists()


def test_opt_in_prunes_only_each_successful_runs_recorded_databases(tmp_path):
    test_root = tmp_path / "runs"
    passed = _test_file(tmp_path, "yes_prune", "assert True")
    for _ in range(2):
        run = _call("run", "--root", test_root, "--prune-passed-dbs", "--", "-q", passed)
        assert run.returncode == 0, run.stdout + run.stderr
        assert "pruned_test_databases=2" in run.stdout
        path = test_root / run.stdout.splitlines()[0].removeprefix("test_run_id=")
        manifest = json.loads((path / "test-run.json").read_text())
        assert len(manifest["removed_artifacts"]) == 2
        assert not list(path.rglob("calculation.prepared"))
        for kept in ("saved.duckdb", "rollback.duckdb", "unrelated.duckdb", "original-junit.xml"):
            assert list(path.rglob(kept)), kept
        junit = path / "evidence" / "junit.xml"
        assert manifest["junit"]["sha256"] == hashlib.sha256(junit.read_bytes()).hexdigest()

    failed = _call("run", "--root", test_root, "--prune-passed-dbs", "--", "-q",
                   _test_file(tmp_path, "no_prune", "assert False"))
    assert failed.returncode == 1
    failed_path = test_root / failed.stdout.splitlines()[0].removeprefix("test_run_id=")
    assert list(failed_path.rglob("calculation.prepared"))
    report = _inspect(test_root)
    assert report["candidate_bytes"] == 0
    by_id = {row["run_id"]: row for row in report["runs"]}
    assert by_id[failed_path.name]["status"] == "failed"
    assert all(len(entry["pruned_artifacts"]) == 2 for key, entry in by_id.items() if key != failed_path.name)


def test_ci_pruning_keeps_databases_when_a_teardown_fails(tmp_path):
    child = tmp_path / "isolated_suite"
    child.mkdir()
    (child / "conftest.py").write_bytes((ROOT / "tests/conftest.py").read_bytes())
    (child / "test_fixture.py").write_text(f"""
import pytest

@pytest.mark.parametrize("teardown_fails", [False, True])
def test_fixture(tmp_path, request, teardown_fails):
    label = "bad" if teardown_fails else "good"
    (tmp_path / f"{{label}}.duckdb").write_bytes({HEADER!r})
    (tmp_path / "calculation.prepared").write_bytes({HEADER!r})
    (tmp_path / "audit").mkdir()
    (tmp_path / "audit" / f"{{label}}-original.duckdb").write_bytes({HEADER!r})
    def finish():
        assert not teardown_fails
    request.addfinalizer(finish)
""", encoding="utf-8")
    state = tmp_path / "child_state"
    env = os.environ | {"PYTHONPATH": str(ROOT), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
                        "STEUERREPORT_TEST_PRUNE_PASSED_DBS": "1"}
    proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                           f"--basetemp={state}", str(child)], cwd=ROOT, env=env,
                          text=True, capture_output=True, check=False)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "2 passed, 1 error" in proc.stdout
    assert not list(state.rglob("good.duckdb"))
    assert list(state.rglob("bad.duckdb"))
    assert len(list(state.rglob("calculation.prepared"))) == 1
    assert len(list(state.rglob("*-original.duckdb"))) == 2
