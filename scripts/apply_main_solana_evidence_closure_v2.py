#!/usr/bin/env python3
from __future__ import annotations

from steuerreport_v2.paths import PROJECT_ROOT as SOFTWARE_ROOT

from steuerreport_v2.private_settings import private_value

import argparse
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
from typing import Any

from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.db.offline_snapshot import blocked_legacy_database_operation
from steuerreport_v2.domain.review import ReviewService


PROJECT_ROOT = SOFTWARE_ROOT
SCRIPT_ROOT = PROJECT_ROOT / "scripts"
DEFAULT_DB = PROJECT_ROOT / "data/steuerreport_v2.duckdb"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "var/main_solana_evidence_closure"
PRICE_PACKAGE_SCRIPT = SCRIPT_ROOT / "import_evidence_price_package_v2.py"
TOKEN_BACKFILL_SCRIPT = SCRIPT_ROOT / "backfill_solana_token_account_evidence_v2.py"
NATIVE_BACKFILL_SCRIPT = SCRIPT_ROOT / "backfill_solana_native_balance_evidence_v2.py"
PRIMARY_TOKEN_AUDIT = (
    PROJECT_ROOT
    / "var/solana_token_account_coverage"
    / "token_account_coverage_20260710T201911Z_6K9n7yyZHxgQ9ycSak29WtVitZy1ZNTF3Jms9CErqEwP.json"
)
SHARK_TOKEN_AUDIT = (
    PROJECT_ROOT
    / "var/solana_token_account_coverage"
    / "token_account_coverage_20260710T212451Z_6K9n7yyZHxgQ9ycSak29WtVitZy1ZNTF3Jms9CErqEwP.json"
)
OPENING_BATCH_ID = "bb73e499-058e-47cb-85ca-ea623a33dae8"
WALLET = private_value('primary_solana_wallet')
EXPECTED_BALANCES = {
    "CWIF": Decimal("11310642.83"),
    "HNT": Decimal("75.175403"),
    "IOT": Decimal("0"),
    "JUP": Decimal("0.000001"),
    "MOBILE": Decimal("0"),
    "SHARK": Decimal("963.536668"),
    "SOL": Decimal("0.236133776"),
    "USDC": Decimal("0.000990"),
    "USDT": Decimal("0.000001"),
}


def _decimal(value: object) -> Decimal:
    try:
        return Decimal(str(value or "0"))
    except Exception:
        return Decimal("0")


def _state(db_path: Path) -> dict[str, Any]:
    with DuckDbStore(db_path).read_existing_snapshot() as store:
        with store.connect() as con:
            balance_rows = con.execute(
                """
                select asset, coalesce(sum(delta_quantity), 0)
                from balance_ledger
                where account = ? and asset in (select unnest(?))
                group by asset order by asset
                """,
                [WALLET, sorted(EXPECTED_BALANCES)],
            ).fetchall()
            tax_rows = con.execute(
                """
                select extract(year from disposed_at)::integer, count(*), coalesce(sum(gain_loss_eur), 0)
                from tax_lines
                where extract(year from disposed_at)::integer between 2021 and 2026
                group by 1 order by 1
                """
            ).fetchall()
            unmatched = int(con.execute("select count(*) from tax_unmatched_disposals").fetchone()[0])
            opening = int(
                con.execute(
                    "select count(*) from raw_import_batches where batch_id = ?",
                    [OPENING_BATCH_ID],
                ).fetchone()[0]
            )
            counts = {
                table: int(con.execute(f"select count(*) from {table}").fetchone()[0])
                for table in ("raw_import_batches", "raw_objects", "canonical_events", "tax_lots", "tax_lines")
            }
        gate = ReviewService(store).gate()
        balances = {str(asset): _decimal(quantity) for asset, quantity in balance_rows}
        return {
            "counts": counts,
            "balances": {asset: str(balances.get(asset, Decimal("0"))) for asset in EXPECTED_BALANCES},
            "tax_years": [
                {"year": int(year), "lines_count": int(count), "gain_loss_eur": str(gain)}
                for year, count, gain in tax_rows
            ],
            "unmatched_disposals": unmatched,
            "opening_batch_present": bool(opening),
            "review_gate": {
                "allow_export": gate.allow_export,
                "issues_open": gate.issues_open,
            },
        }


def _assert_final_state(state: dict[str, Any]) -> None:
    actual = {asset: _decimal(value) for asset, value in state["balances"].items()}
    mismatches = {
        asset: {"expected": str(expected), "actual": str(actual.get(asset, Decimal("0")))}
        for asset, expected in EXPECTED_BALANCES.items()
        if actual.get(asset, Decimal("0")) != expected
    }
    if mismatches:
        raise RuntimeError("final_balance_mismatch:" + json.dumps(mismatches, sort_keys=True))
    if state["opening_batch_present"]:
        raise RuntimeError("opening_balance_batch_still_present")
    if state["unmatched_disposals"]:
        raise RuntimeError(f"unmatched_disposals:{state['unmatched_disposals']}")
    if not state["review_gate"]["allow_export"] or state["review_gate"]["issues_open"]:
        raise RuntimeError(f"review_gate_closed:{state['review_gate']}")


def run(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    if args.execute:
        return blocked_legacy_database_operation(), 2

    db_path = Path(args.db)
    generated_at = datetime.now(timezone.utc)
    required = [
        db_path,
        PRICE_PACKAGE_SCRIPT,
        TOKEN_BACKFILL_SCRIPT,
        NATIVE_BACKFILL_SCRIPT,
        PRIMARY_TOKEN_AUDIT,
        SHARK_TOKEN_AUDIT,
    ]
    missing = [str(path) for path in required if not path.exists()]
    report: dict[str, Any] = {
        "generated_at": generated_at.isoformat(),
        "mode": "preview",
        "apply_available": False,
        "db": str(db_path),
        "required_files_missing": missing,
        "pre_state": _state(db_path) if db_path.exists() else None,
        "target_changed": False,
    }
    if missing:
        report["status"] = "blocked"
        return report, 2
    report["status"] = "ready"
    return report, 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Lesende Vorschau für den Solana-Belegabgleich")
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--backup-dir", default="/root/steuerreport_v2_backups")
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    parser.add_argument("--execute", action="store_true",
                        help="Historischer Schreibmodus. Ohne geprüften Restore gesperrt.")
    args = parser.parse_args()
    report, exit_code = run(args)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
