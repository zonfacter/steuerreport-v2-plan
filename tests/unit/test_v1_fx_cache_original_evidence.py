import base64
import hashlib
import io
import json
import sqlite3
import zipfile
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient

from steuerreport_v2.api.app import create_app
from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
from steuerreport_v2.contracts.tax_filing_snapshots import TaxFilingSnapshotCaptureRequest
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.as_of_price_gate import AsOfPriceGateService
from steuerreport_v2.domain.tax_filing_snapshots import TaxFilingSnapshotService
from steuerreport_v2.domain.tax_valuation import read_tax_valuation
from test_tax_filing_snapshots import _package


CACHE_ROUTE = "/api/v1/prices/import/v1-fx-cache"
HISTORY_ROUTE = "/api/v1/prices/historical"
# Response to https://api.frankfurter.dev/v1/2024-01-01?base=USD&symbols=EUR
FRANKFURTER_HOLIDAY_ORIGINAL = b'{"amount":1.0,"base":"USD","date":"2023-12-29","rates":{"EUR":0.90498}}'


def encode(original):
    return base64.b64encode(json.dumps(original).encode()).decode()


def _v1_fx_case(tmp_path, monkeypatch, symbol, payload):
    def no_network(*args, **kwargs):
        raise AssertionError("the original preview must use only supplied files")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_network)
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    day = datetime(2024, 1, 1, tzinfo=UTC)
    batch = store.create_import_batch(ImportBatchCreate(source="synthetic"))
    raw = store.add_raw_object(batch.batch_id, RawObjectCreate(payload_json=json.dumps(payload)))
    income = store.add_canonical_event(CanonicalEventCreate(
        source="synthetic", source_ref="first", event_type="reward",
        asset=symbol, quantity="1", event_time=day.replace(hour=12), raw_object_id=raw.raw_object_id,
    ))
    cache = tmp_path / "synthetic.sqlite"
    with closing(sqlite3.connect(cache)) as con:
        con.execute("create table fx_cache (rate_date, base_ccy, quote_ccy, rate, source, source_rate_date)")
        con.executemany("insert into fx_cache values (?, ?, ?, ?, ?, ?)", [
            ("2024-01-01", symbol, "USD", "100", f"yahoo_finance_history:{symbol}-USD", "2024-01-01"),
            ("2023-12-29", "USD", "EUR", "0.900", "frankfurter_timeseries", "2023-12-29"),
        ])
        con.commit()

    client = TestClient(create_app(store))
    asset = {
        "chart": {
            "error": None,
            "result": [{
                "meta": {"symbol": f"{symbol}-USD", "currency": "USD", "dataGranularity": "1d", "exchangeTimezoneName": "UTC"},
                "timestamp": [int(day.timestamp())],
                "indicators": {"quote": [{"close": [100]}]},
            }],
        },
    }
    fx = {"amount": 1.0, "base": "USD", "rates": {"2023-12-29": {"EUR": 0.9}}}
    candidate = client.post(CACHE_ROUTE + "/preview", json={"db_path": str(cache)}).json()["data"]
    assert candidate["importable_count"] == 1

    request = {
        "db_path": str(cache),
        "binding": candidate["binding"],
        "asset": symbol,
        "price_date": day.date().isoformat(),
        "asset_original_base64": encode(asset),
        "fx_original_base64": encode(fx),
    }
    return client, store, day, cache, income, asset, fx, request


@pytest.fixture
def v1_fx_case(tmp_path, monkeypatch):
    return _v1_fx_case(tmp_path, monkeypatch, "BTC", {"network": "bitcoin"})


def test_v1_fx_original_preview_binds_both_originals_without_applying(v1_fx_case):
    client, store, day, cache, _, asset, fx, request = v1_fx_case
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


def _confirmed_input(client, request):
    match = client.post(CACHE_ROUTE + "/evidence-preview", json=request)
    assert match.status_code == 200, match.text
    data = match.json()["data"]
    return {
        **request, "request_id": "d06b1506-9a9d-4c08-b739-854d915de770",
        "expected_asset_sha256": data["asset_original"]["original_sha256"],
        "expected_fx_sha256": data["fx_original"]["original_sha256"],
    }


@pytest.mark.parametrize(("symbol", "network", "single_day"), [
    ("BTC", "bitcoin", False),
    ("ETH", "ethereum", False),
    ("ETH", "ethereum", True),
    ("BCH", "bitcoin-cash", False),
    ("DOGE", "dogecoin", False),
    ("SOL", "solana", False),
], ids=["btc", "eth", "eth-frankfurter-single-day", "bch", "doge", "sol"])
def test_v1_fx_confirmed_preview_recalculates_once_and_preserves_old_package(
    tmp_path, monkeypatch, symbol, network, single_day,
):
    payload = {"network": network}
    if symbol == "ETH":
        payload.update(chain="eip155:1", chain_id=1, asset="ETH")
    client, store, day, cache, income, _, fx, request = _v1_fx_case(tmp_path, monkeypatch, symbol, payload)
    fx_rate = Decimal("0.9")
    if single_day:
        encoded_fx = base64.b64encode(FRANKFURTER_HOLIDAY_ORIGINAL).decode()
        unsupported = client.post(CACHE_ROUTE + "/evidence-preview", json={
            **request, "fx_original_base64": encoded_fx,
        })
        assert unsupported.status_code == 409, unsupported.text
        assert unsupported.json()["errors"][0]["code"] == "v1_fx_cache_fx_original_unmatched"
        fx = json.loads(FRANKFURTER_HOLIDAY_ORIGINAL)
        fx_rate = Decimal("0.90498")
        with closing(sqlite3.connect(cache)) as con:
            con.execute(
                "update fx_cache set rate_date = ?, rate = ?, source = 'frankfurter' where base_ccy = 'USD'",
                [day.date().isoformat(), str(fx_rate)],
            )
            con.commit()
        candidate = client.post(CACHE_ROUTE + "/preview", json={"db_path": str(cache)}).json()["data"]
        assert candidate["importable_count"] == 1
        request["binding"] = candidate["binding"]
        request["fx_original_base64"] = encoded_fx
        matched = client.post(CACHE_ROUTE + "/evidence-preview", json=request)
        assert matched.status_code == 200, matched.text
        for change, code in (
            ({"date": "2024-01-02"}, "v1_fx_cache_fx_original_unmatched"),
            ({"date": "2023-12-28"}, "v1_fx_cache_fx_original_value_changed"),
            ({"rates": {"EUR": 0.90497}}, "v1_fx_cache_fx_original_value_changed"),
            ({"start_date": "2023-12-29"}, "v1_fx_cache_fx_original_unmatched"),
        ):
            mismatch = client.post(CACHE_ROUTE + "/evidence-preview", json={
                **request, "fx_original_base64": encode({**fx, **change}),
            })
            assert mismatch.status_code == 409, mismatch.text
            assert mismatch.json()["errors"][0]["code"] == code
    snapshots = TaxFilingSnapshotService(store)
    package = _package(2023)
    saved = snapshots.capture_package(year=2023, package_bytes=package,
        request=TaxFilingSnapshotCaptureRequest(state="reference"), source_kind="test").snapshot
    before_snapshot = snapshots.get(saved.snapshot_id)

    submit = _confirmed_input(client, request)
    bad_fx = {**submit, "fx_original_base64": base64.b64encode(json.dumps(fx, indent=2).encode()).decode()}
    mismatched = client.post(HISTORY_ROUTE + "/v1-fx-previews", json=bad_fx)
    assert mismatched.status_code == 409
    assert mismatched.json()["errors"][0]["code"] == "historical_price_v1_originals_changed"
    response = client.post(HISTORY_ROUTE + "/v1-fx-previews", json=submit)
    assert response.status_code == 200, response.text
    preview = response.json()["data"]
    checks = preview["v1_fx_evidence"]
    assert preview["status"] == "ready" and preview["requests_started"] == 0
    assert not preview["writes_financial_data"] and not store.list_price_points()
    assert checks["asset_original"]["provider_id"] == f"{symbol}-USD"
    assert preview["rows"][0]["asset"] == symbol
    assert preview["rows"][0]["native_network"] == network
    assert preview["rows"][0]["identity_basis"] == "original_native_network"
    assert str(cache) not in response.text and submit["asset_original_base64"] not in response.text
    assert checks["asset_original"]["price_observed_at"] is checks["fx_original"]["fx_observed_at"] is None
    assert preview["rows"][0]["valuation_origin"]["price_observed_at"] is None
    assert preview["rows"][0]["valuation_origin"]["fx_date"] == "2023-12-29"
    preview_route = f"{HISTORY_ROUTE}/previews/{preview['id']}"
    report_response = client.get(preview_route + "/report.zip")
    assert report_response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(report_response.content)) as report:
        assert b"utc_daily_reference" in report.read("2024/preise.csv")
        assert str(cache).encode() not in report.read("report.json")

    apply = {
        "preview_sha256": preview["preview_sha256"], "actor": "Synthetische Prüfung",
        "confirm_prices": True, "confirm_recalculation": True,
    }
    response = client.post(preview_route + "/apply", json={**apply, "confirm_prices": False})
    assert response.status_code == 422 and not store.list_price_points()
    response = client.post(preview_route + "/apply", json={**apply, "preview_sha256": "0" * 64})
    assert response.status_code == 409 and not store.list_price_points()

    private_doc = store.path.parent / "historical_prices" / preview["id"] / "request.json"
    original_request_doc = private_doc.read_bytes()
    private_doc.chmod(0o600)
    obsolete = json.loads(original_request_doc)
    obsolete["binding"]["sqlite_snapshot_sha256"] = "0" * 64
    private_doc.write_text(json.dumps(obsolete), encoding="utf-8")
    response = client.post(preview_route + "/apply", json=apply)
    assert response.status_code == 409
    assert response.json()["errors"][0]["code"] == "historical_price_evidence_changed"
    private_doc.write_bytes(original_request_doc)

    stored_original = store.path.parent / "historical_prices/evidence" / (submit["expected_asset_sha256"] + ".body")
    original_bytes = stored_original.read_bytes()
    stored_original.chmod(0o600)
    stored_original.write_bytes(b"synthetic-changed")
    response = client.post(preview_route + "/apply", json=apply)
    assert response.status_code == 409 and not store.list_price_points()
    assert response.json()["errors"][0]["code"] == "historical_price_evidence_changed"
    stored_original.write_bytes(original_bytes)

    original_cache = cache.read_bytes()
    with closing(sqlite3.connect(cache)) as con:
        con.execute("update fx_cache set rate = '102' where base_ccy = ?", [symbol])
        con.commit()
    response = client.post(preview_route + "/apply", json=apply)
    assert response.status_code == 409 and not store.list_price_points()
    assert response.json()["errors"][0]["code"] == "v1_fx_cache_evidence_basis_changed"
    cache.write_bytes(original_cache)

    applied = client.post(preview_route + "/apply", json=apply)
    assert applied.status_code == 200, applied.text
    assert applied.json()["data"]["applied"]
    assert client.post(preview_route + "/apply", json=apply).json()["data"] == applied.json()["data"]
    assert client.get(preview_route).json()["data"]["applied"]
    assert client.post(HISTORY_ROUTE + "/v1-fx-previews", json=submit).json()["data"]["applied"]
    changed_request = client.post(HISTORY_ROUTE + "/v1-fx-previews", json=bad_fx | {
        "expected_fx_sha256": hashlib.sha256(base64.b64decode(bad_fx["fx_original_base64"])).hexdigest(),
    })
    assert changed_request.status_code == 409
    assert changed_request.json()["errors"][0]["code"] == "historical_price_request_conflict"
    duplicate = client.post(HISTORY_ROUTE + "/v1-fx-previews", json={
        **submit, "request_id": "d06b1506-9a9d-4c08-b739-854d915de771",
    })
    assert duplicate.status_code == 409
    price, = store.list_price_points()
    expected_eur = Decimal(100) * fx_rate
    assert price.asset == symbol and price.price_eur == expected_eur and len(store.list_review_decisions()) == 1
    acquired, = read_tax_valuation(store, income.event_id).entries
    assert acquired.price_id == price.price_id and acquired.amount_eur == expected_eur
    assert acquired.price_observed_at is None and acquired.price_original_currency == "USD"
    assert acquired.fx_rate_to_eur == fx_rate
    if single_day:
        original_fx = store.path.parent / "historical_prices/evidence" / (submit["expected_fx_sha256"] + ".body")
        assert original_fx.read_bytes() == FRANKFURTER_HOLIDAY_ORIGINAL
        reopened, = DuckDbStore(store.path).list_price_points()
        assert reopened.price_id == price.price_id and reopened.price_eur == expected_eur
    assert acquired.source_sha256 == [submit["expected_asset_sha256"], submit["expected_fx_sha256"]]
    report = client.get(preview_route + f"/prices/{price.price_id}/evidence")
    assert report.status_code == 200, report.text
    linked = report.json()["data"]["originals"]
    assert {item["sha256"] for item in linked} == set(acquired.source_sha256)
    for item in linked:
        content = client.get(item["download_url"])
        assert content.status_code == 200
        assert hashlib.sha256(content.content).hexdigest() == item["sha256"]
    gate = AsOfPriceGateService(store).report(as_of=day.replace(hour=13))
    candidate, = [row for row in gate.candidates if row.asset == symbol]
    assert not gate.strict_ready and not candidate.price_time.strict_eligible
    assert candidate.price_time.reference_kind == "daily_reference_candidate"
    assert snapshots.get(saved.snapshot_id) == before_snapshot
    assert snapshots.read_package(saved.snapshot_id) == package
    assert cache.read_bytes() == original_cache


def test_v1_fx_confirmed_preview_rejects_unproven_asset_and_changed_need(v1_fx_case):
    client, store, day, _, _, _, _, request = v1_fx_case
    submit = _confirmed_input(client, request)
    preview = client.post(HISTORY_ROUTE + "/v1-fx-previews", json=submit)
    assert preview.status_code == 200, preview.text
    store.add_canonical_event(CanonicalEventCreate(
        source="synthetic", source_ref="unbound", event_type="reward",
        asset="BTC", quantity="1", event_time=day.replace(hour=13),
    ))
    preview_route = f"{HISTORY_ROUTE}/previews/{submit['request_id']}"
    response = client.post(preview_route + "/apply", json={
        "preview_sha256": preview.json()["data"]["preview_sha256"], "actor": "Synthetische Prüfung",
        "confirm_prices": True, "confirm_recalculation": True,
    })
    assert response.status_code == 409
    assert response.json()["errors"][0]["code"] == "v1_fx_cache_evidence_basis_changed"
    refreshed = client.post(CACHE_ROUTE + "/preview", json={"db_path": submit["db_path"]}).json()["data"]
    response = client.post(HISTORY_ROUTE + "/v1-fx-previews", json={
        **submit, "binding": refreshed["binding"], "request_id": "d06b1506-9a9d-4c08-b739-854d915de775",
    })
    assert response.status_code == 409
    assert response.json()["errors"][0]["code"] == "historical_price_v1_identity_unproved"
    assert not store.list_price_points()


@pytest.mark.parametrize("payload", [
    {"network": "ethereum", "asset": "WETH"},
    {"network": "ethereum", "contract_address": "0x" + "e" * 40},
    {"network": "polygon"},
    {"network": "ethereum", "chain": "polygon"},
    {"network": "ethereum", "chain_id": 137},
    {"network": "ethereum", "token_standard": "ERC-20"},
    {"asset": "ETH"},
], ids=["wrapped-symbol", "contract", "wrong-network", "conflict", "foreign-chain-id", "token-standard", "missing-network"])
def test_v1_fx_eth_rejects_ambiguous_or_nonnative_original(tmp_path, monkeypatch, payload):
    client, store, _, _, _, _, _, request = _v1_fx_case(tmp_path, monkeypatch, "ETH", payload)
    submit = _confirmed_input(client, request)
    response = client.post(HISTORY_ROUTE + "/v1-fx-previews", json=submit)
    assert response.status_code == 409, response.text
    assert response.json()["errors"][0]["code"] in {
        "historical_price_v1_identity_unproved", "historical_price_v1_need_not_open",
    }
    wrapped = client.post(HISTORY_ROUTE + "/v1-fx-previews", json={**submit, "asset": "WETH"})
    assert wrapped.status_code == 409
    assert wrapped.json()["errors"][0]["code"] == "historical_price_v1_asset_unsupported"
    assert not store.list_price_points() and not store.list_review_decisions()


@pytest.mark.parametrize("fee_symbol", ["ETH", "WETH"], ids=["same-native-fee", "wrapped-fee"])
def test_v1_fx_eth_checks_quote_and_fee_originals_for_same_day(tmp_path, monkeypatch, fee_symbol):
    client, store, day, _, _, _, _, request = _v1_fx_case(tmp_path, monkeypatch, "ETH", {"network": "ethereum"})
    batch = store.create_import_batch(ImportBatchCreate(source="synthetic", filename="eth-rollen"))
    raw = store.add_raw_object(batch.batch_id, RawObjectCreate(payload_json=json.dumps({
        "quote_network": "eth", "quote_asset": "ETH", "fee_network": "ethereum",
        "fee_asset": fee_symbol, "network": "bitcoin",
    })))
    store.add_canonical_event(CanonicalEventCreate(
        source="synthetic", source_ref="quote-and-fee", event_type="trade",
        asset="BTC", quantity="-0.01", quote_asset="ETH", quote_quantity="1",
        fee_asset="ETH", fee_quantity="0.05", event_time=day.replace(hour=13), raw_object_id=raw.raw_object_id,
    ))
    candidate = client.post(CACHE_ROUTE + "/preview", json={"db_path": request["db_path"]}).json()["data"]
    assert sum(row["asset"] == "ETH" for row in candidate["importable"]) > 1
    submit = _confirmed_input(client, {**request, "binding": candidate["binding"]})
    response = client.post(HISTORY_ROUTE + "/v1-fx-previews", json=submit)
    if fee_symbol == "ETH":
        assert response.status_code == 200, response.text
        assert response.json()["data"]["prices_count"] == 1
    else:
        assert response.status_code == 409, response.text
        assert response.json()["errors"][0]["code"] == "historical_price_v1_identity_unproved"
    assert not store.list_price_points() and not store.list_review_decisions()


def test_v1_fx_different_eth_cache_rates_still_require_review(tmp_path, monkeypatch):
    client, store, _, cache, _, _, _, request = _v1_fx_case(tmp_path, monkeypatch, "ETH", {"network": "ethereum"})
    with closing(sqlite3.connect(cache)) as con:
        con.execute("insert into fx_cache values (?, ?, ?, ?, ?, ?)",
                    ("2024-01-01", "ETH", "USD", "101", "yahoo_finance_history:ETH-USD", "2024-01-01"))
        con.commit()
    candidate = client.post(CACHE_ROUTE + "/preview", json={"db_path": str(cache)}).json()["data"]
    assert candidate["importable_count"] == 0
    assert candidate["missing"][0]["reason"] == "asset_usd_ambiguous"
    response = client.post(CACHE_ROUTE + "/evidence-preview", json={**request, "binding": candidate["binding"]})
    assert response.status_code == 409
    assert response.json()["errors"][0]["code"] == "v1_fx_cache_evidence_candidate_missing"
    assert not store.list_price_points()
