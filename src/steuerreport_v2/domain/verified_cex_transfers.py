"""Kontogebundene Binance-zu-Bitget-Transfers aus eindeutigen Originalbelegen."""

from collections import defaultdict
from dataclasses import dataclass
import base64
from datetime import datetime
from decimal import Decimal, DecimalException
import hashlib
import json
from pathlib import Path
from uuid import UUID

from steuerreport_v2.contracts.events import CanonicalEvent
from steuerreport_v2.contracts.review import ReviewDecisionCreate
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
_CORRECTION_EVIDENCE_VERSION = 1
TRANSFER_EVIDENCE_INVALID_MARKER = "transfer-evidence-invalid"
LEGACY_APPROVAL = "verified_legacy_binance_bitget_transfer"
_BINANCE_RECEIPT_ENDPOINT = "https://api.binance.com/sapi/v1/capital/withdraw/history"


class _InvalidApprovedOriginal(Exception):
    pass


@dataclass(frozen=True)
class VerifiedCexTransfer:
    source: CanonicalEvent
    target: CanonicalEvent
    tx_id: str
    evidence_sha256: tuple[str, str]
    replay_source_at: datetime | None = None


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


def _legacy_target(event: CanonicalEvent) -> bool:
    return (event.source == "blockpit" and (event.account or "").casefold() == "bitget"
            and event.asset == "USDT" and event.event_type == "transfer" and event.quantity > 0)


def _raw_legacy_rows(store, source, target):
    with store.connect() as con:
        rows = con.execute(
            """select r.raw_object_id, r.payload_json, b.source, b.file_hash from raw_objects r
               join raw_import_batches b using (batch_id) where r.raw_object_id in (?, ?)""",
            [source.raw_object_id, target.raw_object_id],
        ).fetchall()
    by_id = {raw_id: (payload, provider, file_hash) for raw_id, payload, provider, file_hash in rows}
    original_rows = {}
    for event in (source, target):
        body, provider, file_hash = by_id[event.raw_object_id]
        if provider != event.source or not file_hash:
            raise ValueError("legacy_cex_transfer_raw_origin")
        original_rows[event.event_id] = body
    return original_rows


def _legacy_transfer(store, events, source, target, proof) -> VerifiedCexTransfer:
    if (source.source != "binance" or (source.account or "").casefold() != "spot"
            or source.asset != "USDT" or source.event_type != "transfer"
            or not _legacy_target(target) or source.quantity != -target.quantity
            or any(event.fee_quantity or event.quote_quantity for event in (source, target))):
        raise ValueError("legacy_cex_transfer_event_mismatch")
    raw_rows = _raw_legacy_rows(store, source, target)
    outgoing, incoming = (json.loads(raw_rows[event.event_id]) for event in (source, target))
    if not isinstance(outgoing, dict) or not isinstance(incoming, dict):
        raise ValueError("legacy_cex_transfer_original_invalid")
    expected_hashes = {event_id: hashlib.sha256(raw.encode()).hexdigest() for event_id, raw in raw_rows.items()}
    if proof["raw_sha256"] != expected_hashes or proof["endpoint"] != _BINANCE_RECEIPT_ENDPOINT:
        raise ValueError("legacy_cex_transfer_original_changed")
    body = proof["original_body_b64"]
    if not isinstance(body, str) or len(body) > 384 * 1024:
        raise ValueError("legacy_cex_transfer_original_invalid")
    decoded = base64.b64decode(body, validate=True)
    receipt_sha = hashlib.sha256(decoded).hexdigest()
    if receipt_sha != proof["original_sha256"]:
        raise ValueError("legacy_cex_transfer_original_changed")
    receipts = json.loads(decoded)
    if not isinstance(receipts, list):
        raise ValueError("legacy_cex_transfer_original_invalid")
    target_tx = str(target.tx_id or "").lower()
    receipt, = [item for item in receipts if isinstance(item, dict) and str(item.get("txId", "")).lower() == target_tx]
    withdrawal = parse_cex_usdt_transfer_evidence(
        "binance", canonical_json({"endpoint": _ENDPOINTS["binance"], "payload": receipt}),
    )
    initiated, completed = withdrawal.reported_at, withdrawal.completed_at
    credited = as_utc(target.event_time)
    if (initiated is None or completed is None or as_utc(source.event_time) != completed
            or not initiated < credited or (credited - initiated).total_seconds() > 600
            or withdrawal.quantity != target.quantity or withdrawal.tx_id != target_tx):
        raise ValueError("legacy_cex_transfer_receipt_mismatch")
    if (str(outgoing.get("Operation", "")).casefold() != "withdraw"
            or str(outgoing.get("Coin", "")).upper() != "USDT"
            or Decimal(outgoing["Change"]) != source.quantity
            or str(incoming.get("Integration Name", "")).casefold() != "bitget"
            or str(incoming.get("Label", "")).casefold() != "deposit"
            or str(incoming.get("Network", "")).casefold() not in {"bsc", "bep20"}
            or str(incoming.get("Incoming Asset", "")).upper() != "USDT"
            or Decimal(incoming["Incoming Amount"]) != target.quantity
            or str(incoming.get("Trx. ID (optional)", "")).lower() != target_tx
            or str(incoming.get("Address", "")).lower() != withdrawal.recipient):
        raise ValueError("legacy_cex_transfer_import_mismatch")
    if any((event.event_id != source.event_id and event.account == source.account
            and initiated <= as_utc(event.event_time) <= max(credited, completed) and _touches_usdt(event))
           or (event.event_id != target.event_id and event.asset == "USDT" and event.quantity > 0
               and str(event.tx_id or "").lower() == target_tx)
           for event in events):
        raise ValueError("legacy_cex_transfer_competing_event")
    return VerifiedCexTransfer(source, target, target_tx, (receipt_sha, expected_hashes[target.event_id]),
                               replay_source_at=initiated)


def _legacy_decisions(store):
    with store.connect() as con:
        rows = con.execute(
            "select payload_json from review_decisions where json_extract_string(payload_json, '$.decision_type')=?",
            [LEGACY_APPROVAL],
        ).fetchall()
    return [json.loads(row[0]) for row in rows]


def approve_legacy_binance_bitget_transfer(store: DuckDbStore, *, source_event_id: str, target_event_id: str,
                                         response_body: bytes, actor: str) -> VerifiedCexTransfer:
    """Validate an original receipt against two existing rows, then record the link once."""
    with store.exclusive_access():
        events = store.list_canonical_events()
        by_id = {event.event_id: event for event in events}
        source, target = by_id[source_event_id], by_id[target_event_id]
        raw_rows = _raw_legacy_rows(store, source, target)
        proof = {
            "endpoint": _BINANCE_RECEIPT_ENDPOINT,
            "original_body_b64": base64.b64encode(response_body).decode(),
            "original_sha256": hashlib.sha256(response_body).hexdigest(),
            "raw_sha256": {event_id: hashlib.sha256(raw.encode()).hexdigest() for event_id, raw in raw_rows.items()},
        }
        transfer = _legacy_transfer(store, events, source, target, proof)
        ids = [source.event_id, target.event_id]
        current = verified_cex_transfers(store, events, require_approved_originals=True)
        for existing in _legacy_decisions(store):
            if existing["affected_ids"] == ids and existing["payload"] == proof:
                return transfer
        if any(event_id in current for event_id in ids) or any(row.tx_id == transfer.tx_id for row in current.values()):
            raise ValueError("legacy_cex_transfer_approval_conflict")
        store.add_review_decision(ReviewDecisionCreate(
            decision_type=LEGACY_APPROVAL, scope="legacy-cex-transfer:" + source.event_id,
            title="Binance-Auszahlung und Bitget-Gutschrift anhand der Originalbelege verbunden",
            rationale="TXID, BSC-Netzwerk, Empfänger, Betrag und Gebühren mit beiden vorhandenen Buchungen abgeglichen.",
            actor=actor, source="binance+blockpit", evidence_ref=_BINANCE_RECEIPT_ENDPOINT,
            affected_ids=ids, payload=proof,
        ))
        return transfer


def _add_legacy_transfers(store, events, pairs, require_approved_originals):
    if not require_approved_originals and not any(_legacy_target(event) for event in events):
        return pairs
    by_id = {event.event_id: event for event in events}
    candidates = []
    for approval in _legacy_decisions(store):
        try:
            source_id, target_id = approval["affected_ids"]
            pair = _legacy_transfer(store, events, by_id[source_id], by_id[target_id], approval["payload"])
            if (source_id in pairs or target_id in pairs or any(other.tx_id == pair.tx_id for other in pairs.values())):
                raise ValueError("legacy_cex_transfer_approval_conflict")
        except (ValueError, KeyError, TypeError, DecimalException) as exc:
            if require_approved_originals:
                raise _InvalidApprovedOriginal from exc
            continue
        candidates.append(pair)
    event_counts: defaultdict[str, int] = defaultdict(int)
    tx_counts: defaultdict[str, int] = defaultdict(int)
    for pair in candidates:
        event_counts[pair.source.event_id] += 1
        event_counts[pair.target.event_id] += 1
        tx_counts[pair.tx_id] += 1
    for pair in candidates:
        source_id, target_id = pair.source.event_id, pair.target.event_id
        if event_counts[source_id] != 1 or event_counts[target_id] != 1 or tx_counts[pair.tx_id] != 1:
            if require_approved_originals:
                raise _InvalidApprovedOriginal
            continue
        pairs[source_id] = pairs[target_id] = pair
    return pairs


def verified_cex_transfers(
    store: DuckDbStore, events: list[CanonicalEvent], *, approved_storage: HistoryStorage | None = None,
    require_approved_originals: bool = False,
) -> dict[str, VerifiedCexTransfer]:
    """Return pairs indexed by both existing event IDs; ignore incomplete or competing evidence."""
    from steuerreport_v2.importers.cryptocom import active_routes

    pairs = {}
    for route in active_routes(store, events):
        proof = route.record
        for source, target, tx, sha in (
            (route.funding, route.deposit, proof.chain_proof.eth_tx, proof.chain_proof.eth_sha256),
            (route.withdrawal, route.credit, proof.chain_proof.btc_tx, proof.chain_proof.btc_sha256),
        ):
            pair = VerifiedCexTransfer(source, target, tx, (proof.fingerprint(), sha))
            pairs[source.event_id] = pairs[target.event_id] = pair

    eligible: defaultdict[str, list[CanonicalEvent]] = defaultdict(list)
    for event in events:
        if (event.source in _ENDPOINTS and event.asset == "USDT" and event.raw_object_id
                and event.event_type in {"transfer", "unknown"} and (event.account or "").startswith("connection:")):
            eligible[event.raw_object_id].append(event)
    if not eligible:
        return _add_legacy_transfers(store, events, pairs, require_approved_originals)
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
    groups: defaultdict[tuple[str, str], list[tuple[CanonicalEvent, CexUsdtTransferFact, str]]] = defaultdict(list)
    workspace = store.cex_transfer_evidence_workspace or store.path.parent
    preview_job_id = None
    if (store.cex_transfer_evidence_workspace is None and store.path.suffix == ".prepared"
            and workspace.parent.name == "source_history_previews"):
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
            try:
                original_sha256 = job["_records"][identity]
                record, = job_storage.records({**job, "_records": {identity: original_sha256}})
            except (HistoryFetchError, ValueError, TypeError, KeyError) as exc:
                if require_approved_originals:
                    raise _InvalidApprovedOriginal from exc
                continue
            if (record.identity != identity or record.source != provider or scope_identity(target, record) != scope
                    or record_digest(record) != digest or canonical_json(record.raw) != original):
                if require_approved_originals:
                    raise _InvalidApprovedOriginal
                continue
        except (HistoryFetchError, ValueError, TypeError, KeyError, AttributeError):
            continue
        groups[(fact.network, fact.tx_id)].append((event, fact, original_sha256))
    for group in groups.values():
        if len(group) != 2:
            continue
        (outgoing, withdrawal, withdrawal_sha), (incoming, deposit, deposit_sha) = sorted(
            group, key=lambda match: match[0].source,
        )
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
        transfer = VerifiedCexTransfer(debit, incoming, withdrawal.tx_id, (withdrawal_sha, deposit_sha))
        pairs[outgoing.event_id] = pairs[incoming.event_id] = transfer
    return _add_legacy_transfers(store, events, pairs, require_approved_originals)


def verified_cex_transfer_digest(
    store: DuckDbStore, approved_storage: HistoryStorage | None = None,
) -> str | None:
    pairs = verified_cex_transfers(store, store.list_canonical_events(), approved_storage=approved_storage)
    return _pair_digest(pairs)


def _pair_digest(pairs: dict[str, VerifiedCexTransfer], *, include_originals: bool = False) -> str | None:
    if not pairs:
        return None
    identities = sorted(
        (pair.source.event_id, pair.target.event_id, pair.tx_id, *(pair.evidence_sha256 if include_originals else ()))
        for event_id, pair in pairs.items() if event_id == pair.source.event_id
    )
    return hashlib.sha256(canonical_json(identities).encode()).hexdigest()


def correction_transfer_evidence(store: DuckDbStore, *, approved_store: DuckDbStore | None = None) -> dict | None:
    """Bind the matching pairs to their validated originals for one correction."""
    approved_storage = HistoryStorage(approved_store) if approved_store is not None else None
    try:
        pairs = verified_cex_transfers(
            store, store.list_canonical_events(), approved_storage=approved_storage, require_approved_originals=True,
        )
    except _InvalidApprovedOriginal:
        return None
    return {"version": _CORRECTION_EVIDENCE_VERSION, "sha256": _pair_digest(pairs, include_originals=True)}


def correction_calculation_store(source: DuckDbStore, path: Path) -> DuckDbStore:
    clone = DuckDbStore(path)
    clone.cex_transfer_evidence_workspace = source.path.parent
    return clone


def has_current_correction_transfer_evidence(binding: object) -> bool:
    return (isinstance(binding, dict) and binding.get("version") == _CORRECTION_EVIDENCE_VERSION
            and "sha256" in binding)
