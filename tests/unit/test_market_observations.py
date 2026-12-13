from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import pytest

from steuerreport_v2.api.app import create_app
from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
from steuerreport_v2.contracts.prices import PricePointCreate
from steuerreport_v2.contracts.request_limits import RequestLimitProfile
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain import market_observations as market
from steuerreport_v2.domain.external_http import managed_client
from steuerreport_v2.domain.pipeline import PipelineService
from steuerreport_v2.domain.request_limits import RequestLimiter
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder


BASE = "/api/v1/prices/market-observations"
NOW = datetime(2026, 12, 12, 12, tzinfo=UTC)
TARGET = "coingecko:solana"
WRAPPED = "solana:So11111111111111111111111111111111111111112"


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    class Clock(datetime):
        value = NOW

        @classmethod
        def now(cls, tz=None):
            return cls.value.astimezone(tz) if tz else cls.value.replace(tzinfo=None)

    monkeypatch.setattr(market, "datetime", Clock)
    monkeypatch.setenv("STEUERREPORT_STATE_DIR", str(tmp_path))
    store = DuckDbStore(tmp_path / "finance.duckdb")
    store.add_canonical_event(CanonicalEventCreate(
        source="synthetic", source_ref="one-sol", event_time=NOW - timedelta(days=1),
        event_type="transfer", asset="SOL", quantity=Decimal("3"), account="synthetic-account",
    ))
    store.add_price_point(PricePointCreate(
        asset="SOL", price_eur=Decimal("101"), priced_at=NOW - timedelta(days=1), source="synthetic-stored", confidence=Decimal("1"),
    ))
    BalanceLedgerBuilder(store).rebuild()
    monkeypatch.setattr(PipelineService, "rebuild_all", lambda self: pytest.fail("Steuerpipeline aufgerufen"))
    limiter = RequestLimiter(state_root=tmp_path)
    current = limiter.read_config()
    profile = RequestLimitProfile(requests_per_second=1000, requests_per_minute=60000, burst=1000, max_retries=1)
    limiter.write_config(current.model_copy(update={"default_profile": profile}), expected_revision=current.revision)
    calls = []
    coins = {TARGET: {"price": 120, "timestamp": int(NOW.timestamp())},
             WRAPPED: {"price": 999, "timestamp": int(NOW.timestamp())}}

    def handle(request):
        calls.append((request.url.host, request.url.path, dict(request.url.params)))
        assert not request.content
        if request.url.host == "coins.llama.fi":
            assert request.url.path == f"/prices/current/{TARGET}"
            return httpx.Response(200, json={"coins": coins})
        assert request.url.host == "api.frankfurter.dev"
        assert not request.url.path.startswith("/v1/latest")
        return httpx.Response(200, json={"amount": 1, "base": "USD", "rates": {"2026-12-11": {"EUR": 0.9}}})

    monkeypatch.setattr(market, "managed_client", lambda **options: managed_client(
        transport=httpx.MockTransport(handle), limiter=limiter, **options,
    ))
    return store, tmp_path, calls, coins, Clock


def api(client, request_id, budget=4):
    response = client.post(BASE + "/refresh", json={"request_id": request_id, "max_requests": budget, "assets": [" sol "]})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_observation_is_separate_and_restarts_without_new_calls(fixture):
    store, root, calls, coins, clock = fixture
    client = TestClient(create_app(store))
    with store.connect() as connection:
        before = {name: connection.execute(f"select * from {name}").fetchall()
                  for name in ("canonical_events", "price_ledger", "tax_lines")}
    assert client.get(BASE).json()["data"]["status"] == "idle"
    assert not calls and not (root / "market-observations").exists()
    identifier = str(uuid4())
    response = api(client, identifier)
    assert response["status"] == "complete" and response["attempted_requests"] == 2
    quote, = response["observations"]
    assert quote["provider_id"] == TARGET and Decimal(quote["price_eur"]) == Decimal("108")
    assert quote["fx_date"] == "2026-12-11" and quote["observed_at"] == "2026-12-12T12:00:00Z"
    assert quote["fetched_at"] == "2026-12-12T12:00:00Z"
    reopened = TestClient(create_app(DuckDbStore(store.path)))
    assert api(reopened, identifier) == response
    assert len(calls) == 2
    clock.value += timedelta(days=1)
    coins[TARGET]["price"] = 121
    second_run = api(reopened, str(uuid4()))
    assert second_run["observations"] == [quote]  # Derselbe Providerzeitpunkt bleibt unverändert.
    clock.value += timedelta(days=1)
    coins[TARGET]["timestamp"] = int(clock.value.timestamp())
    assert api(reopened, str(uuid4()))["observations"][0]["observed_at"] == "2026-12-14T12:00:00Z"
    recorded = json.loads((root / "market-observations/state.json").read_text())["observations"]
    assert {item["observed_at"] for item in recorded} == {"2026-12-12T12:00:00Z", "2026-12-14T12:00:00Z"}
    with store.connect() as connection:
        assert all(connection.execute(f"select * from {name}").fetchall() == rows for name, rows in before.items())


def test_real_transport_budget_and_daily_budget_survive_restart(fixture):
    store, root, calls, _, clock = fixture
    client = TestClient(create_app(store))
    identifier = str(uuid4())
    limited = api(client, identifier, budget=1)
    assert limited["reason"] == "market_budget_exhausted" and limited["attempted_requests"] == 1
    assert limited["observations"] == []
    assert [host for host, _, _ in calls] == ["coins.llama.fi"]
    state_file = root / "market-observations/state.json"
    persisted = json.loads(state_file.read_text())
    persisted["requests_today"] = market.MAX_DAILY_REQUESTS
    state_file.write_text(json.dumps(persisted))
    restarted = TestClient(create_app(DuckDbStore(store.path)))
    assert api(restarted, identifier) == limited  # Auch mit einem anderen Requestbudget kein Replay.
    assert api(restarted, str(uuid4()))["reason"] == "market_budget_exhausted"
    assert len(calls) == 1
    clock.value += timedelta(days=1)
    assert api(restarted, str(uuid4()))["attempted_requests"] == 2
    assert len(calls) == 3


@pytest.mark.parametrize("timestamp", [None, int((NOW - timedelta(days=4)).timestamp()), int((NOW + timedelta(seconds=1)).timestamp())])
def test_missing_old_and_future_provider_timestamps_are_not_new_quotes(fixture, timestamp):
    store, _, calls, coins, _ = fixture
    client = TestClient(create_app(store))
    initial = api(client, str(uuid4()))
    coins[TARGET]["timestamp"] = timestamp
    failed = api(client, str(uuid4()))
    assert failed["observations"] == initial["observations"]
    assert failed["reason"] == "market_quotes_incomplete" and failed["skipped_assets"] == ["SOL"]
    assert len(calls) == 3


def test_crashed_request_and_parallel_refresh_do_not_restart_outbound(fixture):
    store, root, calls, _, _ = fixture
    client = TestClient(create_app(store))
    identifier = str(uuid4())
    api(client, identifier)
    state_file = root / "market-observations/state.json"
    persisted = json.loads(state_file.read_text())
    persisted["runs"][-1]["status"] = "running"
    state_file.write_text(json.dumps(persisted))
    reopened = TestClient(create_app(DuckDbStore(store.path)))
    assert reopened.get(BASE).json()["data"]["status"] == "interrupted"
    assert api(reopened, identifier)["reason"] == "market_run_interrupted"
    with market._refresh_lock(state_file.parent / "refresh.lock"):
        response = reopened.post(BASE + "/refresh", json={"request_id": str(uuid4())})
        assert response.status_code == 409 and response.json()["errors"][0]["code"] == "market_refresh_in_progress"
    assert len(calls) == 2


def test_saved_observation_is_hidden_when_binding_changes(fixture):
    store, _, calls, _, _ = fixture
    client = TestClient(create_app(store))
    assert api(client, str(uuid4()))["observations"]
    batch = store.create_import_batch(ImportBatchCreate(source="solana_rpc"))
    raw = store.add_raw_object(batch.batch_id, RawObjectCreate(
        payload_json=json.dumps({"mint": "So11111111111111111111111111111111111111112"}),
    ))
    store.add_canonical_event(CanonicalEventCreate(
        source="solana_rpc", source_ref="new-identity", event_time=NOW,
        event_type="transfer", asset="SOL", quantity=Decimal("1"), raw_object_id=raw.raw_object_id,
    ))
    assert client.get(BASE).json()["data"]["observations"] == []
    assert api(client, str(uuid4()))["reason"] == "market_no_eligible_assets"
    assert len(calls) == 2
