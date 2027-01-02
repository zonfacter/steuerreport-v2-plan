import os
import socket
import ipaddress
from pathlib import Path

import pytest


# Tests always use generated fixture identities, never the operator's profile.
os.environ["STEUERREPORT_PRIVATE_PROFILE"] = str(Path(__file__).parent / "fixture_profile.json")
os.environ.pop("STEUERREPORT_PRIVATE_CONFIG_DIR", None)


@pytest.fixture(autouse=True)
def isolated_runtime_and_no_external_network(tmp_path, monkeypatch):
    monkeypatch.setenv("STEUERREPORT_STATE_DIR", str(tmp_path / "runtime"))
    # Import fixtures must not depend on, or read from, the operator's directories.
    monkeypatch.setenv("STEUERREPORT_USERTRANSFER_ROOT", str(tmp_path))
    monkeypatch.setenv("STEUERREPORT_ARTIFACT_ROOT", str(tmp_path / "artifacts"))
    monkeypatch.delenv("STEUERREPORT_PUBLIC_SERVICE_HOSTS", raising=False)
    original = socket.socket.connect
    def connect(sock, address):
        if sock.family in {socket.AF_INET, socket.AF_INET6}:
            try:
                allowed = ipaddress.ip_address(address[0]).is_loopback
            except ValueError:
                allowed = address[0] == "localhost"
            if not allowed:
                raise OSError("Test suite: external network disabled")
        return original(sock, address)
    monkeypatch.setattr(socket.socket, "connect", connect)
    def connect_ex(sock, address):
        try:
            connect(sock, address)
            return 0
        except OSError:
            return 111
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if os.environ.get("STEUERREPORT_TEST_PRUNE_PASSED_DBS") != "1":
        return
    if report.when == "setup":
        item._steuerreport_passed_fixture_dir = None
    elif report.when == "call" and report.passed and not hasattr(report, "wasxfail"):
        item._steuerreport_passed_fixture_dir = item.funcargs.get("tmp_path")
    if report.when == "teardown" and report.passed:
        base = getattr(item, "_steuerreport_passed_fixture_dir", None)
        if isinstance(base, Path):
            from scripts.test_run_storage_v2 import prune_fixture_databases

            # Keep directory names reserved: report caches use database paths as keys.
            prune_fixture_databases(base)
