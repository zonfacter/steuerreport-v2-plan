"""Konfliktbindung vorhandener Auswertungen; keine Methoden- oder Jahresfreigabe."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO, Literal

from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.helium_fifo import HELIUM_FIFO_CONFIG_INPUTS, HELIUM_FIFO_RUN_BINDING_KEY
from steuerreport_v2.domain.update_keys import UPDATE_METADATA_KEYS

if TYPE_CHECKING:
    from steuerreport_v2.contracts.tax_methodology import TaxBmfFilingReadinessReport


BINDING_VERSION = "filing_state_binding_v1"
EXPORT_BINDING_PREFIX = "export.package.binding."
ARCHIVE_TABLES = (
    "export_packages", "tax_filing_snapshots", "tax_filing_snapshot_files",
    "tax_filing_snapshot_events", "tax_year_report_pdf_artifacts",
)
SOLANA_PROVENANCE_NAME = re.compile(r"latest_[0-9]{4}_SOL_provenance_classification\.json")
SOLANA_RPC_SHA256 = re.compile(r"[0-9a-f]{64}")


def _open_regular(path: Path) -> BinaryIO:
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("filing_provenance_input_not_regular")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    source = os.fdopen(os.open(path, flags), "rb")
    if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
        source.close()
        raise ValueError("filing_provenance_input_not_regular")
    return source


def _referenced_rpc_originals(content: bytes) -> set[str]:
    try:
        payload = json.loads(content)
    except ValueError:
        return set()
    rows = payload.get("classifications") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return set()
    references = (row.get("rpc_original_sha256") for row in rows if isinstance(row, dict))
    return {reference for reference in references if isinstance(reference, str) and SOLANA_RPC_SHA256.fullmatch(reference)}


def _rpc_original_binding(directory: Path, reference: str) -> bytes:
    if directory.is_symlink():
        return b"unsafe"
    try:
        with _open_regular(directory / f"{reference}.json") as source:
            return b"bytes\0" + hashlib.file_digest(source, "sha256").digest()
    except FileNotFoundError:
        return b"missing"
    except ValueError:
        return b"unsafe"
    except OSError:
        return b"unreadable"


def _bind_solana_provenance_files(digest: str) -> str:
    from steuerreport_v2.domain.tax_wallet_fifo import WalletFifoPreviewService

    directory = WalletFifoPreviewService.DEFAULT_SOLANA_PROVENANCE_BATCH_DIR
    if directory.is_symlink():
        raise ValueError("filing_provenance_input_not_regular")
    try:
        files = sorted(path for path in directory.iterdir() if SOLANA_PROVENANCE_NAME.fullmatch(path.name))
    except FileNotFoundError:
        return digest
    if not files:
        return digest

    checksum = hashlib.sha256(bytes.fromhex(digest))
    checksum.update(b"solana_provenance_file_binding_v1\0")
    references = set()
    for path in files:
        with _open_regular(path) as source:
            content = source.read()
        checksum.update(path.name.encode("ascii") + b"\0")
        checksum.update(hashlib.sha256(content).digest())
        references.update(_referenced_rpc_originals(content))
    for reference in sorted(references):
        checksum.update(f"rpc_originals/{reference}.json\0".encode("ascii"))
        checksum.update(_rpc_original_binding(directory / "rpc_originals", reference) + b"\0")
    return checksum.hexdigest()


def current_filing_binding(store: DuckDbStore) -> tuple[str, str | None]:
    # Archiv-/Downloadmetadaten aendern keine Berechnung. Fachliche Inputs,
    # Entscheidungen, Ergebnisse und Software-/Konfigurationsdateien bleiben gebunden.
    from steuerreport_v2.domain.ai_changes import _fingerprint
    from steuerreport_v2.domain.helium_fifo import helium_fifo_input_binding

    with store.connect() as con:
        digest = _fingerprint(
            con,
            excluded_tables=ARCHIVE_TABLES,
            excluded_admin_prefixes=(EXPORT_BINDING_PREFIX, "history.job."),
            # Die Release-Suche ändert weder den installierten Code noch den Steuerlauf.
            excluded_admin_keys=UPDATE_METADATA_KEYS,
            excluded_config_inputs=HELIUM_FIFO_CONFIG_INPUTS,
        )
        row = con.execute("select run_id from tax_run_summaries order by created_at desc limit 1").fetchone()
    digest = _bind_solana_provenance_files(digest)
    from steuerreport_v2.domain.moonpay_receipts import MoonpayReceiptService

    moonpay_binding, _readable = MoonpayReceiptService(store).fifo_input_state()
    if moonpay_binding is not None:
        digest = hashlib.sha256(
            bytes.fromhex(digest) + b"moonpay_fifo_v1\0" + bytes.fromhex(moonpay_binding)
        ).hexdigest()
    helium_binding = helium_fifo_input_binding()
    if helium_binding is not None:
        digest = hashlib.sha256(
            bytes.fromhex(digest) + b"helium_fifo_v1\0" + bytes.fromhex(helium_binding)
        ).hexdigest()
    return digest, str(row[0]) if row else None


def helium_fifo_tax_run_status(
    store: DuckDbStore, *, expected_run_id: str | None = None
) -> Literal["current", "stale", "funding_incomplete"]:
    from steuerreport_v2.domain.helium_fifo import helium_fifo_input_state

    binding, complete = helium_fifo_input_state()
    if not complete:
        return "stale"
    with store.connect() as con:
        run_id, marker_json = con.execute(
            """select
                (select run_id from tax_run_summaries order by created_at desc limit 1),
                (select value_json from admin_settings where key = ?)""",
            [HELIUM_FIFO_RUN_BINDING_KEY],
        ).fetchone()
    if marker_json is None:
        return "current" if binding is None else "stale"
    if run_id is None or (expected_run_id is not None and str(run_id) != expected_run_id):
        return "stale"
    try:
        marker = json.loads(marker_json)
    except (TypeError, ValueError):
        return "stale"
    expected_marker = {"input_binding_sha256": binding, "run_id": str(run_id)}
    if marker == expected_marker:
        return "current"
    if isinstance(marker, dict) and marker.get("funding_complete") is False:
        if marker == {**expected_marker, "funding_complete": False}:
            return "funding_incomplete"
    return "stale"


def moonpay_fifo_tax_run_stale(store: DuckDbStore, *, expected_run_id: str | None = None) -> bool:
    from steuerreport_v2.domain.moonpay_receipts import MOONPAY_FIFO_RUN_BINDING_KEY, MoonpayReceiptService

    binding, readable = MoonpayReceiptService(store).fifo_input_state()
    with store.connect() as con:
        run_id, marker_json = con.execute(
            """select
                (select run_id from tax_run_summaries order by created_at desc limit 1),
                (select value_json from admin_settings where key = ?)""",
            [MOONPAY_FIFO_RUN_BINDING_KEY],
        ).fetchone()
        if marker_json is None and binding is None:
            # Vor Einführung der Bindung kann eine belegte Kostenbasis bereits
            # vorliegen, während nach einem Restore nur die Datenbank erreichbar ist.
            if run_id is None:
                return False
            return con.execute(
                """select 1 from tax_event_valuation_evidence evidence,
                            json_each(evidence.entries_json) amount
                   where evidence.run_id = ?
                     and json_extract_string(amount.value, '$.method') = 'receipt_eur'
                   limit 1""",
                [str(run_id)],
            ).fetchone() is not None
    if marker_json is None:
        return True
    if not readable or run_id is None or (expected_run_id is not None and str(run_id) != expected_run_id):
        return True
    try:
        marker = json.loads(marker_json)
    except (TypeError, ValueError):
        return True
    return marker != {"input_binding_sha256": binding, "run_id": str(run_id)}


def matches_filing_archive(path: Path | None, report: TaxBmfFilingReadinessReport) -> bool:
    """Compare the latest alias and an independent dated copy to the parsed report."""
    if path is None or path.name != "latest_bmf_filing_readiness_2021_2025.json":
        return False
    if [row.year for row in report.years] != report.available_years:
        return False
    if report.available_years != sorted(set(report.available_years)):
        return False
    expected = json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=False).encode("utf-8")
    try:
        with _open_regular(path) as source:
            if source.read(len(expected) + 1) != expected:
                return False
        for archive in path.parent.glob("*Z_*_bmf_filing_readiness_*.json"):
            if not re.fullmatch(
                r"[0-9]{8}T[0-9]{12}Z_[0-9a-f]{8}_bmf_filing_readiness_"
                r"(?:2021_202[56]|available_years)\.json",
                archive.name,
            ):
                continue
            if archive.is_symlink() or archive.stat().st_size != len(expected) or archive.samefile(path):
                continue
            with _open_regular(archive) as source:
                if source.read(len(expected) + 1) == expected:
                    return True
    except (OSError, ValueError):
        return False
    return False

def snapshot_binding_status(store: DuckDbStore, report: object | None) -> str:
    if report is None:
        return "missing"
    digest = getattr(report, "input_binding_sha256", None)
    if not digest or getattr(report, "binding_version", None) != BINDING_VERSION:
        return "unbound"
    current, run_id = current_filing_binding(store)
    if current != digest or run_id != getattr(report, "latest_tax_run_id", None):
        return "stale"
    if (helium_fifo_tax_run_status(store, expected_run_id=run_id) == "stale"
            or moonpay_fifo_tax_run_stale(store, expected_run_id=run_id)):
        return "stale"
    return "current"
