"""Der Backend-Lauf muss auch bei einem späten Prozessverlust fehlschlagen."""

import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from scripts import pytest_backend_shard_v2 as shard


def test_worker_failure_is_session_local_and_keeps_other_exit_codes():
    session = SimpleNamespace(config=SimpleNamespace(stash=pytest.Stash()), exitstatus=pytest.ExitCode.OK)
    shard.pytest_testnodedown(session, None)
    shard.pytest_sessionfinish(session)
    assert session.exitstatus == pytest.ExitCode.OK
    shard.pytest_testnodedown(session, "lost")
    shard.pytest_testnodedown(session, None)
    shard.pytest_sessionfinish(session)
    assert session.exitstatus == pytest.ExitCode.TESTS_FAILED
    session.exitstatus = pytest.ExitCode.INTERRUPTED
    shard.pytest_sessionfinish(session)
    assert session.exitstatus == pytest.ExitCode.INTERRUPTED
    new = SimpleNamespace(config=SimpleNamespace(stash=pytest.Stash()), exitstatus=pytest.ExitCode.OK)
    shard.pytest_sessionfinish(new)
    assert new.exitstatus == pytest.ExitCode.OK


def test_backend_shard_detects_exit_during_and_after_tests(tmp_path):
    pytest.importorskip("xdist")
    (tmp_path / "test_sample.py").write_text(
        """import os
from pathlib import Path

def test_sample():
    if os.environ["CASE"] == "during":
        Path("during").touch()
        os._exit(22)
    assert True
""", encoding="utf-8")
    (tmp_path / "conftest.py").write_text(
        """import os
from pathlib import Path
import pytest

@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    if os.environ.get("PYTEST_XDIST_WORKER") == "gw0" and os.environ["CASE"] == "after":
        Path("after").touch()
        os._exit(22)
""", encoding="utf-8")
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "LD_LIBRARY_PATH") if k in os.environ}
    env.update(
        HOME=str(tmp_path), TMPDIR=str(tmp_path), TEMP=str(tmp_path), TMP=str(tmp_path),
        PYTHONPATH=os.pathsep.join([str(Path(shard.__file__).resolve().parents[1]), *filter(None, sys.path)]),
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1",
    )
    for case in ("normal", "after", "during"):
        run = subprocess.run(
            [sys.executable, "-B", "-m", "pytest", "-p", "xdist.plugin", "-p", "no:cacheprovider",
             "-p", "scripts.pytest_backend_shard_v2", "--backend-shard", "2",
             "-n", "1", "--dist", "loadfile", "--max-worker-restart=0", "-q", "test_sample.py"],
            cwd=tmp_path, env={**env, "CASE": case}, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", timeout=60, check=False,
        )
        if case == "normal":
            assert run.returncode == 0 and "1 passed" in run.stdout, run.stdout
        else:
            assert (tmp_path / case).is_file(), run.stdout
            assert run.returncode == pytest.ExitCode.TESTS_FAILED, run.stdout
            assert "Testprozess unerwartet beendet" in run.stdout
        if case == "after":
            assert "1 passed" in run.stdout
