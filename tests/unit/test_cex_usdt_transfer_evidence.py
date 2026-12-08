from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json

import pytest

from steuerreport_v2.importers.cex_usdt_transfer_evidence import (
    CexUsdtTransferEvidenceError,
    parse_cex_usdt_transfer_evidence,
)


_TX = "0x" + "ABCD" * 16
_RECIPIENT = "0x" + "89EF" * 10
_UNITS = "71.123456789012345678"
_REQUEST_AT = datetime(2025, 1, 1, 8, 1, 2, tzinfo=timezone.utc)
_CREDIT_REPORTED_AT = _REQUEST_AT + timedelta(seconds=12, milliseconds=345)
_COMPLETION_AT = _REQUEST_AT + timedelta(minutes=2)


def _native(provider):
    if provider == "binance":
        return ("/sapi/v1/capital/withdraw/history", {
            "id": "synthetic-withdrawal-ID",
            "status": 6,
            "walletType": 0,
            "transferType": 0,
            "coin": "USDT",
            "network": "BSC",
            "txId": _TX,
            "address": _RECIPIENT,
            "amount": _UNITS,
            "transactionFee": "0.00",
            "applyTime": "2025-01-01 08:01:02",
            "completeTime": "2025-01-01 08:03:02",
        })
    return ("/api/v2/spot/wallet/deposit-records", {
        "orderId": "707070707070",
        "status": "success",
        "type": "deposit",
        "dest": "on_chain",
        "coin": "USDT",
        "chain": "bep20",
        "tradeId": _TX.lower(),
        "toAddress": _RECIPIENT.lower(),
        "size": _UNITS,
        "cTime": "1735718474345",
        "uTime": "1735718480100",
    })


def _parse(provider, changes=None, remove=(), endpoint=None):
    native_endpoint, payload = _native(provider)
    for key in remove:
        del payload[key]
    return parse_cex_usdt_transfer_evidence(provider, json.dumps({
        "endpoint": endpoint or native_endpoint, "payload": {**payload, **(changes or {})},
    }))


def test_original_endpoints_retain_exact_principal_and_distinct_native_times():
    withdrawal = _parse("binance")
    deposit = _parse("bitget")
    assert (withdrawal.provider, withdrawal.direction, withdrawal.native_id) == (
        "binance", "withdrawal", "synthetic-withdrawal-ID",
    )
    assert (deposit.provider, deposit.direction, deposit.native_id) == ("bitget", "deposit", "707070707070")
    assert withdrawal.asset == deposit.asset == "USDT"
    assert withdrawal.network == deposit.network == "bsc"
    assert withdrawal.tx_id == deposit.tx_id == _TX.lower()
    assert withdrawal.recipient == deposit.recipient == _RECIPIENT.lower()
    assert withdrawal.quantity == deposit.quantity == Decimal(_UNITS)
    assert withdrawal.fee_quantity == Decimal("0")
    assert deposit.fee_quantity is None
    assert withdrawal.reported_at == _REQUEST_AT
    assert withdrawal.completed_at == _COMPLETION_AT
    assert withdrawal.updated_at is None
    assert deposit.reported_at == _CREDIT_REPORTED_AT
    assert deposit.completed_at is None
    assert deposit.updated_at == _REQUEST_AT + timedelta(seconds=18, milliseconds=100)


def test_missing_optional_native_fields_cannot_invent_a_provider_timestamp_or_fee():
    withdrawal = _parse("binance", remove=("transferType", "applyTime", "completeTime"))
    deposit = _parse("bitget", {"fee": "-0"}, remove=("cTime", "uTime"))
    assert withdrawal.reported_at is None and withdrawal.completed_at is None
    assert deposit.reported_at is None and deposit.updated_at is None
    assert deposit.fee_quantity == Decimal("0")


@pytest.mark.parametrize(("provider", "changes", "code"), [
    ("binance", {"status": 4}, "binance_spot_withdrawal_required"),
    ("binance", {"status": 6.0}, "binance_spot_withdrawal_required"),
    ("binance", {"walletType": 1}, "binance_spot_withdrawal_required"),
    ("binance", {"walletType": False}, "binance_spot_withdrawal_required"),
    ("binance", {"transferType": 1}, "on_chain_required"),
    ("binance", {"transferType": None}, "on_chain_required"),
    ("binance", {"network": "ETH"}, "network_mismatch"),
    ("binance", {"coin": "USDC"}, "asset_mismatch"),
    ("binance", {"txId": "0x" + "0" * 64}, "tx_invalid"),
    ("binance", {"txId": _TX[2:]}, "tx_invalid"),
    ("binance", {"address": "0x" + "0" * 40}, "recipient_invalid"),
    ("binance", {"id": 13}, "native_id_invalid"),
    ("binance", {"amount": 1.1}, "amount_invalid"),
    ("binance", {"amount": "-1.0"}, "amount_invalid"),
    ("binance", {"transactionFee": "0.000000000000000001"}, "zero_fee_required"),
    ("binance", {"transactionFee": "NaN"}, "amount_invalid"),
    ("binance", {"completeTime": "2025-01-01 08:01:01"}, "time_invalid"),
    ("bitget", {"dest": "internal_transfer"}, "on_chain_required"),
    ("bitget", {"status": "pending"}, "bitget_deposit_required"),
    ("bitget", {"type": "withdraw"}, "bitget_deposit_required"),
    ("bitget", {"chain": "erc20"}, "network_mismatch"),
    ("bitget", {"tradeId": "707070707070"}, "tx_invalid"),
    ("bitget", {"toAddress": "an account UID"}, "recipient_invalid"),
    ("bitget", {"orderId": ""}, "native_id_invalid"),
    ("bitget", {"fee": "-0.03"}, "zero_fee_required"),
    ("bitget", {"fee": None}, "amount_invalid"),
    ("bitget", {"size": "0"}, "amount_invalid"),
    ("bitget", {"cTime": "1735718474.345"}, "time_invalid"),
    ("bitget", {"uTime": "1735718474000"}, "time_invalid"),
])
def test_incomplete_or_conflicting_facts_stay_out_of_verified_route(provider, changes, code):
    with pytest.raises(CexUsdtTransferEvidenceError, match=f"^cex_usdt_transfer_{code}$"):
        _parse(provider, changes)


@pytest.mark.parametrize(("provider", "remove", "code"), [
    ("binance", ("network",), "network_mismatch"),
    ("binance", ("walletType",), "binance_spot_withdrawal_required"),
    ("binance", ("transactionFee",), "amount_invalid"),
    ("bitget", ("dest",), "on_chain_required"),
    ("bitget", ("tradeId",), "tx_invalid"),
])
def test_required_original_fields_cannot_be_filled_from_an_alias(provider, remove, code):
    with pytest.raises(CexUsdtTransferEvidenceError, match=f"^cex_usdt_transfer_{code}$"):
        _parse(provider, remove=remove)


def test_endpoint_and_envelope_must_be_unambiguous():
    with pytest.raises(CexUsdtTransferEvidenceError, match="endpoint_mismatch"):
        _parse("binance", endpoint="/sapi/v1/capital/deposit/hisrec")
    with pytest.raises(CexUsdtTransferEvidenceError, match="original_invalid"):
        parse_cex_usdt_transfer_evidence(
            "bitget",
            '{"endpoint":"/api/v2/spot/wallet/deposit-records","payload":{"dest":"on_chain","dest":"internal_transfer"}}',
        )
    with pytest.raises(CexUsdtTransferEvidenceError, match="provider_unsupported"):
        _parse("coinbase")
