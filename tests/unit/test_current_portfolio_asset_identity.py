import json
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from steuerreport_v2.api.app import create_app
from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
from steuerreport_v2.contracts.pipeline import PipelineResult
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain import external_price_backfill as backfill
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder


AT = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
WSOL = "So11111111111111111111111111111111111111112"
NATIVE_ID = "coingecko:solana"
WRAPPED_ID = f"solana:{WSOL}"
OTHER_MINT = "7vfCXTUXx5WJV5JADk17DUJ4ksgau7utNKj4b963voxs"
ENDPOINT = "/api/v1/prices/backfill/current-portfolio"


def observe(store, asset, *, original=None, source="solana_rpc"):
    raw_id = None
    if original is not None:
        batch = store.create_import_batch(ImportBatchCreate(source=source))
        raw = store.add_raw_object(batch.batch_id, RawObjectCreate(payload_json=json.dumps(original)))
        raw_id = raw.raw_object_id
    return store.add_canonical_event(CanonicalEventCreate(
        source=source, source_ref=f"current-price-{uuid4()}", event_time=AT, event_type="transfer",
        asset=asset, quantity=Decimal("1"), account="synthetic-account", raw_object_id=raw_id,
    ))


@pytest.fixture
def current(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return AT.astimezone(tz) if tz else AT.replace(tzinfo=None)

    monkeypatch.setattr(backfill, "datetime", Clock)
    store = DuckDbStore(tmp_path / "store.duckdb")
    env = SimpleNamespace(
        store=store, client=TestClient(create_app(store)), calls=[], rebuilds=[],
        quotes={NATIVE_ID: {"symbol": "SOL", "price": "120"}, WRAPPED_ID: {"symbol": "SOL", "price": "121"}},
        during_request=lambda: None,
    )

    def handle(request):
        env.calls.append((request.url.host, request.url.path, dict(request.url.params)))
        env.during_request()
        if request.url.host == "api.coingecko.com" and request.url.path == "/api/v3/simple/price":
            return httpx.Response(200, json={"solana": {"eur": "100"}, "wrapped-solana": {"eur": "500"}})
        if request.url.host == "coins.llama.fi" and request.url.path.startswith("/prices/current/"):
            return httpx.Response(200, json={"coins": env.quotes})
        if request.url.host == "api.frankfurter.dev" and request.url.path == "/v1/latest":
            return httpx.Response(200, json={"base": "USD", "amount": 1, "date": "2026-12-08", "rates": {"EUR": "0.9"}})
        pytest.fail(f"unexpected provider request {request.url.host} {request.url.path}")

    def rebuild(_):
        env.rebuilds.append(True)
        return PipelineResult(normalized_events=0, balance_entries=0, flow_entries=0, tax_lines=0,
                              review_issues_open=0, allow_export=False)

    monkeypatch.setattr(backfill, "managed_client", lambda **kwargs: httpx.Client(transport=httpx.MockTransport(handle)))
    monkeypatch.setattr(backfill.PipelineService, "rebuild_all", rebuild)
    return env


def request_current(env, assets, *, dry_run=False, config=None, request_id=None):
    BalanceLedgerBuilder(env.store).rebuild()
    payload = {"assets": assets, "dry_run": dry_run, "request_id": request_id or str(uuid4())}
    if config is not None:
        payload["config_path"] = str(config)
    response = env.client.post(ENDPOINT, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def test_current_sol_and_wsol_use_distinct_provider_ids(current):
    observe(current.store, "SOL", original={"asset": "SOL", "event_type": "sol_transfer"})
    observe(current.store, "WSOL", original={"asset": "WSOL", "event_type": "token_transfer", "mint": WSOL})
    preview = request_current(current, ["SOL", "WSOL"], dry_run=True)
    assert {job["asset"]: job["provider_id"] for job in preview["data"]["jobs"]} == {
        "SOL": NATIVE_ID, "WSOL": WRAPPED_ID,
    }
    assert not current.calls and not current.store.list_price_points()
    result = request_current(current, ["SOL", "WSOL"])
    assert {job["asset"]: (job["provider_id"], Decimal(job["price_eur"])) for job in result["data"]["jobs"]} == {
        "SOL": (NATIVE_ID, Decimal("108")), "WSOL": (WRAPPED_ID, Decimal("108.9")),
    }
    assert {price.asset: price.price_eur for price in current.store.list_price_points()} == {
        "SOL": Decimal("108"), "WSOL": Decimal("108.9"),
    }
    assert current.rebuilds == [True]
    assert {path for host, path, _ in current.calls if host == "coins.llama.fi"} == {
        f"/prices/current/{NATIVE_ID},{WRAPPED_ID}",
    }
    assert [params["ids"] for host, _, params in current.calls if host == "api.coingecko.com"] == ["solana"]


def test_wrapped_current_quote_does_not_fall_back_to_symbol_mapping(current, tmp_path):
    config = tmp_path / "mapped.json"
    config.write_text(json.dumps({"assets": [{"symbol": "WSOL", "coingecko_id": "solana"}]}), encoding="utf-8")
    observe(current.store, "WSOL", original={"mint": WSOL})
    del current.quotes[WRAPPED_ID]
    result = request_current(current, ["WSOL"], config=config)["data"]
    assert result["jobs"][0]["provider_id"] == WRAPPED_ID
    assert result["jobs"][0]["status"] == "failed"
    assert not current.store.list_price_points() and not current.rebuilds
    assert current.calls == [("coins.llama.fi", f"/prices/current/{WRAPPED_ID}", {})]


@pytest.mark.parametrize(("scenario", "expected"), [
    ("wrapped_labeled_native", "price_mapping_identity_mismatch"),
    ("different_contracts", "asset_identity_conflict"),
    ("unproved_exchange", "price_mapping_exchange_evidence_missing"),
])
def test_ambiguous_current_asset_never_reaches_a_provider(current, tmp_path, scenario, expected):
    config = tmp_path / "mapped.json"
    config.write_text(json.dumps({"assets": [
        {"symbol": "SOL", "coingecko_id": "wrapped-solana", "defillama_id": WRAPPED_ID},
        {"symbol": "TOK", "defillama_id": WRAPPED_ID},
    ]}), encoding="utf-8")
    asset = "SOL" if scenario == "wrapped_labeled_native" else "TOK"
    observe(current.store, asset, original={"mint": WSOL})
    if scenario == "different_contracts":
        observe(current.store, asset, original={"network": "ethereum", "contract_address": "0x" + "1" * 40}, source="synthetic")
    elif scenario == "unproved_exchange":
        observe(current.store, asset, source="bitget", original={"asset": asset})
    result = request_current(current, [asset], config=config)
    job, = result["data"]["jobs"]
    assert (job["status"], job["reason"], job["additional_reasons"]) == (
        "skipped", "current_price_identity_unproved", [expected],
    )
    assert "current_price_identity_unproved" in {warning["code"] for warning in result["warnings"]}
    assert not current.calls and not current.store.list_price_points() and not current.rebuilds


def test_current_status_round_trips_identity_skip_and_rejects_unknown_detail(current):
    observe(current.store, "WSOL", original={"mint": WSOL})
    observe(current.store, "WSOL", source="bitget", original={"asset": "WSOL"})
    request_id = str(uuid4())
    response = request_current(current, ["WSOL"], request_id=request_id)
    result = response["data"]
    job, = result["jobs"]
    assert job["reason"] == "current_price_identity_unproved"
    assert job["additional_reasons"] == ["price_mapping_exchange_evidence_missing"]

    lookup = {"request_id": request_id}
    stored = current.client.post(f"{ENDPOINT}/status", json=lookup)
    assert stored.status_code == 200, stored.text
    assert stored.json()["data"]["status"] == "recorded"
    assert stored.json()["data"]["result"] == result
    assert {warning["code"] for warning in stored.json()["warnings"]} == {"current_price_identity_unproved"}

    job["additional_reasons"] = ["UNEXPECTED_PRIVATE_DETAIL"]
    with current.store.connect() as con:
        con.execute("update current_price_backfill_requests set result_json = ?", [json.dumps(result)])
    corrupt = current.client.post(f"{ENDPOINT}/status", json=lookup)
    assert corrupt.status_code == 500
    assert corrupt.json()["data"]["status"] == "unknown"
    assert "UNEXPECTED_PRIVATE_DETAIL" not in corrupt.text


def test_current_apply_rechecks_identity_changed_during_provider_call(current):
    observe(current.store, "WSOL", original={"mint": WSOL})

    def add_conflict():
        current.during_request = lambda: None
        observe(current.store, "WSOL", original={"mint": OTHER_MINT})

    current.during_request = add_conflict
    result = request_current(current, ["WSOL"])
    job, = result["data"]["jobs"]
    assert job["status"] == "skipped"
    assert "current_price_identity_changed" in job["additional_reasons"]
    assert current.calls[0][:2] == ("coins.llama.fi", f"/prices/current/{WRAPPED_ID}")
    assert result["data"]["pipeline_status"] == "not_started"
    assert not current.store.list_price_points() and not current.rebuilds


def test_current_cex_ticker_without_network_is_not_sent_to_provider(current):
    observe(current.store, "BTC", source="bitget", original={"asset": "BTC"})
    response = request_current(current, ["BTC"])
    row, = response["data"]["jobs"]
    assert row["status"] == "skipped"
    assert row["additional_reasons"] == ["price_mapping_exchange_evidence_missing"]
    assert not current.calls and not current.store.list_price_points() and not current.rebuilds


def test_current_operator_mapping_alone_never_creates_a_price(current):
    from steuerreport_v2.contracts.historical_prices import PriceMapping
    from steuerreport_v2.domain.historical_prices import HistoricalPriceService

    observe(current.store, "AMBIGUOUS", source="synthetic", original={"asset": "AMBIGUOUS"})
    HistoricalPriceService(current.store).save_mapping(PriceMapping(asset="AMBIGUOUS", coingecko_id="price-test"))
    result = request_current(current, ["AMBIGUOUS"])
    job, = result["data"]["jobs"]
    assert job["reason"] == "current_price_identity_unproved"
    assert job["additional_reasons"] == ["price_mapping_identity_unbound"]
    assert not current.calls and not current.rebuilds and not current.store.list_price_points()
