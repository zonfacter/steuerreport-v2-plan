from datetime import datetime, timezone
from decimal import Decimal

from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.tax_wallet_fifo import WalletFifoPreviewService


def test_transferred_older_hnt_lot_keeps_fifo_priority_after_two_wallet_moves(tmp_path):
    store = DuckDbStore(tmp_path / "tax.duckdb")

    def event(day, source, account, event_type, quantity, *, tx_id=None, euro=None):
        source_ref = (
            f"hnt-hotspotty-daily-2025-jan-jun-v1:daily:{day}:2025-01-0{day}"
            if event_type == "mining" else None
        )
        return CanonicalEventCreate(
            source=source,
            source_ref=source_ref,
            account=account,
            event_time=datetime(2025, 1, day, tzinfo=timezone.utc),
            event_type=event_type,
            asset="HNT",
            quantity=Decimal(quantity),
            tx_id=tx_id,
            quote_asset="EUR" if euro is not None else None,
            quote_quantity=Decimal(euro) if euro is not None else None,
        )

    rows = store.add_canonical_events([
        event(1, "helium", "hnt-earned:gateway-a", "mining", "1", euro="10"),
        event(2, "helium", "hnt-earned:gateway-b", "mining", "1", euro="20"),
        event(3, "helium", "hnt-earned:gateway-b", "transfer", "-1", tx_id="hntclaimb"),
        event(3, "solana_rpc", "own-wallet", "transfer", "1", tx_id="hntclaimb"),
        event(4, "helium", "hnt-earned:gateway-a", "transfer", "-1", tx_id="hntclaima"),
        event(4, "solana_rpc", "own-wallet", "transfer", "1", tx_id="hntclaima"),
        event(5, "solana_rpc", "own-wallet", "transfer", "-2", tx_id="deposit"),
        event(5, "blockpit", "bitget", "transfer", "2", tx_id="deposit"),
        event(6, "blockpit", "bitget", "trade", "-1", euro="30"),
    ])

    state = WalletFifoPreviewService(store).replay()

    assert state.unmatched == []
    assert len(state.transfer_traces) == 3
    assert all(trace.status == "ok" for trace in state.transfer_traces)
    sold, = state.tax_lines
    assert sold.source_event_id == rows[-1].event_id
    assert sold.acquisition_source_event_id == rows[0].event_id
    assert sold.acquired_at == rows[0].event_time
    assert sold.acquisition_cost_eur == Decimal("10")
    assert sold.gain_loss_eur == Decimal("20")
    remaining, = state.open_lots
    assert remaining.pool_id == "bitget:bitget"
    assert remaining.source_event_id == rows[1].event_id
    assert remaining.acquired_at == rows[1].event_time
    assert remaining.cost_basis_eur_total == Decimal("20")
