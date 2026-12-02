#!/usr/bin/env python3
from __future__ import annotations

import argparse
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


DEFAULT_DB = PROJECT_ROOT / "data/steuerreport_v2.duckdb"
DEFAULT_CONFIG = PROJECT_ROOT / "configs/crypto_price_sources.json"
DEFAULT_BACKUP_DIR = Path(str(PROJECT_ROOT / "var/backups/database"))
DEFAULT_ARTIFACT_DIR = PROJECT_ROOT / "var/price_source_identity"
DEFAULT_API_BASE = "http://127.0.0.1:8010"

CWIF_MINT = "7atgF8KQo4wJrD5ATGX7t1V2zVvykPJbFfNeVf1icFv1"
CWIF_INCOME_QUANTITY = Decimal("384000")
CWIF_PRICE_EUR = Decimal("0.00000033943898562")
CWIF_EXPECTED_COST_EUR = CWIF_INCOME_QUANTITY * CWIF_PRICE_EUR
CWIF_PRICE_AT = "2024-03-30T00:00:00Z"
CWIF_SOURCE = (
    f"defillama_token_history:solana:{CWIF_MINT}:"
    "usd_eur:v1_fx_cache:2024-03-30"
)

CURRENT_ASSETS = (
    "CBDC",
    "CWIF",
    "HNT",
    "JLWSOL",
    "JUP",
    "SHARK",
    "SOL",
    "SPCXX",
    "USDC",
    "USDT",
)
PRICE_RANGES_EUR = {
    "CBDC": (Decimal("0.0000000001"), Decimal("0.001")),
    "CWIF": (Decimal("0.000000000001"), Decimal("0.0001")),
    "HNT": (Decimal("0.0001"), Decimal("100")),
    "JLWSOL": (Decimal("1"), Decimal("1000")),
    "JUP": (Decimal("0.0001"), Decimal("100")),
    "SHARK": (Decimal("0.00000001"), Decimal("1")),
    "SOL": (Decimal("1"), Decimal("1000")),
    "SPCXX": (Decimal("1"), Decimal("10000")),
    "USDC": (Decimal("0.5"), Decimal("1.5")),
    "USDT": (Decimal("0.5"), Decimal("1.5")),
}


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
            select year(disposed_at)::integer, count(*)::integer,
                   coalesce(sum(acquisition_cost_eur), 0),
                   coalesce(sum(disposal_proceeds_eur), 0),
                   coalesce(sum(gain_loss_eur), 0)
            from tax_lines
            group by 1
            order by 1
            """
        ).fetchall()
    return [
        {
            "year": int(year),
            "lines_count": int(count),
            "acquisition_cost_eur": str(cost),
            "disposal_proceeds_eur": str(proceeds),
            "gain_loss_eur": str(gain),
        }
        for year, count, cost, proceeds, gain in rows
    ]


def _cwif_income_lot(store: DuckDbStore) -> dict[str, str]:
    with store.connect() as con:
        row = con.execute(
            """
            select e.event_id, e.event_time, l.quantity_total,
                   l.cost_basis_eur_total
            from tax_lots l
            join canonical_events e on e.event_id = l.source_event_id
            where upper(l.asset) = 'CWIF' and e.event_type = 'income'
            order by e.event_time
            """
        ).fetchone()
    if row is None:
        raise RuntimeError("cwif_income_lot_missing")
    return {
        "event_id": str(row[0]),
        "event_time": str(row[1]),
        "quantity": str(row[2]),
        "cost_basis_eur": str(row[3]),
    }


def _validate_config(path: Path) -> list[dict[str, str]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    assets = {
        str(item.get("symbol") or "").upper(): item
        for item in payload.get("assets", [])
        if isinstance(item, dict)
    }
    expected = {
        "CBDC": "solana:2KFZCkfxj1Us8YRQZa5vktSxy3GPzFZvVhWj91n8Fv2J",
        "CWIF": f"solana:{CWIF_MINT}",
        "JLWSOL": "solana:2uQsyo1fXXQkDtcpXnLofWy88PxcvnfH2L8FPSE62FVU",
        "SHARK": "solana:SHARKSYJjqaNyxVfrpnBN9pjgkhwDhatnMyicWPnr1s",
    }
    rows: list[dict[str, str]] = []
    for asset, expected_id in expected.items():
        actual = str((assets.get(asset) or {}).get("defillama_id") or "")
        if actual != expected_id:
            raise RuntimeError(
                f"price_identity_config_mismatch:{asset}:"
                f"expected={expected_id}:actual={actual}"
            )
        rows.append({"asset": asset, "defillama_id": actual})
    return rows


def run(args: argparse.Namespace) -> int:
    if args.execute:
        print(json.dumps(blocked_legacy_database_operation(), indent=2))
        return 2

    db_path = Path(args.db).resolve()
    config_path = Path(args.config).resolve()
    if not db_path.is_file():
        raise FileNotFoundError(db_path)
    with DuckDbStore(db_path).read_existing_snapshot() as store:
        identities = _validate_config(config_path)
        before_tax = _tax_line_totals(store)
        before_lot = _cwif_income_lot(store)
        payload: dict[str, object] = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "mode": "dry-run",
            "apply_available": False,
            "database": str(db_path),
            "config": str(config_path),
            "config_sha256": _sha256(config_path),
            "validated_identities": identities,
            "historical_correction": {
                "asset": "CWIF",
                "mint": CWIF_MINT,
                "quantity": str(CWIF_INCOME_QUANTITY),
                "price_eur": str(CWIF_PRICE_EUR),
                "expected_cost_basis_eur": str(CWIF_EXPECTED_COST_EUR),
                "priced_at": CWIF_PRICE_AT,
                "source": CWIF_SOURCE,
            },
            "current_assets": list(CURRENT_ASSETS),
            "before_tax_line_totals": before_tax,
            "before_cwif_income_lot": before_lot,
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    parser.add_argument("--backup-dir", default=str(DEFAULT_BACKUP_DIR))
    parser.add_argument("--artifact-dir", default=str(DEFAULT_ARTIFACT_DIR))
    parser.add_argument("--api-base", default=DEFAULT_API_BASE)
    parser.add_argument("--reuse-verified-backup-artifact", default="")
    parser.add_argument("--execute", action="store_true",
                        help="Historischer Schreibmodus. Ohne geprüften Restore gesperrt.")
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
