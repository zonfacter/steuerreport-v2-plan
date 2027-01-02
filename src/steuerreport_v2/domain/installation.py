"""Manage operator configuration outside the distributable software tree."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import tempfile
from threading import RLock
from steuerreport_v2.domain.import_paths import ImportPathError, import_path
from steuerreport_v2.domain.service_targets import ServiceTargetError, installation_url

from steuerreport_v2.contracts.installation import (
    InstallationField,
    InstallationSettings,
    InstallationSettingsWrite,
    PrivateConfigDocument,
    PrivateConfigWrite,
    SolanaV1OwnershipScopeConfig,
)
from steuerreport_v2.contracts.source_registry import SourceRegistryConfig
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.secret_vault import load_vault_key
from steuerreport_v2.domain.secrets import resolve_secret_value, upsert_secret
from steuerreport_v2.paths import PROJECT_ROOT
from steuerreport_v2.private_settings import private_profile_path, private_state_root, private_value


# Keys retain compatibility with profiles from the first privacy-clean release.
FIELDS = (
    ("primary_solana_wallet", "Solana-Hauptwallet", "Wallets", "account"),
    ("secondary_solana_wallet", "Weitere Solana-/Jupiter-Wallet", "Wallets", "account"),
    ("legacy_helium_wallet", "Helium Legacy Wallet", "Wallets", "account"),
    ("legacy_staking_wallet", "Legacy Staking Wallet", "Wallets", "account"),
    ("staking_route_wallet", "Staking-Transferroute", "Wallets", "account"),
    ("helium_mobile_position_receipt", "Helium MOBILE Position Receipt", "Wallets", "account"),
    ("helium_iot_position_receipt", "Helium IOT Position Receipt", "Wallets", "account"),
    ("configured_identifier_04", "Bitget-Einzahlungsadresse 1", "Gegenparteien", "account"),
    ("configured_identifier_79", "Bitget-Einzahlungsadresse 2", "Gegenparteien", "account"),
    ("configured_identifier_100", "Binance-Einzahlungsadresse", "Gegenparteien", "account"),
    ("configured_identifier_95", "CEX-Hauptwallet (Belegabgleich)", "Gegenparteien", "account"),
    ("configured_identifier_97", "Bitget-Gegenpartei", "Gegenparteien", "account"),
    ("configured_identifier_80", "MoonPay-Senderwallet", "Gegenparteien", "account"),
    ("import_root", "Importverzeichnis", "Dateien", "path"),
    ("blockpit_reference_file", "Blockpit-Referenzdatei", "Dateien", "path"),
    ("solscan_export_file", "Solscan-Exportdatei", "Dateien", "path"),
    ("wallet_monthly_file", "Wallet-Monatsdatei", "Dateien", "path"),
    ("jup_perps_file", "Jupiter-Perpetuals-Datei", "Dateien", "path"),
    ("bitget_support_root", "Bitget-Supportexport-Verzeichnis", "Dateien", "path"),
    ("moonpay_history_file", "MoonPay-Handelsdatei", "Dateien", "path"),
    ("bank_camt_root", "Bank-CAMT-Verzeichnis", "Dateien", "path"),
    ("bank_statement_root", "Bankauszugsverzeichnis", "Dateien", "path"),
    ("trade_republic_root", "Trade-Republic-Belege", "Dateien", "path"),
    ("inheritance_root", "Herkunftsbelege", "Dateien", "path"),
    ("v1_fx_db_file", "Optionale V1-Preisdatenbank", "Dateien", "path"),
    ("v1_connector_base_url", "Optionale V1-API", "Dienste", "url"),
    ("local_llm_base", "Lokaler LLM-Endpunkt", "Dienste", "url"),
    ("local_llm_model", "Lokales LLM-Modell", "Dienste", "text"),
    ("solana_rpc_url", "Solana-RPC-Endpunkt (ohne API-Key)", "Dienste", "url"),
    ("expected_zero_sources", "Quellen mit erwartetem Nullbestand (kommagetrennt)", "Abgleich", "text"),
)
FIELD_KEYS = {row[0] for row in FIELDS}
PROVIDERS = {"solscan": "secret.solscan.api_key", "alchemy": "secret.alchemy.api_key", "jupiter": "secret.jupiter.api_key", "helius": "secret.helius.api_key"}
CONFIG_FILES = {
    "source_registry.json", "solana_v1_ownership_scope.json",
    "solana_service_swap_tax_mappings.json", "pionex_hnt_reconciliation.json",
    "fairspot_hnt_staking_reconciliation.json", "solana_staking_position_reconciliations.json",
    "token_conversion_mappings.json",
}
_WRITE_LOCK = RLock()


class InstallationSettingsError(ValueError):
    pass


class InstallationSettingsService:
    def __init__(self, store: DuckDbStore):
        self.store = store
        self.path = private_profile_path()
        self.active = {key: private_value(key) for key in FIELD_KEYS}
        self.config_dir = Path(os.environ.get("STEUERREPORT_PRIVATE_CONFIG_DIR", private_state_root() / "configs")).expanduser()
        self.active_configs = {name: self._config_revision(name) for name in CONFIG_FILES}

    def _read(self) -> tuple[dict[str, str], str]:
        if self.path is None or not self.path.exists():
            content = b"{}"
        else:
            try:
                content = self.path.read_bytes()
            except OSError:
                raise InstallationSettingsError("profile_unreadable") from None
        try:
            data = json.loads(content)
        except (ValueError, UnicodeDecodeError):
            raise InstallationSettingsError("profile_invalid") from None
        if not isinstance(data, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in data.items()):
            raise InstallationSettingsError("profile_invalid")
        return data, hashlib.sha256(content).hexdigest()

    def _writable(self) -> bool:
        return self._profile_issue() is None

    def _profile_issue(self) -> str | None:
        if self.path is None:
            return "profile_disabled"
        if self.path.is_symlink():
            return "profile_symlink"
        if self.path.resolve().is_relative_to(PROJECT_ROOT.resolve()):
            return "profile_inside_software"
        path = self.path if self.path.exists() else self.path.parent
        while not path.exists() and path != path.parent:
            path = path.parent
        try:
            if not path.stat().st_mode & 0o222 or not os.access(path, os.W_OK):
                return "profile_permission_denied"
            if path == self.path and (not self.path.parent.stat().st_mode & 0o222 or not os.access(self.path.parent, os.W_OK)):
                return "profile_parent_permission_denied"
            if os.statvfs(path).f_flag & getattr(os, "ST_RDONLY", 1):
                return "profile_readonly_filesystem"
            if self.path.exists() and not self.path.is_file():
                return "profile_not_regular_file"
        except OSError:
            return "profile_storage_unavailable"
        return None

    def read(self) -> InstallationSettings:
        profile, revision = self._read()
        fields = []
        for key, label, group, kind in FIELDS:
            env = "STEUERREPORT_" + key.upper()
            source = "environment" if env in os.environ else "profile" if profile.get(key) else "empty"
            value = os.environ[env] if env in os.environ else profile.get(key, "")
            fields.append(InstallationField(key=key, label=label, group=group, kind=kind, value=value, source=source, editable=source != "environment"))
        providers = {}
        for provider, key in PROVIDERS.items():
            try:
                providers[provider] = bool(resolve_secret_value(self.store, key))
            except (RuntimeError, ValueError):
                providers[provider] = False
        return InstallationSettings(
            fields=fields, revision=revision,
            restart_required=(any(field.value != self.active[field.key] for field in fields)
                              or any(self._config_revision(name) != revision for name, revision in self.active_configs.items())),
            profile_writable=self._writable(), encrypted_secrets_available=load_vault_key() is not None,
            providers=providers,
            profile_issue=self._profile_issue(), server_time_utc=datetime.now(timezone.utc),
            storage_checks=self.storage_checks(),
        )

    def storage_checks(self) -> list[dict[str, str]]:
        issue = self._profile_issue()
        outside = not self.store.path.resolve().is_relative_to(PROJECT_ROOT.resolve())
        key = load_vault_key()
        return [
            {"code": "private_profile", "status": "blocked" if issue else "ready",
             "label": "Privates Profil", "detail": issue or "Profil liegt außerhalb der Software; Speicherberechtigung vorhanden.",
             "action": "STEUERREPORT_PRIVATE_PROFILE auf eine eigene Datei im persistenten Datenvolume setzen; nur dem Dienstbenutzer gezielt Zugriff geben." if issue else "Änderungen werden atomar gespeichert; nach Pfadänderungen Neustarthinweis beachten."},
            {"code": "separate_database", "status": "ready" if outside else "blocked",
             "label": "Getrennter Datenpfad", "detail": "Datenbank außerhalb der Software." if outside else "Datenbank liegt im Softwareverzeichnis.",
             "action": "STEUERREPORT_V2_DB und STEUERREPORT_STATE_DIR auf ein persistentes Datenvolume setzen. Keine bestehende Datenbank überschreiben."},
            {"code": "encrypted_vault", "status": "ready" if key is not None else "blocked",
             "label": "Verschlüsselung", "detail": "Vault-Schlüssel lesbar; Secret-Speicherung erfolgt verschlüsselt." if key is not None else "Vault-Schlüssel fehlt oder ist nicht lesbar.",
             "action": "STEUERREPORT_V2_SECRET_VAULT_KEY_FILE auf die dauerhaft gesicherte 32-Byte-Schlüsseldatei setzen. Schlüssel getrennt von der Datenbank sichern; keinen neuen Schlüssel über einen bestehenden schreiben."},
        ]

    def write(self, payload: InstallationSettingsWrite) -> InstallationSettings:
        if not self._writable():
            raise InstallationSettingsError("profile_location_not_writable")
        if set(payload.values) - FIELD_KEYS:
            raise InstallationSettingsError("unknown_profile_field")
        kinds = {row[0]: row[3] for row in FIELDS}
        values = {}
        for key, raw in payload.values.items():
            if "STEUERREPORT_" + key.upper() in os.environ:
                raise InstallationSettingsError("profile_field_managed_by_environment")
            value = raw.strip()
            if len(value) > 2048 or any(ord(c) < 32 for c in value):
                raise InstallationSettingsError("profile_field_invalid")
            if kinds[key] == "url" and value:
                try:
                    value = installation_url(key, value)
                except ServiceTargetError:
                    raise InstallationSettingsError("profile_url_invalid_or_contains_credentials") from None
            if kinds[key] == "path" and value:
                try:
                    value = import_path(value, directory=key.endswith("_root"))
                except ImportPathError:
                    raise InstallationSettingsError("profile_path_not_allowed") from None
            values[key] = value
        with _WRITE_LOCK:
            profile, revision = self._read()
            if payload.revision != revision:
                raise InstallationSettingsError("profile_revision_conflict")
            profile.update(values)
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent, delete=False) as handle:
                    temporary = Path(handle.name)
                    os.chmod(temporary, 0o600)
                    json.dump(profile, handle, sort_keys=True, indent=2)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.path)
            except OSError:
                raise InstallationSettingsError("profile_write_failed") from None
            finally:
                if temporary and temporary.exists():
                    temporary.unlink()
        return self.read()

    def save_provider(self, provider: str, value: str) -> None:
        if provider not in PROVIDERS:
            raise InstallationSettingsError("provider_not_supported")
        if load_vault_key() is None:
            raise InstallationSettingsError("encrypted_secret_vault_required")
        if not value.strip():
            raise InstallationSettingsError("api_key_required")
        upsert_secret(self.store, PROVIDERS[provider], value)

    def delete_provider(self, provider: str) -> None:
        if provider not in PROVIDERS:
            raise InstallationSettingsError("provider_not_supported")
        self.store.delete_admin_setting(PROVIDERS[provider])

    def _config_path(self, filename: str) -> Path:
        if filename not in CONFIG_FILES:
            raise InstallationSettingsError("config_file_not_supported")
        path = self.config_dir / filename
        if path.is_symlink() or path.resolve().is_relative_to(PROJECT_ROOT.resolve()):
            raise InstallationSettingsError("config_location_not_writable")
        return path

    def _read_config_content(self, filename: str) -> tuple[str, bool]:
        path = self._config_path(filename)
        try:
            return path.read_text(encoding="utf-8"), True
        except FileNotFoundError:
            if filename == "source_registry.json":
                return '{"registry_version":"unconfigured","entries":[],"ledger_adjustments":[],"transfer_evidence":[]}\n', False
            return "{}\n", False
        except (OSError, UnicodeDecodeError):
            raise InstallationSettingsError("config_unreadable") from None

    def _config_revision(self, filename: str) -> str:
        try:
            content, _ = self._read_config_content(filename)
        except InstallationSettingsError as error:
            return f"error:{error}"
        return hashlib.sha256(content.encode()).hexdigest()

    def read_config(self, filename: str) -> PrivateConfigDocument:
        content, exists = self._read_config_content(filename)
        validation_error = None
        if filename == "solana_v1_ownership_scope.json":
            try:
                SolanaV1OwnershipScopeConfig.model_validate(json.loads(content))
            except (ValueError, TypeError):
                validation_error = "solana_ownership_scope_invalid"
        return PrivateConfigDocument(
            filename=filename,
            content=content,
            revision=hashlib.sha256(content.encode()).hexdigest(),
            exists=exists,
            valid=validation_error is None,
            validation_error=validation_error,
        )

    def write_config(self, filename: str, payload: PrivateConfigWrite) -> PrivateConfigDocument:
        path = self._config_path(filename)
        try:
            value = json.loads(payload.content)
            if not isinstance(value, dict):
                raise ValueError()
            if filename == "source_registry.json":
                SourceRegistryConfig.model_validate(value)
            elif filename == "solana_v1_ownership_scope.json":
                SolanaV1OwnershipScopeConfig.model_validate(value)
            elif filename == "token_conversion_mappings.json":
                from steuerreport_v2.contracts.token_conversion import TokenConversionConfig
                TokenConversionConfig.model_validate(value)
        except (ValueError, TypeError):
            raise InstallationSettingsError("config_json_or_schema_invalid") from None
        with _WRITE_LOCK:
            current_revision = self._config_revision(filename)
            if current_revision.startswith("error:"):
                raise InstallationSettingsError(current_revision.removeprefix("error:"))
            if current_revision != payload.revision:
                raise InstallationSettingsError("config_revision_conflict")
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
                    temporary = Path(handle.name)
                    os.chmod(temporary, 0o600)
                    handle.write(payload.content)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, path)
            except OSError:
                raise InstallationSettingsError("config_write_failed") from None
            finally:
                if temporary and temporary.exists():
                    temporary.unlink()
        return self.read_config(filename)
