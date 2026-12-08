"""Originalfelder der belegten Binance-Bitget-USDT-Route lesen."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import re
from typing import Literal


_BINANCE_WITHDRAWAL = "/sapi/v1/capital/withdraw/history"
_BITGET_DEPOSIT = "/api/v2/spot/wallet/deposit-records"
_HEX_HASH = re.compile(r"0[xX][0-9A-Fa-f]{64}")
_HEX_ADDRESS = re.compile(r"0[xX][0-9A-Fa-f]{40}")
_NATIVE_ID = re.compile(r"[A-Za-z0-9_-]{1,160}")
_DECIMAL = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
_MILLISECONDS = re.compile(r"[0-9]{1,16}")
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class CexUsdtTransferEvidenceError(ValueError):
    """Der Originalbeleg belegt keinen unterstuetzten Transfer."""


@dataclass(frozen=True)
class CexUsdtTransferFact:
    provider: Literal["binance", "bitget"]
    direction: Literal["withdrawal", "deposit"]
    native_id: str
    network: Literal["bsc"]
    tx_id: str
    recipient: str
    quantity: Decimal
    fee_quantity: Decimal | None
    reported_at: datetime | None
    completed_at: datetime | None = None
    updated_at: datetime | None = None
    asset: Literal["USDT"] = "USDT"


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise CexUsdtTransferEvidenceError("cex_usdt_transfer_original_invalid")
        result[key] = value
    return result


def _payload(raw_history_record: str, endpoint: str) -> dict[str, object]:
    if not isinstance(raw_history_record, str) or len(raw_history_record) > 32 * 1024:
        raise CexUsdtTransferEvidenceError("cex_usdt_transfer_original_invalid")
    try:
        original = json.loads(raw_history_record, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        raise CexUsdtTransferEvidenceError("cex_usdt_transfer_original_invalid") from None
    if not isinstance(original, dict) or original.get("endpoint") != endpoint:
        raise CexUsdtTransferEvidenceError("cex_usdt_transfer_endpoint_mismatch")
    payload = original.get("payload")
    if not isinstance(payload, dict):
        raise CexUsdtTransferEvidenceError("cex_usdt_transfer_original_invalid")
    return payload


def _text(payload: dict[str, object], key: str) -> str:
    value = payload.get(key)
    return value.strip() if isinstance(value, str) else ""


def _code(payload: dict[str, object], key: str, expected: int) -> bool:
    value = payload.get(key)
    return type(value) is int and value == expected or isinstance(value, str) and value == str(expected)


def _amount(payload: dict[str, object], key: str) -> Decimal:
    value = _text(payload, key)
    if len(value) > 128 or _DECIMAL.fullmatch(value) is None:
        raise CexUsdtTransferEvidenceError("cex_usdt_transfer_amount_invalid")
    return Decimal(value)


def _utc_text(payload: dict[str, object], key: str) -> datetime | None:
    if key not in payload:
        return None
    try:
        return datetime.strptime(_text(payload, key), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        raise CexUsdtTransferEvidenceError("cex_usdt_transfer_time_invalid") from None


def _utc_millis(payload: dict[str, object], key: str) -> datetime | None:
    if key not in payload:
        return None
    value = _text(payload, key)
    if _MILLISECONDS.fullmatch(value) is None:
        raise CexUsdtTransferEvidenceError("cex_usdt_transfer_time_invalid")
    try:
        return _EPOCH + timedelta(milliseconds=int(value))
    except OverflowError:
        raise CexUsdtTransferEvidenceError("cex_usdt_transfer_time_invalid") from None


def _identity_fields(
    payload: dict[str, object], *, network_key: str, id_key: str, tx_key: str, address_key: str,
) -> tuple[str, str, str]:
    if _text(payload, "coin").upper() != "USDT":
        raise CexUsdtTransferEvidenceError("cex_usdt_transfer_asset_mismatch")
    if _text(payload, network_key).lower() not in {"bsc", "bep20"}:
        raise CexUsdtTransferEvidenceError("cex_usdt_transfer_network_mismatch")
    native_id = _text(payload, id_key)
    tx_id = _text(payload, tx_key)
    recipient = _text(payload, address_key)
    if _NATIVE_ID.fullmatch(native_id) is None:
        raise CexUsdtTransferEvidenceError("cex_usdt_transfer_native_id_invalid")
    if _HEX_HASH.fullmatch(tx_id) is None or not tx_id[2:].strip("0"):
        raise CexUsdtTransferEvidenceError("cex_usdt_transfer_tx_invalid")
    if _HEX_ADDRESS.fullmatch(recipient) is None or not recipient[2:].strip("0"):
        raise CexUsdtTransferEvidenceError("cex_usdt_transfer_recipient_invalid")
    return native_id, tx_id.lower(), recipient.lower()


def parse_cex_usdt_transfer_evidence(provider: str, raw_history_record: str) -> CexUsdtTransferFact:
    """Liest die Originalfelder. Konto, Gegenseite und FIFO bleiben Aufgabe des Aufrufers."""
    if provider == "binance":
        payload = _payload(raw_history_record, _BINANCE_WITHDRAWAL)
        if not _code(payload, "status", 6) or not _code(payload, "walletType", 0):
            raise CexUsdtTransferEvidenceError("cex_usdt_transfer_binance_spot_withdrawal_required")
        if "transferType" in payload and not _code(payload, "transferType", 0):
            raise CexUsdtTransferEvidenceError("cex_usdt_transfer_on_chain_required")
        native_id, tx_id, recipient = _identity_fields(
            payload, network_key="network", id_key="id", tx_key="txId", address_key="address",
        )
        quantity = _amount(payload, "amount")
        fee = _amount(payload, "transactionFee")
        reported_at = _utc_text(payload, "applyTime")
        completed_at = _utc_text(payload, "completeTime")
        updated_at = None
        direction: Literal["withdrawal", "deposit"] = "withdrawal"
    elif provider == "bitget":
        payload = _payload(raw_history_record, _BITGET_DEPOSIT)
        if _text(payload, "status").lower() != "success" or _text(payload, "type").lower() != "deposit":
            raise CexUsdtTransferEvidenceError("cex_usdt_transfer_bitget_deposit_required")
        if _text(payload, "dest").lower() != "on_chain":
            raise CexUsdtTransferEvidenceError("cex_usdt_transfer_on_chain_required")
        native_id, tx_id, recipient = _identity_fields(
            payload, network_key="chain", id_key="orderId", tx_key="tradeId", address_key="toAddress",
        )
        quantity = _amount(payload, "size")
        fee = _amount(payload, "fee") if "fee" in payload else None
        reported_at = _utc_millis(payload, "cTime")
        completed_at = None
        updated_at = _utc_millis(payload, "uTime")
        direction = "deposit"
    else:
        raise CexUsdtTransferEvidenceError("cex_usdt_transfer_provider_unsupported")
    if quantity <= 0:
        raise CexUsdtTransferEvidenceError("cex_usdt_transfer_amount_invalid")
    if fee is not None and fee != 0:
        raise CexUsdtTransferEvidenceError("cex_usdt_transfer_zero_fee_required")
    later_at = completed_at or updated_at
    if reported_at is not None and later_at is not None and later_at < reported_at:
        raise CexUsdtTransferEvidenceError("cex_usdt_transfer_time_invalid")
    return CexUsdtTransferFact(
        provider=provider, direction=direction, native_id=native_id, network="bsc",
        tx_id=tx_id, recipient=recipient, quantity=quantity, fee_quantity=fee,
        reported_at=reported_at, completed_at=completed_at, updated_at=updated_at,
    )
