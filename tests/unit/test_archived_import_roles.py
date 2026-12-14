from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from steuerreport_v2.api.app import create_app
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.import_coverage import ImportCoverageService
from steuerreport_v2.domain.import_policy import ImportPolicyService


SPOT = "Spot Financial Record.csv"
FUTURES = "Futures Financial Record.csv"
SUPPORT = ("Spot Trading History.csv", "Futures Trading History.csv", "Strategy.csv", "Deposit-Withdrawal History.csv")
SPOT_HEADER = (
    "Order no.,UID,Coin,Type,Action,Quantity,Amount (USDT),Fee (Coin quantity),"
    "Fee (USDT),Balance before action (Coin quantity),Balance after action (Coin quantity),"
    "Creation timestamp (+8 UTC)"
)
FUTURES_HEADER = (
    "UID,Coin,Trading Pair,Action (English),Balance before action,Surplus/deduction (after fee),"
    "Surplus/deduction (before fee),Fee,Timestamp UTC+8 (Order)"
)


def _folder(root: Path, uid: str = "203") -> Path:
    return root / "bitget" / f"UID-{uid}-trade-record"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


def _ledger(uid: str = "203", filename: str = SPOT) -> str:
    if filename == SPOT:
        header = SPOT_HEADER
        movement = f"1,{uid},USDT,Transfer,deposit,1,1,0,0,0,1,2024-02-01 08:15:00"
    else:
        header = FUTURES_HEADER
        movement = f"{uid},USDT,ETHUSDT,close_long,20,1,1,0,2024-02-01 08:20:00"
    title = Path(filename).stem
    return f"\ufeff{title}{',' * header.count(',')}\r\n{header}\r\n{movement}\r\n"


def test_archive_scan_separates_ledgers_and_evidence_without_creating_bookings(tmp_path):
    root = tmp_path / "input"
    for filename in (SPOT, FUTURES):
        _write(_folder(root) / filename, _ledger(filename=filename))
    for filename in SUPPORT:
        _write(_folder(root) / filename, "Date,Coin,Type,Amount\n2024-02-01,USDT,deposit,1\n")
    before = {p: p.read_bytes() for p in root.rglob("*.csv")}
    store = DuckDbStore(tmp_path / "test.duckdb")
    client = TestClient(create_app(store))
    for _ in range(2):
        audit = client.get("/api/v1/import/policy/audit", params={"root_path": str(root)}).json()["data"]
        assert (audit["files_total"], audit["curated_primary"], audit["reference_only"]) == (6, 2, 4)
        assert audit["unclassified"] == audit["imported_files"] == 0
        assert {Path(d["file_path"]).name for d in audit["decisions"] if d["can_be_realimport"]} == {SPOT, FUTURES}
        scan = client.get("/api/v1/import/coverage", params={"root_path": str(root)}).json()["data"]
        assert scan["files_scanned"] == 6
        assert {Path(d["file_path"]).name for d in scan["rows"] if d["can_import"]} == {SPOT, FUTURES}
        assert all(r["source"] == "bitget" for r in scan["rows"])
    assert store.list_import_batches() == []
    assert store.list_canonical_events() == []
    assert before == {p: p.read_bytes() for p in root.rglob("*.csv")}


@pytest.mark.parametrize("filename", [SPOT, FUTURES])
@pytest.mark.parametrize("case", [
    "other_account", "mixed", "title", "padded_title", "no_rows", "duplicate_column", "short",
    "no_time", "missing_uid", "invalid_utf8", "empty_uid", "not_numeric", "unknown_column",
    "empty_coin", "amount", "date_only", "date_empty",
])
def test_unproven_bitget_account_is_not_an_import_candidate(tmp_path, filename, case):
    folder = _folder(tmp_path, "wrong" if case == "not_numeric" else "203")
    title, header, line = _ledger(filename=filename).splitlines()
    if case == "other_account":
        line = line.replace("203", "204")
    if case == "mixed":
        line += "\n" + line.replace("203", "205")
    if case == "title":
        title = "Other export"
    if case == "padded_title":
        title += "x"
    if case == "no_rows":
        line = ""
    if case == "duplicate_column":
        header += ", uid "
        line += ",203"
    if case == "short":
        line = line.rsplit(",", 1)[0]
    if case == "no_time":
        header = header.rsplit(",", 1)[0] + ",Other"
    if case == "empty_coin":
        line = line.replace(",USDT,", ",,")
    if case == "amount":
        line = line.replace(",1,1,0,", ",NaN,NaN,0,")
    if case == "date_only":
        line = line.rsplit(" ", 1)[0]
    if case == "date_empty":
        line = line.rsplit(",", 1)[0] + ","
    if case == "missing_uid":
        header = header.replace("UID", "User")
    if case == "empty_uid":
        line = line.replace("203", "")
    if case == "unknown_column":
        header = header.replace("Coin,", "Asset,")
    p = _write(folder / filename, f"{title}\n{header}\n{line}\n")
    if case == "invalid_utf8":
        p.write_bytes(p.read_bytes() + b"\xff")
    candidate, = ImportPolicyService().audit(str(tmp_path)).decisions
    assert not candidate.can_be_realimport and not candidate.imported
    assert candidate.category == "unclassified" and candidate.action == "review_required"
    result, = ImportCoverageService(DuckDbStore(tmp_path / "checks.duckdb")).scan(str(tmp_path)).rows
    assert not result.can_import and result.error


@pytest.mark.parametrize("path", [
    "Archiv/kanzlei-emailarchiv-20241231T150000Z/03_Anlagenpool/binance/Trades.csv",
    "Archiv/kanzlei-emailarchiv-20241231T150000Z/02_Themen/Steuer/Spot Trading History.csv",
    "Archiv/kanzlei-emailarchiv-20241231T150000Z/00_Uebersicht/index.csv",
    "evidence-package/tax-year-2023-canonical-events.csv",
    "Steuerfälle/evidence-package/01_Transaktionen/tax-year-2023-reward-mining-staking-events.csv",
    "evidence-package/02_Steuerliche_CSVs/tax-year-2023-tax-lines.csv",
    "Steuerfälle/evidence-package/filing-checklist.csv",
    "Steuerfaelle/2023/Rechnungen/Beispiel_Rechnung_CSV.csv",
    "Steuerfälle/2023/Rechnungen/Februar_Rechnung_CSV.csv",
    "Bankdaten/Umsätze Barclays.xlsx",
    "Kopien/Umsaetze Barclays.XLSX",
])
def test_known_evidence_is_never_previewed_as_a_primary_file(tmp_path, monkeypatch, path):
    f = _write(tmp_path / path, "time,asset,amount,type\n2024-02-01,USDT,9,deposit\n")
    store = DuckDbStore(tmp_path / "preview.duckdb")
    def unexpected_read(*args, **kwargs):
        pytest.fail("Eine reine Referenzdatei wurde als Buchungsdatei geöffnet")
    monkeypatch.setattr(Path, "read_bytes", unexpected_read)
    for root in (tmp_path, f.parent):
        decision, = ImportPolicyService().audit(str(root)).decisions
        assert decision.category == "reference_only" and not decision.can_be_realimport
        assert not decision.imported
        row, = ImportCoverageService(store).scan(str(root)).rows
        assert not row.can_import and not row.columns and row.row_count == 0 and row.error


@pytest.mark.parametrize("path", [
    "unrelated/transactions.csv",
    "tax-year-2023-tax-lines.csv",
    "unknown/Beispiel_Rechnung_CSV.csv",
    "mail/kanzlei-emailarchiv-nodata/03_Anlagenpool/trades.csv",
    "other/UID-203-trade-record/Spot Financial Record.csv",
    "bitget/UID-203-trade-record/other.csv",
    "bitget/UID-203-trade-record/nested/Spot Financial Record.csv",
    "evidence-package/import.csv",
])
def test_ambiguous_names_stay_unclassified(tmp_path, path):
    _write(tmp_path / path, _ledger())
    decision, = ImportPolicyService().audit(str(tmp_path)).decisions
    assert decision.category == "unclassified" and not decision.can_be_realimport


def test_a_matching_basename_is_no_proof_for_a_second_account_or_changed_content(tmp_path):
    first = _write(_folder(tmp_path) / SPOT, _ledger())
    other = _write(_folder(tmp_path, "204") / SPOT, _ledger("204"))
    digest = "sha256:" + hashlib.sha256(first.read_bytes()).hexdigest()
    def batches():
        return [
            SimpleNamespace(filename=SPOT, batch_id="first", file_hash=digest, source="bitget"),
            SimpleNamespace(filename=str(other), batch_id="wrong-hash", file_hash=digest, source="bitget"),
            SimpleNamespace(filename=SPOT, batch_id="wrong-source", file_hash=digest, source="unknown"),
        ]
    service = ImportPolicyService(SimpleNamespace(list_import_batches=batches))
    a, b = service.audit(str(tmp_path)).decisions
    assert a.imported_batch_ids == ["first"] and a.imported_sources == ["bitget"]
    assert not b.imported
    _write(first, _ledger().replace("08:15", "08:16"))
    assert service.audit(str(tmp_path)).imported_files == 0


def test_ledger_symlink_cannot_grant_import_status(tmp_path):
    root = tmp_path / "input"
    f = _folder(root) / SPOT
    f.parent.mkdir(parents=True)
    try:
        f.symlink_to(_write(tmp_path / SPOT, _ledger()))
    except OSError:
        pytest.skip("Symlinks sind auf diesem System nicht verfügbar")
    candidate, = ImportPolicyService().audit(str(root)).decisions
    assert not candidate.can_be_realimport and candidate.category == "unclassified"


def test_validated_file_changed_before_parser_is_not_accepted(tmp_path, monkeypatch):
    folder = _folder(tmp_path / "input")
    candidate = _write(folder / SPOT, _ledger())
    reader = Path.read_bytes

    def change_after_inspection(path):
        if path == candidate:
            return _ledger("501").encode()
        return reader(path)

    monkeypatch.setattr(Path, "read_bytes", change_after_inspection)
    store = DuckDbStore(tmp_path / "test.duckdb")
    row, = ImportCoverageService(store).scan(str(folder)).rows
    assert not row.can_import
    assert "geändert" in row.error
    assert not store.list_import_batches()


def test_repeated_financial_row_reference_does_not_authorize_an_import(tmp_path):
    content = _ledger()
    _write(_folder(tmp_path) / SPOT, content + content.splitlines()[-1] + "\n")
    row, = ImportPolicyService().audit(str(tmp_path)).decisions
    assert not row.can_be_realimport
