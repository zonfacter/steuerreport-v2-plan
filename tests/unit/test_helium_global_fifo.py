from datetime import datetime, timezone
from decimal import Decimal
import json

import pytest

from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain import tax
from steuerreport_v2.domain.helium_fifo import HeliumFifoPosition


def _event(ref, day, asset, quantity, countervalue=None, *, account="verified-wallet"):
    is_trade = countervalue is not None
    return CanonicalEventCreate(
        source="test_exchange" if is_trade else "solana_rpc",
        event_type="trade" if is_trade else "transfer",
        source_ref=ref,
        event_time=datetime(2024, 12, day, tzinfo=timezone.utc),
        asset=asset,
        quantity=Decimal(quantity),
        account=account,
        quote_asset="EUR" if is_trade else None,
        quote_quantity=Decimal(countervalue) if is_trade else None,
    )


def _verified_position(monkeypatch, store, asset, quantity):
    events = {event.source_ref: event for event in store.list_canonical_events()}
    position = HeliumFifoPosition(
        deposit_event_id=events["lock"].event_id,
        withdrawal_event_id=events["return"].event_id,
        asset=asset,
        quantity=Decimal(quantity),
        wallet="verified-wallet",
    )
    monkeypatch.setattr(tax, "load_helium_fifo_positions", lambda _store, _events, **_kwargs: (position,))
    monkeypatch.setattr(tax, "helium_fifo_input_binding", lambda: "a" * 64)
    return events


@pytest.mark.parametrize("asset", ["MOBILE", "IOT"])
def test_held_helium_lots_resume_original_fifo_priority(tmp_path, monkeypatch, asset):
    store = DuckDbStore(tmp_path / "tax.duckdb")
    store.add_canonical_events([
        _event("buy-a", 1, asset, "10", "10"),
        _event("buy-b", 1, asset, "10", "40"),
        _event("lock", 2, asset, "-6"),
        _event("sell-under-lock", 3, asset, "-5", "100"),
        _event("return", 4, asset, "6"),
        _event("sell-after-return", 5, asset, "-7", "140"),
    ])
    events = _verified_position(monkeypatch, store, asset, "6")
    acquisitions = [event for event in store.list_canonical_events() if event.source_ref in {"buy-a", "buy-b"}]
    first, second = acquisitions

    service = tax.TaxService(store)
    result = service.rebuild_fifo()

    assert result.unmatched_disposals == 0
    persisted_lots = {lot.lot_id: lot for lot in service.list_tax_lots()}
    while_locked = [line for line in result.tax_lines if line.source_event_id == events["sell-under-lock"].event_id]
    after_return = [line for line in result.tax_lines if line.source_event_id == events["sell-after-return"].event_id]
    assert [(persisted_lots[line.lot_id].source_event_id, line.quantity) for line in while_locked] == [
        (first.event_id, Decimal("4")), (second.event_id, Decimal("1")),
    ]
    assert [(persisted_lots[line.lot_id].source_event_id, line.quantity) for line in after_return] == [
        (first.event_id, Decimal("6")), (second.event_id, Decimal("1")),
    ]
    carried = after_return[0]
    assert carried.acquired_at == while_locked[0].acquired_at
    assert persisted_lots[carried.lot_id].origin_lot_id == while_locked[0].lot_id
    assert carried.acquisition_cost_eur == Decimal("6") * first.quote_quantity / Decimal("10")
    assert len(result.tax_lines) == 4
    assert sum(lot.quantity_total for lot in result.lots) == Decimal("20")
    assert sum(lot.quantity_remaining for lot in result.lots) == Decimal("8")
    assert sum(lot.cost_basis_eur_total for lot in result.lots) == Decimal("50")
    marker = next(setting for setting in store.list_admin_settings() if setting.key == tax.HELIUM_FIFO_RUN_BINDING_KEY)
    assert json.loads(marker.value_json) == {
        "input_binding_sha256": "a" * 64,
        "run_id": service.latest_summary().run_id,
    }


def test_short_helium_funding_never_creates_unfunded_return_lots(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "tax.duckdb")
    store.add_canonical_events([
        _event("buy", 1, "IOT", "4", "40"),
        _event("lock", 2, "IOT", "-6"),
        _event("sell-under-lock", 3, "IOT", "-1", "20"),
        _event("return", 4, "IOT", "6"),
        _event("sell-after-return", 5, "IOT", "-4", "80"),
    ])
    events = _verified_position(monkeypatch, store, "IOT", "6")

    result = tax.TaxService(store).rebuild_fifo()

    assert result.unmatched_disposals == 2
    assert {item.source_event_id: item.missing_quantity for item in result.unmatched} == {
        events["lock"].event_id: Decimal("2"),
        events["sell-under-lock"].event_id: Decimal("1"),
    }
    assert len(result.lots) == len(result.tax_lines) == 1
    line = result.tax_lines[0]
    assert line.source_event_id == events["sell-after-return"].event_id
    assert line.lot_id == result.lots[0].lot_id
    assert result.lots[0].source_event_id == events["buy"].event_id
    assert line.acquisition_cost_eur == Decimal("40")
    marker = next(setting for setting in store.list_admin_settings() if setting.key == tax.HELIUM_FIFO_RUN_BINDING_KEY)
    assert json.loads(marker.value_json)["funding_complete"] is False


def test_older_lots_from_other_wallet_stay_available_during_helium_lock(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "tax.duckdb")
    store.add_canonical_events([
        _event("old-other-lot", 1, "MOBILE", "5", "100", account="different-wallet"),
        _event("own-lot", 2, "MOBILE", "4", "40"),
        _event("lock", 3, "MOBILE", "-6"),
        _event("sell-under-lock", 4, "MOBILE", "-5", "150"),
        _event("return", 5, "MOBILE", "6"),
        _event("sell-after-return", 6, "MOBILE", "-4", "110"),
    ])
    events = _verified_position(monkeypatch, store, "MOBILE", "6")

    result = tax.TaxService(store).rebuild_fifo()

    assert [(item.source_event_id, item.missing_quantity) for item in result.unmatched] == [
        (events["lock"].event_id, Decimal("2")),
    ]
    funding = {lot.lot_id: lot.source_event_id for lot in result.lots}
    assert [(funding[line.lot_id], line.acquisition_cost_eur) for line in result.tax_lines] == [
        (events["old-other-lot"].event_id, Decimal("100")),
        (events["own-lot"].event_id, Decimal("40")),
    ]


def test_helium_proof_change_leaves_previous_tax_run_intact(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "tax.duckdb")
    service = tax.TaxService(store)
    service.rebuild_fifo()
    previous = service.latest_summary()
    changing_bindings = iter(["a" * 64, "b" * 64])
    monkeypatch.setattr(tax, "helium_fifo_input_binding", lambda: next(changing_bindings))

    def load_original_proof(_store, _events, *, expected_binding):
        assert expected_binding == "a" * 64
        return ()

    monkeypatch.setattr(tax, "load_helium_fifo_positions", load_original_proof)

    with pytest.raises(ValueError, match="waehrend der Berechnung geaendert"):
        service.rebuild_fifo()

    assert service.latest_summary() == previous
