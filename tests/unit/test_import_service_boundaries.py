"""Defensive regressions. Only generated files and mocked network clients."""
import json
import os
import socket
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from steuerreport_v2.api.app import create_app
from steuerreport_v2.contracts.installation import InstallationSettingsWrite
from steuerreport_v2.contracts.solscan import SolscanBlockpitMissingSignature
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain import secrets, solscan_preflight
from steuerreport_v2.domain.import_paths import (
    ImportPathError, artifact_path, import_path, read_regular_text,
)
from steuerreport_v2.domain.installation import InstallationSettingsError, InstallationSettingsService
from steuerreport_v2.domain.service_targets import ServiceTargetError, installation_url, rpc_origin
from test_parity import WISO_SAMPLE


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    imports, artifacts = tmp_path / "in", tmp_path / "evidence"
    imports.mkdir()
    artifacts.mkdir()
    monkeypatch.setenv("STEUERREPORT_USERTRANSFER_ROOT", str(imports))
    monkeypatch.setenv("STEUERREPORT_ARTIFACT_ROOT", str(artifacts))
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    with TestClient(create_app(store)) as client:
        yield client, imports, artifacts, store


def assert_rejected(response, code="import_path_not_allowed"):
    assert response.status_code == 400
    assert response.json() == {"status": "error", "data": None, "errors": [{"code": code, "message": code}]}


def test_only_configured_file_locations_are_accepted(workspace, tmp_path):
    client, imports, artifacts, store = workspace
    outside = tmp_path / "in-sibling"
    outside.mkdir()
    private = outside / "private.json"
    private.write_text('{"rows":[{"value":"synthetic-private"}]}')
    for route in ("coverage", "policy/audit", "parser-preflight"):
        assert_rejected(client.get("/api/v1/import/" + route, params={"root_path": str(outside)}))
    for route in ("solscan/token-preflight", "solscan/evidence-trace", "wallet-monthly/preflight",
                  "jup-perps/preview", "blockpit-solana/preflight"):
        assert_rejected(client.get("/api/v1/import/" + route, params={"file_path": str(private)}))
    for route, field in (
        ("parity/v1/import/wiso", "file_path"),
        ("prices/import/v1-fx-cache/preview", "db_path"),
        ("sources/binance/earn-history-harvest/import", "harvest_path"),
        ("import/solscan/rpc-probe", "blockpit_file_path"),
        ("import/blockpit-solana/price-probe", "price_config_path"),
    ):
        assert_rejected(client.post("/api/v1/" + route, json={field: str(private)}))
    route = "/api/v1/import/solscan/helium-reward-evidence"
    for path in (private, imports / "other.json", artifacts / "wrong.csv", "../other.json"):
        assert_rejected(client.get(route, params={"artifact_path": str(path)}))
    assert store.list_v1_reference_metrics() == []
    (imports / "valid.csv").write_text(WISO_SAMPLE)
    for name in ("valid.csv", str(imports / "valid.csv")):
        result = client.post("/api/v1/parity/v1/import/wiso", json={"file_path": name})
        assert result.json()["data"]["references_created"] == 8
    assert len(store.list_v1_reference_metrics()) == 8
    (artifacts / "report.json").write_text('{"summary":{"reward_rows":1},"rows":[{}]}')
    assert client.get(route, params={"artifact_path": "report.json"}).json()["data"]["status"] == "verified"
    (artifacts / "invalid.json").write_text("synthetic-private")
    result = client.get(route, params={"artifact_path": "invalid.json"})
    assert result.json()["data"]["error"] == "invalid_evidence_artifact"
    assert "synthetic-private" not in result.text


def test_directory_scans_reject_nested_links_and_special_files(workspace, tmp_path, monkeypatch):
    client, imports, artifacts, _ = workspace
    nested = imports / "sub"
    nested.mkdir()
    outside = tmp_path / "private.csv"
    outside.write_text("synthetic-private")
    (nested / "link.csv").symlink_to(outside)
    (artifacts / "link.json").symlink_to(outside)
    for route in ("coverage", "policy/audit", "parser-preflight"):
        assert_rejected(client.get("/api/v1/import/" + route, params={"root_path": str(imports)}))
    with pytest.raises(ImportPathError):
        artifact_path("link.json")
    (imports / "alias").symlink_to(nested, target_is_directory=True)
    (imports / "hard.csv").hardlink_to(outside)
    for path in ("sub/link.csv", "alias/missing.csv", "hard.csv", "sub/../report.csv", "sub", "", "a\x00"):
        with pytest.raises(ImportPathError):
            import_path(path)
    if hasattr(os, "mkfifo"):
        os.mkfifo(imports / "special.csv")
        with pytest.raises(ImportPathError):
            import_path("special.csv")
    monkeypatch.setenv("STEUERREPORT_USERTRANSFER_ROOT", str(imports / "alias"))
    with pytest.raises(ImportPathError):
        import_path("file.csv")


@pytest.mark.skipif(os.open not in os.supports_dir_fd, reason="POSIX descriptor walk")
def test_replaced_directory_cannot_redirect_open(tmp_path):
    original = tmp_path / "folder"
    original.mkdir()
    (original / "proof.csv").write_text("fixture")
    checked = original / "proof.csv"
    assert import_path(str(checked)) == str(checked)
    original.rename(tmp_path / "moved")
    original.symlink_to(tmp_path / "moved", target_is_directory=True)
    with pytest.raises(ImportPathError):
        read_regular_text(checked, root=tmp_path)
    with pytest.raises(ImportPathError):
        read_regular_text(tmp_path / "moved" / "proof.csv", root=tmp_path / "other")


def test_settings_cannot_broaden_roots_or_target_unapproved_services(tmp_path, monkeypatch):
    profile = tmp_path / "profile.json"
    profile.write_text("{}")
    monkeypatch.setenv("STEUERREPORT_PRIVATE_PROFILE", str(profile))
    monkeypatch.setenv("STEUERREPORT_USERTRANSFER_ROOT", str(tmp_path / "imports"))
    service = InstallationSettingsService(DuckDbStore(tmp_path / "synthetic.duckdb"))
    before = service.read().revision
    for key, value in (("import_root", str(tmp_path)), ("bank_camt_root", "../other"),
                       ("blockpit_reference_file", str(profile)), ("local_llm_base", "https://127.0.0.1"),
                       ("v1_connector_base_url", "https://[::1]"), ("solana_rpc_url", "https://private.invalid")):
        with pytest.raises(InstallationSettingsError):
            service.write(InstallationSettingsWrite(revision=before, values={key: value}))
        assert profile.read_text() == "{}"
    service.write(InstallationSettingsWrite(revision=before, values={
        "import_root": "allowed", "solana_rpc_url": "https://api.mainnet-beta.solana.com:443/",
    }))
    assert json.loads(profile.read_text()) == {
        "import_root": str(tmp_path / "imports/allowed"), "solana_rpc_url": "https://api.mainnet-beta.solana.com",
    }


def test_public_service_host_requires_operator_approval_and_only_public_addresses(monkeypatch):
    host = "service.example"
    url = "https://" + host + "/v1"
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_kw: pytest.fail("unapproved DNS"))
    with pytest.raises(ServiceTargetError):
        installation_url("local_llm_base", url)
    monkeypatch.setenv("STEUERREPORT_PUBLIC_SERVICE_HOSTS", host)
    answers = [(None, None, None, None, ("1.1.1.1", 443))]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_kw: answers)
    assert installation_url("local_llm_base", url) == url
    for address in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "::ffff:192.168.1.1", "fe80::1", "fc00::1"):
        answers.append((None, None, None, None, (address, 443)))
        with pytest.raises(ServiceTargetError):
            installation_url("local_llm_base", url)
        answers.pop()


def test_rpc_rejection_precedes_credentials_and_network(workspace, monkeypatch):
    client, _, _, _ = workspace
    def forbidden(*args, **kwargs):
        pytest.fail("no vault lookup or request permitted")
    monkeypatch.setattr(secrets, "resolve_secret_value", forbidden)
    monkeypatch.setattr(solscan_preflight, "managed_client", forbidden)
    for url in (
        "https://127.0.0.1", "https://[::1]", "https://169.254.169.254", "https://10.0.0.1",
        "https://other.invalid", "https://api.mainnet-beta.solana.com.invalid",
        "http://mainnet.helius-rpc.com", "https://user@mainnet.helius-rpc.com",
        "https://mainnet.helius-rpc.com:444", "https://mainnet.helius-rpc.com/path",
        "https://mainnet.helius-rpc.com/?key=fixture", "https://mainnet.helius-rpc.com/#test",
        "https://mainnet.helius-rpc.com\n", "https://[",
    ):
        with pytest.raises(ServiceTargetError):
            rpc_origin(url)
        assert_rejected(client.post("/api/v1/import/solscan/rpc-probe", json={"rpc_url": url}),
                        "service_target_not_allowed")
    assert_rejected(client.get("/api/v1/tax-years/2025/wallet-fifo-solana-provenance-classification",
                               params={"rpc_url": "https://private.invalid"}), "service_target_not_allowed")


def test_only_helius_receives_key_and_redirects_are_never_followed(workspace, monkeypatch):
    client, _, _, _ = workspace
    seen, keys = [], []
    expected = SolscanBlockpitMissingSignature(signature="fixture", event_time="2024-01-01T00:00:00",
                                              label="Deposit", quantity="1")
    monkeypatch.setattr(solscan_preflight.SolscanPreflightService, "inspect_token",
                        lambda *_a, **_kw: SimpleNamespace(missing_blockpit_signatures=[expected]))
    monkeypatch.setattr(secrets, "resolve_secret_value", lambda _db, key: keys.append(key) or "fixture/secret")
    @contextmanager
    def transport(**options):
        assert options["follow_redirects"] is False
        def post(url, **kwargs):
            seen.append(url)
            return SimpleNamespace(status_code=307)
        yield SimpleNamespace(post=post)
    monkeypatch.setattr(solscan_preflight, "managed_client", transport)
    for origin in ("https://api.mainnet-beta.solana.com", "https://mainnet.helius-rpc.com"):
        result = client.post("/api/v1/import/solscan/rpc-probe", json={
            "rpc_url": origin + ":443/", "file_path": "solscan.csv", "blockpit_file_path": "reference.csv",
        })
        assert result.json()["data"]["jobs"][0]["reason"] == "rpc_http_307"
        assert "secret" not in result.text and "api-key" not in result.text
    assert keys == ["secret.helius.api_key"]
    assert seen == ["https://api.mainnet-beta.solana.com", "https://mainnet.helius-rpc.com/?api-key=fixture%2Fsecret"]


def test_error_and_audit_outputs_do_not_echo_internal_details():
    from steuerreport_v2.domain.historical_prices import HistoricalPriceError
    from test_helium_swap_alchemy_audit import MODULE as helium
    from test_solana_tx_alchemy_audit import MODULE as solana
    from test_all_transaction_open_detail_review import MODULE as review

    for audit in (helium, solana, review):
        assert audit._redacted_rpc_url("https://example.invalid/fixture-secret") == "<redacted>"
        assert "fixture-secret" not in audit._redacted_rpc_url("https://solana-mainnet.g.alchemy.com/v2/fixture-secret")
    assert HistoricalPriceError("historical_price_not_found").public_code == "historical_price_not_found"
    assert HistoricalPriceError("internal detail: fixture-secret").public_code == "historical_price_request_failed"
