"""Nachgewiesene Transfers sind kein Kauf. Nur die beiden Gebühren verbrauchen eigene Lose."""

from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING

from steuerreport_v2.contracts.events import CanonicalEvent
from steuerreport_v2.contracts.tax import TaxLot
from steuerreport_v2.importers.cryptocom import ActiveRoute
from steuerreport_v2.importers.cryptocom_evidence import require

if TYPE_CHECKING:
    from steuerreport_v2.domain.tax import TaxService


class ReceiptFifo:
    """Reserviert den Nettoeingang bis zum Tausch und den BTC-Kauf bis zur Gutschrift."""

    def __init__(self, routes: list[ActiveRoute], events: list[CanonicalEvent]):
        self.by_event = {e.event_id: r for r in routes for e in (
            r.funding, r.deposit, r.trade, r.withdrawal, r.credit,
        )}
        self.trade_ids = {route.trade.event_id for route in routes}
        self.disposals = {e.event_id for r in routes for e in (r.funding, r.trade, r.withdrawal)}
        self.funding_sources = {
            event.event_id for event in events
            if event.source == "pionex" and event.account == "pionex"
        }
        self.pending: dict[str, deque[TaxLot]] = {}

    def process(self, tax: TaxService, event: CanonicalEvent, pools, all_lots, lines) -> bool:
        route = self.by_event.pop(event.event_id, None)
        if route is None:
            return False
        key = route.trade.event_id
        asset = event.asset
        if event == route.funding:
            # Zuerst wird der übertragene Teil ausgesondert. Die Auszahlungskosten
            # gehen danach am Quellkonto ab, wie im separaten Wallet-Lauf.
            eligible = {lot.lot_id for lot in all_lots if lot.source_event_id in self.funding_sources}
            moved, gap = tax._reserve_escrow_lots(event, route.deposit.quantity, pools[asset], all_lots, eligible)
            require(gap is None, "Die Pionex-Anschaffungshistorie reicht für den Transfer nicht aus.")
            self.pending[key] = deque(moved)
            charges = deque(lot for lot in pools[asset] if lot.source_event_id in self.funding_sources)
            self._charge(tax, event, charges, lines)
            pools[asset] = deque(lot for lot in pools[asset] if lot.quantity_remaining)
        elif event == route.trade:
            values = tax._swap_tax_values(event)
            require(values and values.disposal_proceeds_eur and values.acquisition_cost_eur,
                    "Beide Tauschkurse werden benötigt.")
            carried = self.pending.pop(key)
            disposed, gap = tax._consume_fifo_asset(
                asset=values.given_asset, quantity=values.given_quantity, disposed_at=event.event_time,
                proceeds_total=values.disposal_proceeds_eur, event=event, lots=carried,
            )
            require(not gap, "Übertragene Lose reichen für den Tausch nicht aus.")
            lines.extend(disposed)
            for lot in carried:
                lot.pool_id = f"{event.source}:{event.account}"
            pools[values.given_asset] = tax._restore_escrow_lots(
                pools[values.given_asset], list(carried), all_lots,
            )
            acquired = tax._lot_from_values(asset=asset, acquired_at=event.event_time,
                quantity=values.received_quantity, cost_basis_eur_total=values.acquisition_cost_eur,
                source_event_id=key)
            all_lots.append(acquired)
            self.pending[key] = deque([acquired])
        elif event == route.withdrawal:
            self._charge(tax, event, self.pending[key], lines)
        elif event == route.credit:
            carried = list(self.pending.pop(key))
            require(len(carried) == 1 and carried[0].quantity_remaining == event.quantity,
                    "BTC-Restlos und Binance-Gutschrift weichen ab.")
            pools[asset] = tax._restore_escrow_lots(pools[asset], carried, all_lots)
        return True

    @staticmethod
    def _charge(tax, source, lots, lines):
        fee, value = tax.receipt_transfer_fee(source)
        created, gap = tax._consume_fifo_asset(
            asset=fee.asset, quantity=-fee.quantity, disposed_at=fee.event_time,
            proceeds_total=value, event=fee, lots=lots,
        )
        require(not gap, "Herkunft der Gebühr unvollständig.")
        lines.extend(created)

    def finish(self, lines, all_lots):
        require(not self.by_event and not self.pending, "Belegzuordnung kollidiert mit einer anderen Regel.")
        lots = {lot.lot_id: lot for lot in all_lots}
        for line in lines:
            lot = lots.get(line.lot_id)
            if lot and (line.source_event_id in self.disposals or lot.source_event_id in self.trade_ids):
                line.acquisition_source_event_id = lot.source_event_id
                line.origin_lot_id = lot.origin_lot_id
