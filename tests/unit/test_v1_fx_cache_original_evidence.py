import base64
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal

import httpx
from fastapi.testclient import TestClient

from steuerreport_v2.api.app import create_app
from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore


CACHE_ROUTE = "/api/v1/prices/import/v1-fx-cache"


def test_v1_fx_original_preview_binds_both_originals_without_applying(tmp_path, monkeypatch):
    def no_network(*args, **kwargs):
        raise AssertionError("the original preview must use only supplied files")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_network)
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    day = datetime(2024, 1, 1, tzinfo=UTC)
    store.add_canonical_event(CanonicalEventCreate(
        source="synthetic", source_ref="first", event_type="reward",
        asset="BTC", quantity="1", event_time=day.replace(hour=12),
    ))
    cache = tmp_path / "synthetic.sqlite"
    with closing(sqlite3.connect(cache)) as con:
        con.execute("create table fx_cache (rate_date, base_ccy, quote_ccy, rate, source, source_rate_date)")
        con.executemany("insert into fx_cache values (?, ?, ?, ?, ?, ?)", [
            ("2024-01-01", "BTC", "USD", "100", "yahoo_finance_history:BTC-USD", "2024-01-01"),
            ("2023-12-29", "USD", "EUR", "0.900", "frankfurter_timeseries", "2023-12-29"),
        ])
        con.commit()

    client = TestClient(create_app(store))
    asset = {
        "chart": {
            "error": None,
            "result": [{
                "meta": {"symbol": "BTC-USD", "currency": "USD", "dataGranularity": "1d", "exchangeTimezoneName": "UTC"},
                "timestamp": [int(day.timestamp())],
                "indicators": {"quote": [{"close": [100]}]},
            }],
        },
    }
    fx = {"amount": 1.0, "base": "USD", "rates": {"2023-12-29": {"EUR": 0.9}}}
    candidate = client.post(CACHE_ROUTE + "/preview", json={"db_path": str(cache)}).json()["data"]
    assert candidate["importable_count"] == 1

    def encode(original):
        return base64.b64encode(json.dumps(original).encode()).decode()

    request = {
        "db_path": str(cache),
        "binding": candidate["binding"],
        "asset": "BTC",
        "price_date": day.date().isoformat(),
        "asset_original_base64": encode(asset),
        "fx_original_base64": encode(fx),
    }
    original_cache = cache.read_bytes()

    def post(**changes):
        return client.post(CACHE_ROUTE + "/evidence-preview", json={**request, **changes})

    def rejects(code, **changes):
        response = post(**changes)
        assert response.status_code == 409, response.text
        assert response.json()["errors"][0]["code"] == code

    first = post()
    assert first.status_code == 200, first.text
    result = first.json()["data"]
    assert result["binding"] == request["binding"]
    assert result["import_allowed"] is False
    assert Decimal(result["price_eur"]) == 90
    assert result["status"] == "original_values_match"
    assert result["asset_original"]["price_date"] == "2024-01-01"
    assert result["asset_original"]["price_observed_at"] is None
    assert result["asset_original"]["period"] == "utc_day_close"
    assert result["asset_original"]["price_usd"] == "100"
    assert result["fx_original"]["reference_date"] == "2023-12-29"
    assert result["fx_original"]["fx_observed_at"] is None
    assert result["fx_original"]["period"] == "fx_daily_reference"
    assert result["fx_original"]["usd_eur"] == "0.9"
    for kind in ("asset", "fx"):
        encoded = request[kind + "_original_base64"]
        assert result[kind + "_original"]["original_sha256"] == hashlib.sha256(base64.b64decode(encoded)).hexdigest()
    assert post().json()["data"] == result

    # Inhaltlich gleicher Kurs, aber eine andere Originaldatei bleibt am Hash erkennbar.
    reformatted = base64.b64encode(json.dumps(fx, indent=2).encode()).decode()
    proof = post(fx_original_base64=reformatted).json()["data"]
    assert proof["fx_original"]["original_sha256"] != result["fx_original"]["original_sha256"]
    assert proof["binding"] == result["binding"]

    yahoo = asset["chart"]["result"][0]
    yahoo["meta"]["symbol"] = "ETH-USD"
    rejects("v1_fx_cache_asset_original_unmatched", asset_original_base64=encode(asset))
    yahoo["meta"]["symbol"] = "BTC-USD"
    yahoo["meta"]["exchangeTimezoneName"] = "Europe/Berlin"
    rejects("v1_fx_cache_asset_original_unmatched", asset_original_base64=encode(asset))
    yahoo["meta"]["exchangeTimezoneName"] = "UTC"
    yahoo["indicators"]["quote"][0]["close"] = [101]
    rejects("v1_fx_cache_asset_original_value_changed", asset_original_base64=encode(asset))
    rejects("v1_fx_cache_fx_original_unmatched", fx_original_base64=encode({
        **fx, "rates": {"2024-01-02": {"EUR": 0.9}},
    }))
    rejects("v1_fx_cache_fx_original_value_changed", fx_original_base64=encode({
        **fx, "rates": {"2023-12-29": {"EUR": 0.91}},
    }))
    rejects("v1_fx_cache_fx_original_invalid", fx_original_base64="%%%%")
    invalid = post(asset_original_base64="synthetic-Overshared-input", unknown_field=True)
    assert invalid.status_code == 422
    assert invalid.json() == {"detail": "v1_fx_cache_evidence_request_invalid"}
    rejects("v1_fx_cache_evidence_basis_changed", db_path="~synthetic-missing-user/input.sqlite")

    assert client.post(CACHE_ROUTE, json={"db_path": str(cache)}).status_code == 409
    assert not store.list_price_points()
    assert cache.read_bytes() == original_cache

    store.add_canonical_event(CanonicalEventCreate(
        source="synthetic", source_ref="new-requirement", event_type="reward",
        asset="ETH", quantity="1", event_time=day.replace(hour=13),
    ))
    rejects("v1_fx_cache_evidence_basis_changed")
    revised_candidate = client.post(CACHE_ROUTE + "/preview", json={"db_path": str(cache)}).json()["data"]
    assert post(binding=revised_candidate["binding"]).status_code == 200
    request["binding"] = revised_candidate["binding"]

    with closing(sqlite3.connect(cache)) as con:
        con.execute("update fx_cache set rate = '102' where base_ccy = 'BTC'")
        con.commit()
    rejects("v1_fx_cache_evidence_basis_changed")
    assert not store.list_price_points()
