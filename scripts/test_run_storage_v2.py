"""Erfasst temporäre Datenbanken eines eigenen Testlaufs und prüft sie lesend."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
from uuid import uuid4


VERSION = 1
PROJECT = Path(__file__).resolve().parents[1]
RUN_PATTERN = re.compile(r"pytest-[a-f0-9]{32}")
MANIFEST = "test-run.json"
RUNTIME = "runtime"
JUNIT = "evidence/junit.xml"
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
SAFE_ENVIRONMENT = {
    "COMSPEC", "LANG", "LC_ALL", "LC_CTYPE", "PATH", "PATHEXT", "SYSTEMDRIVE", "SYSTEMROOT", "TZ", "WINDIR",
    "HOMEDRIVE", "HOMEPATH", "USERPROFILE", "PYTEST_DISABLE_PLUGIN_AUTOLOAD", "PYTHONIOENCODING", "PYTHONUTF8",
}
PRESERVED_PATH_TERMS = {
    "archive", "archives", "audit", "backup", "backups", "evidence", "junit", "original", "originals",
    "production", "raw", "report", "reports", "restore", "rollback",
}


def _stat(path: Path, *, directory: bool = False) -> os.stat_result:
    result = path.lstat()
    reparse = getattr(result, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if reparse or not (stat.S_ISDIR(result.st_mode) if directory else stat.S_ISREG(result.st_mode)):
        raise ValueError("unexpected_path_type")
    if not directory and result.st_nlink != 1:
        raise ValueError("unexpected_path_link_count")
    return result


def _identity(result: os.stat_result) -> list[int]:
    return [result.st_dev, result.st_ino]


def _fingerprint(result: os.stat_result) -> list[int]:
    return [*_identity(result), result.st_size, result.st_mtime_ns, result.st_ctime_ns]


def _location(run: Path, relative: str, *, directory: bool = False) -> Path:
    path = PurePosixPath(relative)
    if path.is_absolute() or "\\" in relative or ":" in relative or ".." in path.parts or path.as_posix() != relative:
        raise ValueError("unexpected_path_reference")
    base = run
    for i, component in enumerate(path.parts, start=1):
        base /= component
        _stat(base, directory=i < len(path.parts) or directory)
    return base


def _is_preserved(component: str) -> bool:
    return bool(set(re.findall(r"[a-z]+", component.lower())) & PRESERVED_PATH_TERMS)


def _purpose(path: PurePosixPath) -> str | None:
    if not path.parts or path.parts[0] != RUNTIME or any(_is_preserved(part) for part in path.parts[1:]):
        return None
    if path.name == "calculation.prepared":
        return "prepared_calculation_database"
    if path.suffix.lower() == ".duckdb":
        return "fixture_database"
    return None


def _database_stamp(path: Path) -> list[int]:
    expected = _fingerprint(_stat(path))
    with path.open("rb") as stream:
        if _fingerprint(os.fstat(stream.fileno())) != expected or stream.read(12)[8:12] != b"DUCK":
            raise ValueError("not_an_identified_test_database")
    if _fingerprint(_stat(path)) != expected:
        raise ValueError("artifact_changed_during_inventory")
    return expected


def _junit_reference(run: Path) -> dict:
    path = _location(run, JUNIT)
    before = _fingerprint(_stat(path))
    with path.open("rb") as stream:
        if _fingerprint(os.fstat(stream.fileno())) != before:
            raise ValueError("junit_changed_during_inventory")
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if not before[2] or _fingerprint(_stat(path)) != before:
        raise ValueError("invalid_junit_artifact")
    return {"fingerprint": before, "sha256": digest}


def _artifact_reference(run: Path, relative: str) -> str:
    return hashlib.sha256(f"{run.name}/{relative}".encode()).hexdigest()[:16]


def _runtime_databases(runtime: Path):
    _stat(runtime, directory=True)
    for directory, children, files in os.walk(runtime, followlinks=False):
        root = Path(directory)
        allowed_children = []
        for child in children:
            if _is_preserved(child):
                continue
            try:
                _stat(root / child, directory=True)
            except (OSError, ValueError):
                continue
            allowed_children.append(child)
        children[:] = allowed_children
        for name in files:
            relative = (root / name).relative_to(runtime).as_posix()
            purpose = _purpose(PurePosixPath(RUNTIME, relative))
            if purpose is None:
                continue
            try:
                stamp = _database_stamp(_location(runtime, relative))
            except (OSError, ValueError):
                continue
            yield relative, purpose, stamp


def _fixture_databases(run: Path) -> list[dict]:
    runtime = _location(run, RUNTIME, directory=True)
    result = []
    for relative, purpose, stamp in _runtime_databases(runtime):
        path = f"{RUNTIME}/{relative}"
        result.append({
            "artifact": _artifact_reference(run, path), "path": path,
            "purpose": purpose, "fingerprint": stamp,
        })
    return sorted(result, key=lambda row: row["path"])


def _remove_unchanged_database(root: Path, relative: str, expected: list[int]) -> bool:
    try:
        path = _location(root, relative)
        if _database_stamp(path) != expected:
            return False
        path.unlink()
    except (OSError, ValueError):
        return False
    return True


def prune_fixture_databases(runtime: Path) -> None:
    """Prune disposable database files below one completed synthetic fixture."""
    try:
        for relative, _, stamp in _runtime_databases(runtime):
            _remove_unchanged_database(runtime, relative, stamp)
    except (OSError, ValueError):
        return  # The fixture directory is already gone or was replaced.


def _write_manifest(run: Path, manifest: dict) -> None:
    temporary = run / f".manifest-{uuid4().hex}.tmp"
    data = json.dumps(manifest, ensure_ascii=True, sort_keys=True).encode("utf-8")
    if len(data) > MAX_MANIFEST_BYTES:
        raise ValueError("manifest_too_large")
    with os.fdopen(os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(run / MANIFEST)


def _read_manifest(run: Path) -> dict:
    expected = _fingerprint(_stat(run / MANIFEST))
    if not 0 < expected[2] <= MAX_MANIFEST_BYTES:
        raise ValueError("invalid_manifest_size")
    with (run / MANIFEST).open("rb") as stream:
        if _fingerprint(os.fstat(stream.fileno())) != expected:
            raise ValueError("manifest_changed_during_inventory")
        raw = stream.read(MAX_MANIFEST_BYTES + 1)
    if len(raw) != expected[2] or _fingerprint(_stat(run / MANIFEST)) != expected:
        raise ValueError("manifest_changed_during_inventory")
    manifest = json.loads(raw)
    if (not isinstance(manifest, dict) or type(manifest.get("version")) is not int
            or manifest["version"] != VERSION or manifest.get("run_id") != run.name):
        raise ValueError("invalid_manifest_binding")
    if manifest.get("run_directory") != _identity(_stat(run, directory=True)):
        raise ValueError("run_directory_replaced")
    if manifest.get("runtime_directory") != _identity(_stat(run / RUNTIME, directory=True)):
        raise ValueError("runtime_directory_replaced")
    return manifest


def _validate_pytest_args(pytest_args: list[str]) -> None:
    for arg in pytest_args:
        if arg == "--" or arg.split("=", 1)[0] in {"--basetemp", "--junitxml", "--junit-xml"}:
            raise ValueError("pytest_storage_arguments_are_managed")


def _test_environment(runtime: Path) -> dict[str, str]:
    imports = runtime / "imports"
    configs = runtime / "configs"
    imports.mkdir(mode=0o700)
    configs.mkdir(mode=0o700)
    env = {key: value for key, value in os.environ.items() if key.upper() in SAFE_ENVIRONMENT}
    env.update({
        "TMP": str(runtime),
        "TEMP": str(runtime),
        "TMPDIR": str(runtime),
        "STEUERREPORT_V2_ROOT": str(PROJECT),
        "STEUERREPORT_V2_DB": str(runtime / "fixture.duckdb"),
        "STEUERREPORT_STATE_DIR": str(runtime / "state"),
        "STEUERREPORT_USERTRANSFER_ROOT": str(imports),
        "STEUERREPORT_PRIVATE_CONFIG_DIR": str(configs),
        "STEUERREPORT_PRIVATE_PROFILE": str(PROJECT / "tests" / "fixture_profile.json"),
    })
    return env


def run_tests(root: Path, pytest_args: list[str], *, prune_passed: bool = False) -> int:
    _validate_pytest_args(pytest_args)
    root.mkdir(parents=True, exist_ok=True)
    run = root.resolve(strict=True) / f"pytest-{uuid4().hex}"
    run.mkdir(mode=0o700)
    runtime = run / RUNTIME
    runtime.mkdir(mode=0o700)
    (run / "evidence").mkdir(mode=0o700)
    manifest = {
        "version": VERSION,
        "run_id": run.name,
        "run_directory": _identity(_stat(run, directory=True)),
        "runtime_directory": _identity(_stat(runtime, directory=True)),
        "state": "running_or_aborted",
    }
    _write_manifest(run, manifest)
    command = [
        sys.executable, "-m", "pytest", *pytest_args,
        "-o", f"cache_dir={runtime / 'pytest-cache'}",
        f"--basetemp={runtime / 'pytest'}", f"--junitxml={run / JUNIT}",
    ]
    env = _test_environment(runtime)
    print(f"test_run_id={run.name}", flush=True)
    try:
        code = subprocess.run(command, cwd=PROJECT, env=env, check=False).returncode
    except KeyboardInterrupt:
        return 130  # Das Startmanifest bleibt zur Diagnose erhalten.
    if code == 0:
        manifest["junit"] = _junit_reference(run)
        manifest["artifacts"] = _fixture_databases(run)
        manifest["state"] = "passed"
    elif code == 2 or code < 0:
        manifest["state"] = "interrupted"
    else:
        manifest["state"] = "failed"
    _write_manifest(run, manifest)
    if code == 0 and prune_passed:
        removed = []
        if _read_manifest(run) == manifest and _junit_reference(run) == manifest["junit"]:
            for entry in manifest["artifacts"]:
                if _remove_unchanged_database(run, entry["path"], entry["fingerprint"]):
                    removed.append(entry["artifact"])
        manifest["removed_artifacts"] = removed
        _write_manifest(run, manifest)
        print(f"pruned_test_databases={len(removed)}", flush=True)
    return code if code >= 0 else 128 - code


def _inspect_run(run: Path) -> dict:
    row: dict = {"run_id": run.name, "candidates": [], "retained": []}
    try:
        manifest = _read_manifest(run)
        state = manifest.get("state")
        if state in ("running_or_aborted", "interrupted", "failed"):
            return row | {"status": state}
        if state != "passed" or not isinstance(entries := manifest.get("artifacts"), list):
            raise ValueError("invalid_manifest_state")
    except (OSError, ValueError, UnicodeError):
        return row | {"status": "unverified_run"}

    try:
        if manifest.get("junit") != _junit_reference(run):
            return row | {"status": "junit_changed_or_missing"}
    except (OSError, ValueError):
        return row | {"status": "junit_changed_or_missing"}

    removed = manifest.get("removed_artifacts", [])
    if not isinstance(removed, list) or not all(isinstance(item, str) for item in removed):
        return row | {"status": "unverified_run"}
    removed = set(removed)
    visited = set()
    pruned = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(relative := entry.get("path"), str):
            return row | {"status": "unverified_run", "candidates": []}
        purpose = _purpose(PurePosixPath(relative))
        reference = _artifact_reference(run, relative)
        if (purpose is None or purpose != entry.get("purpose") or relative in visited
                or reference != entry.get("artifact")):
            return row | {"status": "unverified_run", "candidates": []}
        visited.add(relative)
        try:
            stamp = _database_stamp(_location(run, relative))
        except FileNotFoundError:
            if reference in removed:
                pruned.append(reference)
                continue
            stamp = None
        except (OSError, ValueError):
            stamp = None
        if stamp is None or stamp != entry.get("fingerprint"):
            row["retained"].append({"artifact": reference, "reason": "changed_or_unavailable"})
            continue
        row["candidates"].append({"artifact": reference, "purpose": purpose, "bytes": stamp[2]})
    if pruned:
        row["pruned_artifacts"] = pruned
    return row | {"status": "passed_with_preserved_junit"}


def dry_run(root: Path) -> dict:
    runs = []
    unowned = 0
    for path in sorted(root.resolve(strict=True).iterdir()):
        if not RUN_PATTERN.fullmatch(path.name):
            unowned += 1
            continue
        try:
            _stat(path, directory=True)
        except (OSError, ValueError):
            unowned += 1
            continue
        runs.append(_inspect_run(path))
    return {
        "mode": "read_only",
        "unowned_entries": unowned,
        "candidate_bytes": sum(item["bytes"] for run in runs for item in run["candidates"]),
        "runs": runs,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_subparsers(dest="action", required=True)
    run = action.add_parser("run", help="Erzeugt einen eigenen synthetischen Testlauf.")
    inspect = action.add_parser("dry-run", help="Zeigt belegte Kandidaten rein lesend an.")
    for subcommand in (run, inspect):
        subcommand.add_argument("--root", type=Path, required=True)
    run.add_argument("--prune-passed-dbs", action="store_true", help="Entfernt nur protokollierte Datenbanken des eigenen erfolgreichen Testlaufs.")
    run.add_argument("pytest_args", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    try:
        if args.action == "run":
            parts = args.pytest_args
            return run_tests(args.root, parts[1:] if parts[:1] == ["--"] else parts, prune_passed=args.prune_passed_dbs)
        print(json.dumps(dry_run(args.root), sort_keys=True))
    except (OSError, ValueError, UnicodeError):
        print(json.dumps({"status": "test_inventory_unavailable"}), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
