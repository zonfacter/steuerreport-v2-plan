"""Transferbelege am aktuellen Wallet-FIFO-Lauf pruefen."""

from collections import Counter
import csv
from dataclasses import dataclass
from decimal import Decimal
import gzip
import hashlib
import io
from pathlib import Path
import zlib

from steuerreport_v2.contracts.events import CanonicalEvent
from steuerreport_v2.contracts.source_registry import SourceRegistryConfig
from steuerreport_v2.contracts.tax_wallet_fifo import WalletFifoTransferTrace
from steuerreport_v2.contracts.wallet_fifo_runs import (
    WalletFifoMethodAcceptanceReport,
    WalletFifoParallelRunReport,
)
from steuerreport_v2.domain.asset_identity import AssetIdentityIndex
from steuerreport_v2.domain.source_registry import SourceRegistryService
from steuerreport_v2.domain.tax import FIAT_TAX_EXCLUDED_ASSETS
from steuerreport_v2.domain.tax_time import as_utc, reporting_tax_year
from steuerreport_v2.domain.tax_wallet_fifo import WalletFifoPreviewService, raw_backed_fifo_event_ids
from steuerreport_v2.domain.verified_cex_transfers import verified_cex_transfers
from steuerreport_v2.domain.wallet_fifo_runs import WalletFifoParallelRunService


_TRACE_FILENAME = "wallet_fifo_transfer_traces.csv.gz"
_COMPLETE_TRACES = {"ok", "cross_cex_transfer_evidence_complete"}


@dataclass(frozen=True)
class TransferProvenance:
    event_count: int
    fiat_events_count: int
    documented_count: int
    years: list[int]
    open_years: list[int]
    run_status: str
    run_id: str | None = None

    @property
    def open_count(self) -> int:
        return self.event_count - self.documented_count


def assess_transfer_provenance(
    runs: WalletFifoParallelRunService, acceptance: WalletFifoMethodAcceptanceReport
) -> TransferProvenance:
    events = runs.store.list_canonical_events()
    scoped = {
        event.event_id: event for event in events
        if event.event_type == "transfer" and event.asset.upper() not in FIAT_TAX_EXCLUDED_ASSETS
    }
    fiat_count = sum(
        event.event_type == "transfer" and event.asset.upper() in FIAT_TAX_EXCLUDED_ASSETS
        for event in events
    )
    years = sorted({reporting_tax_year(event.event_time) for event in scoped.values()})
    if not scoped:
        return TransferProvenance(0, fiat_count, 0, [], [], "not_applicable")

    run = runs.latest()
    if run is None:
        return TransferProvenance(len(scoped), fiat_count, 0, years, years, "missing")
    if (
        acceptance.run_id != run.run_id
        or acceptance.run_semantic_sha256 != run.semantic_sha256
        or not acceptance.input_fingerprint_current
        or run.method_version != runs.preview_service.METHOD_VERSION
    ):
        return TransferProvenance(len(scoped), fiat_count, 0, years, years, "stale", run.run_id)
    traces = _verified_traces(runs, run)
    if traces is None:
        return TransferProvenance(len(scoped), fiat_count, 0, years, years, "invalid", run.run_id)

    by_id = {event.event_id: event for event in events}
    pairs = verified_cex_transfers(runs.store, events)
    # Manche Binance-Originale werden bis zur bestaetigten Zuordnung als unknown
    # aufbewahrt. Der Originalbeleg bestimmt, ob dieser Abgang zum Transfer gehoert.
    scoped.update({event_id: by_id[event_id] for event_id in pairs})
    registry = _registry(runs.preview_service.source_registry_config_path)
    originals = raw_backed_fifo_event_ids(runs.store)
    endpoints = Counter(
        event_id for trace in traces for event_id in {trace.source_event_id, trace.target_event_id}
    )
    transaction_legs = Counter((event.tx_id, event.asset.upper()) for event in scoped.values() if event.tx_id)
    identity_problems = None
    documented: set[str] = set()
    for trace in traces:
        pair_ids = {trace.source_event_id, trace.target_event_id}
        if (
            trace.status not in _COMPLETE_TRACES
            or len(pair_ids) != 2
            or not pair_ids <= scoped.keys()
            or not pair_ids <= originals
            or any(endpoints[event_id] != 1 for event_id in pair_ids)
            or trace.source_pool_id == trace.target_pool_id
            or not _has_full_basis(trace)
            or any(as_utc(scoped[event_id].event_time) > as_utc(run.as_of) for event_id in pair_ids)
        ):
            continue
        source, target = scoped[trace.source_event_id], scoped[trace.target_event_id]
        if (
            trace.source_pool_id != WalletFifoPreviewService._pool_id(source)
            or trace.target_pool_id != WalletFifoPreviewService._pool_id(target)
            or trace.asset != source.asset.upper() or trace.asset != target.asset.upper()
            or trace.quantity != target.quantity
        ):
            continue
        if trace.status == "cross_cex_transfer_evidence_complete":
            pair = pairs.get(source.event_id)
            matched = bool(
                pair and pair.target.event_id == target.event_id and pair.tx_id == trace.tx_id
                and pair.source.quantity == -trace.quantity
                and trace.fee_quantity == 0
            )
        else:
            matched = (
                transaction_legs[(trace.tx_id, trace.asset)] == 2
                and _confirmed_same_transaction(registry, trace, source, target)
            )
            if matched:
                if identity_problems is None:
                    identity_problems = AssetIdentityIndex(runs.store).problems
                matched = trace.asset not in identity_problems
        if matched:
            documented.update(pair_ids)
    return TransferProvenance(
        len(scoped), fiat_count, len(documented),
        sorted({reporting_tax_year(event.event_time) for event in scoped.values()}),
        sorted({reporting_tax_year(event.event_time) for key, event in scoped.items() if key not in documented}),
        "current", run.run_id,
    )


def _verified_traces(
    runs: WalletFifoParallelRunService, run: WalletFifoParallelRunReport
) -> list[WalletFifoTransferTrace] | None:
    if runs.get(run.run_id) != run:
        return None
    matches = [
        item for item in run.evidence_files
        if item.kind == "wallet_fifo_transfer_traces" and Path(item.path).name == _TRACE_FILENAME
    ]
    path = runs.evidence_path(run.run_id, _TRACE_FILENAME)
    if len(matches) != 1 or path is None:
        return None
    evidence, = matches
    try:
        with path.open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != evidence.sha256:
                return None
            handle.seek(0)
            with gzip.GzipFile(fileobj=handle) as data, io.TextIOWrapper(data, encoding="utf-8", newline="") as stream:
                traces = [
                    WalletFifoTransferTrace.model_validate({
                        key: value for key, value in row.items() if value not in (None, "")
                    })
                    for row in csv.DictReader(stream)
                ]
    except (OSError, EOFError, ValueError, csv.Error, zlib.error):
        return None
    return traces if len(traces) == evidence.records_count else None


def _has_full_basis(trace: WalletFifoTransferTrace) -> bool:
    return (
        not trace.basis_valuation_pending
        and trace.lots_moved > 0
        and trace.basis_lots_count == trace.lots_moved
        and trace.quantity > 0
        and trace.basis_covered_quantity == trace.quantity
        and trace.basis_missing_quantity == 0
        and trace.carried_cost_basis_eur > Decimal("0")
    )


def _registry(path: Path) -> SourceRegistryConfig | None:
    try:
        config = SourceRegistryConfig.model_validate_json(path.read_bytes())
    except (OSError, ValueError):
        return None
    return config if not SourceRegistryService._validate_config(config) else None


def _confirmed_same_transaction(
    config: SourceRegistryConfig | None,
    trace: WalletFifoTransferTrace,
    source: CanonicalEvent,
    target: CanonicalEvent,
) -> bool:
    return bool(
        config is not None
        and source.tx_id and source.tx_id.strip() and source.tx_id == target.tx_id == trace.tx_id
        and source.raw_object_id != target.raw_object_id
        and source.quantity == -trace.quantity
        and not source.fee_quantity and not target.fee_quantity
        and as_utc(source.event_time) <= as_utc(target.event_time)
        and _owned_at_event(config, source) and _owned_at_event(config, target)
    )


def _owned_at_event(config: SourceRegistryConfig, event: CanonicalEvent) -> bool:
    event_time = as_utc(event.event_time)
    active_entries = [
        entry for entry in config.entries
        if as_utc(entry.valid_from) <= event_time
        and (entry.valid_to is None or as_utc(entry.valid_to) >= event_time)
    ]
    account = (event.account or event.wallet or "").strip()
    entry, match = SourceRegistryService._best_match(active_entries, event.source, account)
    return bool(
        entry and entry.ownership in {"owned", "owned_historical_route"}
        and entry.evidence_refs and match in {"account", "wallet", "address"}
        and any(item.kind == match and item.value.strip() == account for item in entry.identifiers)
    )
