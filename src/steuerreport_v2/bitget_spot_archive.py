"""Prüft alte Bitget-Kontobücher und korrigiert nur eine isolierte Datenkopie."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import tempfile
from decimal import Decimal, localcontext
from pathlib import Path

import duckdb

from steuerreport_v2.contracts.ai_changes import AiChangeApply, AiChangePreview
from steuerreport_v2.db.ai_corrections import digest
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.ai_changes import AiChangeService, _fingerprint
from steuerreport_v2.domain.bitget_spot_archive import BOOK, FILLS, SpotPlan, plan_spot_archive
from steuerreport_v2.domain.tax_years import TaxYearService


def _sha(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _mounted_copy() -> Path:
    state = Path("/state")
    db = state / "data" / "steuerreport_v2.duckdb"
    expected = {
        "STEUERREPORT_STATE_DIR": state,
        "STEUERREPORT_V2_DB": db,
        "STEUERREPORT_PRIVATE_PROFILE": state / "private_profile.json",
        "STEUERREPORT_PRIVATE_CONFIG_DIR": state / "configs",
        "STEUERREPORT_V2_SECRET_VAULT_KEY_FILE": state / "keys" / "vault.key",
        "STEUERREPORT_USERTRANSFER_ROOT": state / "imports",
    }
    if (
        os.getpid() != 1 or (os.getuid(), os.getgid()) != (10001, 10001) or not state.is_mount()
        or {p.name for p in Path("/sys/class/net").iterdir()} != {"lo"}
        or any(os.environ.get(k) != str(v) for k, v in expected.items())
    ):
        raise ValueError("bitget_spot_isolated_copy_required")
    if (
        db.resolve() != db or not db.is_file() or db.stat().st_nlink != 1 or db.stat().st_uid != 10001
        or any(os.path.lexists(str(db) + suffix) for suffix in (".wal", ".tmp"))
    ):
        raise ValueError("bitget_spot_invalid_detached_database")
    return db


def _inputs(folder: Path) -> tuple[bytes, bytes]:
    blobs = []
    for name in (BOOK, FILLS):
        f = folder / name
        if not f.is_file() or f.resolve() != f or not 0 < f.stat().st_size <= 32 * 1024**2:
            raise ValueError("bitget_spot_original_required")
        blobs.append(f.read_bytes())
    return blobs[0], blobs[1]


def _inspect(db: Path, folder: Path) -> tuple[SpotPlan, str]:
    with duckdb.connect(str(db), read_only=True) as con:
        plan = plan_spot_archive(con, *_inputs(folder))
        token = digest([plan.sha256, _fingerprint(con)])
    return plan, token


def _retain(folder: Path, plan: SpotPlan, location: Path) -> None:
    book, executions = _inputs(folder)
    if location.resolve() != location:
        raise ValueError("bitget_spot_invalid_evidence_path")
    location.mkdir(parents=True, mode=0o700, exist_ok=True)
    for blob, expected in ((book, plan.book_hash), (executions, plan.executions_hash)):
        if hashlib.sha256(blob).hexdigest() != expected:
            raise ValueError("bitget_spot_plan_changed")
        target = location / (expected + ".csv")
        if not os.path.lexists(target):
            with target.open("xb") as file:
                file.write(blob)
                file.flush()
                os.fsync(file.fileno())
            target.chmod(0o400)
        if target.resolve() != target or not target.is_file() or _sha(target) != expected:
            raise ValueError("bitget_spot_evidence_mismatch")


def _run_plan(store: DuckDbStore, plan: SpotPlan) -> None:
    workflow = AiChangeService(store)
    for item in plan.corrections:
        draft = workflow.create(item, origin="manual")
        preview = workflow.preview(draft.change_set_id, AiChangePreview(selected_indices=list(range(len(item.changes)))))
        workflow.apply(draft.change_set_id, AiChangeApply(
            preview_sha256=preview.preview["preview_sha256"], actor="bitget_spot_archive",
            rationale="Getrennte Datenkopie. Finanzbuch und Ausführungen vollständig abgeglichen. Keine fachliche Freigabe.",
            confirm=True, evidence_checked=True,
        ))


def _totals(store: DuckDbStore) -> dict:
    by_year = TaxYearService(store)._payment_tax_totals_by_year()
    with store.connect() as con:
        missing = con.execute("select count(*) from tax_unmatched_disposals").fetchone()[0]
        balances = con.execute(
            "select account, asset, sum(delta_quantity) from balance_ledger group by account, asset order by all"
        ).fetchall()
    return dict(years=by_year, missing=missing, balances=balances)


def _deltas(before: dict, after: dict, account: str | None) -> dict:
    with localcontext() as ctx:
        ctx.prec = 80
        return _compare(before, after, account)


def _compare(before: dict, after: dict, account: str | None) -> dict:
    changes = {}
    for year in sorted(before["years"].keys() | after["years"].keys()):
        start = before["years"].get(year, {})
        end = after["years"].get(year, {})
        fields = {
            key: str(Decimal(end.get(key, 0)) - Decimal(start.get(key, 0)))
            for key in sorted(start.keys() | end.keys()) if end.get(key, 0) != start.get(key, 0)
        }
        if fields:
            changes[year] = fields
    old = {(owner, asset): quantity for owner, asset, quantity in before["balances"]}
    new = {(owner, asset): quantity for owner, asset, quantity in after["balances"]}
    expected = account, "USDT"
    different = {key for key in old.keys() | new.keys() if old.get(key, 0) != new.get(key, 0)}
    if different - {expected}:
        raise ValueError("bitget_spot_unexpected_asset_change")
    return dict(
        years=changes, missing_before=before["missing"], missing_after=after["missing"],
        usdt_delta=str(new.get(expected, 0) - old.get(expected, 0)),
    )


def evaluate_copy(db: Path, folder: Path, *, simulate: bool = False, apply_plan: str | None = None) -> dict:
    """Arbeitsdatei neben der Kopie. Kein Austausch bei einer unvollständigen Berechnung."""
    plan, token = _inspect(db, folder)
    report = dict(plan_sha256=token, groups=plan.groups, trades=plan.trades, pending=plan.changes,
                  verified_corrections=plan.confirmed, applied=False)
    if apply_plan is not None and (not re.fullmatch("[a-f0-9]{64}", apply_plan) or apply_plan != token):
        raise ValueError("bitget_spot_plan_changed")
    if not plan.changes or not (simulate or apply_plan):
        return report
    if apply_plan is not None and (simulate or _mounted_copy() != db):
        raise ValueError("bitget_spot_isolated_copy_required")
    if shutil.disk_usage(db.parent).free < db.stat().st_size * 3 + 256 * 1024**2:
        raise ValueError("bitget_spot_storage_insufficient")
    baseline = _sha(db)
    with tempfile.NamedTemporaryFile(prefix=".spot-", suffix=".duckdb", dir=db.parent, delete=False) as handle:
        work = Path(handle.name)
    try:
        # Gleicher Ordner, damit der Belegpfad für bestehende Börsentransfers erhalten bleibt.
        shutil.copyfile(db, work)
        if _sha(work) != baseline or _inspect(work, folder)[1] != token:
            raise ValueError("bitget_spot_copy_mismatch")
        clone = DuckDbStore(work)
        before = _totals(clone)
        _run_plan(clone, plan)
        report.update(_deltas(before, _totals(clone), plan.account))
        final, _ = _inspect(work, folder)
        if final.changes or final.confirmed != plan.confirmed + plan.changes:
            raise ValueError("bitget_spot_corrections_incomplete")
        if _sha(db) != baseline or _inspect(db, folder)[1] != token:
            raise ValueError("bitget_spot_plan_changed")
        if apply_plan is not None:
            _retain(folder, plan, db.parent / "bitget_spot_evidence")
            if _mounted_copy() != db or os.path.lexists(str(work) + ".wal") or _sha(db) != baseline:
                raise ValueError("bitget_spot_plan_changed")
            os.replace(work, db)
            report["applied"] = True
        return report
    finally:
        work.unlink(missing_ok=True)
        Path(str(work) + ".wal").unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--simulate", action="store_true", help="Auswirkung berechnen und Arbeitsdatei verwerfen")
    mode.add_argument("--apply-plan", help="Nur die getrennte Kopie mit dem geprüften Plan aktualisieren")
    args = parser.parse_args()
    os.umask(0o077)
    result = evaluate_copy(_mounted_copy(), Path("/evidence"), simulate=args.simulate, apply_plan=args.apply_plan)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
