"""Gemeinsame Einordnung für Importinventur und Dateivorschau."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from unicodedata import normalize

from steuerreport_v2.importers.bitget_support import BITGET_SUPPORT_FILES, ledger_digest


@dataclass(frozen=True)
class ArchiveRole:
    category: str
    source: str
    action: str
    reason: str
    file_hash: str | None = None


def _evidence(source: str, reason: str) -> ArchiveRole:
    return ArchiveRole("reference_only", source, "evidence_only", reason)


def archive_role(path: Path) -> ArchiveRole | None:
    # Auch beim direkten Scan eines Unterordners bleiben Archivkopien Belege.
    parts = tuple(normalize("NFC", part).strip().casefold() for part in path.parts)
    parents, name = parts[:-1], parts[-1]
    if any(
        re.fullmatch(r"kanzlei-emailarchiv-[0-9]{8}t[0-9]{6}z", folder)
        and section in {"00_uebersicht", "00_übersicht", "02_themen", "03_anlagenpool"}
        for folder, section in zip(parents, parents[1:])
    ):
        return _evidence("archive", "Mailarchiv und Anlagen sind Belegkopien.")
    if "evidence-package" in parents and (
        name in {"correction-map.csv", "filing-checklist.csv"}
        or re.fullmatch(r"tax-year-[0-9]{4}-[a-z0-9-]+\.csv", name)
    ):
        return _evidence("archive", "Bereits ausgegebene Jahresberichte bleiben Vergleichsbelege.")
    if name.endswith("_rechnung_csv.csv") and any(
        folder in {"steuerfälle", "steuerfaelle"} and re.fullmatch(r"[0-9]{4}", year)
        for folder, year in zip(parents, parents[1:])
    ):
        return _evidence("archive", "Die Rechnung im Steuerordner ist ein Kostenbeleg.")
    if name in {"umsätze barclays.xlsx", "umsaetze barclays.xlsx"}:
        return _evidence("bank", "Der Kontoauszug dient zum Abgleich einer Fiat-Zahlung.")

    if len(parents) < 2 or parents[-2] != "bitget":
        return None
    export = parents[-1]
    if export == "support" and path.name in BITGET_SUPPORT_FILES:
        if not BITGET_SUPPORT_FILES[path.name][1]:
            return _evidence("bitget", "Bitget-Ausführungen, Strategie und Transfers dienen zum Abgleich.")
        return None  # Der bestehende Supportpfad hat eigene Importregeln.
    if not export.startswith("uid-") or not export.endswith("-trade-record"):
        return None
    scope = re.fullmatch(r"uid-([0-9]+)-trade-record", export)
    if scope and path.name in BITGET_SUPPORT_FILES:
        label, primary, _ = BITGET_SUPPORT_FILES[path.name]
        if not primary:
            return _evidence("bitget", "Dieser Bitget-Beleg ergänzt das Finanzbuch.")
        digest = ledger_digest(path, scope[1])
        if digest:
            purpose = "Spot-Bestände" if label == "spot_balance_ledger" else "Futures-Zahlungsflüsse"
            return ArchiveRole(
                "curated_primary", "bitget", "curated_realimport",
                f"Bitget-Finanzbuch für {purpose}. Konto und Dateiaufbau stimmen überein.", digest,
            )
    return ArchiveRole(
        "unclassified", "bitget", "review_required",
        "Die Kontozuordnung oder der Aufbau des Bitget-Exports ist nicht eindeutig.",
    )
