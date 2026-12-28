"""Nachweis einer konfigurierten SPL-Mint aus archivierten RPC-Einzeltransfers."""
from datetime import datetime, timezone
from decimal import Decimal
import json

from steuerreport_v2.domain.asset_identity import TokenIdentity, identity_from_payload
from steuerreport_v2.domain.solana_receipts import decode_base58, receipt_transaction
from steuerreport_v2.importers.solana_history_mapper import transaction_rows


def _match(payload, *, symbol, mint, quantity, event_time, signature, account, wallet):
    # Legacy rows can carry an uppercased mint as their label. Never reverse
    # that label into an address. The RPC balance must match the exact mint.
    if (payload.get("source") != "solana_rpc" or payload.get("event_type") != "token_transfer"
            or payload.get("asset") not in (symbol, mint, mint.upper()) or payload.get("tx_id") != signature
            or payload.get("wallet_address") != account or (wallet and wallet != account)
            or len(decode_base58(account)) != 32 or len(decode_base58(signature)) != 64):
        raise ValueError("rpc_transfer_identity")
    if (payload.get("side") != ("in" if quantity > 0 else "out") or not quantity
            or Decimal(str(payload["quantity"])) != quantity.copy_abs()):
        raise ValueError("rpc_transfer_amount")
    if event_time.tzinfo is None:
        event_time = event_time.replace(tzinfo=timezone.utc)
    if datetime.fromisoformat(payload["timestamp_utc"]) != event_time:
        raise ValueError("rpc_transfer_time")
    tx = receipt_transaction(payload)
    signatures = tx["transaction"]["signatures"]
    if (not isinstance(signatures, list) or not signatures or signatures[0] != signature
            or tx["meta"]["err"] is not None
            or datetime.fromtimestamp(tx["blockTime"], timezone.utc) != event_time):
        raise ValueError("rpc_transfer_receipt")

    # Reconstruct the signed wallet movement using the same account and
    # raw-unit checks as the importer. A ticker or another owner's balance is insufficient.
    rows = transaction_rows(account, signature, tx, {mint: symbol})
    matches = [row for row in rows if row["event_type"] == "token_transfer"
               and row["side"] == payload["side"] and Decimal(row["quantity"]) == quantity.copy_abs()]
    if len(matches) != 1 or matches[0]["mint"] != mint:
        raise ValueError("rpc_transfer_ambiguous")
    scales = set()
    for key in ("preTokenBalances", "postTokenBalances"):
        for item in tx["meta"][key]:
            if item["mint"] == mint and item["owner"] == account:
                ui = item["uiTokenAmount"]
                if "amount" not in ui or type(ui.get("decimals")) is not int:
                    raise ValueError("rpc_transfer_scale")
                scales.add(ui["decimals"])
    if len(scales) != 1:
        raise ValueError("rpc_transfer_scale")
    decimals = scales.pop()
    evidence = {"mint": mint, "decimals": decimals, **payload}
    mapped = identity_from_payload(evidence, role="asset", source="solana_rpc", quantity=quantity)
    actual = TokenIdentity("solana", mint, decimals)
    if mapped != actual or payload.get("assetAddress") not in (None, "", mint):
        raise ValueError("rpc_transfer_conflict")
    return actual


def archived_market_identity(con, symbol: str, mint: str) -> TokenIdentity | None:
    """Nur für die Marktansicht. Unklare oder gemischte Transferbelege bleiben offen."""
    try:
        if len(decode_base58(mint)) != 32:
            return None
        rows = con.execute("""
            select e.quantity, e.event_time, e.tx_id, e.account, e.wallet, r.payload_json, b.source
            from canonical_events e
            join raw_objects r on r.raw_object_id=e.raw_object_id
            join raw_import_batches b on b.batch_id=r.batch_id
            where e.source='solana_rpc' and e.asset=?
              and e.event_type in ('transfer', 'reward', 'income')
              and contains(r.payload_json, 'raw_row')
            """, [symbol]).fetchall()
        found = None
        for quantity, at, sig, account, wallet, raw, source in rows:
            payload = json.loads(raw)
            if not isinstance(payload, dict) or payload.get("source") != "solana_rpc" or payload.get("event_type") != "token_transfer":
                continue
            if source != "solana_rpc" or payload.get("asset_address") not in (None, "", mint):
                return None
            identity = _match(payload, symbol=symbol, mint=mint, quantity=quantity, event_time=at,
                              signature=sig, account=account, wallet=wallet)
            if found is not None and found != identity:
                return None
            found = identity
        return found
    except (ValueError, KeyError, TypeError, SyntaxError, RecursionError, ArithmeticError, OSError, IndexError):
        return None
