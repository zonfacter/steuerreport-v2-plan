from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from steuerreport_v2.api.app import create_app
from steuerreport_v2.domain.asset_identity import (
    AssetIdentityIndex, EXCHANGE_EVIDENCE_MISSING, _market_exchange_evidence,
)
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder

from test_current_portfolio_asset_identity import observe
from test_market_observations import BASE, api
from test_market_observations import fixture as fixture


NATIVE = {"Coin": "SOL", "Network": "Solana", "Is Native": "true"}


def test_only_market_reads_native_exchange_columns(fixture):
    store, _, calls, *_ = fixture
    observe(store, "SOL", source="bitget", original=NATIVE)
    BalanceLedgerBuilder(store).rebuild()
    assert "SOL" not in AssetIdentityIndex(store).native_assets
    result = api(TestClient(create_app(store)), str(uuid4()))
    assert result["skipped_reasons"] == {}
    assert result["exchange_gaps"] == {}
    assert result["observations"][0]["provider_id"] == "coingecko:solana"
    assert len(calls) == 2


def test_incomplete_exchange_record_still_blocks_even_after_restart(fixture):
    store, _, calls, *_ = fixture
    observe(store, "SOL", source="bitget", original=NATIVE)
    observe(store, "SOL", source="bitget", original={"Coin": "SOL", "Address": "private"})
    observe(store, "SOL", source="bitget", original={"Coin": "SOL"})
    observe(store, "SOL", source="binance")
    BalanceLedgerBuilder(store).rebuild()
    result = api(TestClient(create_app(store)), str(uuid4()))
    assert result["skipped_reasons"] == {"SOL": EXCHANGE_EVIDENCE_MISSING}
    assert result["exchange_gaps"] == {"SOL": [
        {"source": "binance", "role": "asset", "problem": "original_missing", "count": 1},
        {"source": "bitget", "role": "asset", "problem": "identity_missing", "count": 2},
    ]}
    assert "private" not in str(result)
    assert TestClient(create_app(store)).get(BASE).json()["data"] == result
    assert not calls


def test_contract_and_conflicting_records(fixture):
    store, _, calls, *_ = fixture
    address = "0x" + "1" * 40
    observe(store, "EXAMPLE", source="bitget", original={
        "Coin": "EXAMPLE", "Contract Address": address, "Network": "Ethereum",
    })
    observe(store, "SOL", source="bitget", original={**NATIVE, "network": "ETH"})
    BalanceLedgerBuilder(store).rebuild()
    assert "EXAMPLE" not in AssetIdentityIndex(store).identities
    assert AssetIdentityIndex(store, market_exchange_columns=True).identities["EXAMPLE"].contract == address
    result = api(TestClient(create_app(store)), str(uuid4()))
    assert result["skipped_reasons"] == {"SOL": "market_identity_conflict"}
    assert result["exchange_gaps"] == {}
    assert not calls


@pytest.mark.parametrize("role", ["Fee", "Quote"])
def test_role_specific_only(role):
    prefix = role.lower() + "_"
    fields = {role + " " + key: value for key, value in NATIVE.items()}
    assert _market_exchange_evidence(NATIVE, prefix, "SOL") == NATIVE
    assert _market_exchange_evidence(fields, prefix, "SOL")[prefix + "is_native"] is True
    for extra in ({"Coin": "ETH"}, {"Is Native": "false"}, {"Network": ""}):
        with pytest.raises(ValueError, match="asset_identity_conflict"):
            _market_exchange_evidence({**NATIVE, **fields, **{role + " " + k: v for k, v in extra.items()}},
                                      prefix, "SOL")
