from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.review import ReviewDecisionCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain import bitget_spot_fifo_scope
from steuerreport_v2.domain.tax import TaxService


def test_approved_spot_fifo_uses_provider_order_and_reports_unproved_opening(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "test.duckdb")
    day = datetime(2025, 1, 5, tzinfo=timezone.utc)
    buy_time = day.replace(hour=1)
    sell_time = day.replace(hour=2)
    account = "archive:synthetic:spot"
    asset = "TESTCOIN"
    store.add_canonical_events([
        CanonicalEventCreate(
            source="solana_rpc", account="synthetic-other", source_ref="global-opening",
            event_time=datetime(2023, 1, 1, tzinfo=timezone.utc),
            event_type="trade", asset=asset, quantity=Decimal("20"),
            quote_asset="EUR", quote_quantity=Decimal("50"),
        ),
        CanonicalEventCreate(
            source="bitget", account=account, source_ref="spot-buy-a", event_time=buy_time,
            event_type="trade", asset=asset, quantity=Decimal("2"), quote_asset="EUR",
            quote_quantity=Decimal("10"), fee_asset=asset, fee_quantity=Decimal("0.1"),
        ),
        CanonicalEventCreate(
            source="bitget", account=account, source_ref="spot-buy-b",
            event_time=buy_time.replace(minute=1), event_type="trade", asset=asset,
            quantity=Decimal("2"), quote_asset="EUR", quote_quantity=Decimal("20"),
        ),
        CanonicalEventCreate(
            source="bitget", account=account, source_ref="spot-sell-a", event_time=sell_time,
            event_type="trade", asset=asset, quantity=Decimal("-1"), quote_asset="EUR",
            quote_quantity=Decimal("10"),
        ),
        CanonicalEventCreate(
            source="bitget", account=account, source_ref="spot-sell-b", event_time=sell_time,
            event_type="trade", asset=asset, quantity=Decimal("-2"), quote_asset="EUR",
            quote_quantity=Decimal("12"),
        ),
        CanonicalEventCreate(
            source="solana_rpc", account="synthetic-other", source_ref="global-disposal",
            event_time=sell_time.replace(hour=3), event_type="trade", asset=asset,
            quantity=Decimal("-1"), quote_asset="EUR", quote_quantity=Decimal("10"),
        ),
    ])
    events = {event.source_ref: event for event in store.list_canonical_events()}
    common = TaxService(store).rebuild_fifo()
    old_line = next(line for line in common.tax_lines if line.source_event_id == events["spot-sell-a"].event_id)
    assert old_line.holding_days > 365
    postings = [
        ("spot-buy-a", "2", "-0.1", "2.1"),
        ("spot-buy-b", "2", "0", "4.1"),
        ("spot-sell-b", "-2", "0", "2.1"),
        ("spot-sell-a", "-1", "0", "1.1"),
    ]
    entries = [
        SimpleNamespace(
            event_id=events[key].event_id, signed_quantity=Decimal(quantity),
            same_asset_fee=-Decimal(fee), net_quantity=Decimal(quantity) + Decimal(fee),
            balance_after=Decimal(balance),
        )
        for key, quantity, fee, balance in postings
    ]
    chain = SimpleNamespace(
        entries=entries, opening_quantity=Decimal("0.2"), closing_quantity=Decimal("1.1"),
        evidence_sha256="a" * 64,
    )
    monkeypatch.setattr(bitget_spot_fifo_scope, "verified_bitget_spot_fifo_chain", lambda *args: chain)
    store.add_review_decision(ReviewDecisionCreate(
        decision_type=bitget_spot_fifo_scope.BITGET_SPOT_FIFO_DECISION,
        scope=f"{bitget_spot_fifo_scope.BITGET_SPOT_FIFO_DECISION}:{account}:{asset}",
        title="Synthetische Originalbelege", rationale="Kontofolge und Salden",
        source="bitget", evidence_ref=f"sha256:{chain.evidence_sha256}",
        affected_ids=[entry.event_id for entry in entries],
        payload={"account": account, "asset": asset, "evidence_sha256": chain.evidence_sha256},
    ))

    replay = TaxService(store).rebuild_fifo()
    first = events["spot-sell-b"].event_id
    second = events["spot-sell-a"].event_id
    assert [(line.quantity, line.acquisition_source_event_id) for line in replay.tax_lines if line.source_event_id == first] == [
        (Decimal("1.8"), events["spot-buy-a"].event_id),
    ]
    assert [(line.quantity, line.acquisition_source_event_id) for line in replay.tax_lines if line.source_event_id == second] == [
        (Decimal("0.1"), events["spot-buy-a"].event_id),
        (Decimal("0.9"), events["spot-buy-b"].event_id),
    ]
    unknown, = replay.unmatched
    assert unknown.source_event_id == first
    assert unknown.missing_quantity == Decimal("0.2")
    assert unknown.matched_quantity == Decimal("1.8")
    global_line = next(line for line in replay.tax_lines if line.source_event_id == events["global-disposal"].event_id)
    assert global_line.pool_id is None and global_line.holding_days > 365
    assert sum(lot.quantity_remaining for lot in replay.lots if lot.pool_id) == chain.closing_quantity

    saved = TaxService(store).latest_summary()
    chain.evidence_sha256 = "b" * 64
    with pytest.raises(ValueError, match="Belegkette hat sich"):
        TaxService(store).rebuild_fifo()
    assert TaxService(store).latest_summary() == saved

    chain.evidence_sha256 = "a" * 64
    store.add_canonical_events([CanonicalEventCreate(
        source="solana_rpc", account="synthetic-other", source_ref="claims-spot-lot",
        event_time=sell_time.replace(hour=4), event_type="trade", asset=asset,
        quantity=Decimal("-18"), quote_asset="EUR", quote_quantity=Decimal("45"),
    )])
    with pytest.raises(ValueError, match="außerhalb der Saldenkette zugeordnet"):
        TaxService(store).rebuild_fifo()
    assert TaxService(store).latest_summary() == saved
