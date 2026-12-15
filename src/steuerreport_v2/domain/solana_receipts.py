"""Begrenzte Decoder für historische Solana-Importbelege."""

from __future__ import annotations

import ast
import json


_BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def decode_base58(value: str, *, event: bool = False) -> bytes:
    if not isinstance(value, str) or not 1 <= len(value) <= (153 if event else 100):
        raise ValueError("Ungültiges Solana-Feld")
    result = 0
    for ch in value:
        result = result * 58 + _BASE58.index(ch)
    return bytes(len(value) - len(value.lstrip("1"))) + result.to_bytes((result.bit_length() + 7) // 8, "big")


def archived_transaction(value: object) -> dict:
    if isinstance(value, dict):
        return value
    if not isinstance(value, str) or len(value) > 2_000_000:
        raise ValueError("Keine lesbare Solana-Transaktion")
    try:
        result = json.loads(value)
    except ValueError:
        # Der alte RPC-Import schrieb auch die Python-Darstellung von Objekten.
        result = ast.literal_eval(value)
    if not isinstance(result, dict):
        raise ValueError("Keine lesbare Solana-Transaktion")
    return result


def receipt_transaction(payload: dict) -> dict:
    """Liest die Altzeile oder die aktuelle direkte RPC-Historie, nie eine Mischung."""
    from hashlib import sha256

    from steuerreport_v2.domain.history_types import HistoryRecord, canonical_json, record_digest
    from steuerreport_v2.importers.solana_history_mapper import configured_mint_symbols, transaction_rows
    from steuerreport_v2.paths import PROJECT_ROOT

    proof = {
        "raw_history_record", "history_payload_sha256", "history_source_ref",
        "history_record_id", "history_scope_identity",
    }
    if "raw_row" in payload:
        if proof.intersection(payload) or "raw_transaction" in payload or "history_mapper_version" in payload:
            raise ValueError("solana_conflicting_receipts")
        return archived_transaction(payload["raw_row"])
    if str(payload.get("history_mapper_version")) != "2":
        raise ValueError("solana_receipt_unknown")
    tx = archived_transaction(payload["raw_transaction"])
    wallet = payload["wallet_address"]
    sig = payload["tx_id"]
    if len(decode_base58(sig)) != 64 or len(decode_base58(wallet)) != 32:
        raise ValueError("solana_receipt_identity_mismatch")
    symbols = configured_mint_symbols(PROJECT_ROOT / "configs/crypto_price_sources.json")
    rows = transaction_rows(wallet, sig, tx, symbols)
    if not any(all(payload.get(k) == v for k, v in row.items()) for row in rows):
        raise ValueError("solana_receipt_row_mismatch")
    if proof.intersection(payload):
        raw = json.loads(payload["raw_history_record"])
        record = HistoryRecord(identity="solana:" + sig, source="solana_rpc", rows=rows, raw=raw)
        digest = sha256(canonical_json(["solana", wallet, record.identity]).encode()).hexdigest()
        if (
            raw["transaction"] != tx or raw["wallet_address"] != wallet or raw["signature"] != sig
            or raw["signature_info"]["signature"] != sig or not raw["source_ref"]
            or raw["source_ref"] != payload["history_source_ref"]
            or payload["history_record_id"] != record.identity
            or payload["history_scope_identity"] != digest or payload["history_payload_sha256"] != record_digest(record)
        ):
            raise ValueError("solana_receipt_record_mismatch")
    return tx
