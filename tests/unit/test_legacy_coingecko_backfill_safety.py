import importlib.util
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest
import httpx

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/backfill_coingecko_prices_v2.py"
SPEC = importlib.util.spec_from_file_location("backfill_coingecko_prices_v2", SCRIPT)
legacy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(legacy)


def test_execute_rejected_before_database_or_network(monkeypatch):
    monkeypatch.setattr("sys.argv", ["backfill", "--execute"])

    def unexpected(*args, **kwargs):
        raise AssertionError("no database or provider access allowed")

    monkeypatch.setattr(legacy, "DuckDbStore", unexpected)
    monkeypatch.setattr(legacy.httpx, "get", unexpected)
    with pytest.raises(SystemExit, match="--execute gesperrt"):
        legacy.main()


def test_history_request_uses_utc_iso_date_and_reference_midnight(monkeypatch):
    captured = {}

    def get(url, **kwargs):
        captured.update(url=url, **kwargs)
        return httpx.Response(
            200, request=httpx.Request("GET", url),
            content=b'{"id":"example","market_data":{"current_price":{"eur":12.3456789123456789}}}',
        )

    monkeypatch.setattr(legacy.httpx, "get", get)
    event = datetime(2025, 7, 2, 1, tzinfo=timezone(timedelta(hours=2)))
    value, timestamp, source = legacy._fetch_price_eur(
        coin_id="example", event_time=event, timeout=5, allow_current_fallback=False
    )
    assert captured["params"]["date"] == "2025-07-01"
    assert value == Decimal("12.3456789123456789")
    assert timestamp == datetime(2025, 7, 1, tzinfo=timezone.utc)
    assert source == legacy.COINGECKO_SOURCE


def test_history_error_does_not_silently_use_current_price(monkeypatch):
    request = httpx.Request("GET", "https://example.invalid/history")
    response = httpx.Response(429, request=request)

    def fail(*args, **kwargs):
        raise httpx.HTTPStatusError("limited", request=request, response=response)

    monkeypatch.setattr(legacy, "_fetch_history_price_eur", fail)
    monkeypatch.setattr(
        legacy, "_fetch_current_price_eur", lambda **kwargs: pytest.fail("unexpected fallback")
    )
    with pytest.raises(httpx.HTTPStatusError):
        legacy._fetch_price_eur(
            coin_id="example", event_time=datetime(2025, 1, 1, tzinfo=timezone.utc),
            timeout=5, allow_current_fallback=False,
        )


@pytest.mark.parametrize("identity", [{}, {"id": None}, {"id": 123}, {"id": "other"}])
def test_unproven_history_identity_cannot_return_a_candidate_or_fall_back(monkeypatch, identity):
    request = httpx.Request("GET", "https://api.coingecko.com/api/v3/coins/example/history")
    response = httpx.Response(200, request=request, json={
        **identity, "market_data": {"current_price": {"eur": "12.5"}},
    })
    monkeypatch.setattr(legacy.httpx, "get", lambda *args, **kwargs: response)
    monkeypatch.setattr(legacy, "_fetch_current_price_eur", lambda **kwargs: pytest.fail("unexpected fallback"))
    with pytest.raises(ValueError, match="^historical_price_identity_mismatch$"):
        legacy._fetch_price_eur(
            coin_id="example", event_time=datetime(2025, 1, 1, tzinfo=timezone.utc),
            timeout=5, allow_current_fallback=True,
        )


@pytest.mark.parametrize("status", [401, 403, 404, 429])
def test_current_price_fallback_requires_explicit_permission(monkeypatch, status):
    request = httpx.Request("GET", "https://example.invalid/history")
    response = httpx.Response(status, request=request)

    def fail(*args, **kwargs):
        raise httpx.HTTPStatusError("provider error", request=request, response=response)

    monkeypatch.setattr(legacy, "_fetch_history_price_eur", fail)
    monkeypatch.setattr(legacy, "_fetch_current_price_eur", lambda **kwargs: Decimal("9"))
    price, _, source = legacy._fetch_price_eur(
        coin_id="example", event_time=datetime(2025, 1, 1, tzinfo=timezone.utc),
        timeout=5, allow_current_fallback=True,
    )
    assert price == Decimal("9")
    assert source == legacy.COINGECKO_CURRENT_SOURCE


def test_server_error_does_not_trigger_fallback_even_when_enabled(monkeypatch):
    request = httpx.Request("GET", "https://example.invalid/history")
    response = httpx.Response(500, request=request)
    monkeypatch.setattr(legacy.httpx, "get", lambda *args, **kwargs: response)
    monkeypatch.setattr(
        legacy, "_fetch_current_price_eur", lambda **kwargs: pytest.fail("unexpected fallback")
    )
    with pytest.raises(httpx.HTTPStatusError):
        legacy._fetch_price_eur(
            coin_id="example", event_time=datetime(2025, 1, 1, tzinfo=timezone.utc),
            timeout=5, allow_current_fallback=True,
        )


def test_dry_run_identifies_candidate_without_migrating_legacy_database(monkeypatch, capsys, tmp_path):
    timestamp = datetime(2025, 1, 1, tzinfo=timezone.utc)
    db_path = tmp_path / "legacy.duckdb"
    with duckdb.connect(str(db_path)) as connection:
        connection.execute("create table schema_meta(key varchar, value varchar)")
        connection.execute("insert into schema_meta values ('schema_version', '1')")
        connection.execute("create table balance_ledger(account varchar, asset varchar, delta_quantity decimal(38,18))")
        connection.execute("insert into balance_ledger values ('synthetic', 'LINK', 1)")
        connection.execute("create table price_ledger(asset varchar)")
        connection.execute(
            "create table canonical_events(account varchar, asset varchar, quote_asset varchar, "
            "fee_asset varchar, event_time timestamp)"
        )
        connection.execute("insert into canonical_events values ('synthetic', 'LINK', null, null, ?)",
                           [timestamp.replace(tzinfo=None)])
    original = db_path.read_bytes()
    monkeypatch.setattr("sys.argv", ["backfill", "--db", str(db_path)])
    monkeypatch.setattr(legacy, "_fetch_price_eur", lambda **kwargs: (
        Decimal("1.25"), timestamp, legacy.COINGECKO_SOURCE
    ))
    legacy.main()
    output = json.loads(capsys.readouterr().out)
    assert output["mode"] == "dry-run"
    assert output["targets"][0]["status"] == "candidate_unverified"
    assert output["targets"][0]["price_at_is_verified"] is False
    assert output["targets"][0]["price_reference_kind"] == "daily_reference_candidate"
    assert output["ready"] == output["created"] == 0
    assert output["candidates_unverified"] == 1
    assert output["pipeline"] is None
    assert db_path.read_bytes() == original


def test_dry_run_rejects_missing_database_without_creating_parent(monkeypatch, capsys, tmp_path):
    db_path = tmp_path / "unused" / "new.duckdb"
    monkeypatch.setattr("sys.argv", ["backfill", "--db", str(db_path)])
    with pytest.raises(SystemExit) as failure:
        legacy.main()
    assert failure.value.code == 2
    assert "vorhandene Datenbankdatei" in capsys.readouterr().err
    assert not db_path.parent.exists()
