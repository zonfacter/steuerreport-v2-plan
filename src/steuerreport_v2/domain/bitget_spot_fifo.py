"""Verify the immutable native posting chain for one archived Bitget Spot account and base asset."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import hashlib
import json
import re
from typing import Iterable

from steuerreport_v2.contracts.events import CanonicalEvent
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.tax_time import as_utc


_ARCHIVE_VERSION = "2026-12-04-v1"
_ACCOUNT_ATTRIBUTION = "archived_bitget_owner_product_pair_no_provider_uid"
_FEE_TREATMENT = "separately_debited_in_running_balance"
_SHA256 = re.compile(r"[0-9a-f]{64}")
_UINT = re.compile(r"[1-9][0-9]{0,29}")
_DECIMAL = re.compile(r"-?[0-9]{1,39}(?:\.[0-9]{1,38})?")
_EVENT_FIELDS = (
    "event_id", "source", "account", "event_type", "asset", "quantity", "quote_asset",
    "quote_quantity", "fee_asset", "fee_quantity", "event_time", "source_ref", "tx_id", "raw_object_id",
)


class BitgetSpotFifoChainError(ValueError):
    """The selected scope does not have a complete and consistent canonical receipt chain."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class BitgetSpotFifoEntry:
    event_id: str
    posted_at: datetime
    posting_id: int
    signed_quantity: Decimal
    same_asset_fee: Decimal
    balance_after: Decimal

    @property
    def net_quantity(self) -> Decimal:
        with localcontext() as arithmetic:
            arithmetic.prec = 100
            return self.signed_quantity - self.same_asset_fee


@dataclass(frozen=True)
class BitgetSpotFifoChain:
    entries: tuple[BitgetSpotFifoEntry, ...]
    opening_quantity: Decimal
    closing_quantity: Decimal
    evidence_sha256: str


@dataclass(frozen=True)
class _NativePosting:
    posting_id: int
    business_id: str
    posted_at: datetime
    asset: str
    quantity: Decimal
    fee: Decimal
    balance_after: Decimal


@dataclass(frozen=True)
class _VerifiedReceipt:
    entry: BitgetSpotFifoEntry
    native_posting_ids: tuple[int, int]
    document: tuple[str, str]
    document_line: int
    batch_id: str
    raw_object_id: str
    raw_sha256: str


def _need(condition: bool, code: str) -> None:
    if not condition:
        raise BitgetSpotFifoChainError(code)


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _serialized(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict:
    values = dict(pairs)
    _need(len(values) == len(pairs), "bitget_spot_fifo_ambiguous_json")
    return values


def _object(value: str) -> dict:
    _need(isinstance(value, str) and bool(value), "bitget_spot_fifo_receipt_required")
    result = json.loads(value, object_pairs_hook=_unique_pairs)
    _need(isinstance(result, dict), "bitget_spot_fifo_invalid_receipt")
    return result


def _decimal(value: str) -> Decimal:
    _need(isinstance(value, str) and bool(_DECIMAL.fullmatch(value)), "bitget_spot_fifo_invalid_quantity")
    return Decimal(value)


def _uint(value: str) -> int:
    _need(isinstance(value, str) and bool(_UINT.fullmatch(value)), "bitget_spot_fifo_invalid_posting_identity")
    return int(value)


def _native_posting(value: list) -> _NativePosting:
    raw_id, evidence = value
    raw = evidence["raw"]
    _need(raw["id"] == raw_id, "bitget_spot_fifo_posting_id_mismatch")
    posting_id = _uint(raw_id)
    _uint(raw["bizOrderId"])
    posted_at = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=_uint(raw["ts"]))
    quantity, fee, balance = (_decimal(raw[field]) for field in ("amount", "fee", "balance"))
    direction = "Buy" if quantity > 0 else "Sell"
    _need(
        quantity != 0 and fee <= 0 and balance >= 0 and raw["spotTaxType"] == direction,
        "bitget_spot_fifo_native_posting_mismatch",
    )
    carriers = evidence["carriers"]
    _need(isinstance(carriers, dict) and bool(carriers), "bitget_spot_fifo_missing_native_original")
    for original_hash, origin in carriers.items():
        original = origin["original_json"]
        _need(
            origin["source"].startswith("bitget_api_tax_")
            and _sha(original) == original_hash
            and _object(original)["raw_row"] == raw,
            "bitget_spot_fifo_native_original_mismatch",
        )
    return _NativePosting(posting_id, raw["bizOrderId"], posted_at, raw["coin"], quantity, fee, balance)


def _verify_receipt(row: dict) -> _VerifiedReceipt:
    raw = _object(row["payload_json"])
    context = _object(row["import_context_json"])
    proof = _object(raw["receipt_provenance_json"])
    zip_hash = proof["source_zip_sha256"]
    document_hash = proof["documents"]["spot"]
    _need(
        row["batch_source"] == row["source"] == "bitget" and row["connection_id"] is None
        and context.get("archived_receipt_migration") == _ARCHIVE_VERSION
        and context.get("provider_account_binding") == "archive_attribution_only"
        and context.get("export_timezone") == "UTC" and context.get("product_scope") == "spot"
        and raw.get("Account") == row["account"] and proof["account_attribution"] == _ACCOUNT_ATTRIBUTION
        and context.get("receipts_sha256") == zip_hash
        and set(proof["documents"]) == {"spot"} and _SHA256.fullmatch(zip_hash) and _SHA256.fullmatch(document_hash),
        "bitget_spot_fifo_archive_binding_mismatch",
    )
    native_raw = proof["native_api_rows"]
    _need(isinstance(native_raw, list) and len(native_raw) == 2, "bitget_spot_fifo_trade_legs_missing")
    postings = {posting.asset: posting for posting in map(_native_posting, native_raw)}
    asset, quote_asset = row["asset"], row["quote_asset"]
    _need(asset != quote_asset and set(postings) == {asset, quote_asset}, "bitget_spot_fifo_trade_assets_mismatch")
    base, quote = postings[asset], postings[quote_asset]
    reference = f"bitget:archived-account:spot:{base.business_id}"
    precise_time = as_utc(row["event_time"])
    _need(
        base.business_id == quote.business_id
        and base.posted_at == quote.posted_at == precise_time
        and row["source_ref"] == row["tx_id"] == raw.get("source_ref") == raw.get("tx_id") == reference
        and as_utc(datetime.fromisoformat(raw["Time"])) == precise_time,
        "bitget_spot_fifo_execution_binding_mismatch",
    )

    bought = base.quantity > 0
    received, outgoing = (base, quote) if bought else (quote, base)
    direction = "buy" if bought else "sell"
    economic = proof["economic_posting_evidence"]
    _need(
        base.quantity == row["quantity"]
        and row["quote_quantity"] is not None
        and abs(quote.quantity) == row["quote_quantity"] and outgoing.quantity < 0
        and raw.get("Action") == direction and raw.get("Trading Pair") == f"{asset}/{quote_asset}"
        and _decimal(raw["Quantity"]) == abs(base.quantity)
        and _decimal(raw["Transacted amount"]) == abs(quote.quantity)
        and economic["received"] == received.asset and economic["outgoing"] == outgoing.asset
        and _decimal(economic["received_quantity"]) == received.quantity
        and _decimal(economic["outgoing_quantity"]) == outgoing.quantity,
        "bitget_spot_fifo_trade_economics_mismatch",
    )
    fee = -received.fee
    _need(
        outgoing.fee == 0 and 0 < fee < received.quantity
        and row["fee_asset"] == raw.get("fee_asset") == raw.get("receipt_fee_asset") == received.asset
        and row["fee_quantity"] == _decimal(raw["fee_quantity"]) == _decimal(raw["receipt_fee_quantity"]) == fee
        and raw.get("receipt_fee_posting_treatment") == _FEE_TREATMENT,
        "bitget_spot_fifo_fee_evidence_mismatch",
    )
    receipt, = proof["original_rows"]
    original = receipt["original"]
    line = receipt["line"]
    _need(
        receipt["document"] == "spot" and type(line) is int and line >= 2
        and receipt["row_sha256"] == _sha(_serialized(original))
        and original["Base Asset"] == asset and original["Quote Asset"] == quote_asset
        and original["Direction"].lower() == direction
        and abs(_decimal(original["Amount"])) == abs(base.quantity)
        and abs(_decimal(original["Total"])) == abs(quote.quantity)
        and original["Fee Coin"] == received.asset and abs(_decimal(original["Fee"])) == fee,
        "bitget_spot_fifo_original_document_mismatch",
    )
    return _VerifiedReceipt(
        BitgetSpotFifoEntry(row["event_id"], base.posted_at, base.posting_id, base.quantity, -base.fee, base.balance_after),
        (base.posting_id, quote.posting_id), (zip_hash, document_hash), line,
        row["batch_id"], row["raw_object_id"], _sha(row["payload_json"]),
    )


def _read_scope(store: DuckDbStore, account: str, asset: str) -> list[dict]:
    columns = ", ".join(f"e.{field}" for field in _EVENT_FIELDS)
    with store.connect() as con:
        query = con.execute(
            f"""select {columns}, r.payload_json, b.batch_id, b.source as batch_source,
                       b.connection_id, b.import_context_json
                from canonical_events e left join raw_objects r using (raw_object_id)
                left join raw_import_batches b using (batch_id)
                where e.account=? and (e.asset=? or e.quote_asset=? or e.fee_asset=?)""",
            [account, asset, asset, asset],
        )
        names = [col[0] for col in query.description]
        return [dict(zip(names, row, strict=True)) for row in query.fetchall()]


def verified_bitget_spot_fifo_chain(
    store: DuckDbStore, events: Iterable[CanonicalEvent], account: str, asset: str,
) -> BitgetSpotFifoChain:
    """Bind canonical Spot trades to their original postings and reconcile exact running balances."""
    _need(bool(account and asset), "bitget_spot_fifo_scope_required")
    rows = _read_scope(store, account, asset)
    _need(bool(rows), "bitget_spot_fifo_empty_scope")
    supplied = [event for event in events if event.account == account and asset in (
        event.asset, event.quote_asset, event.fee_asset,
    )]
    by_id = {event.event_id: event for event in supplied}
    _need(
        len(supplied) == len(by_id) and by_id.keys() == {row["event_id"] for row in rows},
        "bitget_spot_fifo_incomplete_canonical_scope",
    )

    with localcontext() as arithmetic:
        arithmetic.prec = 100
        receipts = []
        for row in rows:
            event = by_id[row["event_id"]]
            _need(
                row["asset"] == asset and row["event_type"] == "trade" and row["source"] == "bitget",
                "bitget_spot_fifo_unsupported_account_movement",
            )
            row["event_time"] = as_utc(row["event_time"])
            supplied_fields = {field: getattr(event, field) for field in _EVENT_FIELDS}
            supplied_fields["event_time"] = as_utc(event.event_time)
            _need(
                all(supplied_fields[field] == row[field] for field in _EVENT_FIELDS),
                "bitget_spot_fifo_canonical_scope_changed",
            )
            try:
                receipts.append(_verify_receipt(row))
            except BitgetSpotFifoChainError:
                raise
            except (ArithmeticError, KeyError, TypeError, AttributeError, ValueError, RecursionError):
                raise BitgetSpotFifoChainError("bitget_spot_fifo_invalid_receipt") from None

        _need(len({receipt.document for receipt in receipts}) == 1, "bitget_spot_fifo_mixed_document_bindings")
        post_ids = {posting for receipt in receipts for posting in receipt.native_posting_ids}
        _need(
            len(post_ids) == 2 * len(receipts) and len({receipt.document_line for receipt in receipts}) == len(receipts),
            "bitget_spot_fifo_duplicate_posting",
        )
        receipts.sort(key=lambda receipt: (receipt.entry.posted_at, receipt.entry.posting_id))
        entries = tuple(receipt.entry for receipt in receipts)
        opening = entries[0].balance_after - entries[0].net_quantity
        prior = opening
        _need(prior >= 0, "bitget_spot_fifo_balance_gap")
        for entry in entries:
            _need(prior + entry.net_quantity == entry.balance_after, "bitget_spot_fifo_balance_gap")
            prior = entry.balance_after
        evidence = _sha(_serialized({
            "version": 1, "account": account, "asset": asset, "document": receipts[0].document,
            "receipts": [(receipt.entry.event_id, receipt.native_posting_ids, receipt.document_line,
                          receipt.batch_id, receipt.raw_object_id, receipt.raw_sha256) for receipt in receipts],
        }))
    return BitgetSpotFifoChain(entries, opening, prior, evidence)
