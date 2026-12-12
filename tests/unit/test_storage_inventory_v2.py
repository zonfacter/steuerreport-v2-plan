from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts/storage_inventory_v2.py"
SPEC = importlib.util.spec_from_file_location("storage_inventory_v2", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
storage_inventory = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(storage_inventory)


def _docker_result(stdout: str = "", *, returncode: int = 0, stderr: str = ""):
    return subprocess.CompletedProcess(
        args=["docker", "system", "df"],
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


def _summary() -> str:
    return "\n".join(
        [
            "Images|4|2|1.25GB|250MB (20%)",
            "Containers|3|1|12.5MB|8.0MB (64%)",
            "Local Volumes|5|3|4.0GB|1.0GB (25%)",
            "Build Cache|7|2|750MB|500MB (66.7%)",
        ]
    )


def test_aggregate_summary_reports_sizes_without_names_or_cleanup(tmp_path, capsys):
    calls = []

    def runner(command, **kwargs):
        calls.append((command, kwargs))
        return _docker_result(_summary())

    sentinel = tmp_path / "personal-wallet-export.csv"
    sentinel.write_text("must not be read", encoding="utf-8")
    before = sentinel.stat()
    exit_code = storage_inventory.main(
        ["--path", str(tmp_path), "--docker-data-path", str(tmp_path), "--json"],
        docker_runner=runner,
    )
    after = sentinel.stat()

    assert exit_code == 0
    output = capsys.readouterr().out
    report = json.loads(output)
    assert report["mode"] == "read_only"
    assert report["docker"]["status"] == "available"
    assert {row["type"] for row in report["docker"]["resources"]} == {
        "images",
        "containers",
        "local_volumes",
        "build_cache",
    }
    volumes = next(row for row in report["docker"]["resources"] if row["type"] == "local_volumes")
    assert volumes["docker_reported_size"] == "4.0GB"
    assert volumes["docker_reported_reclaimable"] == "1.0GB (25%)"
    assert volumes["reclaimable_is_safe_to_delete"] is False
    assert all(row["free_bytes"] >= 0 for row in report["filesystems"])
    assert str(tmp_path) not in output
    assert sentinel.name not in json.dumps(report)
    assert before.st_mtime_ns == after.st_mtime_ns
    assert len(calls) == 1
    command, kwargs = calls[0]
    assert command == ["docker", "system", "df", "--format", storage_inventory.DOCKER_DF_FORMAT]
    assert kwargs["capture_output"] is True and kwargs["check"] is False
    assert not any(word in command for word in ("prune", "rm", "volume", "inspect"))


def test_docker_failure_is_partial_and_stderr_is_redacted(tmp_path, capsys):
    def runner(command, **kwargs):
        return _docker_result(returncode=1, stderr="token=secret /home/private/account")

    exit_code = storage_inventory.main(["--path", str(tmp_path), "--json"], docker_runner=runner)
    output = capsys.readouterr().out
    report = json.loads(output)

    assert exit_code == 1
    assert report["status"] == "partial"
    assert report["docker"]["reason"] == "docker_command_failed"
    assert "secret" not in output and "/home/private/account" not in output


def test_unrecognized_docker_output_is_not_echoed(tmp_path, capsys):
    private_value = "wallet-seed-file.csv"

    def runner(command, **kwargs):
        return _docker_result(f"{private_value}|4|2|1GB|1GB (100%)")

    assert storage_inventory.main(["--path", str(tmp_path), "--json"], docker_runner=runner) == 1
    output = capsys.readouterr().out
    report = json.loads(output)
    assert report["docker"]["reason"] == "docker_output_unrecognized"
    assert private_value not in output


def test_filesystem_error_does_not_echo_path(tmp_path, capsys):
    missing_path = tmp_path / "private" / "wallet-data"

    def runner(command, **kwargs):
        return _docker_result(_summary())

    assert storage_inventory.main(["--path", str(missing_path), "--json"], docker_runner=runner) == 1
    output = capsys.readouterr().out
    report = json.loads(output)
    assert report["filesystems"][0]["reason"] == "path_not_found"
    assert str(missing_path) not in output


def test_docker_timeout_is_reported_without_exception_details(tmp_path, capsys):
    def runner(command, **kwargs):
        raise subprocess.TimeoutExpired(command, timeout=kwargs["timeout"], stderr="secret-path")

    assert storage_inventory.main(["--path", str(tmp_path), "--json"], docker_runner=runner) == 1
    output = capsys.readouterr().out
    report = json.loads(output)
    assert report["docker"]["reason"] == "docker_command_timeout"
    assert "secret-path" not in output


def test_missing_docker_cli_is_reported_without_path(tmp_path, capsys):
    def runner(command, **kwargs):
        raise FileNotFoundError("/private/docker-binary")

    assert storage_inventory.main(["--path", str(tmp_path), "--json"], docker_runner=runner) == 1
    output = capsys.readouterr().out
    report = json.loads(output)
    assert report["docker"]["reason"] == "docker_cli_not_found"
    assert "/private/docker-binary" not in output


def test_human_output_is_path_free_and_warns_against_deletion(tmp_path, capsys):
    def runner(command, **kwargs):
        return _docker_result(_summary())

    assert storage_inventory.main(["--path", str(tmp_path)], docker_runner=runner) == 0
    output = capsys.readouterr().out
    assert "Speicherdiagnose (nur lesend)" in output
    assert "reclaimable 1.0GB (25%)" in output
    assert "keine Aussage zur sicheren Loeschbarkeit" in output
    assert str(tmp_path) not in output


def test_incomplete_docker_summary_never_reports_complete(tmp_path, capsys):
    def runner(command, **kwargs):
        return _docker_result("Images|4|2|1GB|0B (0%)")

    assert storage_inventory.main(["--path", str(tmp_path), "--json"], docker_runner=runner) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "partial"
    assert report["docker"]["reason"] == "docker_output_unrecognized"


def test_duplicate_and_unknown_docker_rows_are_rejected(tmp_path, capsys):
    for extra in ("Images|1|0|1GB|0B", "Other|1|0|1GB|0B"):
        def runner(command, **kwargs):
            return _docker_result(_summary() + "\n" + extra)

        assert storage_inventory.main(["--path", str(tmp_path), "--json"], docker_runner=runner) == 1
        assert json.loads(capsys.readouterr().out)["status"] == "partial"


def test_inodes_and_unverified_docker_path_are_reported(tmp_path, capsys):
    def runner(command, **kwargs):
        return _docker_result(_summary())

    assert storage_inventory.main(["--docker-data-path", str(tmp_path), "--json"], docker_runner=runner) == 0
    report = json.loads(capsys.readouterr().out)
    docker_fs = report["filesystems"][-1]
    assert docker_fs["daemon_path_binding"] == "operator_supplied_unverified"
    assert docker_fs["inodes"]["status"] in {"available", "not_reported"}
    assert "Quotas" in report["scope_note"]


@pytest.mark.parametrize(("budget", "inode_budget", "expected_code", "status"), [
    (4096, None, 0, "passed"),
    (4097, None, 2, "insufficient"),
    (4096, 2, 0, "passed"),
    (4096, 3, 2, "insufficient"),
])
def test_docker_capacity_preflight_uses_available_blocks_and_inodes(
    tmp_path, capsys, monkeypatch, budget, inode_budget, expected_code, status,
):
    def runner(command, **kwargs):
        assert command[:3] == ["docker", "system", "df"]
        return _docker_result(_summary())

    stats = SimpleNamespace(f_frsize=4096, f_bsize=4096, f_blocks=10, f_bfree=5, f_bavail=1,
                            f_files=10, f_ffree=5, f_favail=2)
    monkeypatch.setattr(storage_inventory.os, "statvfs", lambda path: stats)
    args = ["--docker-data-path", str(tmp_path), "--min-docker-free-bytes", str(budget), "--json"]
    if inode_budget is not None:
        args += ["--min-docker-free-inodes", str(inode_budget)]
    assert storage_inventory.main(args, docker_runner=runner) == expected_code
    output = capsys.readouterr().out
    assert str(tmp_path) not in output
    assert json.loads(output)["capacity_gate"] == {
        "status": status, "required_bytes": budget, "available_bytes": 4096,
        "required_inodes": inode_budget, "available_inodes": 2,
        "daemon_path_binding": "operator_supplied_unverified",
    }


def test_docker_preflight_fails_when_filesystem_unavailable(tmp_path, capsys):
    args = ["--docker-data-path", str(tmp_path / "missing"), "--min-docker-free-bytes", "4096", "--json"]
    assert storage_inventory.main(args, docker_runner=lambda *args, **kwargs: _docker_result(_summary())) == 2
    assert json.loads(capsys.readouterr().out)["capacity_gate"]["status"] == "unavailable"


@pytest.mark.parametrize("args", [
    ["--min-docker-free-bytes", "1"],
    ["--docker-data-path", ".", "--min-docker-free-bytes", "0"],
    ["--docker-data-path", ".", "--min-docker-free-inodes", "1"],
])
def test_capacity_budget_needs_explicit_volume_and_positive_bytes(args):
    with pytest.raises(SystemExit) as exc:
        storage_inventory.main(args)
    assert exc.value.code == 2


def test_docker_dependencies_keep_stopped_container_references_separate(tmp_path, capsys):
    running, stopped = "a" * 64, "b" * 64
    current_image, rollback_image, unused_image = ("sha256:" + letter * 64 for letter in "cde")
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        prefix = command[1:3]
        if prefix == ["system", "df"]:
            return _docker_result(_summary())
        if prefix == ["container", "ls"]:
            return _docker_result(f"{running}\n{stopped}\n")
        if prefix == ["image", "ls"]:
            return _docker_result("\n".join([current_image, rollback_image, unused_image]))
        if prefix == ["volume", "ls"]:
            return _docker_result("private-live\nprivate-rollback\nprivate-unused\n")
        assert prefix == ["container", "inspect"]
        assert command[3:5] == ["--format", storage_inventory.CONTAINER_DEPENDENCY_FORMAT]
        return _docker_result(
            f"{running}|true|{current_image}|private-live;\n"
            f"{stopped}|false|{rollback_image}|private-live;private-rollback;\n"
        )

    assert storage_inventory.main(["--path", str(tmp_path), "--docker-dependencies", "--json"], docker_runner=runner) == 0
    output = capsys.readouterr().out
    assert "private-" not in output and current_image not in output and running not in output
    data = json.loads(output)["docker_dependencies"]
    assert data["containers"] == {"running": 1, "stopped": 1}
    assert data["images"] == data["local_volumes"] == {
        "known_resources": 3, "referenced_by_running_containers": 1,
        "referenced_only_by_stopped_containers": 1, "without_container_reference": 1,
        "references_missing_from_listing": 0,
    }
    assert data["stopped_references_may_be_rollback_dependencies"] is True
    assert data["build_cache"]["basis"] == "docker_system_df_aggregate"
    assert len(calls) == 5


def test_docker_dependency_query_failure_is_partial_and_redacted(tmp_path, capsys):
    def runner(command, **kwargs):
        if command[1:3] == ["system", "df"]:
            return _docker_result(_summary())
        return _docker_result(returncode=1, stderr="private-volume-or-container")

    assert storage_inventory.main(["--path", str(tmp_path), "--docker-dependencies", "--json"], docker_runner=runner) == 1
    output = capsys.readouterr().out
    assert "private-volume-or-container" not in output
    assert json.loads(output)["docker_dependencies"]["status"] == "unavailable"
