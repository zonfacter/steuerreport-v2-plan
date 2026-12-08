"""Kontogebundene Binance-zu-Bitget-Transfers aus eindeutigen Originalbelegen."""

from collections import defaultdict
from dataclasses import dataclass
import hashlib
import json
from uuid import UUID

from steuerreport_v2.contracts.events import CanonicalEvent
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.history_storage import HistoryStorage
from steuerreport_v2.domain.history_types import HistoryFetchError, HistoryTarget
from steuerreport_v2.domain.import_context import bitget_scoped_account
from steuerreport_v2.domain.price_policy import as_utc
from steuerreport_v2.importers.cex_usdt_transfer_evidence import (
    CexUsdtTransferFact,
    parse_cex_usdt_transfer_evidence,
)
from steuerreport_v2.importers.source_history_importer import canonical_json, record_digest, scope_identity


_ENDPOINTS = {
    "binance": "/sapi/v1/capital/withdraw/history",
    "bitget": "/api/v2/spot/wallet/deposit-records",
}


@dataclass(frozen=True)
class VerifiedCexTransfer:
    source: CanonicalEvent
    target: CanonicalEvent
    tx_id: str


def _bound_fact(
    event: CanonicalEvent, connection_id: str, context_json: str, raw_history_record: str,
) -> CexUsdtTransferFact | None:
    base_account = f"connection:{connection_id}"
    if event.source == "bitget":
        context = json.loads(context_json)
        if context.get("product_scope") != "spot":
            return None
        account = bitget_scoped_account(connection_id, context)
        if event.quantity <= 0 or event.event_type != "transfer":
            return None
    else:
        account = base_account
        if event.event_type not in {"unknown", "transfer"} or event.quantity > 0:
            return None
    if not account or event.account != account or event.fee_quantity or event.quote_quantity:
        return None
    fact = parse_cex_usdt_transfer_evidence(event.source, raw_history_record)
    if as_utc(event.event_time) != fact.reported_at:
        return None
    if event.source == "binance":
        if event.quantity != (-fact.quantity if event.event_type == "transfer" else 0):
            return None
    elif event.quantity != fact.quantity:
        return None
    native_ref = "cex:" + canonical_json([event.source, base_account, _ENDPOINTS[event.source], fact.native_id])
    if event.source_ref != native_ref:
        return None
    return fact


def _touches_usdt(event: CanonicalEvent) -> bool:
    return any(asset == "USDT" and quantity for asset, quantity in (
        (event.asset, event.quantity), (event.quote_asset, event.quote_quantity),
        (event.fee_asset, event.fee_quantity),
    ))


def verified_cex_transfers(
    store: DuckDbStore, events: list[CanonicalEvent], *, approved_storage: HistoryStorage | None = None,
) -> dict[str, VerifiedCexTransfer]:
    """Return pairs indexed by both existing event IDs; ignore incomplete or competing evidence."""
    eligible: defaultdict[str, list[CanonicalEvent]] = defaultdict(list)
    for event in events:
        if (event.source in _ENDPOINTS and event.asset == "USDT" and event.raw_object_id
                and event.event_type in {"transfer", "unknown"} and (event.account or "").startswith("connection:")):
            eligible[event.raw_object_id].append(event)
    if not eligible:
        return {}
    with store.connect() as con:
        rows = con.execute(
            """select r.raw_object_id, b.connection_id, b.import_context_json, b.source, b.filename, b.batch_id,
                      json_extract_string(try_cast(r.payload_json as json), '$.raw_history_record'),
                      json_extract_string(try_cast(r.payload_json as json), '$.history_record_id'),
                      json_extract_string(try_cast(r.payload_json as json), '$.history_scope_identity'),
                      json_extract_string(try_cast(r.payload_json as json), '$.history_payload_sha256')
               from raw_objects r join raw_import_batches b using (batch_id)
               where r.raw_object_id in (select unnest(?)) and b.connection_id is not null
                 and starts_with(b.filename, 'automatic-history-')""",
            [list(eligible)],
        ).fetchall()
    groups: defaultdict[tuple[str, str], list[tuple[CanonicalEvent, CexUsdtTransferFact]]] = defaultdict(list)
    workspace = store.path.parent
    preview_job_id = None
    if store.path.suffix == ".prepared" and workspace.parent.name == "source_history_previews":
        preview_job_id = workspace.name
        workspace = workspace.parent.parent
    storage = HistoryStorage(store, workspace_dir=workspace)
    jobs = {}
    for raw_id, connection, context, provider, filename, batch_id, original, identity, scope, digest in rows:
        if len(eligible[raw_id]) != 1:
            continue
        event = eligible[raw_id][0]
        if provider != event.source or original is None:
            continue
        try:
            fact = _bound_fact(event, connection, context, original)
            if fact is None or identity != event.source_ref:
                continue
            job_id = str(UUID(filename.removeprefix("automatic-history-").removesuffix(f"-{provider}.json")))
            job_storage = approved_storage if approved_storage is not None and job_id != preview_job_id else storage
            if job_id not in jobs:
                jobs[job_id] = job_storage.load(job_id)
            job = jobs[job_id]
            target = HistoryTarget(**job["_target"])
            allowed = (
                job.get("status") == "succeeded" and batch_id in job.get("_preview", {}).get("batch_ids", [])
                or job_id == preview_job_id and batch_id in job.get("_transfer_preview_batches", [])
            )
            if (not allowed or target.provider != provider or target.connection_id != connection
                    or target.account != f"connection:{connection}" or target.legacy_credentials):
                continue
            record, = job_storage.records({**job, "_records": {identity: job["_records"][identity]}})
            if (record.identity != identity or record.source != provider or scope_identity(target, record) != scope
                    or record_digest(record) != digest or canonical_json(record.raw) != original):
                continue
        except (HistoryFetchError, ValueError, TypeError, KeyError, AttributeError):
            continue
        groups[(fact.network, fact.tx_id)].append((event, fact))
    pairs = {}
    for group in groups.values():
        if len(group) != 2:
            continue
        (outgoing, withdrawal), (incoming, deposit) = sorted(group, key=lambda match: match[0].source)
        if (outgoing.source != "binance" or incoming.source != "bitget"
                or withdrawal.quantity != deposit.quantity or withdrawal.recipient != deposit.recipient
                or withdrawal.reported_at is None or deposit.reported_at is None
                or withdrawal.reported_at >= deposit.reported_at or withdrawal.completed_at is None):
            continue
        end = max(withdrawal.completed_at, deposit.reported_at)
        # Source completion can be recorded after the target credit. Decline
        # automatic carry if the uncertain debit interval contains a source movement.
        if any(event.event_id != outgoing.event_id and event.account == outgoing.account
               and withdrawal.reported_at <= as_utc(event.event_time) <= end
               and _touches_usdt(event) for event in events):
            continue
        if any(event.event_id != incoming.event_id and event.account == incoming.account
               and as_utc(event.event_time) == deposit.reported_at and _touches_usdt(event) for event in events):
            continue
        debit = outgoing.model_copy(update={"event_type": "transfer", "quantity": -withdrawal.quantity})
        transfer = VerifiedCexTransfer(debit, incoming, withdrawal.tx_id)
        pairs[outgoing.event_id] = pairs[incoming.event_id] = transfer
    return pairs


def verified_cex_transfer_digest(
    store: DuckDbStore, approved_storage: HistoryStorage | None = None,
) -> str | None:
    pairs = verified_cex_transfers(store, store.list_canonical_events(), approved_storage=approved_storage)
    if not pairs:
        return None
    identities = sorted(
        (pair.source.event_id, pair.target.event_id, pair.tx_id)
        for event_id, pair in pairs.items() if event_id == pair.source.event_id
    )
    return hashlib.sha256(canonical_json(identities).encode()).hexdigest()
