"""Begrenzte Decoder für historische Solana-Importbelege."""

from __future__ import annotations

import ast
import json


_BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def decode_base58(value: str) -> bytes:
    if not isinstance(value, str) or not 1 <= len(value) <= 100:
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
