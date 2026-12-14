"""Original- und Zuordnungsgrenzen für native Kurse und deren Fremdwährungen."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from steuerreport_v2.contracts.historical_prices import HistoricalPriceQuery, PriceMapping
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.asset_identity import AssetIdentityIndex, identity_from_payload
from steuerreport_v2.domain.historical_prices import HistoricalPriceService
from steuerreport_v2.domain.v1_fx_cache_evidence import _frankfurter_reference, _yahoo_day_close
from steuerreport_v2.domain.v1_fx_cache_importer import V1FxCacheEvidenceError

from test_token_identity_conversion import event
from test_v1_fx_cache_original_evidence import CACHE_ROUTE, HISTORY_ROUTE, _confirmed_input, _v1_fx_case, encode


DAY = date(2024, 1, 1)
CONTRACT = "0x" + "c" * 40


@pytest.mark.parametrize("role,prefix", [("asset", ""), ("quote_asset", "quote_"), ("fee_asset", "fee_")])
@pytest.mark.parametrize("claim", [
    {"tokenAddress": "0x" + "a" * 40},
    {"chainId": 137},
    {"is_native": True},
])
def test_contract_original_checks_contradictory_role_aliases(role, prefix, claim):
    fields = {"network": "ethereum", "contract_address": CONTRACT, **claim}
    payload = {prefix + key: value for key, value in fields.items()}
    with pytest.raises(ValueError, match="asset_identity_conflict"):
        identity_from_payload(payload, role=role, source="synthetic", quantity=Decimal(1))


@pytest.mark.parametrize("scope", ["all_observed", "tax_required"])
def test_cex_ticker_cannot_inherit_native_bitcoin_or_operator_id(tmp_path, scope):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    event(store, "exchange", "BTC", "1", {"asset": "BTC"}, kind="reward", source="bitget")
    service = HistoricalPriceService(store)
    query = HistoricalPriceQuery(assets=["BTC"], scope=scope, provider="coingecko")
    for operator in (False, True):
        if operator:
            service.save_mapping(PriceMapping(asset="BTC", coingecko_id="bitcoin"))
        row, = service.plan(query)["rows"]
        assert (row["status"], row["reason"]) == ("blocked", "price_mapping_exchange_evidence_missing")
    assert not store.list_price_points() and not store.list_review_decisions()


@pytest.mark.parametrize("asset", ["BTC", "OTHER"])
def test_native_and_contract_cannot_share_coin_id_across_filtered_inventory(tmp_path, asset):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    event(store, "native", "BTC", "1", {"network": "bitcoin", "asset": "BTC"}, kind="reward", year=2024)
    event(store, "token", "OTHER", "1", {"network": "ethereum", "contract_address": CONTRACT},
          kind="reward", year=2025)
    service = HistoricalPriceService(store)
    service.save_mapping(PriceMapping(asset="OTHER", network="ethereum", contract_address=CONTRACT,
                                      coingecko_id="bitcoin"))
    query = HistoricalPriceQuery(year=2024 if asset == "BTC" else 2025, assets=[asset],
                                 scope="all_observed", provider="coingecko")
    row, = service.plan(query)["rows"]
    assert (row["status"], row["reason"]) == ("blocked", "price_mapping_provider_id_conflict")
    assert AssetIdentityIndex(store).has_conflicting_coingecko_ids(service.mappings(), {"bitcoin"})


def test_native_sol_uses_direct_identity_and_wrapped_uses_mint(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    mint = "So11111111111111111111111111111111111111112"
    event(store, "native", "SOL", "1", {"asset": "SOL", "network": "solana", "is_native": True},
          source="solana_rpc", kind="reward")
    event(store, "wrapped", "WSOL", "1", {"asset": "WSOL", "mint": mint},
          source="solana_rpc", kind="reward")
    service = HistoricalPriceService(store)
    for scope in ("all_observed", "tax_required"):
        rows = service.plan(HistoricalPriceQuery(scope=scope))["rows"]
        assert {row["asset"]: (row["status"], row["provider_id"]) for row in rows} == {
            "SOL": ("planned", "coingecko:solana"), "WSOL": ("planned", "solana:" + mint),
        }
        native = next(row for row in rows if row["asset"] == "SOL")
        assert not native.get("mint") and native["identity_basis"] == "original_native_network"


@pytest.mark.parametrize("claim", [
    {"isWrapped": True}, {"tokenStandard": "ERC-20"}, {"isNative": False}, {"mintAddress": "other"},
])
def test_native_purchase_rejects_non_native_claim_even_with_matching_ticker(tmp_path, monkeypatch, claim):
    client, store, _, _, _, _, _, request = _v1_fx_case(
        tmp_path, monkeypatch, "ETH", {"network": "ethereum", **claim},
    )
    submit = _confirmed_input(client, request)
    response = client.post(HISTORY_ROUTE + "/v1-fx-previews", json=submit)
    assert response.status_code == 409, response.text
    assert response.json()["errors"][0]["code"] in {
        "historical_price_v1_need_not_open", "historical_price_v1_identity_unproved",
    }
    assert not store.list_price_points() and not store.list_review_decisions()


@pytest.mark.parametrize("period", [
    {"start_date": "2023-12-30", "end_date": "2024-01-01"},
    {"start_date": "2023-12-28"},
    {"start_date": "2023-12-31", "end_date": "2023-12-28"},
    {"start_date": "20231229", "end_date": "2024-01-01"},
    {"end_date": "2023-12-28"},
    {"rates": {"20231229": {"EUR": 1}}},
])
def test_fx_series_must_agree_with_declared_period(period):
    fx = {"amount": 1, "base": "USD", "rates": {"2023-12-29": {"EUR": 1}}, **period}
    with pytest.raises(V1FxCacheEvidenceError, match="v1_fx_cache_fx_original_unmatched"):
        _frankfurter_reference(fx, DAY, "frankfurter_timeseries")


def test_fx_series_uses_real_reference_day_within_original_period():
    fx = {"amount": 1, "base": "USD", "rates": {"2023-12-29": {"EUR": Decimal("0.9")}},
          "start_date": "2023-12-28", "end_date": "2024-01-01"}
    quote = _frankfurter_reference(fx, DAY, "frankfurter_timeseries")
    assert quote.reference_date == date(2023, 12, 29)
    assert quote.rate_eur_per_usd == Decimal("0.9")


def test_yahoo_daily_bucket_does_not_accept_a_different_instrument_type():
    chart = {"chart": {"error": None, "result": [{
        "meta": {"currency": "USD", "symbol": "BTC-USD", "instrumentType": "EQUITY",
                 "exchangeTimezoneName": "UTC", "dataGranularity": "1d"},
        "timestamp": [int(datetime(2024, 1, 1, tzinfo=UTC).timestamp())],
        "indicators": {"quote": [{"close": [100]}]},
    }]}}
    with pytest.raises(V1FxCacheEvidenceError, match="v1_fx_cache_asset_original_unmatched"):
        _yahoo_day_close(chart, "BTC-USD", DAY)


def test_cache_malformed_metadata_returns_fixed_error_without_echo(tmp_path, monkeypatch):
    client, store, _, _, _, asset, _, request = _v1_fx_case(tmp_path, monkeypatch, "BTC", {"network": "bitcoin"})
    asset["chart"]["result"][0]["meta"] = ["SYNTHETIC_PRIVATE_INPUT"]
    response = client.post(CACHE_ROUTE + "/evidence-preview",
                           json={**request, "asset_original_base64": encode(asset)})
    assert response.status_code == 409
    assert response.json()["errors"][0]["code"] == "v1_fx_cache_asset_original_unmatched"
    assert "SYNTHETIC_PRIVATE_INPUT" not in response.text
    assert not store.list_price_points() and not store.list_review_decisions()


def test_native_exchange_original_enables_only_matching_id(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    event(store, "verified", "BTC", "1", {"network": "bitcoin", "asset": "BTC"},
          kind="reward", source="bitget")
    service = HistoricalPriceService(store)
    query = HistoricalPriceQuery(assets=["BTC"], scope="all_observed", provider="coingecko")
    first = service.plan(query)
    row, = first["rows"]
    assert row["status"] == "planned" and row["provider_id"] == "bitcoin"
    assert row["native_network"] == "bitcoin" and row["identity_basis"] == "original_native_network"
    service.save_mapping(PriceMapping(asset="BTC", coingecko_id="wrapped-bitcoin"))
    changed = service.plan(query)
    unbound, = changed["rows"]
    assert changed["plan_sha256"] != first["plan_sha256"]
    assert (unbound["status"], unbound["reason"]) == ("blocked", "price_mapping_identity_mismatch")
    assert not store.list_price_points()

@pytest.mark.parametrize("prefix", ["", "quote_"])
def test_bad_chain_cannot_inherit_a_native_price_from_another_year(tmp_path, prefix):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    event(store, "verified", "ETH", "1", {"network": "ethereum"}, year=2025, kind="reward")
    fields = {prefix + "network": "ethereum", prefix + "chainId": 137}
    event(store, "contradiction", "EUR" if prefix else "ETH", "1", fields, year=2024, kind="trade",
          quote="ETH" if prefix else "EUR", quote_quantity="-1")
    service = HistoricalPriceService(store)
    for scope in ("all_observed", "tax_required"):
        query = HistoricalPriceQuery(year=2025, scope=scope, assets=["ETH"], provider="coingecko")
        row, = service.plan(query)["rows"]
        assert row["status"] == "blocked" and row["reason"] == "asset_identity_conflict"
    assert not store.list_price_points() and not store.list_review_decisions()


@pytest.mark.parametrize("symbol,provider_id", [("AMBIGUOUS", "price-test"), ("BTC", "bitcoin")])
def test_operator_ticker_without_independent_original_never_proves_asset(tmp_path, symbol, provider_id):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    event(store, "missing", symbol, "1", {"asset": symbol}, kind="reward")
    service = HistoricalPriceService(store)
    service.save_mapping(PriceMapping(asset=symbol, coingecko_id=provider_id))
    for scope in ("all_observed", "tax_required"):
        query = HistoricalPriceQuery(scope=scope, assets=[symbol], provider="coingecko")
        row, = service.plan(query)["rows"]
        assert row["status"] == "blocked" and row["reason"] == "price_mapping_identity_unbound"
    assert not store.list_price_points() and not store.list_review_decisions()


def test_v1_apply_rechecks_original_values_and_native_role(tmp_path, monkeypatch):
    from steuerreport_v2.domain import historical_prices, v1_fx_cache_evidence

    client, store, _, _, _, _, _, request = _v1_fx_case(tmp_path, monkeypatch, "BTC", {"network": "bitcoin"})
    submit = _confirmed_input(client, request)
    preview = client.post(HISTORY_ROUTE + "/v1-fx-previews", json=submit).json()["data"]
    apply = {
        "preview_sha256": preview["preview_sha256"], "actor": "Synthetische Prüfung",
        "confirm_prices": True, "confirm_recalculation": True,
    }
    reads = []
    yahoo, fx = v1_fx_cache_evidence._yahoo_day_close, v1_fx_cache_evidence._frankfurter_reference

    def checked_yahoo(*args):
        reads.append("asset")
        return yahoo(*args)

    def checked_fx(*args):
        reads.append("fx")
        return fx(*args)

    monkeypatch.setattr(v1_fx_cache_evidence, "_yahoo_day_close", checked_yahoo)
    monkeypatch.setattr(v1_fx_cache_evidence, "_frankfurter_reference", checked_fx)
    monkeypatch.setattr(historical_prices, "has_native_v1_evidence", lambda *args: False)
    response = client.post(f"{HISTORY_ROUTE}/previews/{preview['id']}/apply", json=apply)
    assert response.status_code == 409
    assert response.json()["errors"][0]["code"] == "historical_price_preview_stale"
    assert reads == ["asset", "fx"]
    assert not store.list_price_points() and not store.list_review_decisions()

@pytest.mark.parametrize("scope,strategy", [
    ("all_observed", "automatic"), ("tax_required", "automatic"), ("all_observed", None), ("tax_required", None),
])
def test_operator_native_sol_does_not_inherit_the_bundled_wrapper(tmp_path, scope, strategy):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    mint = "So11111111111111111111111111111111111111112"
    event(store, "native", "SOL", "1", {"network": "solana", "isNative": True}, source="solana_rpc", kind="reward")
    event(store, "wrapper", "WSOL", "1", {"mint": mint}, source="solana_rpc", kind="reward")
    service = HistoricalPriceService(store)
    service.save_mapping(PriceMapping(asset="SOL", network="solana", coingecko_id="solana",
                                      defillama_id="coingecko:solana"))
    query = HistoricalPriceQuery(scope=scope, **({"strategy": strategy} if strategy else {}))
    rows = {row["asset"]: row for row in service.plan(query)["rows"]}
    assert (rows["SOL"]["status"], rows["SOL"]["provider_id"]) == ("planned", "coingecko:solana")
    assert rows["SOL"]["identity_basis"] == "original_native_network"
    assert not rows["SOL"].get("mint") and not rows["SOL"].get("mints")
    assert (rows["WSOL"]["status"], rows["WSOL"]["provider_id"]) == ("planned", "solana:" + mint)
    service.save_mapping(PriceMapping(asset="SOL", network="solana", coingecko_id="wrapped-solana",
                                      defillama_id="solana:" + mint, solana_mint=mint))
    changed = {row["asset"]: row for row in service.plan(query)["rows"]}
    assert changed["SOL"]["status"] == "blocked" and changed["SOL"]["reason"] == "price_mapping_identity_mismatch"
    assert changed["WSOL"]["status"] == "planned"
    assert not store.list_price_points() and not store.list_review_decisions()
