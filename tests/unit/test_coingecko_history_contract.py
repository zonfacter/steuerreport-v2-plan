from contextlib import nullcontext
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from steuerreport_v2.contracts.prices import PricePointCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.external_price_backfill import (
    HISTORICAL_PRICE_IDENTITY_MISMATCH,
    CoinGeckoHistoryIdentityMismatch,
    ExternalPriceBackfillService,
    backfill_result_warnings,
)
from steuerreport_v2.domain.historical_fx import FxReference
from steuerreport_v2.domain.pipeline import PipelineService
from steuerreport_v2.domain.valuation import PriceCoverageService


def test_legacy_coingecko_history_uses_documented_iso_date() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200, content=b'{"id":"synthetic-coin","market_data":{"current_price":{"usd":12.123456789123456789}}}',
        )

    service = object.__new__(ExternalPriceBackfillService)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        value = service._fetch_coingecko_history_price(client, "synthetic-coin", "2025-02-03")

    assert value == Decimal("12.123456789123456789")
    assert len(calls) == 1
    assert calls[0].url.path == "/api/v3/coins/synthetic-coin/history"
    assert calls[0].url.params["date"] == "2025-02-03"
    assert calls[0].url.params["localization"] == "false"


def test_legacy_coingecko_history_keeps_rate_limit_as_missing() -> None:
    service = object.__new__(ExternalPriceBackfillService)
    with httpx.Client(transport=httpx.MockTransport(lambda _request: httpx.Response(429))) as client:
        value = service._fetch_coingecko_history_price(client, "synthetic-coin", "2025-02-03")

    assert value == Decimal("0")


@pytest.mark.parametrize("identity", [{}, {"id": None}, {"id": 123}, {"id": "different-coin"}])
def test_legacy_coingecko_history_rejects_unproven_response_identity(identity):
    payload = {**identity, "market_data": {"current_price": {"usd": "12.5"}}}
    service = object.__new__(ExternalPriceBackfillService)
    with httpx.Client(transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=payload))) as client:
        with pytest.raises(CoinGeckoHistoryIdentityMismatch, match=HISTORICAL_PRICE_IDENTITY_MISMATCH):
            service._fetch_coingecko_history_price(client, "synthetic-coin", "2025-02-03")


def test_legacy_coingecko_history_rejects_non_iso_date_before_provider_access():
    service = object.__new__(ExternalPriceBackfillService)
    transport = httpx.MockTransport(lambda _request: pytest.fail("invalid date must not reach provider"))
    with httpx.Client(transport=transport) as client:
        with pytest.raises(ValueError):
            service._fetch_coingecko_history_price(client, "synthetic-coin", "03-02-2025")


def test_direct_backfill_journals_wrong_coin_without_fallback_writes_or_recalculation(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    store.add_price_point(PricePointCreate(
        asset="OTHER", price_eur=Decimal("3"), priced_at=datetime(2025, 2, 1, tzinfo=timezone.utc), source="fixture",
    ))
    original_prices = store.list_price_points()
    config = tmp_path / "prices.json"
    config.write_text('{"assets":[{"symbol":"SYNTH","coingecko_id":"synthetic-coin","defillama_id":"fixture:token"}]}')
    reference = FxReference(Decimal("0.9"), date(2025, 2, 2), "USD", "EUR", Decimal("0.9"), "fixture")
    requirement = SimpleNamespace(asset="SYNTH", price_date=date(2025, 2, 3))
    monkeypatch.setattr(PriceCoverageService, "requirements", lambda self: SimpleNamespace(requirements=[requirement]))
    monkeypatch.setattr(ExternalPriceBackfillService, "_timed_usd_eur_reference", lambda self, *args: reference)
    monkeypatch.setattr(PipelineService, "rebuild_all", lambda self: pytest.fail("a rejected price must not trigger recalculation"))

    def handler(request):
        assert request.url.host == "api.coingecko.com"  # No fallback to a different provider on an identity error.
        assert request.url.params["date"] == "2025-02-03"
        return httpx.Response(200, json={"id": "unrequested-coin", "market_data": {"current_price": {"usd": "12.5"}}})

    request_id = str(uuid4())
    service = ExternalPriceBackfillService(store)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(
            "steuerreport_v2.domain.external_price_backfill.managed_client", lambda **kwargs: nullcontext(client),
        )
        result = service.run(
            config_path=str(config), v1_fx_db_path=str(tmp_path / "unused.sqlite"), provider="auto",
            assets_filter=[], max_requests=1, timeout_seconds=5, confidence=Decimal("1"),
            dry_run=False, request_id=request_id,
        )

    assert result.failed == result.attempted == 1
    assert result.imported_prices == 0 and result.stored_price_ids == [] and result.pipeline_status == "not_started"
    job, = result.jobs
    assert job.status == "failed" and job.reason == HISTORICAL_PRICE_IDENTITY_MISMATCH
    assert job.provider_id == "synthetic-coin"
    assert HISTORICAL_PRICE_IDENTITY_MISMATCH in {warning.code for warning in backfill_result_warnings(result)}
    assert store.list_price_points() == original_prices
    recorded = service.historical_request_status(request_id)
    assert recorded.status == "recorded"
    assert recorded.result is not None and recorded.result.jobs == result.jobs
