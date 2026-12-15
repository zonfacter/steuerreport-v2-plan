"""Kontogebundener Abgleich zwischen Bitget-Spot-Finanzbuch und Ausführungen."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from steuerreport_v2.contracts.events import CanonicalEvent, CanonicalEventCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.importers.bitget_support import (
    SpotExecution,
    SpotPosting,
    is_support_execution,
    is_support_spot,
    spot_execution,
    spot_posting,
    support_identity,
)
from steuerreport_v2.importers.bitget_trade_evidence import normalized_bitget_row, support_posting_id


@dataclass(frozen=True)
class _Source:
    event_id: str
    document: SpotPosting | SpotExecution
    digest: str
    protected: bool


@dataclass(frozen=True)
class _Effect:
    asset: str
    tx_id: str
    quantity: Decimal = Decimal(0)
    fee_asset: str | None = None
    fee: Decimal | None = None
    quote: str | None = None
    volume: Decimal | None = None


def _resolve(
    records: list[_Source], account: str, canonical: Callable[[str], str],
) -> dict[str, _Effect]:
    """Vergleiche die vollständigen Buchungen einer Kontosekunde einschließlich Mehrfachausführungen."""
    if any(item.protected for item in records):
        return {}
    posted, expected = Counter(), Counter()
    refs = set()
    pending = {}
    for item in records:
        doc = item.document
        key = (type(doc), doc.reference)
        if key in refs:
            raise ValueError("Mehrdeutige Referenz im Bitget-Supportexport.")
        refs.add(key)
        if isinstance(doc, SpotPosting):
            posted[(doc.coin, doc.quantity, doc.fee)] += 1
            coin = canonical(doc.coin)
            pending[item.event_id] = _Effect(
                coin, support_posting_id(account, doc.reference), doc.quantity,
                coin if doc.fee else None, doc.fee or None,
            )
        else:
            expected[(doc.received, doc.gross, doc.fee.copy_negate())] += 1
            expected[(doc.spent, doc.amount.copy_negate(), Decimal(0))] += 1
            pending[item.event_id] = _Effect(canonical(doc.spent), support_posting_id(account, "fill:" + doc.reference))
    if not posted or posted != expected:
        return pending

    # Keine Zuordnung nach Zeilennummer. Die Beleggruppe ist gemeinsam belegt,
    # der Preis und die Mengen stammen je Ausführung aus ihrer eigenen Originalzeile.
    proof = support_posting_id(account, "group:" + "".join(sorted(r.digest for r in records)))
    matched = {}
    for item in records:
        doc = item.document
        tx = proof + ":" + item.digest
        if isinstance(doc, SpotPosting):
            matched[item.event_id] = _Effect(canonical(doc.coin), tx)
            continue
        spent, received = canonical(doc.spent), canonical(doc.received)
        if spent == received:
            return pending
        charge = doc.fee.copy_negate() if doc.fee else None
        base, quantity, quote, volume = doc.trade_legs()
        matched[item.event_id] = _Effect(
            canonical(base), tx, quantity, received if charge else None, charge, canonical(quote), volume,
        )
    return matched


def _group_changes(
    con, connection_id: str, account: str, canonical: Callable[[str], str],
) -> tuple[list[tuple], list[tuple[datetime, str]]]:
    rows = con.execute(
        """select e.event_id, e.event_time, r.payload_json, o.original_json
           from raw_import_batches b join raw_objects r using (batch_id)
           join canonical_events e using (raw_object_id)
           left join ai_correction_overrides o
             on o.kind='event' and o.target_id=e.event_id and o.original_json<>o.corrected_json
           where b.source='bitget' and b.connection_id=? and e.source='bitget'
             and json_extract_string(b.import_context_json, '$.product_scope')='spot'
             and json_extract_string(b.import_context_json, '$.account_scope_version')='1'
             and coalesce(json_extract_string(b.import_context_json, '$.archived_receipt_migration'), '')=''""",
        [connection_id],
    ).fetchall()
    groups = defaultdict(list)
    transfers = []
    for event_id, stamp, payload, override in rows:
        row = normalized_bitget_row(json.loads(payload))
        if is_support_execution(row):
            doc = spot_execution(row)
        elif is_support_spot(row):
            doc = spot_posting(row)
        else:
            continue
        # Eine früher falsch gewählte Zeitzone darf bei einem Teilimport weder
        # die Beleggruppe aufspalten noch den alten Zeitstempel konservieren.
        verified = doc.created_at.replace(tzinfo=None)
        if isinstance(doc, SpotPosting) and not doc.trading:
            if not override and stamp != verified:
                transfers.append((verified, event_id))
            continue
        if override:
            original = datetime.fromisoformat(json.loads(override)["event_time"])
            if original.tzinfo:
                original = original.astimezone(timezone.utc).replace(tzinfo=None)
            if original != verified:
                raise ValueError("Zeit der manuellen Bitget-Korrektur weicht vom Originalbeleg ab. Bitte prüfen.")
        uid, _ = support_identity(row)
        digest = hashlib.sha256(payload.encode()).hexdigest()
        groups[uid, verified].append(_Source(event_id, doc, digest, bool(override)))
    changes = []
    for (_, stamp), group in groups.items():
        for key, effect in _resolve(group, account, canonical).items():
            changes.append((
                "trade" if effect.quote else "unknown", effect.asset, str(effect.quantity),
                effect.quote, str(effect.volume) if effect.volume else None, effect.fee_asset,
                str(effect.fee) if effect.fee else None, effect.tx_id, stamp, key,
            ))
    return changes, transfers


def reconcile_support_spot(
    store: DuckDbStore, batch_id: str, connection_id: str, account: str,
    payloads: list[CanonicalEventCreate], canonical: Callable[[str], str],
) -> list[CanonicalEvent]:
    """Beide Importreihenfolgen erzeugen dieselben Effekte. Belege und Ereignis-IDs bleiben erhalten."""
    with store.connect() as con:
        con.execute("begin transaction")
        try:
            existing = {row[0] for row in con.execute(
                """select e.raw_object_id from raw_objects r join canonical_events e using (raw_object_id)
                   where r.batch_id=?""", [batch_id],
            ).fetchall()}
            store._insert_canonical_events(con, [p for p in payloads if p.raw_object_id not in existing])
            changes, transfers = _group_changes(con, connection_id, account, canonical)
            if transfers:
                con.executemany("update canonical_events set event_time=? where event_id=?", transfers)
            if changes:
                con.executemany(
                    """update canonical_events set event_type=?, asset=?, quantity=?, quote_asset=?,
                       quote_quantity=?, fee_asset=?, fee_quantity=?, tx_id=?, event_time=? where event_id=?""",
                    changes,
                )
            con.execute("commit")
        except Exception:
            con.execute("rollback")
            raise
    return store.list_canonical_events(batch_id)
