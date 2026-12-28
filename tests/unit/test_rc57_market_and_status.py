from datetime import datetime, timezone
from decimal import Decimal
import json

import pytest

from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.asset_identity import AssetIdentityIndex
from steuerreport_v2.domain.derivatives import DerivativesManager
from steuerreport_v2.domain.market_observations import MarketObservationService
from steuerreport_v2.domain.moonpay_receipts import MoonpayReceiptService
from steuerreport_v2.domain.tax import TaxService
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder

WALLET = "1" * 31 + "2"
SIGNATURE = "1" * 63 + "3"
MINT = "iotEVVZLEywoTn1QdwNPddxPWszn3zFhEot3MfL9fns"
AT = datetime(2025, 1, 10, tzinfo=timezone.utc)


def insert(store, variant):
    item = {"accountIndex": 1, "mint": MINT, "owner": WALLET,
            "uiTokenAmount": {"amount": "1250000", "decimals": 6}}
    tx = {
        "blockTime": int(AT.timestamp()),
        "transaction": {"signatures": [SIGNATURE], "message": {"accountKeys": [WALLET, "1" * 31 + "4"]}},
        "meta": {"err": None, "fee": 0, "preBalances": [1, 0], "postBalances": [1, 0],
                 "preTokenBalances": [], "postTokenBalances": [item]},
    }
    if variant == "mint":
        item["mint"] = "1" * 31 + "8"
    elif variant == "owner":
        item["owner"] = "1" * 31 + "9"
    elif variant == "error":
        tx["meta"]["err"] = {"error": 1}
    elif variant == "time":
        tx["blockTime"] += 1
    elif variant == "quantity":
        item["uiTokenAmount"]["amount"] = "1250001"
    elif variant == "signature":
        tx["transaction"]["signatures"] = ["1" * 63 + "4"]
    elif variant == "ambiguous":
        tx["transaction"]["message"]["accountKeys"].append("1" * 31 + "5")
        tx["meta"]["preBalances"].append(0)
        tx["meta"]["postBalances"].append(0)
        tx["meta"]["postTokenBalances"].append(dict(item, accountIndex=2, mint="1" * 31 + "7"))
    payload = {"asset": "IOT", "source": "solana_rpc", "event_type": "token_transfer",
               "wallet_address": WALLET, "tx_id": SIGNATURE, "quantity": "1.25", "side": "in",
               "timestamp_utc": AT.isoformat(), "raw_row": repr(tx)}
    if variant in ("legacy", "wrong_case"):
        payload["asset"] = MINT.upper()
    if variant == "wrong_case":
        item["mint"] = MINT.upper()
        payload["raw_row"] = repr(tx)
    if variant == "wrong_network":
        payload["network"] = "ethereum"
    if variant == "wrong_scale":
        payload["decimals"] = 9
    if variant == "wrong_label":
        payload["asset"] = "FOREIGN"
    batch = store.create_import_batch(ImportBatchCreate(source="solana_rpc", filename="synthetic.csv"))
    raw = store.add_raw_object(batch.batch_id, RawObjectCreate(payload_json=json.dumps(payload)))
    store.add_canonical_event(CanonicalEventCreate(
        source="solana_rpc", source_ref="synthetic", event_time=AT, tx_id=SIGNATURE,
        event_type="transfer", asset="IOT", quantity=Decimal("1.25"), account=WALLET,
        raw_object_id=raw.raw_object_id,
    ))
    BalanceLedgerBuilder(store).rebuild()


@pytest.mark.parametrize("variant", [
    "valid", "legacy", "wrong_case", "wrong_label", "wrong_network", "wrong_scale",
    "mint", "owner", "error", "time", "quantity", "signature", "ambiguous",
])
def test_market_requires_unambiguous_archived_movement(tmp_path, variant):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    insert(store, variant)
    assert not AssetIdentityIndex(store).identities
    service = MarketObservationService(store)
    with store.read_snapshot() as snapshot:
        plan, _ = service._plan(["IOT"], snapshot)
    if variant in ("valid", "legacy"):
        assert plan["IOT"].key("defillama", "daily") == "solana:" + MINT
    else:
        assert "IOT" not in plan
    assert not AssetIdentityIndex(store).identities


def test_lazy_prices_are_local_to_a_single_service(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    loads = []
    original = store.list_price_points

    def counted(*args, **kwargs):
        loads.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "list_price_points", counted)
    tax = TaxService(store)
    tax.list_tax_lots()
    tax.latest_summary()
    tax.list_unmatched_disposals()
    MoonpayReceiptService(store).fifo_input_state()
    DerivativesManager(store).latest_summary()
    assert not loads
    lookup = tax.price_lookup
    assert tax.price_lookup is lookup and len(loads) == 1
    assert TaxService(store).price_lookup is not lookup and len(loads) == 2
