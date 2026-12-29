"""Lokale Vorschau und Berechnung in einer neuen, nicht aktiven DuckDB-Kopie."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.pipeline import PipelineService
from steuerreport_v2.importers.cryptocom import apply, preview
from steuerreport_v2.importers.cryptocom_evidence import require, utc


def _hash(path: Path) -> bytes:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def stage(database: Path, evidence: Path, expected_digest: str, output: Path) -> dict:
    """Nur eine vollständig berechnete Kopie sichtbar machen. Kein Ersetzen der Betriebsdatei."""
    require(not output.exists() and not output.is_symlink() and output.suffix == ".duckdb",
            "Ausgabedatei muss neu sein und auf .duckdb enden.")
    require(output.parent.resolve() == database.parent.resolve(), "Datenverzeichnis muss gleich bleiben.")
    wal = Path(str(database) + ".wal")
    require(database.is_file() and not database.is_symlink() and not wal.exists(),
            "Geschlossene Datenbank ohne WAL erforderlich.")
    before = _hash(database)
    fd, filename = tempfile.mkstemp(suffix=".prepared", prefix=".crypto-com-", dir=database.parent)
    os.close(fd)
    temporary = Path(filename)
    try:
        shutil.copyfile(database, temporary)
        require(not wal.exists() and before == _hash(temporary) == _hash(database),
                "Die Quelldatenbank hat sich beim Kopieren geändert.")
        store = DuckDbStore(temporary)
        batch_id, changed = apply(store, evidence, expected_digest)
        result = PipelineService(store).rebuild_ledgers()
        proof, existing = preview(store, evidence)
        require(existing == batch_id and proof.fingerprint() == expected_digest,
                "Abschlussprüfung des Belegpakets fehlgeschlagen.")
        require(not Path(filename + ".wal").exists() and not wal.exists() and before == _hash(database),
                "Offener Schreibvorgang oder Änderung der Quelle.")
        os.link(temporary, output)  # Kein Überschreiben bei paralleler Bereitstellung.
        return {"changed": changed, "receipt_sha256": expected_digest,
                "tax_lines": result.tax_lines, "review_issues": result.review_issues_open}
    finally:
        temporary.unlink(missing_ok=True)
        Path(filename + ".wal").unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--apply", metavar="SHA256")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if bool(args.apply) != bool(args.output):
        parser.error("--apply und --output sind gemeinsam anzugeben.")
    try:
        if args.apply:
            response = stage(args.database, args.evidence, args.apply, args.output)
        else:
            route, current = preview(DuckDbStore(args.database), args.evidence)
            r = route.receipt
            response = {
                "preview_sha256": route.fingerprint(), "already_imported": bool(current), "token": r.token,
                "deposit": r.deposited, "funding_fee": route.funding.event.fee_quantity,
                "swap_utc": utc(r.swap_at).isoformat(), "spent": r.spent, "received_btc": r.received_btc,
                "sent_btc": r.sent_btc, "fee_btc": r.fee_btc, "remaining": r.deposited - r.spent,
                "replaced_basis_eur": route.opening.event.quote_quantity,
                "market_prices": [q.snapshot()[0].model_dump(mode="json") for q in (
                    route.funding_price, route.spent_price, route.received_price, route.withdrawal_price,
                )],
            }
    except (ValueError, KeyError, TypeError, ArithmeticError, OSError) as exc:
        # Validierungsfehler können Eingabefelder und Adressen enthalten.
        message = str(exc) if str(exc).startswith("Crypto.com: ") else "Datei oder Wert im Belegpaket ungültig."
        parser.error(message)
    print(json.dumps(response, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
