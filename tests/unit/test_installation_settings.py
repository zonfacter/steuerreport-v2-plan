import json
import builtins
import os
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from steuerreport_v2.contracts.installation import InstallationSettingsWrite, PrivateConfigWrite
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.installation import FIELD_KEYS, InstallationSettingsError, InstallationSettingsService
from steuerreport_v2.private_settings import _read_profile


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setenv("STEUERREPORT_PRIVATE_PROFILE", str(tmp_path / "private/profile.json"))
    monkeypatch.setenv("STEUERREPORT_PRIVATE_CONFIG_DIR", str(tmp_path / "private/configs"))
    (tmp_path / "private").mkdir()
    (tmp_path / "private/profile.json").write_text("{}\n")
    _read_profile.cache_clear()
    yield InstallationSettingsService(DuckDbStore(tmp_path / "ledger.duckdb"))
    _read_profile.cache_clear()


def test_fresh_installation_has_no_accounts_or_secrets(service):
    state = service.read()
    assert state.profile_writable
    assert not state.restart_required
    assert not any(field.value for field in state.fields)
    assert not any(state.providers.values())


def test_profile_write_roundtrip_atomic_permissions_and_restart(service, tmp_path):
    before = service.read()
    state = service.write(InstallationSettingsWrite(revision=before.revision, values={"primary_solana_wallet": "fixture-wallet", "import_root": str(tmp_path / "test-imports")}))
    assert state.restart_required
    assert service.path.stat().st_mode & 0o777 == 0o600
    assert json.loads(service.path.read_text())["primary_solana_wallet"] == "fixture-wallet"
    assert list(service.path.parent.iterdir()) == [service.path]
    with pytest.raises(InstallationSettingsError, match="revision_conflict"):
        service.write(InstallationSettingsWrite(revision=before.revision, values={"primary_solana_wallet": "stale"}))
    environment = dict(os.environ)
    result = subprocess.run([sys.executable, "-c", "from steuerreport_v2.private_settings import private_value; assert private_value('primary_solana_wallet') == 'fixture-wallet'; from steuerreport_v2.domain.tax_wallet_fifo import WalletFifoPreviewService as S; assert S.PRIMARY_SOLANA_WALLET == 'fixture-wallet'; from steuerreport_v2.paths import configured_import_path; import os; from pathlib import Path; assert configured_import_path('solscan_export_file', 'solscan/export.csv') == Path(os.environ['STEUERREPORT_USERTRANSFER_ROOT']) / 'test-imports/solscan/export.csv'"], env=environment, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_profile_rejects_unknown_keys_and_does_not_clobber_hidden_keys(service):
    service.path.write_text('{"future_field":"keep"}')
    before = service.read()
    with pytest.raises(InstallationSettingsError, match="unknown_profile_field"):
        service.write(InstallationSettingsWrite(revision=before.revision, values={"secret": "value"}))
    service.write(InstallationSettingsWrite(revision=before.revision, values={"primary_solana_wallet": ""}))
    assert json.loads(service.path.read_text())["future_field"] == "keep"


def test_environment_managed_field_cannot_be_silently_overridden(service, monkeypatch):
    monkeypatch.setenv("STEUERREPORT_PRIMARY_SOLANA_WALLET", "environment-fixture")
    state = service.read()
    field = next(field for field in state.fields if field.key == "primary_solana_wallet")
    assert not field.editable
    assert field.source == "environment"
    with pytest.raises(InstallationSettingsError, match="managed_by_environment"):
        service.write(InstallationSettingsWrite(revision=state.revision, values={field.key: "ignored"}))


@pytest.mark.parametrize("value", ["https://user:pass@example.invalid", "https://example.invalid/?api-key=fixture", "file:///private", "https://example.invalid/#token"])
def test_service_urls_cannot_smuggle_credentials(service, value):
    with pytest.raises(InstallationSettingsError, match="profile_url_invalid"):
        service.write(InstallationSettingsWrite(revision=service.read().revision, values={"v1_connector_base_url": value}))


def test_symlink_profile_is_never_overwritten(service, tmp_path):
    target = tmp_path / "original.json"
    target.write_text("{}")
    service.path.unlink()
    service.path.symlink_to(target)
    assert not service.read().profile_writable
    with pytest.raises(InstallationSettingsError, match="location_not_writable"):
        service.write(InstallationSettingsWrite(revision=service.read().revision, values={}))
    assert target.read_text() == "{}"


def test_config_editor_is_external_revision_bound_and_does_not_run_pipeline(service):
    before = service.read_config("source_registry.json")
    value = json.loads(before.content)
    value["registry_version"] = "fixture-registry"
    result = service.write_config(before.filename, PrivateConfigWrite(revision=before.revision, content=json.dumps(value)))
    assert result.revision != before.revision
    assert service.read().restart_required
    assert (service.config_dir / before.filename).stat().st_mode & 0o777 == 0o600
    assert service.store.list_canonical_events() == []
    with pytest.raises(InstallationSettingsError, match="revision_conflict"):
        service.write_config(before.filename, PrivateConfigWrite(revision=before.revision, content=json.dumps(value)))
    with pytest.raises(InstallationSettingsError, match="not_supported"):
        service.read_config("../profile.json")
    with pytest.raises(InstallationSettingsError, match="schema_invalid"):
        service.write_config(before.filename, PrivateConfigWrite(revision=result.revision, content='{"entries":"wrong"}'))


@pytest.mark.parametrize("content", [
    '{"outside_owned_wallet_scope_txids":"signature"}',
    '{"outside_owned_wallet_scope_txids":null}',
    '{"outside_owned_wallet_scope_txids":[123]}',
    '{"outside_owned_wallet_scope_txids":[""]}',
])
def test_solana_ownership_config_rejects_invalid_values_without_writing(service, content):
    before = service.read_config("solana_v1_ownership_scope.json")
    assert not before.exists and before.valid
    with pytest.raises(InstallationSettingsError, match="config_json_or_schema_invalid"):
        service.write_config(
            before.filename,
            PrivateConfigWrite(revision=before.revision, content=content),
        )
    assert not (service.config_dir / before.filename).exists()
    after = service.read_config(before.filename)
    assert after.revision == before.revision
    assert not after.exists and after.valid


def test_solana_ownership_config_preserves_audit_metadata_and_reports_corrupt_existing_file(service):
    filename = "solana_v1_ownership_scope.json"
    before = service.read_config(filename)
    audit = {
        "generated_at": "2026-10-29T12:00:00+00:00",
        "wallet": "synthetic-wallet",
        "provider": "synthetic-provider",
        "outside_owned_wallet_scope_txids": ["synthetic-signature"],
    }
    result = service.write_config(
        filename,
        PrivateConfigWrite(revision=before.revision, content=json.dumps(audit)),
    )
    assert result.valid and result.exists
    assert json.loads(result.content) == audit

    path = service.config_dir / filename
    path.write_text('{"outside_owned_wallet_scope_txids": "broken"}\n')
    corrupt = service.read_config(filename)
    assert corrupt.exists and not corrupt.valid
    assert corrupt.validation_error == "solana_ownership_scope_invalid"
    assert corrupt.content == path.read_text()


def test_unreadable_optional_config_does_not_block_installation_page(service, monkeypatch):
    from steuerreport_v2.api.app import create_app

    filename = "solana_v1_ownership_scope.json"
    path = service.config_dir / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"outside_owned_wallet_scope_txids":[]}\n')
    original_read_text = Path.read_text

    def deny_config_read(candidate, *args, **kwargs):
        if candidate == path:
            raise PermissionError("synthetic unreadable config")
        return original_read_text(candidate, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny_config_read)
    isolated = InstallationSettingsService(service.store)
    assert isolated.read().fields
    with pytest.raises(InstallationSettingsError, match="config_unreadable"):
        isolated.read_config(filename)

    client = TestClient(create_app(service.store))
    assert client.get("/api/v1/admin/installation").status_code == 200
    response = client.get(f"/api/v1/admin/installation/configs/{filename}")
    assert response.status_code == 400
    assert response.json()["detail"] == "config_unreadable"


def test_provider_secret_requires_encryption_and_is_never_returned(service, tmp_path, monkeypatch):
    monkeypatch.delenv("STEUERREPORT_V2_SECRET_VAULT_KEY_FILE", raising=False)
    with pytest.raises(InstallationSettingsError, match="encrypted_secret_vault_required"):
        service.save_provider("solscan", "fixture-api-token")
    key = tmp_path / "vault.key"
    key.write_bytes(os.urandom(32))
    monkeypatch.setenv("STEUERREPORT_V2_SECRET_VAULT_KEY_FILE", str(key))
    service.save_provider("solscan", "fixture-api-token")
    assert service.read().providers["solscan"]
    assert "fixture-api-token" not in service.read().model_dump_json()
    assert "fixture-api-token" not in service.store.list_admin_settings()[0].value_json
    service.delete_provider("solscan")
    assert not service.read().providers["solscan"]


def test_profile_field_catalog_covers_every_used_private_value():
    import ast

    used = set()
    for path in (Path(__file__).resolve().parents[2] / "src/steuerreport_v2").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"private_value", "private_alias", "configured_import_path"} and node.args and isinstance(node.args[0], ast.Constant):
                used.add(node.args[0].value)
    assert not used - FIELD_KEYS


def test_settings_endpoints_do_not_return_secrets(service, monkeypatch, tmp_path):
    from steuerreport_v2.api.app import create_app

    key = tmp_path / "key"
    key.write_bytes(os.urandom(32))
    monkeypatch.setenv("STEUERREPORT_V2_SECRET_VAULT_KEY_FILE", str(key))
    client = TestClient(create_app(service.store))
    state = client.get("/api/v1/admin/installation").json()["data"]
    assert client.put("/api/v1/admin/installation", json={"revision": state["revision"], "values": {"primary_solana_wallet": "api-fixture"}}).status_code == 200
    result = client.put("/api/v1/admin/installation/providers/solscan", json={"api_key": "fixture-only-token"})
    assert result.status_code == 200
    assert "fixture-only-token" not in result.text
    assert "fixture-only-token" not in client.get("/api/v1/admin/installation").text
    assert client.delete("/api/v1/admin/installation/providers/unknown").status_code == 400
    missing_scope = client.get("/api/v1/admin/installation/configs/solana_v1_ownership_scope.json").json()["data"]
    assert missing_scope["exists"] is False and missing_scope["valid"] is True
    invalid_scope = client.put(
        "/api/v1/admin/installation/configs/solana_v1_ownership_scope.json",
        json={"revision": missing_scope["revision"], "content": '{"outside_owned_wallet_scope_txids":null}'},
    )
    assert invalid_scope.status_code == 400
    assert not (service.config_dir / "solana_v1_ownership_scope.json").exists()
    assert client.get("/api/v1/admin/installation", headers={"Origin": "https://untrusted.invalid"}).status_code == 403
    assert client.get("/api/v1/admin/installation", headers={"Host": "untrusted.invalid"}).status_code == 400


def test_container_state_initialization_never_replaces_profile_or_key(tmp_path, monkeypatch):
    from steuerreport_v2.container_entrypoint import initialize_state

    monkeypatch.setenv("STEUERREPORT_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("STEUERREPORT_PRIVATE_PROFILE", str(tmp_path / "profile.json"))
    monkeypatch.setenv("STEUERREPORT_V2_SECRET_VAULT_KEY_FILE", str(tmp_path / "keys/vault.key"))
    monkeypatch.setenv("STEUERREPORT_V2_DB", str(tmp_path / "state.duckdb"))
    monkeypatch.setenv("STEUERREPORT_USERTRANSFER_ROOT", str(tmp_path / "imports"))
    monkeypatch.setenv("STEUERREPORT_V2_REQUIRE_ENCRYPTED_SECRETS", "false")
    previous_umask = os.umask(0o077)
    try:
        initialize_state()
        key = (tmp_path / "keys/vault.key").read_bytes()
        assert len(key) == 32
        (tmp_path / "profile.json").write_text('{"primary_solana_wallet":"fixture-only"}')
        initialize_state()
        assert (tmp_path / "keys/vault.key").read_bytes() == key
        assert json.loads((tmp_path / "profile.json").read_text())["primary_solana_wallet"] == "fixture-only"
    finally:
        os.umask(previous_umask)


def test_container_state_with_missing_vault_key_fails_before_generating_replacement(tmp_path, monkeypatch):
    from steuerreport_v2.container_entrypoint import initialize_state
    from steuerreport_v2.domain.secret_vault import decode_secret_setting, encrypt_secret_setting

    state = tmp_path / "state"
    profile = tmp_path / "profile/private_profile.json"
    database = tmp_path / "database/steuerreport_v2.duckdb"
    key_file = tmp_path / "vault/vault.key"
    monkeypatch.setenv("STEUERREPORT_STATE_DIR", str(state))
    monkeypatch.setenv("STEUERREPORT_PRIVATE_PROFILE", str(profile))
    monkeypatch.setenv("STEUERREPORT_V2_DB", str(database))
    monkeypatch.setenv("STEUERREPORT_V2_SECRET_VAULT_KEY_FILE", str(key_file))
    monkeypatch.setenv("STEUERREPORT_V2_REQUIRE_ENCRYPTED_SECRETS", "true")

    initialize_state()
    original_key = key_file.read_bytes()
    envelope = encrypt_secret_setting("secret.fixture", "fixture-secret", original_key)
    key_file.unlink()

    with pytest.raises(RuntimeError, match="secret_vault_key_missing"):
        initialize_state()

    assert not key_file.exists()
    key_file.write_bytes(original_key)
    monkeypatch.setenv("STEUERREPORT_V2_SECRET_VAULT_KEY_FILE", str(key_file))
    assert decode_secret_setting("secret.fixture", envelope) == "fixture-secret"


def test_container_state_normalizes_empty_optional_paths(tmp_path, monkeypatch):
    from steuerreport_v2.container_entrypoint import initialize_state

    state = tmp_path / "private-state"
    monkeypatch.setenv("STEUERREPORT_STATE_DIR", str(state))
    monkeypatch.setenv("STEUERREPORT_PRIVATE_PROFILE", "")
    monkeypatch.setenv("STEUERREPORT_V2_DB", "")
    monkeypatch.delenv("STEUERREPORT_V2_SECRET_VAULT_KEY_FILE", raising=False)

    initialize_state()

    assert not (state / "private_profile.json").exists()
    assert os.environ["STEUERREPORT_PRIVATE_PROFILE"] == ""
    assert os.environ["STEUERREPORT_V2_DB"] == str(state / "data/steuerreport_v2.duckdb")
    assert (state / "keys/vault.key").is_file()


def _state_snapshot(root: Path) -> dict[str, tuple]:
    snapshot = {}
    if not root.exists():
        return snapshot
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        info = path.lstat()
        snapshot[relative] = (
            info.st_mode,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
            path.read_bytes() if path.is_file() and not path.is_symlink() else None,
        )
    return snapshot


def test_wrong_but_well_formed_vault_key_blocks_before_writes_or_server_start(
    tmp_path, monkeypatch, capsys
):
    import duckdb

    from steuerreport_v2.container_entrypoint import initialize_state, main
    from steuerreport_v2.domain.secret_vault import decode_secret_setting, is_encrypted_envelope

    state = tmp_path / "wrong-key-state"
    profile = state / "private_profile.json"
    database = state / "data/steuerreport_v2.duckdb"
    key_file = state / "keys/vault.key"
    monkeypatch.setenv("STEUERREPORT_STATE_DIR", str(state))
    monkeypatch.setenv("STEUERREPORT_PRIVATE_PROFILE", str(profile))
    monkeypatch.setenv("STEUERREPORT_V2_DB", str(database))
    monkeypatch.setenv("STEUERREPORT_V2_SECRET_VAULT_KEY_FILE", str(key_file))
    monkeypatch.setenv("STEUERREPORT_V2_REQUIRE_ENCRYPTED_SECRETS", "true")
    monkeypatch.delenv("STEUERREPORT_V2_CONNECTOR_SETUP_TOKEN_FILE", raising=False)
    monkeypatch.delenv("STEUERREPORT_V2_ALLOW_INITIAL_VAULT_KEY_PROVISIONING", raising=False)

    initialize_state()
    original_key = key_file.read_bytes()
    service = InstallationSettingsService(DuckDbStore(database))
    service.save_provider("solscan", "synthetic-secret-value")
    setting = next(row for row in service.store.list_admin_settings() if row.key == "secret.solscan.api_key")
    assert is_encrypted_envelope(setting.value_json)

    wrong_key = bytes(value ^ 0xFF for value in original_key)
    assert len(wrong_key) == 32 and wrong_key != original_key
    key_file.write_bytes(wrong_key)
    before = _state_snapshot(state)
    connection_modes = []
    uvicorn_imports = []
    original_connect = duckdb.connect
    original_import = builtins.__import__

    def track_connection_mode(*args, **kwargs):
        connection_modes.append(kwargs.get("read_only", False))
        return original_connect(*args, **kwargs)

    def track_uvicorn_import(name, *args, **kwargs):
        if name == "uvicorn":
            uvicorn_imports.append(name)
        return original_import(name, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(duckdb, "connect", track_connection_mode)
        patch.setattr(builtins, "__import__", track_uvicorn_import)
        with pytest.raises(RuntimeError, match="existing_secret_vault_key_incompatible") as error:
            main()

    assert "synthetic-secret-value" not in str(error.value)
    assert connection_modes == [True]
    assert uvicorn_imports == []
    assert _state_snapshot(state) == before
    assert key_file.read_bytes() == wrong_key
    output = capsys.readouterr()
    assert "synthetic-secret-value" not in output.out + output.err

    key_file.write_bytes(original_key)
    restored = next(row for row in DuckDbStore(database).list_admin_settings() if row.key == setting.key)
    assert restored.value_json == setting.value_json
    assert decode_secret_setting(restored.key, restored.value_json) == "synthetic-secret-value"


def test_profile_only_state_needs_explicit_one_time_key_provisioning(tmp_path, monkeypatch):
    from steuerreport_v2.container_entrypoint import initialize_state

    state = tmp_path / "profile-only-state"
    profile = state / "private_profile.json"
    profile.parent.mkdir(parents=True)
    profile.write_text('{"synthetic":"preserve"}\n', encoding="utf-8")
    key_file = state / "keys/vault.key"
    monkeypatch.setenv("STEUERREPORT_STATE_DIR", str(state))
    monkeypatch.setenv("STEUERREPORT_PRIVATE_PROFILE", str(profile))
    monkeypatch.setenv("STEUERREPORT_V2_DB", str(state / "data/steuerreport_v2.duckdb"))
    monkeypatch.setenv("STEUERREPORT_V2_SECRET_VAULT_KEY_FILE", str(key_file))
    monkeypatch.setenv("STEUERREPORT_V2_ALLOW_INITIAL_VAULT_KEY_PROVISIONING", "true")
    monkeypatch.delenv("STEUERREPORT_V2_CONNECTOR_SETUP_TOKEN_FILE", raising=False)

    initialize_state()

    assert len(key_file.read_bytes()) == 32
    assert json.loads(profile.read_text(encoding="utf-8")) == {"synthetic": "preserve"}
    assert not (state / "data/steuerreport_v2.duckdb").exists()
    assert not (state / "connector-setup.token").exists()
