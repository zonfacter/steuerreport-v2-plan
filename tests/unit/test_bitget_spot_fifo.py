from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json

import pytest

from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.bitget_spot_fifo import BitgetSpotFifoChainError, verified_bitget_spot_fifo_chain


ACCOUNT = "Bitget archive fixture"
ASSET = "TEST"
ZIP = "a" * 64
DOCUMENT = "b" * 64
STAMP = "1736035200000"
LATER = "1736035201000"


def _dump(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _carrier(posting):
    original = _dump({"raw_row": posting})
    return {_digest(original): {"source": "bitget_api_tax_fixture", "original_json": original}}


def _receipt(index, *, balance=None, duplicate_posting=False):
    base_id, business_id, epoch, base_qty, quote_qty, base_fee, quote_fee, expected_balance = (
        ("90", "100", STAMP, "2", "-20", "-0.02", "0", "2.23"),
        ("100", "101", STAMP, "3", "-30", "-0.03", "0", "5.20"),
        ("200", "102", LATER, "-4", "40", "0", "-0.04", "1.20"),
    )[index]
    if duplicate_posting:
        base_id = "90"
    bought = not base_qty.startswith("-")
    direction = "buy" if bought else "sell"
    fee_asset, fee = (ASSET, "0.02" if index == 0 else "0.03") if bought else ("EUR", "0.04")
    base = {"id": base_id, "bizOrderId": business_id, "coin": ASSET, "ts": epoch,
            "amount": base_qty, "fee": base_fee, "balance": balance or expected_balance,
            "spotTaxType": "Buy" if bought else "Sell"}
    quote = {"id": str(int(base_id) + 1), "bizOrderId": business_id, "coin": "EUR", "ts": epoch,
             "amount": quote_qty, "fee": quote_fee, "balance": "110",
             "spotTaxType": "Sell" if bought else "Buy"}
    original = {"Base Asset": ASSET, "Quote Asset": "EUR", "Direction": direction.upper(),
                "Amount": base_qty.lstrip("-"), "Total": quote_qty.lstrip("-"), "Fee Coin": fee_asset, "Fee": fee}
    proof = {
        "source_zip_sha256": ZIP, "documents": {"spot": DOCUMENT},
        "account_attribution": "archived_bitget_owner_product_pair_no_provider_uid",
        "original_rows": [{"document": "spot", "line": index + 2, "original": original,
                           "row_sha256": _digest(_dump(original))}],
        "native_api_rows": [[posting["id"], {"raw": posting, "carriers": _carrier(posting)}]
                            for posting in (base, quote)],
        "economic_posting_evidence": {
            "received": ASSET if bought else "EUR", "received_quantity": base_qty if bought else quote_qty,
            "outgoing": "EUR" if bought else ASSET, "outgoing_quantity": quote_qty if bought else base_qty,
        },
    }
    reference = f"bitget:archived-account:spot:{business_id}"
    event_time = datetime.fromtimestamp(int(epoch) // 1000, tz=timezone.utc)
    payload = {
        "Time": event_time.isoformat(), "Account": ACCOUNT, "source_ref": reference, "tx_id": reference,
        "Trading Pair": f"{ASSET}/EUR", "Action": direction,
        "Quantity": base_qty.lstrip("-"), "Transacted amount": quote_qty.lstrip("-"),
        "receipt_fee_posting_treatment": "separately_debited_in_running_balance",
        "fee_asset": fee_asset, "receipt_fee_asset": fee_asset,
        "fee_quantity": fee, "receipt_fee_quantity": fee,
    }
    event = CanonicalEventCreate(
        source="bitget", account=ACCOUNT, event_time=event_time, event_type="trade",
        asset=ASSET, quantity=Decimal(base_qty), quote_asset="EUR", quote_quantity=abs(Decimal(quote_qty)),
        fee_asset=fee_asset, fee_quantity=Decimal(fee), source_ref=reference, tx_id=reference,
    )
    return event, payload, proof


def _store(tmp_path, mocked_problem=None):
    store = DuckDbStore(tmp_path / "bitget-chain.duckdb")
    context = {
        "archived_receipt_migration": "2026-12-04-v1", "provider_account_binding": "archive_attribution_only",
        "export_timezone": "UTC", "product_scope": "spot", "receipts_sha256": ZIP,
    }
    batch = store.create_import_batch(ImportBatchCreate(source="bitget", import_context=context))
    rows = []
    for index in (2, 1, 0):
        event, raw, proof = _receipt(
            index, balance="5.21" if mocked_problem == "balance" and index == 1 else None,
            duplicate_posting=mocked_problem == "duplicate" and index == 1,
        )
        if index == 1:
            if mocked_problem == "document":
                proof["documents"]["spot"] = "c" * 64
            if mocked_problem == "native":
                proof["native_api_rows"][0][1]["raw"]["balance"] = "999"
            if mocked_problem == "fees":
                raw["receipt_fee_quantity"] = "0.01"
            if mocked_problem == "uploaded_row":
                proof["original_rows"][0]["original"]["Amount"] = "99"
            if mocked_problem == "business":
                raw["tx_id"] = "bad-test-reference"
        raw["receipt_provenance_json"] = _dump(proof)
        entry = store.add_raw_object(batch.batch_id, RawObjectCreate(row_number=index + 1, payload_json=_dump(raw)))
        rows.append(store.add_canonical_event(event.model_copy(update={"raw_object_id": entry.raw_object_id})))
    return store, rows


def test_archived_bitget_base_fifo_uses_provider_posting_order_and_charges_same_asset_fee_once(tmp_path):
    store, rows = _store(tmp_path)
    chain = verified_bitget_spot_fifo_chain(store, rows, ACCOUNT, ASSET)
    assert chain == verified_bitget_spot_fifo_chain(store, reversed(rows), ACCOUNT, ASSET)
    assert len(chain.evidence_sha256) == 64
    assert chain.opening_quantity == Decimal("0.25")
    assert chain.closing_quantity == Decimal("1.20")
    assert [entry.event_id for entry in chain.entries] == [row.event_id for row in reversed(rows)]
    assert [entry.posting_id for entry in chain.entries] == [90, 100, 200]
    assert [entry.net_quantity for entry in chain.entries] == [Decimal("1.98"), Decimal("2.97"), Decimal("-4")]
    assert [entry.same_asset_fee for entry in chain.entries] == [Decimal("0.02"), Decimal("0.03"), Decimal("0")]


@pytest.mark.parametrize(("problem", "reason"), [
    ("balance", "balance_gap"),
    ("duplicate", "duplicate_posting"),
    ("document", "mixed_document_bindings"),
    ("native", "native_original_mismatch"),
    ("fees", "fee_evidence_mismatch"),
    ("uploaded_row", "original_document_mismatch"),
    ("business", "execution_binding_mismatch"),
])
def test_archived_bitget_fifo_refuses_incomplete_or_conflicting_receipts(tmp_path, problem, reason):
    store, rows = _store(tmp_path, problem)
    with pytest.raises(BitgetSpotFifoChainError, match=f"^bitget_spot_fifo_{reason}$"):
        verified_bitget_spot_fifo_chain(store, rows, ACCOUNT, ASSET)


def test_archived_bitget_fifo_requires_exact_stored_scope_and_base_legs(tmp_path):
    store, rows = _store(tmp_path)
    with pytest.raises(BitgetSpotFifoChainError, match="bitget_spot_fifo_incomplete_canonical_scope"):
        verified_bitget_spot_fifo_chain(store, rows[:-1], ACCOUNT, ASSET)
    altered = deepcopy(rows)
    altered[0].quantity = Decimal("-9")
    with pytest.raises(BitgetSpotFifoChainError, match="bitget_spot_fifo_canonical_scope_changed"):
        verified_bitget_spot_fifo_chain(store, altered, ACCOUNT, ASSET)
    counterleg = store.add_canonical_event(CanonicalEventCreate(
        source="bitget", account=ACCOUNT, event_time=rows[0].event_time, event_type="trade",
        asset="OTHER", quote_asset=ASSET, quantity=Decimal("3"), quote_quantity=Decimal("2"),
    ))
    with pytest.raises(BitgetSpotFifoChainError, match="bitget_spot_fifo_unsupported_account_movement"):
        verified_bitget_spot_fifo_chain(store, [*rows, counterleg], ACCOUNT, ASSET)
