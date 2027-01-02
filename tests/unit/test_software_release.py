import importlib.util
from pathlib import Path
import re
import zipfile


def _builder():
    path = Path(__file__).resolve().parents[2] / "scripts/build_software_release_v2.py"
    spec = importlib.util.spec_from_file_location("software_release_builder", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_release_excludes_case_work_runtime_and_originals():
    builder = _builder()
    for name in (
        "src/steuerreport_v2/domain/family_law_disclosure.py",
        "tests/unit/test_legal_email_archive.py",
        "scripts/build_lawyer_crypto_disclosure_package_v2.py",
        "docs/729_CONFIDENTIAL_FAMILY_LAW_DISCLOSURE_PACKAGE_2026-09-24.md",
        "data/steuerreport.duckdb", "frontend/node_modules/a.js",
        "frontend/dist/index.html", ".env", "src/steuerreport_v2.egg-info/PKG-INFO",
        "tests/evidence.pdf", "tests/export.csv", "../secret.py",
        "frontend/public/import-vorlagen/private.csv",
        "frontend/public/import-vorlagen/private.xlsx",
        "configs/source_registry.json", "configs/solana_v1_ownership_scope.json",
        "src/steuerreport_v2/connector-setup.token", "frontend/public/operator.token",
        "tests/private-backup.tar.gz", "tests/state-backup.zip", "tests/state-backup.zst",
        "frontend/private-backup.tgz", "scripts/private-backup.tar",
    ):
        assert not builder.software_path(name), name
    for name in (
        "src/steuerreport_v2/domain/tax_filing_audit.py",
        "src/steuerreport_v2/domain/mobile_documents.py",
        "tests/unit/test_tax_filing_audit.py", "frontend/package-lock.json",
        "docs/openapi/steuerreport-v2-openapi.json", ".env.example",
        "docs/RELEASE_0.2.0rc42.md", "docs/RELEASE_0.2.0rc41.md",
        "docs/RELEASE_0.2.0rc40.md",
        "docs/RELEASE_0.2.0rc39.md",
        "docs/STORAGE_DIAGNOSE.md", "docs/DOCKER_LAYER_CACHE.md",
        "docs/DOCKER_BACKUP_RESTORE.md", "docs/OFFLINE_DATENBANKKOPIE.md",
        "docs/audit/ISSUE53_OFFLINE_INTEGRATION_2026-11-15.md",
        "docs/audit/PORTABLE_STATE_INTEGRATION_2026-11-15.md",
        "docs/audit/ISSUE49_CHECKPOINT_VERTRAG_2026-11-15.md",
        "docs/audit/ISSUE49_CHECKPOINT_INTEGRATION_2026-11-15.md",
        "docs/audit/ISSUE46_ZEITBELEG_VERTRAG_2026-11-15.md",
        "docs/audit/ISSUE46_ZEITBELEG_INTEGRATION_2026-11-15.md",
        "docs/audit/ISSUE46_POSITIVER_BELEGPFAD_VERTRAG_2026-11-15.md",
        "docs/audit/ISSUE46_63_BELEGZULASSUNG_2026-11-15.md",
        "docs/audit/ISSUE63_RECENT_VERTRAG_2026-11-15.md",
        "docs/audit/ISSUE46_IMPORTBELEG_READER_VERTRAG_2026-11-15.md",
        "docs/audit/ISSUE46_63_IMPORTBELEGE_RECENT_2026-11-15.md",
        "docs/audit/ISSUE46_MENSCHLICHE_PREISBESTAETIGUNG_VERTRAG_2026-11-15.md",
        "docs/audit/ISSUE46_MENSCHLICHE_PREISBESTAETIGUNG_2026-11-15.md",
        "docs/audit/2026-11-15/price_admission_acceptance_original.py",
        "docs/audit/2026-11-15/price_admission_readonly_review_original.py",
        "docs/STICHTAG_ZEITBELEGE.md",
        "docs/ISSUE_49_AKTUELLE_PORTFOLIOPREISE.md",
        "scripts/docker_state_v2.py", "src/steuerreport_v2/db/offline_snapshot.py",
        "docs/RELEASE_0.2.0rc36.md", "docs/RELEASE_0.2.0rc35.md",
        "docs/audit/2026-10-28/acceptance_tests.py",
        "docs/audit/2026-10-28/issues/issue2-original.py",
        "configs/source_registry.example.json",
        "configs/provider_request_references.json",
        "configs/binance_small_assets_price_evidence_20260710.json",
        "frontend/public/benutzerleitfaden.pdf", "frontend/public/import-vorlage.csv",
        "frontend/public/importformate.pdf", "docs/IMPORTFORMATE.md",
        "frontend/public/ki-einsatzleitfaden.pdf", "docs/KI_EINSATZLEITFADEN.md",
        "frontend/public/import-vorlagen/import-vorlagen.xlsx",
        "frontend/public/import-vorlagen/bitget.csv",
        "frontend/public/import-vorlagen/mexc.csv",
        "docs/RELEASE_0.2.0rc63.md", "docs/RELEASE_0.2.0rc62.md", "docs/RELEASE_0.2.0rc61.md", "docs/RELEASE_0.2.0rc60.md", "docs/CRYPTO_COM_BELEGE.md",
        "docs/RELEASE_0.2.0rc59.md", "docs/PRODUKTABNAHME.md", "docs/BITGET_SPOT_ARCHIV.md",
        "docs/HELIUM_UND_JUPITER.md",
        "docs/portfolio-current-price-selection.md", "docs/market-prices-native-docker.md",
        "docs/MARKTPREISE_TAGESABRUF.md",
        "docs/audit/LEGACY_NACHWEISE_2026-12-14.md",
        "docs/audit/ISSUE19_WORKFLOW_NACHINVENTUR_2026-11-15.md",
        "docs/ISSUE_44_FX_BACKFILL_GRENZEN.md",
    ):
        assert builder.software_path(name), name


def test_release_zip_is_reproducible_and_preserves_bytes(tmp_path):
    builder = _builder()
    source = tmp_path / "source.py"
    source.write_bytes(b"print('software')\n")
    first = tmp_path / "first.zip"
    second = tmp_path / "second.zip"
    builder.write_zip(first, [("src/source.py", source)])
    builder.write_zip(second, [("src/source.py", source)])
    assert first.read_bytes() == second.read_bytes()
    with zipfile.ZipFile(first) as archive:
        assert archive.testzip() is None
        assert archive.read("src/source.py") == source.read_bytes()


def test_release_contains_local_links_from_entry_points():
    builder = _builder()
    for guide in ("README.md", "docs/PRODUKTABNAHME.md", "docs/RELEASE_0.2.0rc63.md", "docs/RELEASE_0.2.0rc62.md", "docs/RELEASE_0.2.0rc61.md", "docs/RELEASE_0.2.0rc60.md", "docs/CRYPTO_COM_BELEGE.md",
                  "docs/RELEASE_0.2.0rc59.md",
                  "docs/audit/LEGACY_NACHWEISE_2026-12-14.md", "docs/MARKTPREISE_TAGESABRUF.md",
                  "docs/market-prices-native-docker.md", "docs/INBETRIEBNAHME.md", "docs/BITGET_SPOT_ARCHIV.md",
                  "docs/HELIUM_UND_JUPITER.md"):
        path = builder.ROOT / guide
        for href in re.findall(r"\]\(([^ )]+)", path.read_text(encoding="utf-8")):
            name = href.split("#", 1)[0]
            if not name or name.startswith(("https:", "http:", "/", "mailto:")):
                continue
            target = (path.parent / name).resolve()
            assert target.is_file() and builder.software_path(target.relative_to(builder.ROOT).as_posix()), (guide, href)


def test_release_delivers_versioned_documents_and_nested_frontend_files(tmp_path):
    builder = _builder()
    assert builder.software_path(".gitattributes")
    for path in builder.DOCUMENTS | builder.PUBLIC_DOCUMENTS:
        assert (builder.ROOT / path).is_file(), path
    frontend = tmp_path / "source/frontend/dist"
    (frontend / "assets").mkdir(parents=True)
    (frontend / "index.html").write_bytes(b"<title>test</title>")
    (frontend / "assets/app.js").write_bytes(b"// test")
    (tmp_path / "SOURCE_MANIFEST.json").write_text('{"files":[],"version":"test"}')
    builder.package(tmp_path)
    with zipfile.ZipFile(tmp_path / "distributions/steuerreport-v2-test-frontend.zip") as archive:
        assert archive.testzip() is None
        assert archive.namelist() == ["assets/app.js", "index.html"]
        assert archive.read("assets/app.js") == b"// test"


def test_privacy_guard_rejects_new_hardcoded_wallet_defaults(tmp_path):
    path = Path(__file__).resolve().parents[2] / "scripts/check_private_data_v2.py"
    spec = importlib.util.spec_from_file_location("private_data_guard", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    package = tmp_path / "src/steuerreport_v2"
    package.mkdir(parents=True)
    code = package / "example.py"
    code.write_text('PRIMARY_SOLANA_WALLET = "' + "1" * 32 + '"\n')
    assert module.violations(tmp_path) == ["src/steuerreport_v2/example.py:1:hardcoded_account"]
    code.write_text('PRIMARY_SOLANA_WALLET = private_value("primary_solana_wallet")\n')
    assert module.violations(tmp_path) == []
