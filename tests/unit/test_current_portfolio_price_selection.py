from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

from fastapi.testclient import TestClient

from steuerreport_v2.api.app import create_app
from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.prices import PricePointCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.current_portfolio_prices import select_current_portfolio_prices
from steuerreport_v2.domain.portfolio import PortfolioService
from steuerreport_v2.domain.pipeline import PipelineService
from steuerreport_v2.domain.price_lookup import HistoricalPriceLookup
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder


def add_price(store, asset, value, at, source, confidence="1"):
    return store.add_price_point(PricePointCreate(
        asset=asset, price_eur=Decimal(value), priced_at=at,
        source=source, confidence=Decimal(confidence),
    ))


def add_balance(store, asset, quantity="2"):
    store.add_canonical_event(CanonicalEventCreate(
        source="synthetic", source_ref=f"balance-{asset}",
        event_time=datetime(2020, 1, 1, tzinfo=timezone.utc),
        event_type="transfer", asset=asset, quantity=Decimal(quantity), account="synthetic-wallet",
    ))
    BalanceLedgerBuilder(store).rebuild()


def test_selector_rejects_invalid_candidates_and_falls_back(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    cutoff = datetime(2024, 5, 10, 12, tzinfo=timezone.utc)
    good = add_price(store, "TEST", "7", cutoff - timedelta(days=8), "independent")
    add_price(store, "TEST", "100", cutoff + timedelta(microseconds=1), "independent")
    add_price(store, "TEST", "-1", cutoff, "independent")
    add_price(store, "TEST", "0", cutoff, "independent")
    add_price(store, "TEST", "99", cutoff, "\u2003DeRiVeD:EvEnT_QuOtE:trade")

    result = select_current_portfolio_prices(store, cutoff)

    assert result.selected["TEST"].price_id == good.price_id
    diagnostic = result.diagnostics["TEST"]
    assert (diagnostic.candidate_count, diagnostic.future_count, diagnostic.nonpositive_count,
            diagnostic.event_quote_count, diagnostic.eligible_price_found) == (5, 1, 2, 1, True)


def test_equivalent_duplicate_prices_preserve_selection_and_real_previous_quote(tmp_path):
    cutoff = datetime(2024, 5, 10, 12, tzinfo=timezone.utc)
    results = []
    for index, entries in enumerate((
        [("z-source", "10", "0.9"), ("a-source", "10", "0.9"), ("high-source", "10", "0.95")],
        [("high-source", "10", "0.95"), ("a-source", "10", "0.9"), ("z-source", "10", "0.9")],
    )):
        store = DuckDbStore(tmp_path / f"synthetic-{index}.duckdb")
        prior = add_price(store, "TEST", "8", cutoff - timedelta(seconds=1), "older-source")
        for source, value, confidence in entries:
            add_price(store, "TEST", value, cutoff, source, confidence)
        selection = select_current_portfolio_prices(store, cutoff)
        assert selection.previous["TEST"].price_id == prior.price_id
        assert not selection.diagnostics["TEST"].latest_timestamp_conflict
        assert selection.diagnostics["TEST"].latest_timestamp_quote_count == 3
        assert not selection.diagnostics["TEST"].previous_timestamp_conflict
        results.append((selection.selected["TEST"].source, selection.previous["TEST"].source))
    assert results == [("high-source", "older-source"), ("high-source", "older-source")]


def test_conflicting_latest_prices_are_unvalued_and_make_the_total_partial(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    add_balance(store, "CONFLICT")
    add_balance(store, "PRICED")
    now = datetime.now(timezone.utc) - timedelta(minutes=5)
    add_price(store, "CONFLICT", "19", now, "a-source")
    add_price(store, "CONFLICT", "20", now, "b-source", "0.9")
    add_price(store, "CONFLICT", "15", now - timedelta(seconds=1), "a-source")
    add_price(store, "PRICED", "3", now, "a-source")

    client = TestClient(create_app(store))
    snapshot = client.get("/api/v1/portfolio/snapshot").json()["data"]
    position = next(item for item in snapshot["positions"] if item["asset"] == "CONFLICT")
    assert position["price_conflict"] and position["price_eur"] is None and position["value_eur"] is None
    summary = next(item for item in snapshot["asset_summary"] if item["asset"] == "CONFLICT")
    assert summary["price_conflict"] and summary["price_status"] == "missing"
    diagnostic = next(item for item in snapshot["price_selection_diagnostics"] if item["asset"] == "CONFLICT")
    assert diagnostic["latest_timestamp_conflict"] and not diagnostic["eligible_price_found"]
    assert diagnostic["latest_timestamp_quote_count"] == 2
    assert snapshot["valuation_coverage_status"] == "partial"
    assert Decimal(snapshot["total_value_eur"]) == Decimal("6")

    audit = client.get("/api/v1/portfolio/valuation-audit").json()["data"]
    row = next(item for item in audit["rows"] if item["asset"] == "CONFLICT")
    assert row["current_price_eur"] is None and row["value_delta_eur"] is None
    assert "Widersprüchliche" in row["note"]
    assert audit["value_delta_eur"] is None


def test_previous_conflict_does_not_create_a_comparison_or_change_current_total(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    add_balance(store, "TEST")
    now = datetime.now(timezone.utc) - timedelta(minutes=5)
    add_price(store, "TEST", "7", now - timedelta(days=2), "stable-older-source")
    add_price(store, "TEST", "8", now - timedelta(days=1), "a-source")
    add_price(store, "TEST", "9", now - timedelta(days=1), "b-source")
    add_price(store, "TEST", "10", now, "a-source")

    service = PortfolioService(store)
    audit = service.valuation_audit()
    row, = audit.rows
    assert row.current_price_eur == Decimal("10")
    assert audit.valuation_coverage_status == "complete" and audit.total_value_eur == Decimal("20")
    assert row.previous_price_conflict and row.previous_price_eur is None and row.previous_priced_at is None
    assert row.value_delta_eur is None and audit.previous_total_value_eur is None and audit.value_delta_eur is None
    assert "vorherigen Zeitpunkt" in row.note
    diagnostics, = service.snapshot().price_selection_diagnostics
    assert diagnostics.previous_timestamp_conflict and diagnostics.previous_timestamp_quote_count == 2


def test_snapshot_api_reports_unpriced_position_and_partial_total(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    add_balance(store, "UNPRICED")
    add_balance(store, "PRICED")
    now = datetime.now(timezone.utc)
    add_price(store, "UNPRICED", "5", now + timedelta(days=1), "future")
    add_price(store, "UNPRICED", "-4", now, "negative")
    add_price(store, "UNPRICED", "9", now, "derived:event_quote")
    add_price(store, "PRICED", "3", now - timedelta(days=1), "independent")
    monkeypatch.setattr(PipelineService, "rebuild_all", lambda self: (_ for _ in ()).throw(
        AssertionError("snapshot must not rebuild the pipeline")
    ))
    with store.connect() as con:
        price_count_before = con.execute("select count(*) from price_ledger").fetchone()[0]

    response = TestClient(create_app(store)).get("/api/v1/portfolio/snapshot")
    assert response.status_code == 200
    snapshot = response.json()["data"]
    unpriced = next(item for item in snapshot["positions"] if item["asset"] == "UNPRICED")
    assert unpriced["price_eur"] is None and unpriced["value_eur"] is None
    assert snapshot["missing_price_assets"] == ["UNPRICED"]
    assert snapshot["valuation_coverage_status"] == "partial"
    assert "valuation_status" not in snapshot
    assert "Teilwert" in snapshot["total_value_semantics"]
    assert Decimal(snapshot["total_value_eur"]) == Decimal("6")
    summary = next(item for item in snapshot["asset_summary"] if item["asset"] == "UNPRICED")
    assert summary["price_status"] == "missing"
    assert snapshot["account_summary"][0]["unpriced_position_count"] == 1
    diagnostic = next(item for item in snapshot["price_selection_diagnostics"] if item["asset"] == "UNPRICED")
    assert (diagnostic["future_count"], diagnostic["nonpositive_count"], diagnostic["event_quote_count"],
            diagnostic["eligible_price_found"]) == (1, 1, 1, False)

    audit = PortfolioService(store).valuation_audit()
    row = next(item for item in audit.rows if item.asset == "UNPRICED")
    assert audit.valuation_coverage_status == "partial"
    assert "Teilwert" in audit.total_value_semantics
    assert row.current_price_eur is None
    assert row.previous_price_eur is None
    assert audit.value_delta_eur is None
    assert audit.previous_total_value_eur is None
    with store.connect() as con:
        assert con.execute("select count(*) from price_ledger").fetchone()[0] == price_count_before


def test_snapshot_empty_and_no_candidate_are_explicit(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    assert PortfolioService(store).snapshot().valuation_coverage_status == "empty"
    add_balance(store, "MISSING")
    result = PortfolioService(store).snapshot()
    assert result.valuation_coverage_status == "partial"
    assert result.positions[0].value_eur is None
    assert result.price_selection_diagnostics[0].candidate_count == 0


def test_historical_lookup_and_global_latest_are_not_changed(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    cutoff = datetime(2024, 5, 10, 12, tzinfo=timezone.utc)
    derived = add_price(store, "TEST", "9", cutoff - timedelta(hours=1), "derived:event_quote")
    future = add_price(store, "TEST", "10", cutoff + timedelta(days=1), "independent")
    selection = select_current_portfolio_prices(store, cutoff)
    assert "TEST" not in selection.selected
    assert HistoricalPriceLookup(store).at_or_before("TEST", cutoff).price_id == derived.price_id
    assert store.latest_price_points()["TEST"].price_id == future.price_id


def test_embedded_virtual_wallet_uses_same_safe_prices(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    add_balance(store, "TEST")
    now = datetime.now(timezone.utc)
    add_price(store, "TEST", "9", now - timedelta(minutes=1), "derived:event_quote")
    monkeypatch.setattr(
        PortfolioService, "_separation_fiat_purchase_lots",
        lambda self, cutoff: [(SimpleNamespace(asset="TEST", quantity_remaining=Decimal("1")), None)],
    )
    wallet = PortfolioService(store).snapshot().separation_virtual_wallet
    assert wallet.missing_price_assets == ["TEST"]
    assert wallet.positions[0].price_eur is None
    assert wallet.positions[0].value_eur is None


def test_cutoff_and_overlapping_rejection_reasons_use_utc(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    cutoff = datetime(2024, 5, 10, 14, tzinfo=timezone(timedelta(hours=2)))
    instant = datetime(2024, 5, 10, 12, tzinfo=timezone.utc)
    good = add_price(store, "TEST", "3", instant, "independent")
    add_price(store, "TEST", "-1", instant + timedelta(seconds=1), "derived:event_quote")
    selection = select_current_portfolio_prices(store, cutoff)
    assert selection.selected["TEST"].price_id == good.price_id
    diagnostic = selection.diagnostics["TEST"]
    assert (diagnostic.future_count, diagnostic.nonpositive_count, diagnostic.event_quote_count) == (1, 1, 1)


def test_audit_previous_price_uses_only_eligible_candidates(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    add_balance(store, "TEST")
    now = datetime.now(timezone.utc)
    add_price(store, "TEST", "3", now - timedelta(hours=3), "independent")
    add_price(store, "TEST", "5", now - timedelta(hours=2), "independent")
    add_price(store, "TEST", "99", now - timedelta(hours=1), "derived:event_quote")
    add_price(store, "TEST", "-2", now, "independent")
    add_price(store, "TEST", "999", now + timedelta(days=1), "independent")

    audit = PortfolioService(store).valuation_audit()
    row = audit.rows[0]
    assert row.current_price_eur == Decimal("5")
    assert row.previous_price_eur == Decimal("3")
    assert row.value_delta_eur == Decimal("4")
    assert audit.value_delta_eur == Decimal("4")


def test_live_anchor_with_only_rejected_price_is_visible_as_unpriced(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    add_price(store, "TEST", "9", datetime.now(timezone.utc), "derived:event_quote")
    monkeypatch.setattr(PortfolioService, "PRIMARY_SOLANA_WALLET", "synthetic-live-wallet")
    monkeypatch.setattr(PortfolioService, "KNOWN_JUP_WALLET", "synthetic-other-wallet")
    monkeypatch.setattr(PortfolioService, "_connector_live_snapshot_is_current",
                        lambda self, connector_id: connector_id == "solana_wallet")
    monkeypatch.setattr(PortfolioService, "_stored_live_balance_snapshots",
                        lambda self, connector_id: {"TEST": Decimal("2")})

    snapshot = PortfolioService(store).snapshot()
    assert snapshot.positions[0].quantity == Decimal("2")
    assert snapshot.positions[0].value_eur is None
    assert snapshot.positions[0].balance_source == "solana_wallet"
    assert snapshot.unpriced_live_assets == {}
    assert snapshot.missing_price_assets == ["TEST"]
    assert snapshot.valuation_coverage_status == "partial"


def test_unpriced_live_only_symbols_are_diagnostics_not_owned_assets(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    add_balance(store, "EUR", "25")
    monkeypatch.setattr(PortfolioService, "_connector_live_snapshot_is_current",
                        lambda self, connector_id: connector_id == "solana_wallet")
    monkeypatch.setattr(PortfolioService, "_stored_live_balance_snapshots",
                        lambda self, connector_id: {"UNVERIFIED": Decimal("99"), "ZERO": Decimal("0")})
    snapshot = PortfolioService(store).snapshot()
    assert snapshot.unpriced_live_assets == {"solana_wallet": ["UNVERIFIED"]}
    assert [(p.asset, p.balance_source) for p in snapshot.positions] == [("EUR", "ledger")]
    assert snapshot.total_value_eur == 25
    assert snapshot.missing_price_assets == []
    assert len(store.list_canonical_events()) == 1


def test_future_wallet_and_exchange_balances_cannot_replace_the_ledger(tmp_path, monkeypatch):
    service = PortfolioService(DuckDbStore(tmp_path / "synthetic.duckdb"))
    monkeypatch.setattr(service, "_latest_live_snapshot_at",
                        lambda connector: datetime.now(timezone.utc) + timedelta(days=1))
    assert not service._connector_live_snapshot_is_current("solana_wallet")
    assert not service._connector_live_snapshot_is_current("binance")


def test_full_price_coverage_does_not_claim_old_price_is_fresh(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    add_balance(store, "TEST")
    add_price(store, "TEST", "3", datetime.now(timezone.utc) - timedelta(days=400), "independent")

    snapshot = PortfolioService(store).snapshot()
    assert snapshot.valuation_coverage_status == "complete"
    assert snapshot.asset_summary[0].price_status == "outdated"
    assert snapshot.asset_summary[0].price_age_days >= 400
    audit = PortfolioService(store).valuation_audit()
    assert audit.valuation_coverage_status == "complete"
    assert audit.rows[0].current_price_status == "outdated"


def test_ledger_price_changes_invalidate_an_inflight_snapshot_without_timeouts(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    add_balance(store, "TEST", "2")
    client = TestClient(create_app(store))
    ready, finish = Event(), Event()
    method = PortfolioService.snapshot
    path = "/api/v1/portfolio/snapshot"

    def snapshot(service):
        result = method(service)
        if not ready.is_set():
            ready.set()
            assert finish.wait(60)
        return result

    monkeypatch.setattr(PortfolioService, "snapshot", snapshot)
    # Der bisherige Lesestand wird erst nach Abschluss des Imports zurückgegeben.
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.get, path)
        try:
            assert ready.wait(60)
            saved = client.post("/api/v1/prices", json={
                "asset": "TEST", "price_eur": "3", "priced_at": "2021-01-01T00:00:00Z", "source": "manual-test",
            })
            assert saved.status_code == 200
        finally:
            finish.set()
        assert first.result().json()["data"]["missing_price_assets"] == ["TEST"]
    assert Decimal(client.get(path).json()["data"]["total_value_eur"]) == 6
    name = saved.json()["data"]["price"]["price_id"]
    assert client.delete(f"/api/v1/prices/{name}").json()["data"]["deleted"]
    assert client.get(path).json()["data"]["missing_price_assets"] == ["TEST"]
    posted = client.post("/api/v1/prices/import/csv", json={
        "content": "asset,price_eur,priced_at,source\nTEST,4,2021-01-01,unit-test\n",
        "default_source": "unit-test",
    })
    assert posted.json()["data"]["imported_prices"] == 1
    assert Decimal(client.get(path).json()["data"]["total_value_eur"]) == 8
