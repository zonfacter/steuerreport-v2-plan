#!/usr/bin/env python3
from __future__ import annotations

from steuerreport_v2.paths import PROJECT_ROOT as SOFTWARE_ROOT

import argparse
import hashlib
import json
from pathlib import Path

from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.db.offline_snapshot import blocked_legacy_database_operation
from steuerreport_v2.domain.pionex_reconciliation import (
    PionexHntReconciliationService,
)


PROJECT_ROOT = SOFTWARE_ROOT
DEFAULT_DB = PROJECT_ROOT / "data/steuerreport_v2.duckdb"
DEFAULT_CONFIG = PROJECT_ROOT / "configs/pionex_hnt_reconciliation.json"
DEFAULT_SOURCE_DIR = Path("/workspace/steuerreport/usertransfer/pionex")
DEFAULT_BACKUP_DIR = Path("/root/steuerreport_v2_backups")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _expected_pionex_batches(config: dict[str, object]) -> dict[str, str]:
    source_files = config["source_files"]
    raw = source_files["raw_trading_details"]
    return {
        "deposit-withdraw.csv": "sha256:a2efec5498ebf77ff4f2c0ce7b796818cffc87970302f3cbd43f27cd5ffab21e",
        "dust-collector.csv": "sha256:5c708492eabd555186eba2441f83addf5799abf9e199daf9b4bf98d629d8bb4d",
        str(raw["filename"]): f"sha256:{raw['sha256']}",
    }


def _validate_current_batches(
    store: DuckDbStore, expected: dict[str, str]
) -> list[dict[str, object]]:
    with store.connect() as con:
        rows = con.execute(
            """
            select b.filename, b.file_hash, count(r.raw_object_id)
            from raw_import_batches b
            left join raw_objects r using(batch_id)
            where lower(b.source) = 'pionex'
            group by b.filename, b.file_hash
            order by b.filename
            """
        ).fetchall()
    actual = {str(row[0]): str(row[1]) for row in rows}
    if actual != expected:
        raise RuntimeError(
            "unexpected_pionex_batches:"
            + json.dumps({"expected": expected, "actual": actual}, sort_keys=True)
        )
    return [
        {"filename": str(row[0]), "file_hash": str(row[1]), "raw_objects": int(row[2])}
        for row in rows
    ]


def run(args: argparse.Namespace) -> int:
    if args.execute:
        print(json.dumps(blocked_legacy_database_operation(), indent=2))
        return 2

    db_path = Path(args.db)
    config_path = Path(args.config)
    source_dir = Path(args.source_dir)
    config_sha = _sha256(config_path)
    config = json.loads(config_path.read_text(encoding="utf-8"))
    if not db_path.is_file():
        raise FileNotFoundError(db_path)
    with DuckDbStore(db_path).read_existing_snapshot() as store:
        service = PionexHntReconciliationService(
            store,
            config_path=config_path,
            source_dir=source_dir,
        )
        before = service.report()
        current_batches = _validate_current_batches(
            store, _expected_pionex_batches(config)
        )
        print(
            json.dumps(
                {
                    "mode": "dry-run",
                    "apply_available": False,
                    "config_sha256": config_sha,
                    "current_batches": current_batches,
                    "preflight": before.model_dump(mode="json"),
                },
                indent=2,
                default=str,
            ),
            flush=True,
        )
        if not before.preflight_ready:
            raise RuntimeError("pionex_reconciliation_preflight_not_ready")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Prüft lesend die SHA-gebundene Pionex-HNT-Minimalreconciliation."
    )
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    parser.add_argument("--source-dir", default=str(DEFAULT_SOURCE_DIR))
    parser.add_argument("--backup-dir", default=str(DEFAULT_BACKUP_DIR))
    parser.add_argument("--execute", action="store_true",
                        help="Historischer Schreibmodus. Ohne geprüften Restore gesperrt.")
    parser.add_argument("--expected-config-sha256", default="")
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
