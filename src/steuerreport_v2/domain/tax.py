from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from functools import cached_property
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal
from uuid import uuid4
import hashlib
import json

import pandas as pd

from steuerreport_v2.contracts.events import CanonicalEvent
from steuerreport_v2.contracts.prices import PricePoint
from steuerreport_v2.contracts.service_swap_tax_mapping import (
    ServiceSwapTaxMappingRecord,
)
from steuerreport_v2.contracts.tax import (
    TaxLine,
    TaxHoldingPeriodBucket,
    TaxHoldingPeriodLot,
    TaxHoldingPeriodReport,
    TaxLot,
    TaxRunResult,
    TaxRunSummary,
    TaxUnmatchedDisposal,
)
from steuerreport_v2.contracts.tax_valuation import BMF_SPLIT_SWAP_VALUATION_METHOD, TaxValuationEntry
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.binance_earn_fifo import (
    locked_redemption_clawback_reward_event_ids,
)
from steuerreport_v2.domain.bitget_spot_fifo_scope import (
    BookedBitgetSpotSale,
    active_bitget_spot_fifo_chains,
    allocate_bitget_spot_fifo,
    bitget_spot_fifo_decisions,
    release_replaced_spot_allocations,
)
from steuerreport_v2.domain.price_lookup import HistoricalPriceLookup
from steuerreport_v2.domain.fifo_methods import (
    GLOBAL_ASSET_FIFO_SCOPE,
    WALLET_DEPOT_FIFO_SCOPE,
    active_fifo_scope,
)
from steuerreport_v2.domain.jupiter_executions import order_by_reserve
from steuerreport_v2.domain.jupiter_rent import order_portfolio
from steuerreport_v2.domain.helium_fifo import (
    HELIUM_FIFO_RUN_BINDING_KEY,
    HeliumFifoPosition,
    helium_fifo_input_binding,
    load_helium_fifo_positions,
)
from steuerreport_v2.domain.moonpay_receipts import MOONPAY_FIFO_RUN_BINDING_KEY, MoonpayReceiptService
from steuerreport_v2.domain.tax_time import private_disposal_tax_free_at, reporting_time, reporting_year_sql
from steuerreport_v2.domain.tax_valuation import TaxValuationRecorder, unit_value
from steuerreport_v2.domain.service_swap_tax_mapping import (
    ServiceSwapTaxMappingService,
)

LOT_ACQUISITION_EVENT_TYPES = {"trade", "income", "reward", "staking", "mining"}
FIAT_TAX_EXCLUDED_ASSETS = {"EUR"}
STABLE_VALUE_ANCHOR_ASSETS = {
    "EUR",
    "USD",
    "USDT",
    "USDC",
    "BUSD",
    "FDUSD",
    "TUSD",
    "DAI",
    "EURC",
    "EURS",
}


def is_ordinary_crypto_swap(event: CanonicalEvent) -> bool:
    return bool(
        event.event_type == "trade" and event.quantity and event.asset
        and event.quote_asset and event.quote_quantity
        and event.asset.upper() != event.quote_asset.upper()
        and event.asset.upper() not in FIAT_TAX_EXCLUDED_ASSETS
        and event.quote_asset.upper() not in FIAT_TAX_EXCLUDED_ASSETS
    )


def fee_reaches_receipt(event: CanonicalEvent) -> bool:
    """Ein Abzug aus dem Zugang muss noch eine positive Menge übrig lassen."""
    if event.event_type != "trade" or not event.quantity or not event.fee_quantity or not event.fee_asset:
        return False
    asset, gross = (
        (event.asset, event.quantity) if event.quantity > 0 else (event.quote_asset, event.quote_quantity)
    )
    return bool(asset and gross and event.fee_asset.upper() == asset.upper()
                and abs(event.fee_quantity) >= abs(gross))


PENDING_FIFO_REASONS = frozenset({
    "fee_at_or_above_receipt", "missing_cost_and_proceeds",
    "missing_disposal_proceeds", "missing_acquisition_cost",
})


def pending_fifo_reason(
    event: CanonicalEvent, basis: Decimal | None, proceeds: Decimal | None,
) -> str | None:
    if proceeds is None:
        if fee_reaches_receipt(event):
            return "fee_at_or_above_receipt"
        return "missing_cost_and_proceeds" if basis is None else "missing_disposal_proceeds"
    return "missing_acquisition_cost" if basis is None else None


def pending_fifo_message(count: int) -> str:
    affected = "einem Vorgang" if count == 1 else f"{count} Vorgängen"
    return (
        f"Offene FIFO-Bewertungen bei {affected}. "
        "Die Beträge sind Teilsummen der bewerteten Veräußerungen. "
        "Anschaffungskosten, Erlöse und Gebühren vor der Abgabe prüfen."
    )


@dataclass(frozen=True)
class _SwapTaxValues:
    given_asset: str
    given_quantity: Decimal
    received_asset: str
    received_quantity: Decimal
    disposal_proceeds_eur: Decimal | None
    acquisition_cost_eur: Decimal | None


@dataclass(frozen=True)
class _TradeFeeAccounting:
    asset: str
    quantity: Decimal
    value_eur: Decimal | None
    separate_disposal: bool
    allocation: Literal[
        "included_in_net_quantity", "acquisition_cost", "disposal_cost", "review_required",
    ]


@dataclass(frozen=True)
class _ServiceSwapOperation:
    event_time: datetime
    sequence: int
    kind: str
    mapping: ServiceSwapTaxMappingRecord
    event: CanonicalEvent
    quantity: Decimal = Decimal("0")


class TaxService:
    def __init__(
        self,
        store: DuckDbStore,
        *,
        service_swap_tax_mapping_config_path: Path | None = None,
        service_swap_evidence_dir: Path | None = None,
    ) -> None:
        self.store = store
        self.valuation_recorder: TaxValuationRecorder | None = None
        self.receipt_prices: dict[tuple[str, str], PricePoint] = {}
        self.service_swap_tax_mapping = ServiceSwapTaxMappingService(
            store,
            config_path=service_swap_tax_mapping_config_path,
            evidence_dir=service_swap_evidence_dir,
        )

    @cached_property
    def price_lookup(self) -> HistoricalPriceLookup:
        # Metadata, receipt and status queries need no price ledger. Scope the
        # first actual price read to this service instance, never to the process.
        return HistoricalPriceLookup(self.store)

    def reset_price_lookup(self) -> None:
        # Eine Instanz kann nach einer belegten Kursergänzung erneut rechnen.
        # Innerhalb eines Laufs verwenden Berechnung und Bindung denselben Stand.
        self.__dict__.pop("price_lookup", None)

    def rebuild_fifo(self) -> TaxRunResult:
        with self.store.exclusive_access():
            self.reset_price_lookup()
            self.valuation_recorder = TaxValuationRecorder(self.store)
            try:
                if active_fifo_scope(self.store) == WALLET_DEPOT_FIFO_SCOPE:
                    return self._rebuild_wallet_fifo()
                return self._rebuild_global_fifo()
            finally:
                self.valuation_recorder = None

    def fee_input_binding(self) -> str:
        from steuerreport_v2.domain.token_conversion import config_binding
        payload = {"policy": "explicit_trade_fee_and_conversion_v1",
            "swap_valuation_method": BMF_SPLIT_SWAP_VALUATION_METHOD,
            "events": [event.model_dump(mode="json") for event in self.store.list_canonical_events()],
            "prices": [point.model_dump(mode="json") for asset in sorted(self.price_lookup._points)
                       for point in self.price_lookup._points[asset]],
            "fifo_scope": active_fifo_scope(self.store), "conversion_inputs": config_binding()}
        if any(e["source"] == "crypto_com_receipts" for e in payload["events"]):
            from steuerreport_v2.importers.cryptocom import records

            with self.store.connect() as con:
                payload["crypto_com_proof_sha256"] = [r.fingerprint() for _, _, r in records(con)]
        approved = bitget_spot_fifo_decisions(self.store)
        if approved:
            payload["bitget_spot_fifo_evidence_sha256"] = [item.evidence_sha256 for item in approved]
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    def crypto_to_crypto_valuation_events(self) -> list[CanonicalEvent]:
        """Return economic positive swap events after service-route normalization."""
        events = self.store.list_canonical_events()
        return [
            operation
            for operation in self._rebuild_operations(events)
            if isinstance(operation, CanonicalEvent)
            and operation.event_type == "trade"
            and operation.quantity > 0
            and operation.quote_asset is not None
            and operation.quote_asset.upper() not in FIAT_TAX_EXCLUDED_ASSETS
            and operation.quote_quantity is not None
            and operation.quote_quantity != 0
        ]

    def _rebuild_global_fifo(self) -> TaxRunResult:
        helium_binding = helium_fifo_input_binding()
        moonpay_input = MoonpayReceiptService(self.store).fifo_input_state()
        events = self.store.list_canonical_events()
        helium_positions = load_helium_fifo_positions(self.store, events, expected_binding=helium_binding)
        fee_binding = self.fee_input_binding()
        result = self._preview_global_fifo(events, helium_positions, split_swap_values=True)
        helium_event_ids = {
            event_id for position in helium_positions
            for event_id in (position.deposit_event_id, position.withdrawal_event_id)
        }
        self._replace_tax_tables(
            result.lots, result.tax_lines, result.unmatched, fee_binding=fee_binding,
            swap_valuation_method=BMF_SPLIT_SWAP_VALUATION_METHOD,
            helium_binding=helium_binding,
            moonpay_input=moonpay_input,
            helium_funding_complete=not any(
                unmatched.source_event_id in helium_event_ids for unmatched in result.unmatched
            ),
        )
        return result

    def preview_global_fifo(
        self,
        *,
        received_asset_first: bool = False,
        split_swap_values: bool = False,
    ) -> TaxRunResult:
        """Calculate global FIFO in memory without replacing productive tax tables."""
        self.reset_price_lookup()
        events = self.store.list_canonical_events()
        return self._preview_global_fifo(
            events, load_helium_fifo_positions(self.store, events),
            received_asset_first=received_asset_first, split_swap_values=split_swap_values,
        )

    def _preview_global_fifo(
        self,
        events: list[CanonicalEvent],
        helium_positions: tuple[HeliumFifoPosition, ...],
        *,
        received_asset_first: bool = False,
        split_swap_values: bool = False,
    ) -> TaxRunResult:
        from steuerreport_v2.domain.cryptocom_fifo import ReceiptFifo

        routes = self.bind_receipt_prices(events)
        receipts = ReceiptFifo(routes, events) if routes else None
        lots_by_asset: defaultdict[str, deque[TaxLot]] = defaultdict(deque)
        all_lots: list[TaxLot] = []
        tax_lines: list[TaxLine] = []
        unmatched: list[TaxUnmatchedDisposal] = []
        moonpay_cost_basis_by_event = (
            MoonpayReceiptService(self.store).ready_cost_basis_by_event()
        )

        portfolio = order_portfolio(self.store, events)
        settled = portfolio.executed
        events = order_by_reserve(events, settled)
        fills = {eid: order for order in settled for eid in order.execution_ids}
        reservations = (*helium_positions, *portfolio.positions)
        escrow_deposits = {position.deposit_event_id: position for position in reservations}
        escrow_withdrawals = {
            position.withdrawal_event_id: position for position in reservations if position.withdrawal_event_id
        }
        locked_escrow_lots: dict[str, deque[TaxLot]] = {}
        token_movements = portfolio.token_by_event
        token_lots: dict[str, list[TaxLot]] = {}

        def sale_pool(entry: CanonicalEvent, asset: str) -> deque[TaxLot]:
            bound = fills.pop(entry.event_id, None)
            if bound is None:
                return lots_by_asset[asset]
            if asset != bound.asset or bound.deposit_event_id not in locked_escrow_lots:
                raise ValueError("FIFO: Reservierung der Auftragsausführung fehlt.")
            return locked_escrow_lots[bound.deposit_event_id]
        from steuerreport_v2.domain.token_conversion import TokenConversionService, carry_conversion_lots
        conversions = {event_id: item for item in TokenConversionService(self.store).report(events)["ready"]
                       for event_id in (item.source.event_id, item.target.event_id)}
        converted_events: set[str] = set()
        clawback_reward_event_ids = locked_redemption_clawback_reward_event_ids(
            self.store, events
        )
        operations = self._rebuild_operations(events)
        bitget_chains = active_bitget_spot_fifo_chains(self.store, events)
        bitget_assets = {
            entry.event_id: asset
            for _, asset, chain in bitget_chains
            for entry in chain.entries
        }
        bitget_acquisitions: dict[str, TaxLot] = {}
        bitget_sales: dict[str, BookedBitgetSpotSale] = {}

        def append_trade_lot(lot: TaxLot) -> None:
            all_lots.append(lot)
            lots_by_asset[lot.asset].append(lot)
            if bitget_assets.get(lot.source_event_id) == lot.asset:
                bitget_acquisitions[lot.source_event_id] = lot

        def dispose_trade(
            event: CanonicalEvent, asset: str, quantity: Decimal, proceeds: Decimal | None,
        ) -> tuple[list[TaxLine], list[TaxUnmatchedDisposal]]:
            if bitget_assets.get(event.event_id) == asset:
                bitget_sales[event.event_id] = BookedBitgetSpotSale(event, quantity, proceeds)
            return self._consume_fifo_asset(
                asset=asset, quantity=quantity, disposed_at=event.event_time,
                proceeds_total=proceeds, event=event, lots=sale_pool(event, asset),
            )

        if reservations:
            escrow_event_ids = (
                escrow_deposits.keys() | escrow_withdrawals.keys() | fills.keys() | token_movements.keys()
            )
            canonical_operation_ids = {
                operation.event_id for operation in operations if isinstance(operation, CanonicalEvent)
            }
            if escrow_event_ids & conversions.keys() or not escrow_event_ids <= canonical_operation_ids:
                raise ValueError("FIFO: Sperre oder Rueckgabe hat eine andere aktive Zuordnung.")
        for operation in operations:
            if isinstance(operation, _ServiceSwapOperation):
                created_lots, created_lines, missing = (
                    self._process_service_swap_operation(
                        operation=operation,
                        lots_by_asset=lots_by_asset,
                    )
                )
                all_lots.extend(created_lots)
                tax_lines.extend(created_lines)
                unmatched.extend(missing)
                continue
            event = operation
            if receipts and receipts.process(self, event, lots_by_asset, all_lots, tax_lines):
                continue
            deposit = escrow_deposits.pop(event.event_id, None)
            if deposit is not None:
                # Globale Lose behalten bei internen Transfers ihren Kaufbeleg.
                # Nur die Helium-Zuordnung grenzt die Finanzierungsquelle ein.
                funding_lot_ids: set[str] | None = None
                if isinstance(deposit, HeliumFifoPosition):
                    wallet = deposit.wallet or event.account or event.wallet
                    funding_events = {
                        candidate.event_id for candidate in events
                        if wallet and wallet in (candidate.account, candidate.wallet)
                    }
                    funding_lot_ids = {
                        lot.lot_id for lot in all_lots if lot.source_event_id in funding_events
                    }
                reserved, missing = self._reserve_escrow_lots(
                    event, deposit.quantity, lots_by_asset[deposit.asset], all_lots, funding_lot_ids,
                )
                locked_escrow_lots[deposit.deposit_event_id] = deque(reserved)
                if missing is not None:
                    unmatched.append(missing)
            token = token_movements.get(event.event_id)
            if token is not None:
                # Die Kontosicherheit gehört weiter zum Vermögen. Bis zum
                # belegten Kontoschluss kann ein Verkauf diese Lose nicht nutzen.
                if token.deposit_event_id == event.event_id:
                    kept, missing = self._reserve_escrow_lots(
                        event, token.quantity, lots_by_asset[token.asset], all_lots, None,
                    )
                    for lot in kept:
                        lot.pool_id = token.pool_id
                    token_lots[token.deposit_event_id] = kept
                    if missing is not None:
                        unmatched.append(missing)
                else:
                    released = token_lots.pop(token.deposit_event_id)
                    for lot in released:
                        lot.pool_id = None
                    lots_by_asset[token.asset] = self._restore_escrow_lots(
                        lots_by_asset[token.asset], released, all_lots,
                    )
            if deposit is not None or token is not None:
                continue
            withdrawal = escrow_withdrawals.pop(event.event_id, None)
            if withdrawal is not None:
                reserved = locked_escrow_lots.pop(withdrawal.deposit_event_id, None)
                if reserved is None:
                    raise ValueError("FIFO: Rueckgabe ohne zuvor verarbeitete Sperre.")
                if reserved:
                    lots_by_asset[withdrawal.asset] = self._restore_escrow_lots(
                        lots_by_asset[withdrawal.asset], list(reserved), all_lots,
                    )
                continue
            if event.event_id in converted_events:
                continue
            conversion = conversions.get(event.event_id)
            if conversion is not None:
                def create_converted_lot(original, quantity, basis):
                    lot = self._lot_from_values(asset=conversion.target.asset,
                        acquired_at=original.acquired_at, quantity=quantity,
                        cost_basis_eur_total=basis, source_event_id=conversion.target.event_id)
                    return lot.model_copy(update={"origin_lot_id": original.origin_lot_id or original.lot_id})
                old_lots = lots_by_asset[conversion.source.asset]
                available = sum((lot.quantity_remaining for lot in old_lots), Decimal("0"))
                created, missing_quantity = carry_conversion_lots(old_lots, conversion, create_converted_lot)
                target_lots = lots_by_asset[conversion.target.asset]
                target_lots.extend(created)
                lots_by_asset[conversion.target.asset] = deque(sorted(target_lots,
                    key=lambda lot: (self._normalize_datetime(lot.acquired_at), lot.source_event_id, lot.lot_id)))
                all_lots.extend(created)
                if missing_quantity:
                    unmatched.append(TaxUnmatchedDisposal(unmatched_id=str(uuid4()),
                        source_event_id=conversion.source.event_id, source=conversion.source.source,
                        raw_object_id=conversion.source.raw_object_id, source_ref=conversion.source.source_ref,
                        event_time=conversion.source.event_time, event_type="transfer",
                        account=conversion.source.account, asset=conversion.source.asset,
                        quantity=abs(conversion.source.quantity),
                        matched_quantity=abs(conversion.source.quantity) - missing_quantity,
                        missing_quantity=missing_quantity, available_before=available,
                        proceeds_total_eur=Decimal("0")))
                converted_events.update((conversion.source.event_id, conversion.target.event_id))
                continue
            if event.asset in FIAT_TAX_EXCLUDED_ASSETS:
                continue
            moonpay_evidence = moonpay_cost_basis_by_event.get(event.event_id)
            if moonpay_evidence is not None:
                self._record_valuation(
                    event, "acquisition", event.asset, event.quantity, moonpay_evidence.cost_basis_eur,
                    "receipt_eur", unit_price=unit_value(moonpay_evidence.cost_basis_eur, event.quantity),
                )
                lot = self._lot_from_values(
                    asset=event.asset,
                    acquired_at=event.event_time,
                    quantity=event.quantity,
                    cost_basis_eur_total=moonpay_evidence.cost_basis_eur
                    or Decimal("0"),
                    source_event_id=event.event_id,
                )
                lots_by_asset[event.asset].append(lot)
                all_lots.append(lot)
                continue
            if self._is_binance_locked_redemption_loss(event):
                missing = self._consume_fifo_without_tax_line(
                    event=event,
                    lots=lots_by_asset[event.asset],
                    reward_event_ids=clawback_reward_event_ids.get(
                        event.event_id, frozenset()
                    ),
                )
                unmatched.extend(missing)
                continue
            if not self._is_tax_relevant_event(event):
                continue
            if fee_reaches_receipt(event):
                asset, quantity = self._record_receipt_conflict(event)
                if asset in FIAT_TAX_EXCLUDED_ASSETS or not quantity:
                    unmatched.append(TaxUnmatchedDisposal(
                        unmatched_id=str(uuid4()), source_event_id=event.event_id, source=event.source,
                        source_ref=event.source_ref, raw_object_id=event.raw_object_id, event_time=event.event_time,
                        event_type=event.event_type, account=event.account, asset=asset, quantity=quantity,
                        matched_quantity=quantity, missing_quantity=Decimal("0"), available_before=quantity,
                        proceeds_total_eur=None, reason="fee_at_or_above_receipt",
                    ))
                else:
                    _, missing = dispose_trade(event, asset, quantity, None)
                    unmatched.extend(missing)
                continue
            values = self._fifo_swap_values(event, split_swap_values)
            if values is not None:
                lot = self._lot_from_values(
                    asset=values.received_asset,
                    acquired_at=event.event_time,
                    quantity=self._net_acquired_quantity(
                        event=event, acquired_asset=values.received_asset, gross_quantity=values.received_quantity,
                    ),
                    cost_basis_eur_total=self._trade_acquisition_cost(event, values.acquisition_cost_eur),
                    source_event_id=event.event_id,
                )
                append_trade_lot(lot)
                if event.quantity < 0 or values.given_asset in lots_by_asset:
                    proceeds = values.disposal_proceeds_eur
                    if event.quantity < 0:
                        proceeds = self._net_disposal_value_eur(event, proceeds)
                    created, missing = dispose_trade(event, values.given_asset, values.given_quantity, proceeds)
                    tax_lines.extend(created)
                    unmatched.extend(missing)
                created, missing = self._consume_trade_fee(event, lots_by_asset)
                tax_lines.extend(created)
                unmatched.extend(missing)
                continue
            if event.event_type == "trade" and event.quantity > 0:
                event_value_eur = self._eur_value(
                    event,
                    record=True,
                    prefer_received_asset=self._use_received_asset_value_for_quote_disposal(
                        event,
                        received_asset_first=received_asset_first,
                    ),
                )
                lot = self._lot_from_buy(event, value_eur=event_value_eur)
                append_trade_lot(lot)
                if (
                    self._is_taxable_quote_disposal(event)
                    and str(event.quote_asset) in lots_by_asset
                ):
                    created, missing = self._consume_fifo_asset(
                        asset=str(event.quote_asset),
                        quantity=abs(event.quote_quantity or Decimal("0")),
                        disposed_at=event.event_time,
                        proceeds_total=event_value_eur,
                        event=event,
                        lots=sale_pool(event, str(event.quote_asset)),
                    )
                    tax_lines.extend(created)
                    unmatched.extend(missing)
                created, missing = self._consume_trade_fee(
                    event, lots_by_asset
                )
                tax_lines.extend(created)
                unmatched.extend(missing)
                continue
            if event.event_type == "trade" and event.quantity < 0:
                created, missing = dispose_trade(event, event.asset, abs(event.quantity), self._disposal_value_eur(event))
                tax_lines.extend(created)
                unmatched.extend(missing)
                if self._is_taxable_quote_acquisition(event):
                    quote_asset = str(event.quote_asset)
                    lot = self._lot_from_values(
                        asset=quote_asset,
                        acquired_at=event.event_time,
                        quantity=self._net_acquired_quantity(
                            event=event,
                            acquired_asset=quote_asset,
                            gross_quantity=abs(event.quote_quantity or Decimal("0")),
                        ),
                        cost_basis_eur_total=self._disposal_value_eur(event),
                        source_event_id=event.event_id,
                    )
                    lots_by_asset[lot.asset].append(lot)
                    all_lots.append(lot)
                created, missing = self._consume_trade_fee(
                    event, lots_by_asset
                )
                tax_lines.extend(created)
                unmatched.extend(missing)
                continue
            if event.quantity > 0:
                lot = self._lot_from_buy(event)
                lots_by_asset[event.asset].append(lot)
                all_lots.append(lot)

        for completed in settled:
            if not completed.withdrawal_event_id:
                used = locked_escrow_lots.pop(completed.deposit_event_id, None)
                if used is None or any(lot.quantity_remaining for lot in used):
                    raise ValueError("FIFO: Ausgeführter Auftrag mit unerklärtem Rest.")
        if set(token_lots) != {t.deposit_event_id for t in portfolio.token_accounts if not t.withdrawal_event_id}:
            raise ValueError("FIFO: Nicht alle Tokenkonto-Sicherheiten wurden verarbeitet.")
        if escrow_deposits or escrow_withdrawals or locked_escrow_lots or fills:
            raise ValueError("FIFO: Verifizierte Sperre oder Rueckgabe fehlt im Berechnungslauf.")
        tax_lines, unmatched = release_replaced_spot_allocations(
            bitget_acquisitions, bitget_sales, all_lots, tax_lines, unmatched,
        )
        scoped_lines, scoped_unmatched = allocate_bitget_spot_fifo(
            bitget_chains, bitget_acquisitions, bitget_sales, self._consume_fifo_asset,
        )
        tax_lines.extend(scoped_lines)
        unmatched.extend(scoped_unmatched)
        if receipts:
            receipts.finish(tax_lines, all_lots)
        return TaxRunResult(
            lots=all_lots,
            tax_lines=tax_lines,
            unmatched_disposals=len(unmatched),
            unmatched=unmatched,
        )

    def _rebuild_wallet_fifo(self) -> TaxRunResult:
        from steuerreport_v2.domain.tax_wallet_fifo import WalletFifoPreviewService
        from steuerreport_v2.domain.wallet_fifo_persistence import wallet_fifo_tax_rows
        from steuerreport_v2.domain.wallet_fifo_runs import WalletFifoParallelRunService

        helium_binding = helium_fifo_input_binding()
        moonpay_input = MoonpayReceiptService(self.store).fifo_input_state()
        helium_positions = load_helium_fifo_positions(
            self.store, self.store.list_canonical_events(), expected_binding=helium_binding,
        )
        fee_binding = self.fee_input_binding()
        as_of = datetime.now(timezone.utc)
        fingerprint = WalletFifoParallelRunService(self.store).input_fingerprint(as_of)
        wallet = WalletFifoPreviewService(self.store)
        wallet.tax_service.valuation_recorder = self.valuation_recorder
        state = wallet.replay(as_of=as_of, split_swap_values=True, helium_positions=helium_positions)
        # Echte Bestandslücken verhindern weiterhin die Aktivierung. Offene
        # Bewertungen für vollständig zugeordnete Mengen bleiben im Lauf sichtbar.
        if any(
            item.reason not in PENDING_FIFO_REASONS or item.missing_quantity or item.available_before is None
            for item in state.unmatched
        ):
            raise ValueError(
                "Wallet-/Depot-FIFO-Rebuild abgebrochen: "
                f"{len(state.unmatched)} unmatched Abgaenge muessen zuerst geprueft werden."
            )
        lots, tax_lines = wallet_fifo_tax_rows(state)
        events = {event.event_id: event for event in state.canonical_events}
        pending = []
        for item in state.unmatched:
            event = events[item.source_event_id]
            pending.append(TaxUnmatchedDisposal(
                unmatched_id=str(uuid4()), source_event_id=event.event_id, source=event.source,
                source_ref=event.source_ref, raw_object_id=event.raw_object_id, event_time=item.event_time,
                event_type=item.event_type, account=event.account, asset=item.asset, quantity=item.quantity,
                matched_quantity=item.matched_quantity, missing_quantity=item.missing_quantity,
                available_before=item.available_before, proceeds_total_eur=item.proceeds_total_eur,
                reason=item.reason, lot_id=item.lot_id, acquisition_source_event_id=item.acquisition_source_event_id,
            ))
        self._replace_tax_tables(
            lots,
            tax_lines,
            pending,
            fifo_method=WALLET_DEPOT_FIFO_SCOPE,
            input_fingerprint_digest=fingerprint.digest,
            fee_binding=fee_binding,
            swap_valuation_method=BMF_SPLIT_SWAP_VALUATION_METHOD,
            helium_binding=helium_binding,
            moonpay_input=moonpay_input,
        )
        return TaxRunResult(
            lots=lots,
            tax_lines=tax_lines,
            unmatched_disposals=len(pending),
            unmatched=pending,
        )

    def _rebuild_operations(
        self,
        events: list[CanonicalEvent],
    ) -> list[CanonicalEvent | _ServiceSwapOperation]:
        mappings = self.service_swap_tax_mapping.ready_mappings(events=events)
        events_by_id = {event.event_id: event for event in events}
        mapped_event_ids = {
            event_id
            for mapping in mappings
            for event_id in (
                mapping.source_event_id,
                mapping.funding_event_id,
                mapping.deposit_event_id,
                *mapping.deposit_mirror_event_ids,
            )
        }
        operations: list[
            tuple[datetime, int, int, CanonicalEvent | _ServiceSwapOperation]
        ] = [
            (self._normalize_datetime(event.event_time), 0, index, event)
            for index, event in enumerate(events)
            if event.event_id not in mapped_event_ids
        ]
        next_sequence = len(events)
        for mapping in mappings:
            source_event = events_by_id[mapping.source_event_id]
            funding_event = events_by_id[mapping.funding_event_id]
            for offset, operation in enumerate(
                (
                    _ServiceSwapOperation(
                        event_time=self._database_datetime(
                            mapping.source_event_time
                        ),
                        sequence=next_sequence,
                        kind="direct_cost",
                        mapping=mapping,
                        event=source_event,
                        quantity=mapping.source_direct_cost_quantity,
                    ),
                    _ServiceSwapOperation(
                        event_time=self._database_datetime(
                            mapping.funding_event_time
                        ),
                        sequence=next_sequence + 1,
                        kind="direct_cost",
                        mapping=mapping,
                        event=funding_event,
                        quantity=mapping.funding_direct_cost_quantity,
                    ),
                    _ServiceSwapOperation(
                        event_time=self._database_datetime(mapping.swap_event_time),
                        sequence=next_sequence + 2,
                        kind="swap",
                        mapping=mapping,
                        event=source_event,
                    ),
                )
            ):
                operations.append(
                    (
                        self._normalize_datetime(operation.event_time),
                        1,
                        next_sequence + offset,
                        operation,
                    )
                )
            next_sequence += 3
        operations.sort(key=lambda item: (item[0], item[1], item[2]))
        return [operation for _time, _priority, _sequence, operation in operations]

    def _process_service_swap_operation(
        self,
        *,
        operation: _ServiceSwapOperation,
        lots_by_asset: defaultdict[str, deque[TaxLot]],
    ) -> tuple[list[TaxLot], list[TaxLine], list[TaxUnmatchedDisposal]]:
        mapping = operation.mapping
        if operation.kind == "direct_cost":
            if operation.quantity <= 0:
                return [], [], []
            cost_value = self._required_asset_value_eur(
                mapping.direct_cost_asset,
                operation.quantity,
                operation.event_time,
                mapping_id=mapping.mapping_id,
                event=operation.event,
                role="service_swap_fee",
                linked_event_id=mapping.source_event_id,
            )
            fee_event = operation.event.model_copy(
                update={
                    "event_time": operation.event_time,
                    "event_type": "trade",
                    "asset": mapping.direct_cost_asset,
                    "quantity": -operation.quantity,
                    "quote_asset": "EUR",
                    "quote_quantity": cost_value,
                    "fee_asset": None,
                    "fee_quantity": None,
                }
            )
            lines, missing = self._consume_fifo_asset(
                asset=mapping.direct_cost_asset,
                quantity=operation.quantity,
                disposed_at=operation.event_time,
                proceeds_total=cost_value,
                event=fee_event,
                lots=lots_by_asset[mapping.direct_cost_asset],
            )
            return [], lines, missing
        if operation.kind != "swap":
            raise ValueError(f"unsupported_service_swap_operation:{operation.kind}")
        output_value = self._required_asset_value_eur(
            mapping.acquired_asset,
            mapping.acquired_quantity,
            operation.event_time,
            mapping_id=mapping.mapping_id,
            event=operation.event,
            role="service_swap",
            linked_event_id=mapping.deposit_event_id,
        )
        direct_cost_value = sum(
            (
                self._required_asset_value_eur(
                    mapping.direct_cost_asset,
                    quantity,
                    event_time,
                    mapping_id=mapping.mapping_id,
                )
                for quantity, event_time in (
                    (
                        mapping.source_direct_cost_quantity,
                        mapping.source_event_time,
                    ),
                    (
                        mapping.funding_direct_cost_quantity,
                        mapping.funding_event_time,
                    ),
                )
            ),
            Decimal("0"),
        )
        swap_event = operation.event.model_copy(
            update={
                "event_time": operation.event_time,
                "event_type": "trade",
                "asset": mapping.source_asset,
                "quantity": -mapping.source_quantity,
                "quote_asset": mapping.acquired_asset,
                "quote_quantity": mapping.acquired_quantity,
                "fee_asset": None,
                "fee_quantity": None,
                "tx_id": mapping.swap_tx_id,
            }
        )
        lines, missing = self._consume_fifo_asset(
            asset=mapping.source_asset,
            quantity=mapping.source_quantity,
            disposed_at=operation.event_time,
            proceeds_total=max(output_value - direct_cost_value, Decimal("0")),
            event=swap_event,
            lots=lots_by_asset[mapping.source_asset],
        )
        lot = self._lot_from_values(
            asset=mapping.acquired_asset,
            acquired_at=operation.event_time,
            quantity=mapping.acquired_quantity,
            cost_basis_eur_total=output_value,
            source_event_id=mapping.deposit_event_id,
        )
        lots_by_asset[mapping.acquired_asset].append(lot)
        return [lot], lines, missing

    def _required_asset_value_eur(
        self,
        asset: str,
        quantity: Decimal,
        at: datetime,
        *,
        mapping_id: str,
        event: CanonicalEvent | None = None,
        role: str = "service_swap",
        linked_event_id: str | None = None,
    ) -> Decimal:
        value = self._valued_asset(
            asset, quantity, at, event=event, role=role, linked_event_id=linked_event_id,
        )
        if value is None:
            raise RuntimeError(
                f"service_swap_tax_mapping_price_missing:{mapping_id}:{asset}:{at.isoformat()}"
            )
        return value

    def latest_summary(self) -> TaxRunSummary | None:
        with self.store.connect() as con:
            row = con.execute(
                """
                select run_id, tax_lines_count, unmatched_disposals, created_at,
                       coalesce(fifo_method, ?), input_fingerprint_digest, swap_valuation_method
                from tax_run_summaries
                order by created_at desc
                limit 1
                """,
                [GLOBAL_ASSET_FIFO_SCOPE],
            ).fetchone()
        if row is None:
            return None
        return TaxRunSummary(
            run_id=row[0],
            tax_lines_count=row[1],
            unmatched_disposals=row[2],
            created_at=row[3],
            fifo_method=row[4],
            input_fingerprint_digest=row[5],
            swap_valuation_method=row[6],
        )

    def list_tax_lines(self) -> list[TaxLine]:
        with self.store.connect() as con:
            rows = con.execute(
                """
                select
                    l.tax_line_id, l.asset, coalesce(l.acquired_at, lot.acquired_at),
                    l.disposed_at, l.quantity,
                    acquisition_cost_eur, disposal_proceeds_eur, gain_loss_eur,
                    holding_days, l.source_event_id, l.lot_id, l.pool_id,
                    l.acquisition_source_event_id, l.origin_lot_id,
                    coalesce(l.fifo_method, ?)
                from tax_lines l
                join tax_lots lot on lot.lot_id = l.lot_id
                order by l.disposed_at, l.tax_line_id
                """,
                [GLOBAL_ASSET_FIFO_SCOPE],
            ).fetchall()
        return [
            TaxLine(
                tax_line_id=row[0],
                asset=row[1],
                acquired_at=row[2],
                disposed_at=row[3],
                quantity=row[4],
                acquisition_cost_eur=row[5],
                disposal_proceeds_eur=row[6],
                gain_loss_eur=row[7],
                holding_days=row[8],
                source_event_id=row[9],
                lot_id=row[10],
                pool_id=row[11],
                acquisition_source_event_id=row[12],
                origin_lot_id=row[13],
                fifo_method=row[14],
            )
            for row in rows
        ]

    def list_tax_lots(self) -> list[TaxLot]:
        with self.store.connect() as con:
            rows = con.execute(
                """
                select
                    lot_id, asset, acquired_at, quantity_total,
                    quantity_remaining, cost_basis_eur_total, source_event_id,
                    pool_id, origin_lot_id, coalesce(fifo_method, ?)
                from tax_lots
                order by acquired_at, lot_id
                """,
                [GLOBAL_ASSET_FIFO_SCOPE],
            ).fetchall()
        return [
            TaxLot(
                lot_id=row[0],
                asset=row[1],
                acquired_at=row[2],
                quantity_total=row[3],
                quantity_remaining=row[4],
                cost_basis_eur_total=row[5],
                source_event_id=row[6],
                pool_id=row[7],
                origin_lot_id=row[8],
                fifo_method=row[9],
            )
            for row in rows
        ]

    def list_unmatched_disposals(self) -> list[TaxUnmatchedDisposal]:
        with self.store.connect() as con:
            # Die zusätzlichen Bewertungsfelder gibt es erst nach dem ersten
            # aktuellen Lauf. Lesender Zugriff auf alte Stände bleibt möglich.
            cursor = con.execute(
                """
                select *
                from tax_unmatched_disposals
                order by event_time, unmatched_id
                """
            )
            names = [entry[0] for entry in cursor.description]
            return [TaxUnmatchedDisposal(**dict(zip(names, row))) for row in cursor.fetchall()]

    def pending_valuations_by_year(self) -> dict[int, int]:
        # Ein Tausch kann in mehreren Zeilen und auf beiden Seiten offen sein.
        # Pro Steuerjahr zählt das jeweilige Ereignis einmal. Alte Schemata
        # haben keine Bewertungsgründe und werden hier ausschließlich gelesen.
        with self.store.connect() as con:
            has_reasons = "reason" in {
                name for (name, *_) in con.execute("describe tax_unmatched_disposals").fetchall()
            }
            if not has_reasons:
                return {}
            rows = con.execute(f"""
                select tax_year, count(*) from (
                    select {reporting_year_sql("acquired_at")} as tax_year, source_event_id
                    from tax_lots where cost_basis_eur_total is null
                    union
                    select {reporting_year_sql("event_time")} as tax_year, source_event_id
                    from tax_unmatched_disposals where reason is not null
                ) group by tax_year order by tax_year
            """).fetchall()
        return {int(year): int(count) for year, count in rows}

    def holding_period_report(
        self,
        *,
        min_value_eur: Decimal = Decimal("1"),
        as_of: datetime | None = None,
    ) -> TaxHoldingPeriodReport:
        as_of = self._normalize_datetime(as_of or datetime.now(timezone.utc))
        latest_prices = {
            point.asset.upper(): point
            for point in self.store.list_latest_price_points()
            if point.price_eur > 0
        }
        event_context = self._lot_event_context()
        current_quantities = self._current_portfolio_quantities()
        use_current_quantity_cap = bool(current_quantities)
        lots: list[TaxHoldingPeriodLot] = []
        hidden_dust = 0
        missing_price_assets: set[str] = set()

        for lot in self.list_tax_lots():
            if lot.quantity_remaining <= 0:
                continue
            asset_key = lot.asset.upper()
            sellable_quantity = lot.quantity_remaining
            if use_current_quantity_cap:
                available_current = current_quantities.get(asset_key, Decimal("0"))
                if available_current <= 0:
                    continue
                sellable_quantity = min(lot.quantity_remaining, available_current)
                current_quantities[asset_key] = available_current - sellable_quantity
            price = latest_prices.get(lot.asset.upper())
            if price is None:
                missing_price_assets.add(lot.asset.upper())
                continue
            current_value = sellable_quantity * price.price_eur
            if current_value < min_value_eur:
                hidden_dust += 1
                continue
            cost_basis_remaining = self._remaining_cost_basis(lot, sellable_quantity)
            tax_free_at = self._tax_free_at(lot.acquired_at)
            days_until = max(
                (reporting_time(tax_free_at).date() - reporting_time(as_of).date()).days,
                0,
            )
            context = event_context.get(lot.source_event_id, {})
            lots.append(
                TaxHoldingPeriodLot(
                    lot_id=lot.lot_id,
                    asset=lot.asset,
                    acquired_at=lot.acquired_at,
                    tax_free_at=tax_free_at,
                    days_until_tax_free=days_until,
                    bucket=self._holding_bucket(days_until),
                    quantity_remaining=sellable_quantity,
                    cost_basis_eur_remaining=cost_basis_remaining,
                    current_price_eur=price.price_eur,
                    current_value_eur=current_value,
                    unrealized_gain_loss_eur=current_value - cost_basis_remaining if cost_basis_remaining is not None else None,
                    price_source=price.source,
                    priced_at=price.priced_at,
                    source_event_id=lot.source_event_id,
                    source=context.get("source"),
                    account=context.get("account"),
                )
            )

        lots.sort(key=lambda item: (item.days_until_tax_free, item.tax_free_at, item.asset, item.lot_id))
        buckets = self._holding_buckets(lots)
        value_by_bucket = {bucket.bucket: bucket.value_eur for bucket in buckets}
        return TaxHoldingPeriodReport(
            generated_at=datetime.now(timezone.utc),
            as_of=as_of,
            min_value_eur=min_value_eur,
            visible_lots_count=len(lots),
            hidden_dust_lots_count=hidden_dust,
            missing_price_assets=sorted(missing_price_assets),
            tax_free_now_value_eur=value_by_bucket.get("tax_free_now", Decimal("0")),
            next_7_days_value_eur=value_by_bucket.get("next_7_days", Decimal("0")),
            next_30_days_value_eur=value_by_bucket.get("next_30_days", Decimal("0")),
            next_7_months_value_eur=value_by_bucket.get("next_7_months", Decimal("0")),
            next_year_value_eur=value_by_bucket.get("next_year", Decimal("0")),
            buckets=buckets,
            lots=lots,
            methodology=(
                "Read-only Haltefristansicht aus offenen FIFO-Lots und aktuellen "
                "sichtbaren Portfolio-Mengen. Modellierte private Jahresfrist in "
                "Europe/Berlin: Jahrestag noch innerhalb, Folgetag ausserhalb; "
                "keine Entscheidung ueber Privat-/Betriebsvermoegen. Lots unter "
                "min_value_eur werden als Dust ausgeblendet."
            ),
        )

    def _lot_from_buy(self, event: CanonicalEvent, *, value_eur: Decimal | None = None) -> TaxLot:
        cost_basis = value_eur if value_eur is not None else self._eur_value(event, record=True)
        cost_basis = self._trade_acquisition_cost(event, cost_basis)
        return self._lot_from_values(
            asset=event.asset,
            acquired_at=event.event_time,
            quantity=self._net_acquired_quantity(
                event=event,
                acquired_asset=event.asset,
                gross_quantity=event.quantity,
            ),
            cost_basis_eur_total=cost_basis,
            source_event_id=event.event_id,
        )

    def trade_fee_accounting(
        self, event: CanonicalEvent, *, capture: Literal["acquisition", "disposal", "consumption"] | None = None,
    ) -> _TradeFeeAccounting | None:
        """Fee role and valuation, independent of any private/business approval."""
        if (event.event_type != "trade" or not event.quantity
                or not event.fee_asset or not event.fee_quantity):
            return None
        asset = event.fee_asset.upper()
        quantity = abs(event.fee_quantity)
        acquired_asset = event.asset if event.quantity > 0 else event.quote_asset
        if acquired_asset and acquired_asset.upper() != "EUR" and asset == acquired_asset.upper():
            allocation = (
                "included_in_net_quantity" if str(event.quote_asset or "").upper() == "EUR"
                else "review_required"
            )
            # A sale's received-asset fee is valued in the proceeds calculation.
            if capture == "acquisition" and event.quantity > 0:
                point = self._swap_market_price(event, asset) if is_ordinary_crypto_swap(event) else None
                # Der Kurs belegt den Gegenwert der Gebuehrenmenge. Die Kostenrolle bleibt offen.
                self._record_valuation(
                    event, "fee", asset, quantity, None, "quantity_only", allocation=allocation,
                    unit_price=point.price_eur if point else None, point=point,
                    reference_amount=quantity * point.price_eur if point else None,
                )
            return _TradeFeeAccounting(
                asset, quantity, None, False, allocation,
            )
        allocation = "review_required"
        if str(event.quote_asset or "").upper() == "EUR":
            allocation = "acquisition_cost" if event.quantity > 0 else "disposal_cost"
        capture_value = (
            (capture == "acquisition" and allocation == "acquisition_cost")
            or (capture == "disposal" and allocation == "disposal_cost")
            or (capture == "consumption" and asset != "EUR")
        )
        if capture == "consumption" and asset == "EUR" and allocation == "review_required":
            self._record_valuation(event, "fee", asset, quantity, None, "quantity_only", allocation=allocation)
        return _TradeFeeAccounting(
            asset, quantity, self._valued_asset(
                asset, quantity, event.event_time, event=event if capture_value else None,
                role="fee", allocation=allocation,
            ),
            asset != "EUR", allocation,
        )

    def _record_receipt_conflict(self, event: CanonicalEvent) -> tuple[str, Decimal]:
        self._record_valuation(
            event, "fee", event.fee_asset.upper(), abs(event.fee_quantity), None,
            "quantity_only", allocation="review_required",
        )
        if event.quantity < 0:
            return event.asset, abs(event.quantity)
        return (event.quote_asset or event.asset).upper(), abs(event.quote_quantity or Decimal("0"))

    def _trade_acquisition_cost(self, event: CanonicalEvent, value_eur: Decimal | None) -> Decimal | None:
        fee = self.trade_fee_accounting(event, capture="acquisition")
        if value_eur is None:
            return None
        if fee is not None and fee.allocation == "acquisition_cost" and fee.value_eur is not None:
            return value_eur + fee.value_eur
        return value_eur

    def _consume_trade_fee(
        self, event: CanonicalEvent, lots_by_asset: defaultdict[str, deque[TaxLot]],
    ) -> tuple[list[TaxLine], list[TaxUnmatchedDisposal]]:
        fee = self.trade_fee_accounting(event, capture="consumption")
        if fee is None or not fee.separate_disposal:
            return [], []
        # None is retained in fee accounting for the gate; Decimal rows are provisional.
        proceeds = fee.value_eur if fee.value_eur is not None else Decimal("0")
        fee_event = event.model_copy(update={
            "event_type": "fee", "asset": fee.asset, "quantity": -fee.quantity,
            "quote_asset": "EUR", "quote_quantity": fee.value_eur,
            "fee_asset": None, "fee_quantity": None,
        })
        return self._consume_fifo_asset(
            asset=fee.asset, quantity=fee.quantity, disposed_at=event.event_time,
            proceeds_total=proceeds, event=fee_event, lots=lots_by_asset[fee.asset],
        )

    def _lot_from_values(
        self,
        asset: str,
        acquired_at: datetime,
        quantity: Decimal,
        cost_basis_eur_total: Decimal | None,
        source_event_id: str,
    ) -> TaxLot:
        return TaxLot(
            lot_id=str(uuid4()),
            asset=asset,
            acquired_at=acquired_at,
            quantity_total=quantity,
            quantity_remaining=quantity,
            cost_basis_eur_total=cost_basis_eur_total,
            source_event_id=source_event_id,
        )

    def _lot_event_context(self) -> dict[str, dict[str, str | None]]:
        with self.store.connect() as con:
            rows = con.execute(
                """
                select event_id, source, account
                from canonical_events
                """
            ).fetchall()
        return {
            row[0]: {"source": row[1], "account": row[2]}
            for row in rows
        }

    @staticmethod
    def _normalize_datetime(value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    @classmethod
    def _database_datetime(cls, value: datetime) -> datetime:
        return cls._normalize_datetime(value).replace(tzinfo=None)

    @staticmethod
    def _remaining_cost_basis(lot: TaxLot, quantity: Decimal | None = None) -> Decimal | None:
        if lot.cost_basis_eur_total is None:
            return None
        if lot.quantity_total == 0:
            return Decimal("0")
        basis_quantity = quantity if quantity is not None else lot.quantity_remaining
        return lot.cost_basis_eur_total * (basis_quantity / lot.quantity_total)

    def _current_portfolio_quantities(self) -> dict[str, Decimal]:
        from steuerreport_v2.domain.portfolio import PortfolioService

        try:
            snapshot = PortfolioService(self.store).snapshot()
        except Exception:
            return {}
        quantities: dict[str, Decimal] = defaultdict(Decimal)
        for position in snapshot.positions:
            if position.quantity > 0:
                quantities[position.asset.upper()] += position.quantity
        return dict(quantities)

    @staticmethod
    def _tax_free_at(acquired_at: datetime) -> datetime:
        return private_disposal_tax_free_at(acquired_at)

    @staticmethod
    def _holding_bucket(days_until: int) -> str:
        if days_until <= 0:
            return "tax_free_now"
        if days_until <= 7:
            return "next_7_days"
        if days_until <= 30:
            return "next_30_days"
        if days_until <= 213:
            return "next_7_months"
        if days_until <= 365:
            return "next_year"
        return "later"

    @staticmethod
    def _holding_bucket_label(bucket: str) -> str:
        labels = {
            "tax_free_now": "Jetzt steuerfrei",
            "next_7_days": "Naechste 7 Tage",
            "next_30_days": "Naechste 30 Tage",
            "next_7_months": "Naechste 7 Monate",
            "next_year": "Naechstes Jahr",
            "later": "Spaeter",
        }
        return labels.get(bucket, bucket)

    def _holding_buckets(self, lots: list[TaxHoldingPeriodLot]) -> list[TaxHoldingPeriodBucket]:
        result = []
        for bucket in ["tax_free_now", "next_7_days", "next_30_days", "next_7_months", "next_year", "later"]:
            bucket_lots = [lot for lot in lots if lot.bucket == bucket]
            if not bucket_lots:
                continue
            result.append(
                TaxHoldingPeriodBucket(
                    bucket=bucket,
                    label=self._holding_bucket_label(bucket),
                    lots_count=len(bucket_lots),
                    value_eur=sum((lot.current_value_eur for lot in bucket_lots), Decimal("0")),
                    assets=sorted({lot.asset for lot in bucket_lots}),
                )
            )
        return result

    def _is_tax_relevant_event(self, event: CanonicalEvent) -> bool:
        if event.event_type in LOT_ACQUISITION_EVENT_TYPES:
            return True
        return (
            event.quantity > 0
            and event.quote_asset is not None
            and event.quote_quantity is not None
        )

    @staticmethod
    def _is_binance_locked_redemption_loss(event: CanonicalEvent) -> bool:
        return (
            event.source.strip().lower() == "binance_simple_earn_api"
            and event.event_type == "fee"
            and event.quantity < 0
            and str(event.source_ref or "").startswith(
                "locked_redemption_loss:"
            )
        )

    def _reserve_escrow_lots(
        self,
        event: CanonicalEvent,
        quantity: Decimal,
        available: deque[TaxLot],
        all_lots: list[TaxLot],
        funding_lot_ids: set[str] | None,
    ) -> tuple[list[TaxLot], TaxUnmatchedDisposal | None]:
        reserved: list[TaxLot] = []
        passed_lots: list[TaxLot] = []
        remaining = quantity
        while available and remaining > 0:
            lot = available.popleft()
            if funding_lot_ids is not None and (lot.origin_lot_id or lot.lot_id) not in funding_lot_ids:
                passed_lots.append(lot)
                continue
            if lot.quantity_remaining <= remaining:
                if lot.quantity_remaining > 0:
                    reserved.append(lot)
                    remaining -= lot.quantity_remaining
                continue

            basis = self._remaining_cost_basis(lot, remaining)
            fragment = lot.model_copy(update={
                "lot_id": str(uuid4()),
                "origin_lot_id": lot.origin_lot_id or lot.lot_id,
                "quantity_total": remaining,
                "quantity_remaining": remaining,
                "cost_basis_eur_total": basis,
            })
            lot.quantity_total -= remaining
            lot.quantity_remaining -= remaining
            if basis is not None:
                lot.cost_basis_eur_total -= basis
            available.appendleft(lot)
            reserved.append(fragment)
            all_lots.append(fragment)
            remaining = Decimal("0")
        available.extendleft(reversed(passed_lots))

        if remaining == 0:
            return reserved, None
        matched = quantity - remaining
        return reserved, TaxUnmatchedDisposal(
            unmatched_id=str(uuid4()),
            source_event_id=event.event_id,
            source=event.source,
            raw_object_id=event.raw_object_id,
            source_ref=event.source_ref,
            event_time=event.event_time,
            event_type=event.event_type,
            account=event.account,
            asset=event.asset,
            quantity=quantity,
            matched_quantity=matched,
            missing_quantity=remaining,
            available_before=matched,
            proceeds_total_eur=Decimal("0"),
        )

    def _restore_escrow_lots(
        self,
        active: deque[TaxLot],
        reserved: list[TaxLot],
        all_lots: list[TaxLot],
    ) -> deque[TaxLot]:
        creation_order = {lot.lot_id: index for index, lot in enumerate(all_lots)}

        def priority(lot: TaxLot) -> tuple[datetime, int, int]:
            index = creation_order[lot.lot_id]
            return (
                self._normalize_datetime(lot.acquired_at),
                creation_order.get(lot.origin_lot_id or lot.lot_id, index),
                index,
            )

        return deque(sorted((*active, *reserved), key=priority))

    def _consume_fifo_without_tax_line(
        self,
        *,
        event: CanonicalEvent,
        lots: deque[TaxLot],
        reward_event_ids: frozenset[str],
    ) -> list[TaxUnmatchedDisposal]:
        quantity = abs(event.quantity)
        quantity_remaining = quantity
        eligible_lots = [
            lot for lot in lots if lot.source_event_id in reward_event_ids
        ]
        available_before = sum(
            (lot.quantity_remaining for lot in eligible_lots), Decimal("0")
        )
        for lot in eligible_lots:
            if quantity_remaining <= 0:
                break
            used_quantity = min(quantity_remaining, lot.quantity_remaining)
            lot.quantity_remaining -= used_quantity
            quantity_remaining -= used_quantity
            if lot.quantity_remaining == 0:
                lots.remove(lot)
        if quantity_remaining == 0:
            return []
        return [
            TaxUnmatchedDisposal(
                unmatched_id=str(uuid4()),
                source_event_id=event.event_id,
                source=event.source,
                source_ref=event.source_ref,
                raw_object_id=event.raw_object_id,
                event_time=event.event_time,
                event_type=event.event_type,
                account=event.account,
                asset=event.asset,
                quantity=quantity,
                matched_quantity=quantity - quantity_remaining,
                missing_quantity=quantity_remaining,
                available_before=available_before,
                proceeds_total_eur=Decimal("0"),
            )
        ]

    def _consume_fifo_asset(
        self,
        asset: str,
        quantity: Decimal,
        disposed_at: datetime,
        proceeds_total: Decimal | None,
        event: CanonicalEvent,
        lots: deque[TaxLot],
    ) -> tuple[list[TaxLine], list[TaxUnmatchedDisposal]]:
        quantity_to_sell = quantity
        available_before = self._available_quantity(lots)
        created: list[TaxLine] = []
        unmatched: list[TaxUnmatchedDisposal] = []

        while quantity_to_sell > 0:
            if not lots:
                if (event.event_type != "fee" and proceeds_total is not None
                        and self._is_ignored_dust_disposal(asset, quantity_to_sell, proceeds_total)):
                    break
                matched_quantity = quantity - quantity_to_sell
                unmatched.append(
                    TaxUnmatchedDisposal(
                        unmatched_id=str(uuid4()),
                        source_event_id=event.event_id,
                        source=event.source,
                        source_ref=event.source_ref,
                        raw_object_id=event.raw_object_id,
                        event_time=disposed_at,
                        event_type=event.event_type,
                        account=event.account,
                        asset=asset,
                        quantity=quantity,
                        matched_quantity=matched_quantity,
                        missing_quantity=quantity_to_sell,
                        available_before=available_before,
                        proceeds_total_eur=proceeds_total,
                        reason=pending_fifo_reason(event, None, proceeds_total) if proceeds_total is None else None,
                    )
                )
                break

            lot = lots[0]
            used_quantity = min(quantity_to_sell, lot.quantity_remaining)
            lot_ratio = used_quantity / lot.quantity_total
            proceeds = proceeds_total * (used_quantity / quantity) if proceeds_total is not None else None
            lot.quantity_remaining -= used_quantity
            quantity_to_sell -= used_quantity
            if lot.quantity_remaining == 0:
                lots.popleft()
            reason = pending_fifo_reason(event, lot.cost_basis_eur_total, proceeds)
            if reason:
                # Die FIFO-Menge ist verbraucht. Ohne beide Beträge entsteht
                # keine Gewinnzeile und das nächste Los bleibt in Reihenfolge.
                unmatched.append(TaxUnmatchedDisposal(
                    unmatched_id=str(uuid4()), source_event_id=event.event_id,
                    source=event.source, source_ref=event.source_ref, raw_object_id=event.raw_object_id,
                    event_time=disposed_at, event_type=event.event_type, account=event.account,
                    asset=asset, quantity=used_quantity, matched_quantity=used_quantity,
                    missing_quantity=Decimal("0"), available_before=available_before,
                    proceeds_total_eur=proceeds, reason=reason, lot_id=lot.lot_id,
                    acquisition_source_event_id=lot.source_event_id,
                ))
                continue
            acquisition_cost = lot.cost_basis_eur_total * lot_ratio
            holding_days = (disposed_at.date() - lot.acquired_at.date()).days

            created.append(
                TaxLine(
                    tax_line_id=str(uuid4()),
                    asset=asset,
                    acquired_at=lot.acquired_at,
                    disposed_at=disposed_at,
                    quantity=used_quantity,
                    acquisition_cost_eur=acquisition_cost,
                    disposal_proceeds_eur=proceeds,
                    gain_loss_eur=proceeds - acquisition_cost,
                    holding_days=holding_days,
                    source_event_id=event.event_id,
                    lot_id=lot.lot_id,
                )
            )

        return created, unmatched

    def _is_ignored_dust_disposal(
        self,
        asset: str,
        missing_quantity: Decimal,
        proceeds_total: Decimal,
    ) -> bool:
        return (
            asset.upper() == "SOL"
            and missing_quantity <= Decimal("0.00001")
            and abs(proceeds_total) <= Decimal("0.01")
        )

    def _is_taxable_quote_disposal(self, event: CanonicalEvent) -> bool:
        if event.quote_asset is None or event.quote_quantity is None:
            return False
        return (
            event.quote_asset not in FIAT_TAX_EXCLUDED_ASSETS
            and event.quote_quantity != 0
        )

    def _is_taxable_quote_acquisition(self, event: CanonicalEvent) -> bool:
        if event.quote_asset is None or event.quote_quantity is None:
            return False
        return (
            event.quote_asset not in FIAT_TAX_EXCLUDED_ASSETS
            and event.quote_quantity != 0
        )

    def _use_received_asset_value_for_quote_disposal(
        self,
        event: CanonicalEvent,
        *,
        received_asset_first: bool = False,
    ) -> bool:
        if event.quote_asset is None or event.quote_quantity is None:
            return False
        return (
            event.quantity > 0
            and event.quote_asset not in FIAT_TAX_EXCLUDED_ASSETS
            and (
                received_asset_first
                or event.asset.upper() in STABLE_VALUE_ANCHOR_ASSETS
            )
        )

    def _available_quantity(self, lots: deque[TaxLot]) -> Decimal:
        return sum((lot.quantity_remaining for lot in lots), Decimal("0"))

    def _eur_value(
        self, event: CanonicalEvent, *, prefer_received_asset: bool = False, record: bool = False,
    ) -> Decimal | None:
        role = (
            "acquisition" if event.event_type != "trade"
            else "swap" if event.quote_asset and event.quote_asset not in FIAT_TAX_EXCLUDED_ASSETS and event.quote_quantity
            else "trade_buy" if event.quantity > 0 else "trade_sell"
        )
        context = event if record else None
        if prefer_received_asset and event.quantity > 0:
            received_value = self._valued_asset(
                event.asset, abs(event.quantity), event.event_time, event=context,
                role=role, record_missing=False,
            )
            if received_value is not None:
                return received_value
        if event.quote_quantity is not None and event.quote_asset is not None:
            quote_value = self._valued_asset(
                event.quote_asset,
                abs(event.quote_quantity),
                event.event_time,
                event=context,
                role=role,
                booked_eur=event.quote_asset == "EUR",
            )
            return quote_value
        value = self._valued_asset(
            event.asset, abs(event.quantity), event.event_time, event=context, role=role,
        )
        if value is None:
            return Decimal("0")
        return value

    def _disposal_value_eur(self, event: CanonicalEvent) -> Decimal | None:
        return self._net_disposal_value_eur(event, self._eur_value(event, record=True))

    def _net_disposal_value_eur(self, event: CanonicalEvent, value: Decimal | None) -> Decimal | None:
        fee = self.trade_fee_accounting(event, capture="disposal")
        if value is None:
            if fee and fee.asset == (event.quote_asset or "").upper():
                self._record_valuation(event, "fee", fee.asset, fee.quantity, None, "missing_price",
                                       allocation="net_quote_deduction")
            return None
        if fee is not None and fee.allocation == "disposal_cost":
            return value - fee.value_eur if fee.value_eur is not None else value
        if (
            event.event_type == "trade"
            and event.quantity < 0
            and event.quote_asset
            and event.fee_asset
            and event.fee_quantity
            and event.quote_asset.upper() == event.fee_asset.upper()
        ):
            fee_value = self._valued_asset(
                event.fee_asset,
                abs(event.fee_quantity),
                event.event_time,
                event=event,
                role="fee",
                allocation="net_quote_deduction",
            )
            if fee_value is not None:
                return max(value - fee_value, Decimal("0"))
        return value

    @staticmethod
    def _net_acquired_quantity(
        *,
        event: CanonicalEvent,
        acquired_asset: str,
        gross_quantity: Decimal,
    ) -> Decimal:
        if (
            gross_quantity > 0
            and event.fee_asset
            and event.fee_quantity
            and event.fee_asset.upper() == acquired_asset.upper()
        ):
            net = gross_quantity - abs(event.fee_quantity)
            if net <= 0:
                # Der normale FIFO-Lauf erfasst diesen Beleg vor der Losbildung.
                raise ValueError("FIFO: Gebühr erreicht oder übersteigt den Bruttozugang.")
            return net
        return gross_quantity

    def _asset_value_eur(self, asset: str, quantity: Decimal, at: datetime) -> Decimal | None:
        return self._valued_asset(asset, quantity, at)

    def bind_receipt_prices(self, events: list[CanonicalEvent]):
        from steuerreport_v2.domain.price_evidence import price_point_fingerprint
        from steuerreport_v2.importers.cryptocom import active_routes

        routes = active_routes(self.store, events)
        self.receipt_prices = {}
        for route in routes:
            for event, observation in route.observations():
                point, origin = observation.snapshot()
                self.receipt_prices[event.event_id, point.asset] = point
                if self.valuation_recorder is not None:
                    self.valuation_recorder.origins[point.price_id] = (
                        price_point_fingerprint(point), origin.model_dump_json(),
                    )
        return routes

    def receipt_transfer_fee(self, event: CanonicalEvent) -> tuple[CanonicalEvent, Decimal]:
        point = self.receipt_prices.get((event.event_id, event.asset))
        fee = event.fee_quantity
        if not point or not fee or fee <= 0 or event.fee_asset != event.asset:
            raise ValueError("Crypto.com: Transfergebühr oder Kursnachweis fehlt.")
        value = fee * point.price_eur
        self._record_valuation(event, "fee", event.asset, fee, value, "historical_price",
                               allocation="transfer_service", unit_price=point.price_eur, point=point)
        return event.model_copy(update={"event_type": "fee", "quantity": -fee,
                                         "fee_asset": None, "fee_quantity": None}), value

    def _swap_market_price(self, event: CanonicalEvent, asset: str) -> PricePoint | None:
        if point := self.receipt_prices.get((event.event_id, asset)):
            return point
        return self.price_lookup.at_or_before(
            asset, event.event_time, allow_derived=event.source.strip().lower() != "solana_rpc",
        )

    def _fifo_swap_values(self, event: CanonicalEvent, split: bool) -> _SwapTaxValues | None:
        # Auch eine Vergleichsvorschau darf bei fehlendem Kurs keinen Erlös
        # oder keine Anschaffungskosten aus einem Nullersatz herleiten.
        if split or (is_ordinary_crypto_swap(event) and (
            self._swap_market_price(event, event.asset) is None
            or self._swap_market_price(event, event.quote_asset) is None
        )):
            return self._swap_tax_values(event)
        return None

    def _swap_tax_values(self, event: CanonicalEvent) -> _SwapTaxValues | None:
        if not is_ordinary_crypto_swap(event) or event.quote_asset is None or event.quote_quantity is None:
            return None
        base = (event.asset, abs(event.quantity))
        quote = (event.quote_asset, abs(event.quote_quantity))
        given, received = (quote, base) if event.quantity > 0 else (base, quote)
        given_price = self._swap_market_price(event, given[0])
        received_price = self._swap_market_price(event, received[0])
        use_fallback = received_price is None and given_price is not None
        proceeds = self._record_swap_value(
            event, "disposal_proceeds", "given_fallback" if use_fallback else "received",
            given if use_fallback else received, given, given_price if use_fallback else received_price,
        )
        acquisition = self._record_swap_value(event, "acquisition_cost", "given", given, received, given_price)
        return _SwapTaxValues(*given, *received, proceeds, acquisition)

    def _record_swap_value(
        self, event: CanonicalEvent, effect: Literal["disposal_proceeds", "acquisition_cost"],
        basis: Literal["received", "given", "given_fallback"], market_leg: tuple[str, Decimal],
        transaction_leg: tuple[str, Decimal], point: PricePoint | None,
    ) -> Decimal | None:
        market_asset, market_quantity = market_leg
        transaction_asset, transaction_quantity = transaction_leg
        value = market_quantity * point.price_eur if point is not None else None
        if self.valuation_recorder is not None:
            self.valuation_recorder.add(TaxValuationEntry(
                role="swap", asset=market_asset, quantity=market_quantity, amount_eur=value,
                unit_price_eur=point.price_eur if point is not None else None,
                method="historical_price" if point is not None else "missing_price",
                valuation_at=self._normalize_datetime(event.event_time), source_event_id=event.event_id,
                transaction_asset=transaction_asset, transaction_quantity=transaction_quantity,
                transaction_unit_price_eur=unit_value(value, transaction_quantity),
                swap_effect=effect, swap_price_basis=basis, swap_valuation_method=BMF_SPLIT_SWAP_VALUATION_METHOD,
                **(self.valuation_recorder.price_fields(point) if point is not None else {}),
            ))
        return value

    def _valued_asset(
        self,
        asset: str,
        quantity: Decimal,
        at: datetime,
        *,
        event: CanonicalEvent | None = None,
        role: str = "acquisition",
        allocation: str | None = None,
        booked_eur: bool = False,
        record_missing: bool = True,
        linked_event_id: str | None = None,
    ) -> Decimal | None:
        point = None
        if asset == "EUR":
            value, unit = quantity, Decimal("1")
            method = "booked_eur" if booked_eur else "eur_identity"
        else:
            point = self.price_lookup.at_or_before(asset, at)
            unit = point.price_eur if point is not None else None
            value = quantity * unit if unit is not None else None
            method = "historical_price" if point is not None else "missing_price"
        if event is not None and (value is not None or record_missing):
            self._record_valuation(
                event, role, asset, quantity, value, method, at=at, unit_price=unit,
                allocation=allocation, linked_event_id=linked_event_id, point=point,
            )
        return value

    def _record_valuation(
        self, event: CanonicalEvent, role: str, asset: str, quantity: Decimal,
        amount: Decimal | None, method: str, *, at: datetime | None = None,
        unit_price: Decimal | None = None, allocation: str | None = None,
        linked_event_id: str | None = None, point=None, reference_amount: Decimal | None = None,
    ) -> None:
        if self.valuation_recorder is None:
            return
        transaction_quantity = abs(event.quantity) if role in ("trade_buy", "trade_sell", "swap") else None
        self.valuation_recorder.add(TaxValuationEntry(
            role=role, asset=asset, quantity=quantity, amount_eur=amount, unit_price_eur=unit_price,
            reference_amount_eur=reference_amount, method=method, valuation_at=self._normalize_datetime(at or event.event_time),
            source_event_id=event.event_id, linked_event_id=linked_event_id, allocation=allocation,
            transaction_asset=event.asset if transaction_quantity is not None else None,
            transaction_quantity=transaction_quantity,
            transaction_unit_price_eur=unit_value(amount, transaction_quantity) if transaction_quantity else None,
            **(self.valuation_recorder.price_fields(point) if point is not None else {}),
        ))

    def _replace_tax_tables(
        self,
        lots: list[TaxLot],
        tax_lines: list[TaxLine],
        unmatched_disposals: list[TaxUnmatchedDisposal],
        *,
        fifo_method: str = GLOBAL_ASSET_FIFO_SCOPE,
        input_fingerprint_digest: str | None = None,
        fee_binding: str | None = None,
        swap_valuation_method: str | None = None,
        helium_binding: str | None = None,
        helium_funding_complete: bool = True,
        moonpay_input: tuple[str | None, bool] = (None, True),
    ) -> None:
        created_at = datetime.now(timezone.utc)
        run_id = str(uuid4())
        evidence_rows = (
            self.valuation_recorder.rows(run_id, self._database_datetime(created_at))
            if self.valuation_recorder is not None else []
        )
        with self.store.connect() as con:
            con.execute("begin transaction")
            DuckDbStore.prepare_fifo_outputs(con)
            con.execute("delete from tax_lots")
            con.execute("delete from tax_lines")
            con.execute("delete from tax_run_summaries")
            con.execute("delete from tax_unmatched_disposals")
            con.execute("delete from tax_event_valuation_evidence")
            if evidence_rows:
                evidence_frame = pd.DataFrame(evidence_rows, columns=["run_id", "event_id", "recorded_at", "entries_json"])
                con.register("tax_valuation_to_insert", evidence_frame)
                con.execute("insert into tax_event_valuation_evidence select run_id, event_id, recorded_at, entries_json from tax_valuation_to_insert")
                con.unregister("tax_valuation_to_insert")
            if lots:
                lot_frame = pd.DataFrame(
                    [
                        (
                            lot.lot_id,
                            lot.asset,
                            lot.acquired_at,
                            str(lot.quantity_total),
                            str(lot.quantity_remaining),
                            str(lot.cost_basis_eur_total) if lot.cost_basis_eur_total is not None else None,
                            lot.source_event_id,
                            lot.pool_id,
                            lot.origin_lot_id,
                            lot.fifo_method,
                            created_at,
                        )
                        for lot in lots
                    ],
                    columns=[
                        "lot_id",
                        "asset",
                        "acquired_at",
                        "quantity_total",
                        "quantity_remaining",
                        "cost_basis_eur_total",
                        "source_event_id",
                        "pool_id",
                        "origin_lot_id",
                        "fifo_method",
                        "created_at",
                    ],
                )
                con.register("tax_lots_to_insert", lot_frame)
                con.execute(
                    """
                    insert into tax_lots (
                        lot_id, asset, acquired_at, quantity_total,
                        quantity_remaining, cost_basis_eur_total,
                        source_event_id, pool_id, origin_lot_id,
                        fifo_method, created_at
                    )
                    select
                        lot_id, asset, acquired_at,
                        cast(quantity_total as decimal(38, 18)),
                        cast(quantity_remaining as decimal(38, 18)),
                        cast(cost_basis_eur_total as decimal(38, 18)),
                        source_event_id, pool_id, origin_lot_id,
                        fifo_method, created_at
                    from tax_lots_to_insert
                    """
                )
                con.unregister("tax_lots_to_insert")
            con.execute(
                """
                insert into tax_run_summaries (
                    run_id, tax_lines_count, unmatched_disposals, created_at,
                    fifo_method, input_fingerprint_digest, swap_valuation_method
                )
                values (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    run_id,
                    len(tax_lines),
                    len(unmatched_disposals),
                    created_at,
                    fifo_method,
                    input_fingerprint_digest,
                    swap_valuation_method,
                ],
            )
            if tax_lines:
                line_frame = pd.DataFrame(
                    [
                        (
                            line.tax_line_id,
                            line.asset,
                            line.disposed_at,
                            str(line.quantity),
                            str(line.acquisition_cost_eur),
                            str(line.disposal_proceeds_eur),
                            str(line.gain_loss_eur),
                            line.holding_days,
                            line.source_event_id,
                            line.lot_id,
                            line.pool_id,
                            line.acquired_at,
                            line.acquisition_source_event_id,
                            line.origin_lot_id,
                            line.fifo_method,
                            created_at,
                        )
                        for line in tax_lines
                    ],
                    columns=[
                        "tax_line_id",
                        "asset",
                        "disposed_at",
                        "quantity",
                        "acquisition_cost_eur",
                        "disposal_proceeds_eur",
                        "gain_loss_eur",
                        "holding_days",
                        "source_event_id",
                        "lot_id",
                        "pool_id",
                        "acquired_at",
                        "acquisition_source_event_id",
                        "origin_lot_id",
                        "fifo_method",
                        "created_at",
                    ],
                )
                con.register("tax_lines_to_insert", line_frame)
                con.execute(
                    """
                    insert into tax_lines (
                        tax_line_id, asset, disposed_at, quantity,
                        acquisition_cost_eur, disposal_proceeds_eur,
                        gain_loss_eur, holding_days, source_event_id,
                        lot_id, pool_id, acquired_at,
                        acquisition_source_event_id, origin_lot_id,
                        fifo_method, created_at
                    )
                    select
                        tax_line_id, asset, disposed_at,
                        cast(quantity as decimal(38, 18)),
                        cast(acquisition_cost_eur as decimal(38, 18)),
                        cast(disposal_proceeds_eur as decimal(38, 18)),
                        cast(gain_loss_eur as decimal(38, 18)),
                        holding_days, source_event_id, lot_id, pool_id,
                        acquired_at, acquisition_source_event_id, origin_lot_id,
                        fifo_method, created_at
                    from tax_lines_to_insert
                    """
                )
                con.unregister("tax_lines_to_insert")
            if unmatched_disposals:
                unmatched_frame = pd.DataFrame(
                    [
                        (
                            item.unmatched_id,
                            item.source_event_id,
                            item.source,
                            item.source_ref,
                            item.raw_object_id,
                            item.event_time,
                            item.event_type,
                            item.account,
                            item.asset,
                            str(item.quantity),
                            str(item.matched_quantity),
                            str(item.missing_quantity),
                            str(item.available_before),
                            str(item.proceeds_total_eur) if item.proceeds_total_eur is not None else None,
                            item.reason,
                            item.lot_id,
                            item.acquisition_source_event_id,
                            created_at,
                        )
                        for item in unmatched_disposals
                    ],
                    columns=[
                        "unmatched_id",
                        "source_event_id",
                        "source",
                        "source_ref",
                        "raw_object_id",
                        "event_time",
                        "event_type",
                        "account",
                        "asset",
                        "quantity",
                        "matched_quantity",
                        "missing_quantity",
                        "available_before",
                        "proceeds_total_eur",
                        "reason",
                        "lot_id",
                        "acquisition_source_event_id",
                        "created_at",
                    ],
                )
                con.register("tax_unmatched_to_insert", unmatched_frame)
                con.execute(
                    """
                    insert into tax_unmatched_disposals (
                        unmatched_id, source_event_id, source, source_ref,
                        raw_object_id, event_time, event_type, account, asset,
                        quantity, matched_quantity, missing_quantity,
                        available_before, proceeds_total_eur, reason, lot_id, acquisition_source_event_id, created_at
                    )
                    select
                        unmatched_id, source_event_id, source, source_ref,
                        raw_object_id, event_time, event_type, account, asset,
                        cast(quantity as decimal(38, 18)),
                        cast(matched_quantity as decimal(38, 18)),
                        cast(missing_quantity as decimal(38, 18)),
                        cast(available_before as decimal(38, 18)),
                        cast(proceeds_total_eur as decimal(38, 18)),
                        reason, lot_id, acquisition_source_event_id,
                        created_at
                    from tax_unmatched_to_insert
                    """
                )
                con.unregister("tax_unmatched_to_insert")
            counts = con.execute(
                """
                select
                    (select count(*) from tax_lots),
                    (select count(*) from tax_lines),
                    (select count(*) from tax_unmatched_disposals),
                    (select count(*) from tax_run_summaries),
                    (
                        select count(*)
                        from tax_lines line
                        left join tax_lots lot on lot.lot_id = line.lot_id
                        where lot.lot_id is null
                    ),
                    (select count(*) from tax_lots where coalesce(fifo_method, '') <> ?),
                    (select count(*) from tax_lines where coalesce(fifo_method, '') <> ?)
                """,
                [fifo_method, fifo_method],
            ).fetchone()
            expected = (
                len(lots),
                len(tax_lines),
                len(unmatched_disposals),
                1,
                0,
                0,
                0,
            )
            if tuple(int(value) for value in counts) != expected:
                raise ValueError(
                    "Atomarer Tax-Tabellentausch hat die internen "
                    f"Integritaetschecks nicht bestanden: {counts} != {expected}."
                )
            if fee_binding is None:
                con.execute("delete from admin_settings where key='tax.fee_accounting_binding'")
            else:
                con.execute("insert into admin_settings (key,value_json,updated_at) values (?,?,?) "
                    "on conflict(key) do update set value_json=excluded.value_json,updated_at=excluded.updated_at",
                    ["tax.fee_accounting_binding", json.dumps(fee_binding), created_at])
            if helium_fifo_input_binding() != helium_binding:
                raise ValueError("Helium-FIFO: Belege wurden waehrend der Berechnung geaendert.")
            has_helium_marker = con.execute(
                "select 1 from admin_settings where key = ?", [HELIUM_FIFO_RUN_BINDING_KEY],
            ).fetchone()
            if helium_binding is not None or has_helium_marker:
                marker: dict[str, str | bool | None] = {
                    "input_binding_sha256": helium_binding, "run_id": run_id,
                }
                if not helium_funding_complete:
                    marker["funding_complete"] = False
                con.execute(
                    "insert into admin_settings (key,value_json,updated_at) values (?,?,?) "
                    "on conflict(key) do update set value_json=excluded.value_json,updated_at=excluded.updated_at",
                    [HELIUM_FIFO_RUN_BINDING_KEY, json.dumps(marker), created_at],
                )
            if MoonpayReceiptService(self.store).fifo_input_state() != moonpay_input:
                raise ValueError("MoonPay-Originalbelege wurden während der Berechnung geändert.")
            has_moonpay_marker = con.execute(
                "select 1 from admin_settings where key = ?", [MOONPAY_FIFO_RUN_BINDING_KEY],
            ).fetchone()
            if moonpay_input[0] is not None or has_moonpay_marker:
                con.execute(
                    "insert into admin_settings (key,value_json,updated_at) values (?,?,?) "
                    "on conflict(key) do update set value_json=excluded.value_json,updated_at=excluded.updated_at",
                    [MOONPAY_FIFO_RUN_BINDING_KEY,
                     json.dumps({"input_binding_sha256": moonpay_input[0], "run_id": run_id}), created_at],
                )
            con.execute("commit")
