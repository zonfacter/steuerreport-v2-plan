#!/usr/bin/env python3
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sys


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "src"))

from steuerreport_v2.db.duckdb_store import DuckDbStore  # noqa: E402
from steuerreport_v2.db.offline_snapshot import blocked_legacy_database_operation  # noqa: E402
from steuerreport_v2.domain.binance_earn import BinanceEarnHistoryService  # noqa: E402


DEFAULT_DB = PROJECT_ROOT / "data/steuerreport_v2.duckdb"
DEFAULT_BACKUP_DIR = Path(str(PROJECT_ROOT / "var/backups/database"))
DEFAULT_ARTIFACT_DIR = PROJECT_ROOT / "var/binance_simple_earn_history"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tax_line_totals(store: DuckDbStore) -> list[dict[str, object]]:
    with store.connect() as con:
        rows = con.execute(
            """
            select
                year(disposed_at)::integer as year,
                count(*)::integer as lines_count,
                coalesce(sum(acquisition_cost_eur), 0) as acquisition_cost_eur,
                coalesce(sum(disposal_proceeds_eur), 0) as disposal_proceeds_eur,
                coalesce(sum(gain_loss_eur), 0) as gain_loss_eur
            from tax_lines
            group by year
            order by year
            """
        ).fetchall()
    return [
        {
            "year": int(year),
            "lines_count": int(count),
            "acquisition_cost_eur": str(cost),
            "disposal_proceeds_eur": str(proceeds),
            "gain_loss_eur": str(gain_loss),
        }
        for year, count, cost, proceeds, gain_loss in rows
    ]


def _prepared_summary(rows: list[dict[str, object]]) -> dict[str, object]:
    counts: Counter[str] = Counter()
    quantities: defaultdict[tuple[str, str], Decimal] = defaultdict(
        lambda: Decimal("0")
    )
    for row in rows:
        record_type = str(row.get("record_type") or "")
        asset = str(row.get("asset") or "").upper()
        counts[f"{record_type}:{asset}"] += 1
        quantity = row.get("rewards") or row.get("amount") or "0"
        quantities[(record_type, asset)] += Decimal(str(quantity))
    return {
        "rows": len(rows),
        "counts": dict(sorted(counts.items())),
        "quantities": {
            f"{record_type}:{asset}": str(quantity)
            for (record_type, asset), quantity in sorted(quantities.items())
        },
    }


def _event_summary(store: DuckDbStore, batch_id: str) -> list[dict[str, object]]:
    with store.connect() as con:
        rows = con.execute(
            """
            select event_type, coalesce(account, ''), upper(asset), count(*)::integer,
                   coalesce(sum(quantity), 0)
            from canonical_events
            where raw_object_id in (
                select raw_object_id from raw_objects where batch_id = ?
            )
            group by 1, 2, 3
            order by 3, 1, 2
            """,
            [batch_id],
        ).fetchall()
    return [
        {
            "event_type": str(event_type),
            "account": str(account),
            "asset": str(asset),
            "events_count": int(count),
            "quantity": str(quantity),
        }
        for event_type, account, asset, count, quantity in rows
    ]


def _validate_api_harvest(payload: dict[str, object]) -> None:
    requests = payload.get("requests")
    if payload.get("credential_status") != "configured":
        raise RuntimeError("binance_earn_harvest_credentials_not_configured")
    if payload.get("truncated") is True:
        raise RuntimeError("binance_earn_harvest_truncated")
    if not isinstance(requests, list) or any(
        not isinstance(item, dict) or item.get("status") != "ok"
        for item in requests
    ):
        raise RuntimeError("binance_earn_harvest_request_error")


def _assert_expected_rows(
    summary: dict[str, object],
    *,
    expected_rows: int,
    expected_jup_rewards: Decimal,
    expected_jup_redemption: Decimal,
    expected_sol_rewards: Decimal,
) -> None:
    quantities = summary["quantities"]
    if not isinstance(quantities, dict):
        raise RuntimeError("binance_earn_prepared_summary_invalid")
    expected = {
        "flexible_rewards_realtime:JUP": expected_jup_rewards,
        "flexible_redemption:JUP": expected_jup_redemption,
        "locked_rewards:SOL": expected_sol_rewards,
    }
    if int(summary["rows"]) != expected_rows:
        raise RuntimeError(
            f"binance_earn_rows_mismatch:expected={expected_rows}:actual={summary['rows']}"
        )
    for key, expected_quantity in expected.items():
        actual = Decimal(str(quantities.get(key, "0")))
        if actual != expected_quantity:
            raise RuntimeError(
                f"binance_earn_quantity_mismatch:{key}:"
                f"expected={expected_quantity}:actual={actual}"
            )


def run(args: argparse.Namespace) -> int:
    if args.execute:
        print(json.dumps(blocked_legacy_database_operation(), indent=2))
        return 2

    db_path = Path(args.db).resolve()
    harvest_path = Path(args.harvest).resolve()
    if not db_path.is_file():
        raise RuntimeError("binance_earn_database_missing")
    if not harvest_path.is_file():
        raise RuntimeError("binance_earn_harvest_missing")
    harvest_sha = _sha256(harvest_path)
    if harvest_sha != args.expected_harvest_sha256:
        raise RuntimeError(
            "binance_earn_harvest_sha_mismatch:"
            f"expected={args.expected_harvest_sha256}:actual={harvest_sha}"
        )
    harvest_payload = json.loads(harvest_path.read_text(encoding="utf-8"))
    if not isinstance(harvest_payload, dict):
        raise RuntimeError("binance_earn_harvest_payload_invalid")
    _validate_api_harvest(harvest_payload)

    with DuckDbStore(db_path).read_existing_snapshot() as store:
        service = BinanceEarnHistoryService(store)
        all_rows, prepared_rows, warnings, duplicate = service._prepared_rows_from_harvest(
            str(harvest_path)
        )
        preview = service.preview_harvest_import(str(harvest_path))
        prepared_summary = _prepared_summary(prepared_rows)
        _assert_expected_rows(
            prepared_summary,
            expected_rows=args.expected_rows,
            expected_jup_rewards=Decimal(args.expected_jup_rewards),
            expected_jup_redemption=Decimal(args.expected_jup_redemption),
            expected_sol_rewards=Decimal(args.expected_sol_rewards),
        )
        if not preview.can_execute or duplicate is not None:
            raise RuntimeError(
                f"binance_earn_preflight_blocked:{preview.blocked_reason or 'duplicate'}"
            )
        before_tax = _tax_line_totals(store)
        payload: dict[str, object] = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "mode": "dry-run",
            "apply_available": False,
            "database": str(db_path),
            "harvest_path": str(harvest_path),
            "harvest_sha256": harvest_sha,
            "api_records_total": len(all_rows),
            "prepared_summary": prepared_summary,
            "warnings": warnings,
            "preflight": preview.model_dump(mode="json"),
            "before_tax_line_totals": before_tax,
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--harvest", required=True)
    parser.add_argument("--backup-dir", default=str(DEFAULT_BACKUP_DIR))
    parser.add_argument("--artifact-dir", default=str(DEFAULT_ARTIFACT_DIR))
    parser.add_argument("--expected-harvest-sha256", required=True)
    parser.add_argument("--expected-rows", type=int, required=True)
    parser.add_argument("--expected-normalized-events", type=int, required=True)
    parser.add_argument("--expected-jup-rewards", required=True)
    parser.add_argument("--expected-jup-redemption", required=True)
    parser.add_argument("--expected-sol-rewards", required=True)
    parser.add_argument("--execute", action="store_true",
                        help="Historischer Schreibmodus. Ohne geprüften Restore gesperrt.")
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
