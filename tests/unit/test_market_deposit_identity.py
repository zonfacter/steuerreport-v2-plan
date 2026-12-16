from datetime import datetime, timezone
from decimal import Decimal
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from steuerreport_v2.api.app import create_app
from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
from steuerreport_v2.domain.asset_identity import (
    AssetIdentityIndex, EXCHANGE_EVIDENCE_MISSING, _binance_deposit_evidence, _market_exchange_evidence,
)
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder

from test_current_portfolio_asset_identity import observe
from test_market_observations import api
from test_market_observations import fixture as fixture


AT = datetime(2025, 1, 20, 0, 39, 17, tzinfo=timezone.utc)
ROW = {"Address": "private", "Amount": "4", "Coin": "SOL", "Network": "SOL",
       "Status": "Completed", "TXID": "2" * 88, "Time": "25-01-20 02:39:17"}


def deposit(store, symbol, **updates):
    tx_id = {"SOL": ROW["TXID"], "BTC": "a" * 64}.get(symbol, "private-" + symbol)
    batch = store.create_import_batch(ImportBatchCreate(source="binance", filename="Deposits UTC+2.csv"))
    original = {**ROW, "Coin": symbol, "Network": symbol, "TXID": tx_id, **updates}
    raw = store.add_raw_object(batch.batch_id, RawObjectCreate(payload_json=json.dumps(original)))
    store.add_canonical_event(CanonicalEventCreate(
        source="binance", source_ref=str(uuid4()), event_time=AT, tx_id=tx_id,
        event_type="transfer", asset=symbol, quantity=Decimal("4"), account="synthetic",
        raw_object_id=raw.raw_object_id,
    ))


def test_native_deposit_binds_only_its_market_role(fixture):
    store, _, calls, *_ = fixture
    deposit(store, "SOL")
    deposit(store, "BTC", Time=AT.isoformat())
    deposit(store, "HNT")
    deposit(store, "JUP", Network="SOL")
    BalanceLedgerBuilder(store).rebuild()
    assert not AssetIdentityIndex(store).native_assets
    index = AssetIdentityIndex(store, market_exchange_columns=True)
    assert index.native_assets == {"SOL", "BTC"}
    assert set(index.exchange_gaps) == {"JUP", "HNT"}
    assert not index.identities
    client = TestClient(create_app(store))
    result = api(client, str(uuid4()))
    assert result["observations"][0]["provider_id"] == "coingecko:solana"
    assert len(calls) == 2 and "private" not in str(calls) + str(result)

    observe(store, "SOL", source="binance", original={"Coin": "SOL", "Operation": "Buy"})
    BalanceLedgerBuilder(store).rebuild()
    blocked = api(client, str(uuid4()))
    assert blocked["skipped_reasons"] == {"SOL": EXCHANGE_EVIDENCE_MISSING}
    assert not blocked["observations"] and len(calls) == 2


def test_unexpected_columns_do_not_override_conflicts(fixture):
    store, _, calls, *_ = fixture
    deposit(store, "SOL", **{"Is Wrapped": "true"})
    BalanceLedgerBuilder(store).rebuild()
    result = api(TestClient(create_app(store)), str(uuid4()))
    assert result["skipped_reasons"] == {"SOL": "market_identity_conflict"}
    assert not calls


@pytest.mark.parametrize("changes", [
    {"TXID": "wrong"}, {"Address": ""}, {"Amount": "4.01"}, {"Amount": "NaN"},
    {"Network": "ETH"}, {"Status": "Pending"}, {"Time": "25-01-20 02:39:18"}, {"Coin": "JUP"},
])
def test_mismatched_deposit_metadata_rejected(changes):
    with pytest.raises(ValueError, match="asset_identity_conflict"):
        _binance_deposit_evidence({**ROW, **changes}, "SOL", Decimal("4"), AT, ROW["TXID"], "transfer", "Test UTC+2.csv")


def test_lowercase_coin_cannot_contradict_network_role():
    with pytest.raises(ValueError, match="asset_identity_conflict"):
        _market_exchange_evidence({"coin": "JUP", "network": "SOL"}, "", "SOL")


def test_time_offset_comes_from_the_import_filename():
    for name in ("Test.csv", "Test UTC+01:00.csv", None):
        with pytest.raises(ValueError, match="asset_identity_conflict"):
            _binance_deposit_evidence(ROW, "SOL", Decimal("4"), AT, ROW["TXID"], "transfer", name)
    matched = _binance_deposit_evidence({**ROW, "Time": "25-01-19 20:09:17"}, "SOL", Decimal("4"), AT,
                                        ROW["TXID"], "transfer", "Test UTC-04:30.csv")
    assert matched == {"asset": "SOL", "network": "solana"}
