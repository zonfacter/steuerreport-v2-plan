"""Tagesplanung mit kontrollierter Uhr, echter lokaler Limitierung und Mock-Anbietern."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import hashlib
import json
import shutil
from threading import Event
import time
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from steuerreport_v2.api.market_observations import build_market_observations_router
from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
from steuerreport_v2.contracts.market_observations import MarketObservation, MarketSchedule
from steuerreport_v2.contracts.request_limits import RequestLimitProfile
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain import market_observations as market, market_schedule
from steuerreport_v2.domain.external_http import managed_client
from steuerreport_v2.domain.market_journal import MarketState
from steuerreport_v2.domain.pipeline import PipelineService
from steuerreport_v2.domain.request_limits import RequestLimiter
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder


URL = "/api/v1/prices/market-observations"
SETTINGS = URL + "/schedule"
NOW = datetime(2026, 12, 14, 6, 55, tzinfo=UTC)
SOL = "coingecko:solana"


@pytest.fixture
def case(tmp_path, monkeypatch):
    class Clock(datetime):
        instant = NOW

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)

    monkeypatch.setattr(market, "datetime", Clock)
    monkeypatch.setenv("STEUERREPORT_STATE_DIR", str(tmp_path))
    store = DuckDbStore(tmp_path / "finance.duckdb")
    batch = store.create_import_batch(ImportBatchCreate(source="solana_rpc"))
    raw = store.add_raw_object(batch.batch_id, RawObjectCreate(
        payload_json=json.dumps({"network": "solana", "asset": "SOL", "is_native": True}),
    ))
    store.add_canonical_event(CanonicalEventCreate(
        source="solana_rpc", raw_object_id=raw.raw_object_id, source_ref="orig", event_time=NOW - timedelta(days=1),
        event_type="transfer", asset="SOL", quantity=Decimal("3.456"), account="never-send-this",
    ))
    BalanceLedgerBuilder(store).rebuild()
    frozen = [hashlib.sha256(store.path.read_bytes()).digest()]
    archive = tmp_path / "archived.zip"
    archive.write_bytes(b"synthetic immutable snapshot")
    monkeypatch.setattr(PipelineService, "rebuild_all", lambda *a, **k: pytest.fail("Steuerpipeline aufgerufen"))
    limits = RequestLimiter(state_root=tmp_path)
    config = limits.read_config()
    limits.write_config(config.model_copy(update={"default_profile": RequestLimitProfile(
        requests_per_second=1000, requests_per_minute=60000, burst=1000, max_retries=1,
        backoff_base_seconds=0.01, backoff_max_seconds=0.01,
    )}), expected_revision=config.revision)
    mock = SimpleNamespace(calls=[], price=100, timestamp="now", response=200, before_send=None,
                           native="solana", fx=0.9)

    def serve(request):
        assert request.method == "GET" and not request.content
        assert "authorization" not in request.headers and "never-send-this" not in str(request.url)
        mock.calls.append(request.url.host)
        if mock.before_send:
            mock.before_send()
        if request.url.host == "api.coingecko.com":
            assert request.url.path == "/api/v3/simple/price"
            assert dict(request.url.params) == {"ids": "solana", "vs_currencies": "usd", "include_last_updated_at": "true"}
            assert not any(key.startswith("x-cg-") for key in request.headers)
            stamp = int(Clock.instant.timestamp()) if mock.timestamp == "now" else mock.timestamp
            return httpx.Response(mock.response, json={mock.native: {"usd": mock.price, "last_updated_at": stamp}})
        if request.url.host == "coins.llama.fi":
            assert request.url.path == "/prices/current/" + SOL and not request.url.query
            stamp = int(Clock.instant.timestamp()) if mock.timestamp == "now" else mock.timestamp
            return httpx.Response(mock.response, json={"coins": {SOL: {"price": mock.price, "timestamp": stamp}}})
        assert request.url.host == "api.frankfurter.dev"
        assert dict(request.url.params) == {"from": "USD", "to": "EUR"}
        day = (Clock.instant - timedelta(days=1)).date().isoformat()
        return httpx.Response(200, json={"amount": 1, "base": "USD", "rates": {day: {"EUR": mock.fx}}})

    monkeypatch.setattr(market, "managed_client", lambda **kw: managed_client(
        transport=httpx.MockTransport(serve), limiter=limits, **kw,
    ))
    app = FastAPI()
    app.include_router(build_market_observations_router(store))
    yield SimpleNamespace(
        store=store, api=TestClient(app), app=app, clock=Clock, mock=mock, root=tmp_path,
        service=market.MarketObservationService(store), frozen=frozen,
    )
    assert hashlib.sha256(store.path.read_bytes()).digest() == frozen[0]
    assert archive.read_bytes() == b"synthetic immutable snapshot"


def change(**updates):
    return {"settings": {"enabled": True, **updates}, "expected_revision": None, "confirm_external": True}


def status(case):
    response = case.api.get(SETTINGS)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def save(case, **settings):
    request = change(**settings)
    request["expected_revision"] = status(case)["revision"]
    response = case.api.post(SETTINGS, json=request)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def manual(case, key=None, **extra):
    return case.api.post(URL + "/refresh", json={"request_id": str(key or uuid4()), **extra})


def test_opt_in_and_settings_conflicts_no_automatic_dispatch(case):
    assert not status(case)["settings"]["enabled"]
    assert case.api.get(URL + "/history").json()["data"]["observations"] == []
    assert case.service.tick() is None
    assert not (case.root / "market-observations").exists()
    for payload in [
        {**change(), "confirm_external": False}, {**change(), "confirm_external": "true"},
        change(time_local="24:00"), change(timezone="Berlin/Unknown"), change(timezone="../../etc"),
        change(max_requests=13), change(max_requests=4, daily_limit=3),
        change(provider="custom-url"), change(enabled=1), change(unknown=True),
    ]:
        assert case.api.post(SETTINGS, json=payload).status_code == 422
    first = save(case)
    assert first["settings"]["timezone"] == "Europe/Berlin" and first["next_run_at"] == "2026-12-14T07:00:00Z"
    assert case.api.post(SETTINGS, json=change()).status_code == 409
    assert case.service.tick() is None
    case.clock.instant = NOW + timedelta(minutes=5)
    assert status(case)["next_run_at"] == "2026-12-14T07:00:00Z"
    assert not save(case, enabled=False)["next_run_at"]
    assert case.service.tick() is None and not case.mock.calls


def test_daily_window_restart_day_change_and_sparse_history(case):
    save(case)
    case.clock.instant += timedelta(minutes=5)
    result = case.service.tick()
    assert result.status == "complete" and result.attempted_requests == 2
    assert status(case)["latest_run"]["trigger"] == "daily"
    assert status(case)["requests_today"] == 2
    reopened = market.MarketObservationService(DuckDbStore(case.store.path))
    assert reopened.tick() is None
    assert case.api.get(URL).json()["data"]["status"] == "complete"
    assert len(case.mock.calls) == 2
    save(case, time_local="08:10")
    case.clock.instant += timedelta(minutes=10)
    assert reopened.tick() is None  # Umstellen am selben Tag reserviert keinen zweiten Lauf.
    case.clock.instant += timedelta(days=1)
    case.mock.timestamp = None
    assert reopened.tick().reason == "market_quotes_incomplete"
    assert status(case)["requests_today"] == 1
    case.clock.instant += timedelta(days=1)
    case.mock.timestamp = "now"
    case.mock.response = 403
    assert reopened.tick().reason == "market_provider_unavailable"
    assert reopened.tick() is None
    case.clock.instant += timedelta(days=1)
    case.mock.response = 200
    case.mock.price = 120
    assert reopened.tick().status == "complete"
    rows = case.api.get(URL + "/history?days=4").json()["data"]["observations"]
    assert [row["observed_at"][:10] for row in rows] == ["2026-12-14", "2026-12-17"]
    assert [Decimal(row["price_eur"]) for row in rows] == [90, 108]
    assert [row["fx_date"] for row in rows] == ["2026-12-13", "2026-12-16"]
    assert case.api.get(URL + "/history?days=2").json()["data"]["observations"] == rows[1:]
    assert case.api.get(URL + "/history?days=91").status_code == 422
    assert len(case.mock.calls) == 6


def test_crash_before_io_reserves_the_day_and_skips_missed_days(case, monkeypatch):
    save(case)
    case.clock.instant += timedelta(minutes=5)
    with monkeypatch.context() as patch:
        def crash(*args):
            raise RuntimeError("controlled crash")
        patch.setattr(case.service, "_refresh", crash)
        with pytest.raises(RuntimeError, match="controlled crash"):
            case.service.tick()
    reopened = market.MarketObservationService(DuckDbStore(case.store.path))
    assert status(case)["latest_run"]["status"] == "interrupted"
    assert reopened.tick() is None
    case.clock.instant += timedelta(days=8, minutes=16)
    assert reopened.tick() is None and not case.mock.calls
    case.clock.instant += timedelta(days=1, minutes=-16)
    assert reopened.tick().status == "complete" and len(case.mock.calls) == 2


def test_daily_limit_shared_with_manual_requests_does_not_reset_on_edit_or_rollback(case):
    save(case, daily_limit=3, max_requests=2)
    assert manual(case).json()["data"]["attempted_requests"] == 2
    case.clock.instant += timedelta(minutes=5)
    stopped = case.service.tick()
    assert stopped.attempted_requests == 1 and stopped.reason == "market_budget_exhausted"
    save(case, daily_limit=3, max_requests=2)
    assert manual(case).json()["data"]["attempted_requests"] == 0
    case.clock.instant -= timedelta(days=1)
    assert status(case)["clock_backwards"] and not status(case)["next_run_at"]
    assert case.service.tick() is None and manual(case).status_code == 409
    assert len(case.mock.calls) == 3
    case.clock.instant += timedelta(days=2)
    assert case.service.tick().attempted_requests == 2 and len(case.mock.calls) == 5


@pytest.mark.parametrize("kind", ["state", "directory", "volume", "missing_anchor", "lost_budget"])
def test_restore_needs_bound_confirmation_and_never_renews_todays_budget(case, kind):
    save(case, daily_limit=2, max_requests=2)
    state_path = case.service.journal.path
    snapshot = state_path.read_bytes()
    old_anchor = case.service.journal.guard.read_bytes()
    case.clock.instant += timedelta(minutes=5)
    assert case.service.tick().status == "complete"
    if kind == "missing_anchor":
        case.service.journal.guard.unlink()
    elif kind == "lost_budget":
        content = json.loads(state_path.read_bytes())
        content["requests_today"] = 0
        state_path.write_text(json.dumps(content))
    else:
        state_path.write_bytes(snapshot)
        if kind in {"directory", "volume"}:
            previous = case.root / "previous"
            state_path.parent.rename(previous)
            shutil.copytree(previous, state_path.parent)
        if kind == "volume":
            case.service.journal.guard.write_bytes(old_anchor)
    reopened = market.MarketObservationService(DuckDbStore(case.store.path))
    assert reopened.tick() is None and manual(case).status_code == 409
    info = status(case)
    assert info["recovery_key"] and not info["next_run_at"]
    proposed = {**change(), "expected_revision": info["revision"]}
    assert case.api.post(SETTINGS, json=proposed).status_code == 409
    proposed["confirm_recovery"] = info["recovery_key"]
    resumed = case.api.post(SETTINGS, json=proposed).json()["data"]
    assert resumed["requests_today"] == 60 and not resumed["recovery_key"]
    assert case.api.post(SETTINGS, json=proposed).status_code == 409
    assert reopened.tick() is None and manual(case).json()["data"]["attempted_requests"] == 0
    assert len(case.mock.calls) == 2
    case.clock.instant += timedelta(days=1)
    assert reopened.tick().status == "complete" and len(case.mock.calls) == 4


def test_recovery_confirmation_does_not_compete_with_a_paused_worker(case, monkeypatch):
    save(case, daily_limit=2, max_requests=2)
    case.clock.instant += timedelta(minutes=5)
    case.service.journal.guard.unlink()
    info = status(case)
    assert info["recovery_key"] and not info["next_run_at"]
    checking, resume = Event(), Event()
    original = case.service.journal.recovery_key

    def pause_after_check(state):
        key = original(state)
        if key:
            checking.set()
            assert resume.wait(10)
        return key

    monkeypatch.setattr(case.service.journal, "recovery_key", pause_after_check)
    request = {**change(), "expected_revision": info["revision"], "confirm_recovery": info["recovery_key"]}
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(case.service.tick)
        try:
            assert checking.wait(10)
            accepted = case.api.post(SETTINGS, json=request)
        finally:
            resume.set()
        assert future.result(timeout=10) is None
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["data"]["requests_today"] == 60
    assert not status(case)["recovery_key"]
    assert case.api.post(SETTINGS, json=request).status_code == 409
    assert manual(case).json()["data"]["attempted_requests"] == 0
    assert not case.mock.calls


def test_worker_rechecks_restore_after_an_initially_valid_read(case, monkeypatch):
    save(case)
    case.clock.instant += timedelta(minutes=5)
    journal = case.service.journal
    original = journal.recovery_key

    def invalidate_after_check(state):
        key = original(state)
        if not key:
            journal.guard.unlink()
        return key

    monkeypatch.setattr(journal, "recovery_key", invalidate_after_check)
    assert case.service.tick() is None
    assert status(case)["recovery_key"]
    assert not case.mock.calls and not case.service.snapshot().observations


def test_cancel_is_bound_to_the_run_and_prevents_fx_and_replay(case):
    active, resume = Event(), Event()

    def hold():
        active.set()
        assert resume.wait(10)

    case.mock.before_send = hold
    key = str(uuid4())
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(manual, case, key)
        try:
            assert active.wait(10)
            assert status(case)["latest_run"]["status"] == "running"
            assert manual(case).status_code == 409
            assert case.api.post(URL + "/cancel", json={"request_id": str(uuid4())}).status_code == 409
            assert case.api.post(URL + "/cancel", json={"request_id": key}).status_code == 200
        finally:
            resume.set()
        result = future.result(timeout=10).json()["data"]
    assert result["status"] == "cancelled" and not result["observations"]
    assert manual(case, key).json()["data"] == result
    assert case.api.post(URL + "/cancel", json={"request_id": key}).status_code == 409
    assert case.mock.calls == ["coins.llama.fi"] and status(case)["requests_today"] == 1
    assert manual(case).json()["data"]["status"] == "complete"


def test_overlapping_ticks_do_not_consume_a_second_daily_job(case):
    save(case)
    case.clock.instant += timedelta(minutes=5)
    active, resume = Event(), Event()

    def hold():
        active.set()
        assert resume.wait(10)

    case.mock.before_send = hold
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(case.service.tick)
        try:
            assert active.wait(10)
            assert market.MarketObservationService(DuckDbStore(case.store.path)).tick() is None
            assert case.api.post(SETTINGS, json=change()).status_code == 409
        finally:
            resume.set()
        assert future.result(timeout=10).status == "complete"
    assert case.service.tick() is None and len(case.mock.calls) == 2


def test_real_router_lifespan_stops_on_shutdown_and_demo_cannot_run(case, monkeypatch):
    save(case)
    monkeypatch.setattr(market_schedule, "CHECK_SECONDS", 0.02)
    case.clock.instant += timedelta(minutes=5)
    case.app.state.ux_sandbox = True
    with TestClient(case.app) as client:
        for path, data in [("/schedule", change()), ("/refresh", {"request_id": str(uuid4())}),
                           ("/cancel", {"request_id": str(uuid4())})]:
            assert client.post(URL + path, json=data).status_code == 403
        assert not Event().wait(0.1) and not case.mock.calls
    case.app.state.ux_sandbox = False
    with TestClient(case.app):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            run = status(case)["latest_run"]
            if run and run["status"] == "complete":
                break
            time.sleep(0.02)
        assert status(case)["latest_run"]["status"] == "complete"
    case.clock.instant += timedelta(days=1)
    assert not Event().wait(0.1) and len(case.mock.calls) == 2


@pytest.mark.parametrize(("day", "expected"), [
    ("2026-03-29", "2026-03-29T01:30:00+00:00"),
    ("2026-10-25", "2026-10-25T00:30:00+00:00"),
])
def test_local_clock_gap_and_fold_have_one_unique_utc_slot(day, expected):
    now = datetime.fromisoformat(day).replace(tzinfo=UTC)
    settings = MarketSchedule(enabled=True, time_local="02:30")
    kwargs = {"settings": settings, "now": now, "effective_after": now - timedelta(days=1)}
    first = market_schedule.next_slot(**kwargs, last_run=None, last_day=None)
    assert first.isoformat() == expected
    kwargs["now"] = first + timedelta(hours=1)
    second = market_schedule.next_slot(**kwargs, last_run=first, last_day=now.date())
    assert second.date() == now.date() + timedelta(days=1)


def test_wrong_future_day_never_erases_other_series_and_storage_is_bounded(monkeypatch):
    def row(asset, instant):
        return MarketObservation(
            asset=asset, price_usd=10, price_eur=9, provider_id="coingecko:" + asset.lower(),
            observed_at=instant, fetched_at=instant, fx_date=instant.date(), usd_eur=Decimal("0.9"),
        )
    monkeypatch.setattr(market, "MAX_OBSERVATIONS", 2)
    btc, sol = row("BTC", NOW), row("SOL", NOW)
    state = MarketState(observations=[btc, sol])
    future = row("SOL", NOW + timedelta(days=400))
    assert market._retain_observations(state, [future]) == ({"SOL"}, False)
    assert state.observations == [btc, future]
    assert market._retain_observations(state, [row("ETH", NOW)]) == (set(), True)
    assert state.observations == [btc, future]


def test_daily_schedule_validates_identity_again_after_provider_call(case):
    save(case)
    case.clock.instant += timedelta(minutes=5)
    def change_identity():
        batch = case.store.create_import_batch(ImportBatchCreate(source="solana_rpc"))
        raw = case.store.add_raw_object(batch.batch_id, RawObjectCreate(
            payload_json=json.dumps({"mint": "So11111111111111111111111111111111111111112"}),
        ))
        case.store.add_canonical_event(CanonicalEventCreate(
            source="solana_rpc", source_ref="new-identity", event_time=NOW,
            event_type="transfer", asset="SOL", quantity=Decimal(1), raw_object_id=raw.raw_object_id,
        ))
        case.frozen[0] = hashlib.sha256(case.store.path.read_bytes()).digest()
        case.mock.before_send = None
    case.mock.before_send = change_identity
    run = case.service.tick()
    assert run.status == "partial" and run.skipped_assets == ["SOL"]
    assert not case.service.journal.read().observations


def test_coingecko_only_by_explicit_choice_separate_proof_same_budget(case):
    save(case, provider="coingecko", daily_limit=5, max_requests=2)
    assert not case.mock.calls
    case.clock.instant += timedelta(minutes=5)
    result = case.service.tick()
    assert result.status == "complete" and result.attempted_requests == 2
    quote, = result.observations
    assert (quote.trigger, quote.source, quote.provider, quote.provider_id) == (
        "daily", "coingecko:frankfurter", "coingecko", "solana",
    )
    assert quote.observed_at == case.clock.instant and quote.price_eur == 90
    assert status(case)["latest_run"]["provider"] == "coingecko"
    case.clock.instant += timedelta(minutes=2)
    assert manual(case).json()["data"]["status"] == "complete"
    history = case.api.get(URL + "/history").json()["data"]["observations"]
    assert [(row["trigger"], row["provider_id"]) for row in history] == [
        ("daily", "solana"), ("manual", SOL),
    ]
    assert manual(case, provider="coingecko").json()["data"]["reason"] == "market_budget_exhausted"
    assert case.mock.calls == ["api.coingecko.com", "api.frankfurter.dev", "coins.llama.fi",
                               "api.frankfurter.dev", "api.coingecko.com"]
    assert case.service.journal.read().requests_today == 5


def test_coingecko_never_falls_back_or_invents_a_quote(case):
    for code in (401, 403):
        case.mock.response = code
        assert manual(case, provider="coingecko").json()["data"]["reason"] == "market_provider_unavailable"
    case.mock.response = 200
    case.mock.native = "wrapped-solana"
    assert manual(case, provider="coingecko").json()["data"]["reason"] == "market_quotes_incomplete"
    case.mock.native = "solana"
    for stamp in (None, int(NOW.timestamp()) + 1, int(NOW.timestamp()) - 4 * 86400):
        case.mock.timestamp = stamp
        assert manual(case, provider="coingecko").json()["data"]["reason"] == "market_quotes_incomplete"
    case.mock.timestamp, case.mock.fx = "now", True
    assert manual(case, provider="coingecko").json()["data"]["reason"] == "market_quotes_incomplete"
    assert case.mock.calls == ["api.coingecko.com"] * 7 + ["api.frankfurter.dev"]
    assert not case.service.journal.read().observations


def test_daily_and_direct_coingecko_require_a_native_original(case):
    case.store.add_canonical_event(CanonicalEventCreate(
        source="synthetic", source_ref="ticker-only", event_time=NOW,
        event_type="transfer", asset="BTC", quantity=Decimal(1),
    ))
    BalanceLedgerBuilder(case.store).rebuild()
    case.frozen[0] = hashlib.sha256(case.store.path.read_bytes()).digest()
    save(case, assets=["BTC"])
    case.clock.instant += timedelta(minutes=5)
    assert case.service.tick().reason == "market_no_eligible_assets"
    assert manual(case, assets=["BTC"], provider="coingecko").json()["data"]["reason"] == "market_no_eligible_assets"
    assert not case.mock.calls


def test_public_provider_retries_must_use_the_same_budget(case):
    save(case, provider="coingecko", daily_limit=2, max_requests=2)
    case.clock.instant += timedelta(minutes=5)
    case.mock.response = 429
    result = case.service.tick()
    assert result.reason == "market_provider_unavailable" and result.attempted_requests == 2
    assert status(case)["requests_today"] == 2
    assert manual(case).json()["data"]["reason"] == "market_budget_exhausted"
    assert case.mock.calls == ["api.coingecko.com", "api.coingecko.com"]


def test_a_wallet_in_the_token_field_must_never_be_dispatched(case):
    private = "7" * 44
    batch = case.store.create_import_batch(ImportBatchCreate(source="solana_rpc"))
    raw = case.store.add_raw_object(batch.batch_id, RawObjectCreate(
        payload_json=json.dumps({"network": "solana", "mint": private}),
    ))
    case.store.add_canonical_event(CanonicalEventCreate(
        source="solana_rpc", source_ref="mixed-up", event_time=NOW,
        event_type="transfer", asset="TOKEN", quantity=Decimal(1),
        raw_object_id=raw.raw_object_id, wallet=private,
    ))
    BalanceLedgerBuilder(case.store).rebuild()
    case.frozen[0] = hashlib.sha256(case.store.path.read_bytes()).digest()
    save(case, assets=["TOKEN"])
    case.clock.instant += timedelta(minutes=5)
    assert case.service.tick().reason == "market_no_eligible_assets"
    assert manual(case, assets=["TOKEN"]).json()["data"]["reason"] == "market_no_eligible_assets"
    assert not case.mock.calls


def test_pre_schedule_market_journal_is_readable_without_auto_enabling(case):
    journal = case.service.journal
    journal.directory.mkdir(mode=0o700)
    original = {
        "budget_day": NOW.date().isoformat(), "requests_today": 2,
        "observations": [{
            "asset": "SOL", "provider_id": SOL, "price_usd": "120", "price_eur": "108",
            "source": "defillama:frankfurter", "observed_at": NOW.isoformat(), "fetched_at": NOW.isoformat(),
            "fx_date": "2026-12-11", "usd_eur": "0.9",
        }],
    }
    journal.path.write_text(json.dumps(original))
    assert case.service.tick() is None
    assert not status(case)["settings"]["enabled"] and not status(case)["recovery_key"]
    item, = case.service.history(30).observations
    assert item.provider == "defillama" and item.trigger == "manual"
    assert json.loads(journal.path.read_bytes()) == original
    assert save(case, enabled=False)["requests_today"] == 2
    assert journal.guard.is_file() and not case.mock.calls
