"""Synthetische Originalformate für die reinen Börsenproduktregeln."""
from datetime import datetime, timezone
from decimal import Decimal
import json
from shutil import copy2
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from steuerreport_v2.api.app import create_app
from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.asset_identity import AssetIdentityIndex, EXCHANGE_EVIDENCE_MISSING
from steuerreport_v2.domain.market_exchange_products import (
    RULE_VERSION, _CASH, _bitget, _earn, _read, _spot, product_for,
)
from steuerreport_v2.domain.market_observations import MarketObservationService
from steuerreport_v2.importers.raw_normalizer import RawNormalizer
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder

from test_current_portfolio_asset_identity import observe
from test_market_observations import BASE, TARGET, api
from test_market_observations import fixture as fixture

AT = datetime(2026, 1, 2, tzinfo=timezone.utc)
SPOT = {
    "amount": "500", "executed_qty": "5", "fee": "0.001", "fee_coin": "SOL",
    "date(UTC+0)": "2026-01-02 00:00:00", "market_type": "Spot", "order_type": "LIMIT",
    "side": "BUY", "state": "FILLED", "symbol": "SOL_USDT", "price": "100", "tax_id": "private-fill",
}
EARN = {
    "account_type": "simple_earn_flexible", "amount": "1", "asset": "JUP", "position_id": "",
    "product_id": "JUP001", "purchase_id": "", "record_type": "flexible_rewards_realtime",
    "redeem_id": "", "rewards": "1", "source_ref": "synthetic-earn", "status": "",
    "time": str(int(AT.timestamp() * 1000)), "time_iso": AT.isoformat(), "type": "REALTIME",
}


def ledger(coin, operation, delta):
    return {"Coin": coin, "Time": AT.isoformat(), "Operation": operation, "Change": delta,
            "Account": "Spot", "User ID": "private-id", "Remark": ""}


def ingest(store, source, *rows):
    batch = store.create_import_batch(ImportBatchCreate(source=source, filename="synthetic UTC+0.csv"))
    for number, p in enumerate(rows):
        store.add_raw_object(batch.batch_id, RawObjectCreate(row_number=number + 1, payload_json=json.dumps(p)))
    RawNormalizer(store).normalize_batch(batch.batch_id)
    BalanceLedgerBuilder(store).rebuild()
    return batch.batch_id


def plan(store, asset, reasons=None):
    with store.read_snapshot() as snapshot:
        opts, _ = MarketObservationService(store)._plan([asset], snapshot, reasons=reasons)
    return opts.get(asset)


def test_pionex_reimport_and_restored_copy_keep_proof_without_tax_changes(fixture):
    store, root, calls, *_ = fixture
    bid = ingest(store, "pionex", SPOT)
    original = store.list_canonical_events(bid)
    assert len(original) == 1
    assert "SOL" not in AssetIdentityIndex(store).native_assets
    client = TestClient(create_app(store))
    token = str(uuid4())
    result = api(client, token)
    assert result["exchange_products"]["SOL"] == {
        "sources": ["pionex"], "provider_id": TARGET, "rule": RULE_VERSION,
    }
    assert len(calls) == 2 and "private-fill" not in str(calls) + str(result)
    assert store.list_canonical_events(bid) == original
    assert len(store.list_price_points()) == 1
    RawNormalizer(store).normalize_batch(bid)
    BalanceLedgerBuilder(store).rebuild()
    assert len(store.list_canonical_events(bid)) == 1
    restored = DuckDbStore(copy2(store.path, root / "restored.duckdb"))
    assert plan(restored, "SOL").key("defillama", "daily") == TARGET
    assert plan(restored, "SOL").key("coingecko", "daily") is None
    assert api(client, token) == result and len(calls) == 2
    assert client.get(BASE).json()["data"] == result
    assert len(restored.list_canonical_events(bid)) == 1


@pytest.mark.parametrize("changes", [
    {"symbol": "SOL_BTC"}, {"price": "NaN"}, {"side": "SELL"}, {"tax_id": "other"}, {"state": "PENDING"},
    {"fee_coin": "USDT"}, {"fee": "0.2"}, {"executed_qty": "4"}, {"amount": "499"},
    {"date(UTC+0)": "2026-01-02 00:00:01"}, {"market_type": "Futures"}, {"chain": "other"},
])
def test_one_bad_execution_stops_product_even_with_other_valid_rows(fixture, changes):
    store, _, calls, *_ = fixture
    bid = ingest(store, "pionex", SPOT, dict(SPOT, tax_id="second"))
    with store.connect() as c:
        c.execute("update raw_objects set payload_json=? where batch_id=? and row_number=1",
                  [json.dumps({**SPOT, **changes}), bid])
    reasons = {}
    assert plan(store, "SOL", reasons) is None
    assert reasons["SOL"] in {EXCHANGE_EVIDENCE_MISSING, "market_identity_conflict"}
    assert not calls


def test_binance_statement_reconstructs_both_trade_roles(fixture):
    store, *_ = fixture
    bid = ingest(store, "binance", ledger("ADA", "Transaction Buy", "10"),
                 ledger("USDT", "Transaction Spend", "-5"))
    assert any(e.quote_asset == "USDT" for e in store.list_canonical_events(bid))
    assert plan(store, "ADA").key("defillama", "daily") == "coingecko:cardano"
    assert not AssetIdentityIndex(store).market_products
    with store.connect() as c:
        c.execute("update raw_objects set payload_json=? where batch_id=? and row_number=2",
                  [json.dumps(ledger("BTC", "Transaction Spend", "-5")), bid])
    assert plan(store, "ADA") is None


def test_exchange_listing_rejects_wallet_collision_and_incomplete_second_exchange(fixture):
    store, *_ = fixture
    ingest(store, "binance", ledger("ADA", "Deposit", "15"))
    observe(store, "ADA", source="solana_rpc", original={"mint": "2" * 44, "network": "solana"})
    reasons = {}
    assert plan(store, "ADA", reasons) is None
    assert reasons["ADA"] == "market_identity_conflict"
    ingest(store, "pionex", SPOT)
    observe(store, "SOL", source="bitget", original={"Coin": "SOL"})
    assert plan(store, "SOL") is None


def test_earn_signed_time_product_and_event_must_agree(fixture):
    store, *_ = fixture
    bid = ingest(store, "binance_simple_earn_api", EARN)
    e, = store.list_canonical_events(bid)
    assert plan(store, "JUP").key("defillama", "daily") == "coingecko:jupiter-exchange-solana"
    assert not _earn(dict(EARN, product_id="SOL001"), e)
    assert not _earn(dict(EARN, status="FAILED"), e)
    assert not _earn(dict(EARN, time="0"), e)


def test_bitget_product_and_reference_amount(fixture):
    store, *_ = fixture
    row = {field: "" for field in _CASH}
    row.update({"UID": "private", "Type": "Deposit", "Action": "RECHARGE", "Coin": "XRP",
                "Order no.": "one", "Creation timestamp (+8 UTC)": "2026-01-02 08:00:00",
                "Quantity": "15", "Amount (USDT)": "30", "Fee (Coin quantity)": "0"})
    bid = ingest(store, "bitget", row)
    e, = store.list_canonical_events(bid)
    assert _bitget(row, e) and not _bitget(dict(row, Coin="BTC"), e)
    assert plan(store, "XRP").key("defillama", "daily") == "coingecko:ripple"
    observe(store, "USDT", source="synthetic")
    BalanceLedgerBuilder(store).rebuild()
    assert plan(store, "USDT") is None


def test_legacy_token_requires_independent_migration_proof(fixture):
    store, _, calls, *_ = fixture
    ingest(store, "pionex", dict(SPOT, symbol="MXC_USDT", fee_coin="MXC"))
    with store.read_snapshot() as snapshot:
        gaps = {}
        plan, _ = MarketObservationService(store)._plan(["MXC"], snapshot, gaps=gaps)
    assert not plan and not calls
    assert {(g.role, g.problem) for g in gaps["MXC"]} == {
        ("asset", "migration_unverified"), ("fee_asset", "migration_unverified"),
    }


def test_catalog_does_not_authorize_unknown_products_or_historical_namesakes():
    assert not product_for("pionex", "MXC", AT, "mxc")
    assert not product_for("pionex", "SOL", AT, "wrapped-solana")
    assert not product_for("binance", "TRUMP", AT.replace(year=2023), "official-trump")
    assert not product_for("other", "BTC", AT, "bitcoin")
    assert _spot(SPOT)[1] == Decimal(5)
    with pytest.raises(ValueError):
        _read('{"asset":"BTC","asset":"ETH"}')
