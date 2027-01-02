from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from uuid import uuid4

from steuerreport_v2.contracts.events import CanonicalEvent
from steuerreport_v2.contracts.tax import TaxLine, TaxLot, TaxUnmatchedDisposal
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.bitget_spot_fifo import (
    BitgetSpotFifoChain,
    verified_bitget_spot_fifo_chain,
)


BITGET_SPOT_FIFO_DECISION = "bitget_spot_fifo_receipt_chain"


def _scope(account: str, asset: str) -> str:
    return f"{BITGET_SPOT_FIFO_DECISION}:{account}:{asset}"


@dataclass(frozen=True)
class _SpotFifoDecision:
    account: str
    asset: str
    evidence_sha256: str
    event_ids: tuple[str, ...]


def bitget_spot_fifo_decisions(store: DuckDbStore) -> list[_SpotFifoDecision]:
    result: dict[str, _SpotFifoDecision] = {}
    for decision in store.list_review_decisions():
        if decision.decision_type != BITGET_SPOT_FIFO_DECISION or decision.scope in result:
            continue
        account = decision.payload.get("account")
        asset = decision.payload.get("asset")
        evidence = decision.payload.get("evidence_sha256")
        if (
            decision.source != "bitget"
            or not isinstance(account, str) or not account
            or not isinstance(asset, str) or not asset or asset != asset.upper()
            or not isinstance(evidence, str) or len(evidence) != 64
            or decision.scope != _scope(account, asset)
            or decision.evidence_ref != f"sha256:{evidence}"
        ):
            raise ValueError("Bitget-Spot-FIFO: Ungültige Belegfreigabe.")
        result[decision.scope] = _SpotFifoDecision(account, asset, evidence, tuple(decision.affected_ids))
    return sorted(result.values(), key=lambda item: (item.account, item.asset))


def active_bitget_spot_fifo_chains(
    store: DuckDbStore, events: list[CanonicalEvent]
) -> list[tuple[str, str, BitgetSpotFifoChain]]:
    result = []
    for decision in bitget_spot_fifo_decisions(store):
        chain = verified_bitget_spot_fifo_chain(store, events, decision.account, decision.asset)
        if (
            chain.evidence_sha256 != decision.evidence_sha256
            or tuple(entry.event_id for entry in chain.entries) != decision.event_ids
        ):
            raise ValueError("Bitget-Spot-FIFO: Belegkette hat sich seit der Prüfung geändert.")
        result.append((decision.account, decision.asset, chain))
    return result


@dataclass(frozen=True)
class BookedBitgetSpotSale:
    event: CanonicalEvent
    quantity: Decimal
    proceeds: Decimal | None


def release_replaced_spot_allocations(
    acquisitions: dict[str, TaxLot],
    sales: dict[str, BookedBitgetSpotSale],
    all_lots: list[TaxLot],
    tax_lines: list[TaxLine],
    unmatched: list[TaxUnmatchedDisposal],
) -> tuple[list[TaxLine], list[TaxUnmatchedDisposal]]:
    if not sales and not acquisitions:
        return tax_lines, unmatched
    bought_ids = {lot.lot_id for lot in acquisitions.values()}
    lots = {lot.lot_id: lot for lot in all_lots}
    released: dict[str, Decimal] = defaultdict(Decimal)
    kept = []
    for line in tax_lines:
        sale = sales.get(line.source_event_id)
        if sale and line.asset == sale.event.asset:
            released[line.lot_id] += line.quantity
        elif line.lot_id in bought_ids:
            raise ValueError("Bitget-Spot-FIFO: Ein belegtes Kauflos ist außerhalb der Saldenkette zugeordnet.")
        else:
            kept.append(line)
    kept_unmatched = []
    for row in unmatched:
        sale = sales.get(row.source_event_id)
        if sale and row.asset == sale.event.asset:
            # Bewertungsfälle verbrauchen reale Lose, reine Fehlmengen nicht.
            if row.lot_id is not None:
                released[row.lot_id] += row.matched_quantity
        elif row.lot_id in bought_ids:
            raise ValueError("Bitget-Spot-FIFO: Ein belegtes Kauflos ist außerhalb der Saldenkette zugeordnet.")
        else:
            kept_unmatched.append(row)
    if any(lot.origin_lot_id in bought_ids for lot in all_lots):
        raise ValueError("Bitget-Spot-FIFO: Ein belegtes Kauflos wurde außerhalb der Saldenkette übertragen.")
    for lot in acquisitions.values():
        if lot.quantity_remaining + released[lot.lot_id] != lot.quantity_total:
            raise ValueError("Bitget-Spot-FIFO: Der bisherige Losverbrauch ist nicht vollständig erklärt.")
    for lot_id, quantity in released.items():
        lot = lots[lot_id]
        lot.quantity_remaining += quantity
        if lot.quantity_remaining > lot.quantity_total:
            raise ValueError("Bitget-Spot-FIFO: Die freigegebene Menge übersteigt den ursprünglichen Bestand.")
    return kept, kept_unmatched


def allocate_bitget_spot_fifo(
    chains: list[tuple[str, str, BitgetSpotFifoChain]],
    acquisitions: dict[str, TaxLot],
    sales: dict[str, BookedBitgetSpotSale],
    consume: Callable[..., tuple[list[TaxLine], list[TaxUnmatchedDisposal]]],
) -> tuple[list[TaxLine], list[TaxUnmatchedDisposal]]:
    lines: list[TaxLine] = []
    unresolved: list[TaxUnmatchedDisposal] = []
    for account, asset, chain in chains:
        pool_id = f"bitget:{account}".replace(" ", "_")
        lots: deque[TaxLot] = deque()
        lots_by_id: dict[str, TaxLot] = {}
        opening = chain.opening_quantity
        available = opening
        for entry in chain.entries:
            if entry.signed_quantity > 0:
                lot = acquisitions.pop(entry.event_id, None)
                if lot is None or lot.quantity_total != entry.net_quantity:
                    raise ValueError("Bitget-Spot-FIFO: Der Nettokauf weicht von der Originalbuchung ab.")
                lot.pool_id = pool_id
                lots.append(lot)
                lots_by_id[lot.lot_id] = lot
                available += lot.quantity_total
            else:
                sale = sales.pop(entry.event_id, None)
                if (
                    sale is None or sale.quantity != -entry.signed_quantity
                    or entry.same_asset_fee or sale.quantity > available
                ):
                    raise ValueError("Bitget-Spot-FIFO: Der Verkauf weicht von der Originalbuchung ab.")
                pending = min(opening, sale.quantity)
                known = sale.quantity - pending
                if known:
                    created, missing = consume(
                        asset=asset, quantity=known, disposed_at=sale.event.event_time,
                        proceeds_total=None if sale.proceeds is None else sale.proceeds * known / sale.quantity,
                        event=sale.event, lots=lots,
                    )
                    assigned = sum((line.quantity for line in created), Decimal("0"))
                    assigned += sum((row.matched_quantity for row in missing), Decimal("0"))
                    if any(row.missing_quantity or row.lot_id not in lots_by_id for row in missing) or assigned != known:
                        raise ValueError("Bitget-Spot-FIFO: Die verifizierten Kauflose decken den Verkauf nicht.")
                    unresolved.extend(missing)
                    lines.extend(line.model_copy(update={
                        "pool_id": pool_id,
                        "acquisition_source_event_id": lots_by_id[line.lot_id].source_event_id,
                    }) for line in created)
                if pending:
                    unresolved.append(TaxUnmatchedDisposal(
                        unmatched_id=str(uuid4()), source_event_id=sale.event.event_id,
                        source=sale.event.source, source_ref=sale.event.source_ref,
                        raw_object_id=sale.event.raw_object_id, event_time=sale.event.event_time,
                        event_type=sale.event.event_type, account=account, asset=asset,
                        quantity=sale.quantity, matched_quantity=known, missing_quantity=pending,
                        available_before=available - opening, proceeds_total_eur=sale.proceeds,
                    ))
                opening -= pending
                available -= sale.quantity
            if available != entry.balance_after:
                raise ValueError("Bitget-Spot-FIFO: Der abgeleitete Bestand weicht vom Belegsaldo ab.")
        if available != chain.closing_quantity or available != opening + sum(
            (lot.quantity_remaining for lot in lots), Decimal("0")
        ):
            raise ValueError("Bitget-Spot-FIFO: Der Endsaldo stimmt nicht mit den verbleibenden Losen überein.")
    if acquisitions or sales:
        raise ValueError("Bitget-Spot-FIFO: Buchungen fallen außerhalb der verifizierten Belegkette.")
    return lines, unresolved
