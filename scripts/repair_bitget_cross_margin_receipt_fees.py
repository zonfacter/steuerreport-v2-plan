"""Prüft und übernimmt belegte Bitget-Archivgebühren in einer freien Docker-Datenkopie."""

from argparse import ArgumentParser
from datetime import date
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import duckdb

from steuerreport_v2.contracts.ai_changes import AiChangeApply, AiChangePreview
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.ai_changes import AiChangeService
from steuerreport_v2.domain.bitget_archived_fee_repair import fee_repair_draft, plan_archived_fees, read_statement


def detached_database(volume: str) -> Path:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", volume):
        raise ValueError("bitget_cross_margin_invalid_volume")
    containers = subprocess.check_output(
        ["docker", "container", "ls", "--all", "--quiet", "--filter", f"volume={volume}"], text=True,
    )
    if containers.strip():
        raise ValueError("bitget_cross_margin_volume_must_be_detached")
    details, = json.loads(subprocess.check_output(["docker", "volume", "inspect", volume], text=True))
    root = Path(details["Mountpoint"])
    database = root / "data" / "steuerreport_v2.duckdb"
    if (
        details["Name"] != volume or details["Driver"] != "local"
        or root != Path("/var/lib/docker/volumes") / volume / "_data"
        or not database.is_file() or database.resolve() != database or database.stat().st_nlink != 1
        or any(os.path.lexists(str(database) + suffix) for suffix in (".wal", ".tmp"))
    ):
        raise ValueError("bitget_cross_margin_invalid_detached_database")
    return database


def latest_run_id(connection) -> str | None:
    row = connection.execute("select run_id from tax_run_summaries order by created_at desc, run_id desc limit 1").fetchone()
    return row[0] if row else None


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--volume", required=True, help="Name einer Docker-Datenkopie ohne zugeordneten Container")
    parser.add_argument("--archive", required=True, help="Vollständiger ursprünglicher Bitget-ZIP-Export oder - für stdin")
    parser.add_argument("--date", required=True, type=date.fromisoformat, help="Buchungstag in Europe/Berlin")
    parser.add_argument("--apply-plan", help="Prüfplan-SHA-256 zur Übernahme in die nicht eingebundene Datenkopie")
    args = parser.parse_args()
    database = detached_database(args.volume)
    if args.archive == "-":
        limit = 64 * 1024**2
        content = sys.stdin.buffer.read(limit + 1)
        if len(content) > limit:
            raise ValueError("bitget_cross_margin_archive_too_large")
        statement = read_statement(BytesIO(content))
    else:
        statement = read_statement(Path(args.archive))
    with duckdb.connect(str(database), read_only=True) as con:
        plan = plan_archived_fees(con, statement, args.date)
        prior_run = latest_run_id(con)
    result = {"plan_sha256": plan.sha256, "verified_receipts": plan.verified,
              "pending_corrections": len(plan.changes), "tax_run_id_before": prior_run}
    if args.apply_plan is not None:
        if args.apply_plan != plan.sha256:
            raise ValueError("bitget_cross_margin_plan_changed")
        if plan.changes:
            detached_database(args.volume)
            workflow = AiChangeService(DuckDbStore(database))
            draft = workflow.create(fee_repair_draft(plan), origin="manual")
            preview = workflow.preview(draft.change_set_id, AiChangePreview(selected_indices=list(range(len(plan.changes)))))
            detached_database(args.volume)
            workflow.apply(draft.change_set_id, AiChangeApply(
                preview_sha256=preview.preview["preview_sha256"],
                actor="bitget_archived_fee_repair",
                rationale="Originaler Cross-Margin-Kontoexport und unmittelbar folgende Saldenbewegung geprüft.",
                confirm=True, evidence_checked=True,
            ))
        with duckdb.connect(str(database), read_only=True) as con:
            result["tax_run_id_after"] = latest_run_id(con)
        result["applied_corrections"] = len(plan.changes)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
