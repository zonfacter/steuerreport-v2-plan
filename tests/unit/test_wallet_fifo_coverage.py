from datetime import datetime, timezone
from decimal import Decimal
import json

import pytest

from steuerreport_v2.contracts.events import CanonicalEvent, CanonicalEventCreate
from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
from steuerreport_v2.contracts.tax_wallet_fifo import WalletFifoOriginRawEvidence
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.binance_journal import journal_candidates
from steuerreport_v2.domain.history_types import HistoryRecord, canonical_json, record_digest
from steuerreport_v2.domain.solana_mint_evidence import is_direct_token_mint
from steuerreport_v2.domain.tax_methodology import TaxMethodologyService
from steuerreport_v2.domain.tax_wallet_fifo import WalletFifoPreviewService
from steuerreport_v2.importers.solana_history_mapper import transaction_rows


UTC = timezone.utc
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"


def _mint_receipt(fault=None):
    mint = "Af" * 22
    wallet = "test-wallet"
    signature = "synthetic-transaction"
    timestamp = datetime(2024, 5, 1, tzinfo=UTC)

    def balance(amount):
        return {
            "accountIndex": 1, "mint": mint, "owner": wallet,
            "uiTokenAmount": {"decimals": 0, "amount": str(amount)},
        }

    instruction = {
        "programId": TOKEN_PROGRAM,
        "parsed": {
            "type": "mintTo",
            "info": {
                "mint": mint, "mintAuthority": "issuer",
                "amount": "7", "account": "token-account",
            },
        },
    }
    message = {
        "accountKeys": [
            {"pubkey": "other-payer", "signer": True},
            {"pubkey": "token-account", "signer": False},
        ],
        "instructions": [instruction],
    }
    tx = {
        "blockTime": int(timestamp.timestamp()),
        "transaction": {"signatures": [signature], "message": message},
        "meta": {
            "fee": 5000, "err": None, "preBalances": [9000, 100],
            "postBalances": [4000, 100],
            "preTokenBalances": [balance(1)], "postTokenBalances": [balance(8)],
        },
    }
    if fault == "wrong_program":
        instruction["programId"] = "not-a-token-program"
    elif fault == "wrong_quantity":
        instruction["parsed"]["info"]["amount"] = "6"
    elif fault == "wrong_destination":
        instruction["parsed"]["info"]["account"] = "another-account"
    elif fault == "wrong_mint":
        instruction["parsed"]["info"]["mint"] = mint.swapcase()
    elif fault == "transfer":
        instruction["parsed"]["type"] = "transferChecked"
    elif fault == "double":
        message["instructions"].append(instruction)
    elif fault == "authority":
        instruction["parsed"]["info"]["mintAuthority"] = wallet
    elif fault == "wallet_present":
        message["accountKeys"].append({"pubkey": wallet, "signer": True})
        tx["meta"]["preBalances"].append(100)
        tx["meta"]["postBalances"].append(100)
    elif fault == "signature":
        tx["transaction"]["signatures"] = ["different-transaction"]
    raw = {
        "source_ref": "mock", "transaction": tx, "wallet_address": wallet,
        "signature": signature, "signature_info": {"signature": signature},
    }
    rows = transaction_rows(wallet, signature, tx, {})
    row, = rows
    record = HistoryRecord(identity="solana:" + signature, source="solana_rpc", rows=rows, raw=raw)
    payload = dict(
        row, raw_history_record=canonical_json(raw), history_source_ref="mock",
        history_record_id=record.identity, history_payload_sha256=record_digest(record),
    )
    if fault == "digest":
        payload["history_payload_sha256"] = "0" * 64
    elif fault == "no_record":
        payload.pop("raw_history_record")
    elif fault == "invalid_record":
        payload["raw_history_record"] = "{"
    event = CanonicalEvent(
        event_id="e1", raw_object_id="receipt", source="solana_rpc",
        event_type="transfer", asset=row["asset"], quantity=Decimal("7"),
        account=wallet, tx_id=signature, event_time=timestamp,
    )
    evidence = WalletFifoOriginRawEvidence(
        raw_object_id="receipt", batch_id="archive", source="solana_rpc", payload=payload,
    )
    return event, evidence


@pytest.mark.parametrize("fault", [
    "wrong_program", "wrong_quantity", "wrong_destination", "wrong_mint",
    "transfer", "double", "authority", "wallet_present", "signature",
    "digest", "no_record", "invalid_record",
])
def test_unproven_mint_is_not_classified(fault):
    event, receipt = _mint_receipt(fault)
    assert not is_direct_token_mint(event, receipt)


def test_direct_mint_matches_one_event_only():
    event, receipt = _mint_receipt()
    assert is_direct_token_mint(event, receipt)
    for change in (
        {"event_time": datetime(2024, 5, 2, tzinfo=UTC)},
        {"raw_object_id": "unrelated"},
        {"account": "another-owner"},
        {"quantity": Decimal("8")},
        {"quote_asset": "EUR", "quote_quantity": Decimal("7")},
        {"tx_id": "second"},
        {"asset": "USDC"},
    ):
        assert not is_direct_token_mint(event.model_copy(update=change), receipt)


def test_direct_mint_has_a_technical_proof_and_an_economic_review(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    event, receipt = _mint_receipt()
    batch = store.create_import_batch(
        ImportBatchCreate(source="solana_rpc", filename="mint.json", file_hash="mint")
    )
    raw = store.add_raw_object(batch.batch_id, RawObjectCreate(
        row_number=1, payload_json=json.dumps(receipt.payload),
    ))
    store.add_canonical_event(CanonicalEventCreate(
        **event.model_dump(exclude={"raw_object_id", "event_id"}),
        raw_object_id=raw.raw_object_id,
    ))
    closure = WalletFifoPreviewService(store).provenance_closure_report(2024)
    one, = closure.items
    assert one.closure_status == "solana_direct_mint_economic_review"
    assert one.requires_review
    assert closure.unresolved_inbound_provenance_count == 1
    method = TaxMethodologyService(store).report(2024)
    gap = next(g for g in method.gaps if g.code == "wallet_fifo_unresolved_inbound_provenance")
    assert gap.count == 1 and gap.blocks_bmf_ready
    assert "MintTo" in gap.message and "Wert" in gap.action
    assert gap.evidence_ref.endswith("/wallet-fifo-provenance-closure")
    assert not method.bmf_ready


def _journal():
    events = [
        CanonicalEvent(
            event_id="dep", raw_object_id="receipt", source="binance",
            event_type="transfer", asset="HNT", quantity=Decimal("7"),
            account="binance", tx_id="deposit-id",
            event_time=datetime(2024, 1, 1, tzinfo=UTC),
        ),
        CanonicalEvent(
            event_id="spot", raw_object_id="ledger", source="binance",
            event_type="transfer", asset="HNT", quantity=Decimal("7"),
            account="Spot", event_time=datetime(2024, 1, 1, 0, 0, 30, tzinfo=UTC),
        ),
    ]
    evidence = {
        "receipt": WalletFifoOriginRawEvidence(
            raw_object_id="receipt", batch_id="deposit", source="binance",
            payload={
                "Status": "Completed", "TXID": "deposit-id", "Network": "SOL",
                "Address": "example", "Coin": "HNT", "Amount": "7",
            },
        ),
        "ledger": WalletFifoOriginRawEvidence(
            raw_object_id="ledger", batch_id="journal", source="binance",
            payload={
                "Account": "Spot", "User_ID": "first", "Operation": "Deposit",
                "Coin": "HNT", "Change": "7",
            },
        ),
    }
    return events, evidence


def test_a_deposit_and_its_journal_mirror_are_one_candidate():
    events, evidence = _journal()
    assert journal_candidates(events, evidence) == {"spot": events[0]}
    assert journal_candidates(events[::-1], evidence) == {"spot": events[0]}
    assert not journal_candidates(events, {})
    assert not journal_candidates(events + [events[1].model_copy(update={"event_id": "other"})], evidence)
    assert not journal_candidates(events + [events[0].model_copy(update={"event_id": "other"})], evidence)
    evidence["receipt"].payload["TXID"] = "unrelated"
    assert not journal_candidates(events, evidence)


@pytest.mark.parametrize("field, value", [
    ("Change", "8"), ("Change", "NaN"), ("Operation", "Withdraw"),
    ("Change", "-7"), ("User_ID", ""), ("Coin", "SOL"),
])
def test_unrelated_journal_is_not_a_source(field, value):
    events, evidence = _journal()
    evidence["ledger"].payload[field] = value
    assert not journal_candidates(events, evidence)


def test_journal_never_combines_multiple_user_ids():
    events, evidence = _journal()
    events.append(events[1].model_copy(update={
        "event_id": "eth", "raw_object_id": "eth-receipt", "asset": "ETH",
    }))
    evidence["eth-receipt"] = WalletFifoOriginRawEvidence(
        raw_object_id="eth-receipt", batch_id="another-ledger", source="binance",
        payload={"User ID": "second", "Account": "Spot"},
    )
    assert not journal_candidates(events, evidence)


def test_fiat_purchase_requires_the_complete_transaction_id_in_the_journal():
    events, evidence = _journal()
    events[0] = events[0].model_copy(update={"quote_asset": "EUR", "quote_quantity": Decimal("15")})
    evidence["receipt"].payload = {
        "Status": "Successful", "Transaction ID": "deposit-id", "Receive Amount": "7 HNT",
    }
    evidence["ledger"].payload.update({"Operation": "Buy Crypto", "Remark": "Order: deposit-id"})
    assert journal_candidates(events, evidence) == {"spot": events[0]}
    evidence["ledger"].payload["Remark"] = "Order: deposit-id-2"
    assert not journal_candidates(events, evidence)


def test_deposit_receipt_and_journal_must_not_identify_different_users():
    events, evidence = _journal()
    evidence["receipt"].payload["User ID"] = "second"
    assert not journal_candidates(events, evidence)


def test_manual_evidence_only_explains_a_combined_deposit_file():
    events, evidence = _journal()
    evidence["ledger"].payload.pop("User_ID")
    manual = frozenset({"dep"})
    assert not journal_candidates(events, evidence, manual_deposits=manual)
    evidence["ledger"] = evidence["ledger"].model_copy(update={"batch_id": "deposit"})
    assert not journal_candidates(events, evidence)
    assert journal_candidates(events, evidence, manual_deposits=manual) == {"spot": events[0]}
    evidence["receipt"].payload["Status"] = "Failed"
    assert not journal_candidates(events, evidence, manual_deposits=manual)


@pytest.mark.parametrize("fault", [
    "none", "wrong_id", "unrelated_target", "other_network",
    "failed", "asset", "other_spot", "new_record", "different_amount", "missing_raw",
])
def test_legacy_hnt_requires_a_separate_payer_and_tracker_pair(fault):
    events, evidence = _journal()
    events[1] = events[1].model_copy(update={"raw_object_id": None})
    raw = {"Network": "HNT", "Address": "legacy", "TXID": "deposit-id"}
    evidence["receipt"].payload = raw
    assert not journal_candidates(events, evidence)
    if fault == "wrong_id":
        raw["TXID"] = "someone-else"
    elif fault == "unrelated_target":
        events[1] = events[1].model_copy(update={"tx_id": "other"})
    elif fault == "other_network":
        raw["Network"] = "SOL"
    elif fault == "failed":
        raw["Status"] = "Failed"
    elif fault == "asset":
        events = [row.model_copy(update={"asset": "SOL"}) for row in events]
    elif fault == "other_spot":
        events.append(events[1].model_copy(update={"event_id": "again"}))
    elif fault == "new_record":
        events[1] = events[1].model_copy(update={"raw_object_id": "missing"})
    elif fault == "different_amount":
        raw["Amount"] = "5"
    elif fault == "missing_raw":
        del evidence["receipt"]
    expected = {"spot": events[0]} if fault == "none" else {}
    assert journal_candidates(events, evidence, legacy_hnt=frozenset({"dep"})) == expected


def test_two_funding_references_must_not_collide_with_anonymous_entries():
    events, evidence = _journal()
    events[0] = events[0].model_copy(update={
        "account": "Funding", "event_type": "trade", "quote_asset": "EUR",
        "quote_quantity": Decimal("15"), "tx_id": None,
    })
    assert not journal_candidates(events, evidence)
    assert not journal_candidates(events, {})
