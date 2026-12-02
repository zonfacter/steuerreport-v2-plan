#!/usr/bin/env python3
from __future__ import annotations

from steuerreport_v2.paths import PROJECT_ROOT as SOFTWARE_ROOT

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.db.offline_snapshot import blocked_legacy_database_operation
from steuerreport_v2.domain.moonpay_receipts import MoonpayReceiptService


PROJECT_ROOT = SOFTWARE_ROOT
DEFAULT_DB = PROJECT_ROOT / "data/steuerreport_v2.duckdb"
DEFAULT_TRADE_HISTORY = Path(
    "/workspace/steuerreport/usertransfer/MoonPay_trade-history.csv"
)
DEFAULT_BACKUP_DIR = Path(
    str(PROJECT_ROOT / "var/backups/database")
)
DEFAULT_ARTIFACT_DIR = PROJECT_ROOT / "var/moonpay_receipts"


def _sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _tax_line_totals(store: DuckDbStore) -> list[dict[str, object]]:
    with store.connect() as con:
        rows = con.execute(
            """
            select
                year(disposed_at)::integer as year,
                count(*)::integer as lines_count,
                coalesce(sum(gain_loss_eur), 0) as gain_loss_eur
            from tax_lines
            group by year
            order by year
            """
        ).fetchall()
    return [
        {"year": int(year), "lines_count": int(count), "gain_loss_eur": str(total)}
        for year, count, total in rows
    ]


def _moonpay_lots(
    store: DuckDbStore, event_ids: list[str]
) -> list[dict[str, object]]:
    placeholders = ",".join("?" for _ in event_ids)
    with store.connect() as con:
        rows = con.execute(
            f"""
            select
                upper(e.asset) as asset,
                count(*)::integer as lots_count,
                coalesce(sum(l.quantity_total), 0) as quantity,
                coalesce(sum(l.cost_basis_eur_total), 0) as cost_basis_eur
            from tax_lots l
            join canonical_events e on e.event_id = l.source_event_id
            where e.event_id in ({placeholders})
            group by upper(e.asset)
            order by asset
            """,
            event_ids,
        ).fetchall()
    return [
        {
            "asset": str(asset),
            "lots_count": int(count),
            "quantity": str(quantity),
            "cost_basis_eur": str(cost_basis),
        }
        for asset, count, quantity, cost_basis in rows
    ]


def run(args: argparse.Namespace) -> int:
    if args.execute:
        print(json.dumps(blocked_legacy_database_operation(), indent=2))
        return 2

    db_path = Path(args.db).resolve()
    trade_history_path = Path(args.trade_history).resolve()
    if not db_path.is_file():
        raise RuntimeError("moonpay_database_missing")
    if not trade_history_path.is_file():
        raise RuntimeError("moonpay_trade_history_missing")
    trade_history_sha = _sha256(trade_history_path)
    if trade_history_sha != args.expected_trade_history_sha256:
        raise RuntimeError(
            "moonpay_trade_history_sha_mismatch:"
            f"expected={args.expected_trade_history_sha256}:actual={trade_history_sha}"
        )

    with DuckDbStore(db_path).read_existing_snapshot() as store:
        service = MoonpayReceiptService(store, trade_history_path=trade_history_path)
        preflight = service.report()
        if not preflight.strict_ready or preflight.ready_count != 12:
            raise RuntimeError(
                "moonpay_preflight_not_ready:"
                f"status={preflight.status}:ready={preflight.ready_count}:"
                f"candidates={preflight.candidates_count}"
            )
        if args.expected_bank_camt_semantic_sha256:
            if (
                preflight.bank_camt_semantic_sha256
                != args.expected_bank_camt_semantic_sha256
                or preflight.bank_debits_matched_count != preflight.ready_count
                or preflight.total_bank_debits_eur
                != preflight.total_receipt_cost_basis_eur
            ):
                raise RuntimeError(
                    "moonpay_bank_camt_preflight_mismatch:"
                    f"expected={args.expected_bank_camt_semantic_sha256}:"
                    f"actual={preflight.bank_camt_semantic_sha256}:"
                    f"matched={preflight.bank_debits_matched_count}:"
                    f"bank={preflight.total_bank_debits_eur}:"
                    f"basis={preflight.total_receipt_cost_basis_eur}"
                )
        event_ids = [item.event_id for item in preflight.items]
        before_lines = _tax_line_totals(store)
        before_lots = _moonpay_lots(store, event_ids)
        payload: dict[str, object] = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "mode": "dry-run",
            "apply_available": False,
            "database": str(db_path),
            "trade_history_path": str(trade_history_path),
            "trade_history_sha256": trade_history_sha,
            "preflight": preflight.model_dump(mode="json"),
            "before_tax_line_totals": before_lines,
            "before_moonpay_lots": before_lots,
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--trade-history", default=str(DEFAULT_TRADE_HISTORY))
    parser.add_argument("--backup-dir", default=str(DEFAULT_BACKUP_DIR))
    parser.add_argument("--artifact-dir", default=str(DEFAULT_ARTIFACT_DIR))
    parser.add_argument("--expected-trade-history-sha256", required=True)
    parser.add_argument("--expected-bank-camt-semantic-sha256")
    parser.add_argument("--execute", action="store_true",
                        help="Historischer Schreibmodus. Ohne geprüften Restore gesperrt.")
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
