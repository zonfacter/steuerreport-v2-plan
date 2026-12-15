"""Technische Belegprüfung für direkte Solana-Ausgaben ohne Wertannahme."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
import re

from steuerreport_v2.contracts.events import CanonicalEvent
from steuerreport_v2.contracts.tax_wallet_fifo import WalletFifoOriginRawEvidence
from steuerreport_v2.domain.history_types import HistoryRecord, record_digest
from steuerreport_v2.importers.solana_history_mapper import transaction_rows


_TOKEN_PROGRAMS = {
    "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
}


def is_direct_token_mint(
    event: CanonicalEvent, evidence: WalletFifoOriginRawEvidence | None,
) -> bool:
    """Nur den technischen Zugang bestätigen, nie Herkunftskosten oder Steuerart."""
    if (
        evidence is None or evidence.source != "solana_rpc"
        or not event.raw_object_id or evidence.raw_object_id != event.raw_object_id
        or event.source != "solana_rpc" or event.event_type != "transfer"
        or not event.asset.startswith("SOLANA_") or event.quantity <= 0
        or event.quote_asset or event.quote_quantity or event.fee_quantity
        or not event.tx_id or not event.account
    ):
        return False

    try:
        payload = evidence.payload
        raw = json.loads(payload["raw_history_record"])
        tx = raw["transaction"]
        wallet, signature = event.account, event.tx_id
        if (
            raw["wallet_address"] != wallet or raw["signature"] != signature
            or raw["signature_info"]["signature"] != signature
            or raw["source_ref"] != payload["history_source_ref"]
            or payload["history_record_id"] != "solana:" + signature
            or tx["transaction"]["signatures"][0] != signature
            or tx["meta"]["err"] is not None
        ):
            return False
        # Derselbe Parser wie beim Import. Die unbekannte Mint wird mit
        # Groß-/Kleinschreibung in den technischen Asset-Schlüssel gebunden.
        rows = transaction_rows(wallet, signature, tx, {})
        if len(rows) != 1:
            return False
        row = rows[0]
        if (
            row["event_type"] != "token_transfer" or row["side"] != "in"
            or row["asset"] != event.asset or Decimal(row["quantity"]) != event.quantity
            or any(payload.get(k) != v for k, v in row.items())
        ):
            return False
        when = event.event_time
        utc = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
        record = HistoryRecord(
            identity="solana:" + signature, source="solana_rpc", rows=rows, raw=raw,
        )
        if (
            datetime.fromtimestamp(tx["blockTime"], timezone.utc) != utc
            or record_digest(record) != payload["history_payload_sha256"]
        ):
            return False
        return _matches_mint(tx, wallet, row["mint"])
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, ArithmeticError, OSError):
        # Fehlende oder beschädigte historische Einzelbelege bleiben offen.
        return False


def _matches_mint(tx: dict, wallet: str, mint: str) -> bool:
    if not re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", mint):
        return False
    message, meta = tx["transaction"]["message"], tx["meta"]
    keys = message["accountKeys"]
    if (
        keys[0]["signer"] is not True
        or any(key["pubkey"] == wallet for key in keys)
        or any(type(key["signer"]) is not bool for key in keys)
    ):
        return False
    # Enger Fall: genau ein bestehendes Tokenkonto, derselbe Eigentümer,
    # keine Abgänge aus dessen anderen Konten und genau eine direkte MintTo.
    def owned(field: str) -> list:
        return [
            item for item in meta[field]
            if item.get("owner") == wallet and item["mint"] == mint
        ]

    before, = owned("preTokenBalances")
    after, = owned("postTokenBalances")
    if before["accountIndex"] != after["accountIndex"]:
        return False
    destination = keys[after["accountIndex"]]["pubkey"]
    first, last = before["uiTokenAmount"], after["uiTokenAmount"]
    if first["decimals"] != last["decimals"]:
        return False
    delta = int(last["amount"]) - int(first["amount"])
    matched = 0
    for instruction in message["instructions"]:
        parsed = instruction.get("parsed")
        if not isinstance(parsed, dict) or parsed.get("type") != "mintTo":
            continue
        info = parsed["info"]
        if info.get("account") != destination:
            continue
        if (
            instruction["programId"] not in _TOKEN_PROGRAMS
            or info["mint"] != mint or not info.get("mintAuthority")
            or info["mintAuthority"] == wallet
            or not re.fullmatch(r"[0-9]+", info["amount"])
            or int(info["amount"]) != delta or delta <= 0
        ):
            return False
        matched += 1
    return matched == 1
