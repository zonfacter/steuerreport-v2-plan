"""Wiederholung älterer Solana-Importe mit getrenntem Gebührenzahler."""
from decimal import Decimal
import json

import pytest

from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.importers import raw_normalizer
from steuerreport_v2.importers.csv_raw_importer import CsvRawImporter
from steuerreport_v2.importers.raw_normalizer import RawNormalizer
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder


def _row(*, wallet="local-wallet", payer="other-wallet", signature="synthetic-tx"):
    return {
        "timestamp_utc": "2023-08-03T02:11:00Z",
        "event_type": "solana_tx",
        "asset": "SOL",
        "quantity": "0",
        "tx_id": signature,
        "wallet_address": wallet,
        "fee_asset": "SOL",
        "fee": "0.0000067",
        "v1_unique_event_id": "test-history",
        "raw_row": {
            "transaction": {
                "signatures": [signature],
                "message": {"accountKeys": [{"pubkey": payer, "signer": True}]},
            },
            "meta": {
                "err": None,
                "fee": 6700,
                "preBalances": [1_000_000_000],
                "postBalances": [999_993_300],
                "preTokenBalances": [],
                "postTokenBalances": [],
            },
        },
    }


@pytest.fixture
def scope_file(tmp_path, monkeypatch):
    cfg = tmp_path / "solana_v1_ownership_scope.json"
    monkeypatch.setattr(raw_normalizer, "DEFAULT_SOLANA_OWNERSHIP_CONFIG", cfg)
    return cfg


def _make(tmp_path, rows):
    store = DuckDbStore(tmp_path / "test.duckdb")
    batch = CsvRawImporter(store).import_rows(
        source="solana_rpc", filename="archived.json", file_hash="fixture-import", rows=rows,
    )
    return store, batch.batch_id


def _exclude(cfg, wallet="local-wallet"):
    cfg.write_text(json.dumps({
        "wallet": wallet,
        "outside_owned_wallet_scope_txids": ["synthetic-tx"],
    }), encoding="utf-8")


def test_confirmed_neutral_row_survives_missing_config_and_repeated_import(tmp_path, scope_file):
    _exclude(scope_file)
    store, batch_id = _make(tmp_path, [_row()])
    previous, = RawNormalizer(store).normalize_batch(batch_id)
    assert previous.account == "solana_rpc_unowned_evidence"
    assert previous.fee_quantity is None
    original = store.list_raw_objects(batch_id)[0].payload_json
    scope_file.unlink()
    for _ in range(2):
        restored, = RawNormalizer(store).normalize_batch(batch_id)
        assert restored == previous
        assert store.list_raw_objects(batch_id)[0].payload_json == original
        assert all(item.delta_quantity == 0 for item in BalanceLedgerBuilder(store).rebuild())


@pytest.mark.parametrize("as_json", [False, True])
def test_external_payer_never_changes_balance_or_proves_ownership(tmp_path, scope_file, as_json):
    row = _row()
    if as_json:
        row["raw_row"] = json.dumps(row["raw_row"])
    store, batch_id = _make(tmp_path, [row])
    event, = RawNormalizer(store).normalize_batch(batch_id)
    assert event.account == "local-wallet"
    assert event.event_type == "unknown" and event.quantity == 0
    assert event.fee_quantity is None and event.fee_asset is None
    assert all(item.delta_quantity == 0 for item in BalanceLedgerBuilder(store).rebuild())


def test_prior_neutral_decision_does_not_transfer_to_another_wallet(tmp_path, scope_file):
    _exclude(scope_file)
    store, batch_id = _make(tmp_path, [_row(), _row(wallet="other-wallet")])
    events = RawNormalizer(store).normalize_batch(batch_id)
    assert len(events) == 2
    assert {e.account for e in events} == {"solana_rpc_unowned_evidence", "other-wallet"}
    payer, = [e for e in events if e.account == "other-wallet"]
    assert payer.fee_quantity == Decimal("0.0000067")
    assert sum(e.delta_quantity for e in BalanceLedgerBuilder(store).rebuild()) == Decimal("-0.0000067")


def test_previous_scope_can_be_explicitly_cleared(tmp_path, scope_file):
    _exclude(scope_file)
    store, batch_id = _make(tmp_path, [_row()])
    RawNormalizer(store).normalize_batch(batch_id)
    scope_file.write_text('{"outside_owned_wallet_scope_txids":[]}', encoding="utf-8")
    refreshed, = RawNormalizer(store).normalize_batch(batch_id)
    assert refreshed.account == "local-wallet"
    assert refreshed.fee_quantity is None


def test_replay_does_not_carry_exclusion_to_own_fee_or_modified_evidence(tmp_path, scope_file):
    _exclude(scope_file)
    store, batch_id = _make(tmp_path, [_row()])
    before, = RawNormalizer(store).normalize_batch(batch_id)
    scope_file.unlink()
    # Synthetic replacement simulates a conflicting archive using the same raw key.
    with store.connect() as con:
        con.execute(
            "update raw_objects set payload_json=? where raw_object_id=?",
            [json.dumps(_row(payer="local-wallet")), before.raw_object_id],
        )
    after, = RawNormalizer(store).normalize_batch(batch_id)
    assert after.account == "local-wallet"
    assert after.fee_quantity == Decimal("0.0000067")


@pytest.mark.parametrize("change", ["different_signature", "second_signature", "no_signature", "wrong_fee", "missing_key", "not_signer", "other_asset"])
def test_foreign_payer_requires_primary_signature_and_identical_fee(tmp_path, scope_file, change):
    row = _row()
    tx = row["raw_row"]["transaction"]
    if change == "different_signature":
        tx["signatures"] = ["other-id"]
    elif change == "second_signature":
        tx["signatures"].insert(0, "another-id")
    elif change == "no_signature":
        del tx["signatures"]
    elif change == "wrong_fee":
        row["raw_row"]["meta"]["fee"] = 9000
    elif change == "missing_key":
        tx["message"]["accountKeys"] = []
    elif change == "not_signer":
        tx["message"]["accountKeys"][0]["signer"] = False
    elif change == "other_asset":
        row["fee_asset"] = "USDT"
    store, batch_id = _make(tmp_path, [row])
    event, = RawNormalizer(store).normalize_batch(batch_id)
    assert event.account == "local-wallet"
    assert event.fee_asset == row["fee_asset"]
    assert event.fee_quantity == Decimal("0.0000067")


@pytest.mark.parametrize("wallet", ["", "other ", None, 17])
def test_malformed_wallet_cannot_widen_exclusion(scope_file, wallet):
    _exclude(scope_file, wallet)
    with pytest.raises(ValueError, match="solana_ownership_scope_config_invalid"):
        RawNormalizer._load_solana_unowned_txids(scope_file)


def test_failed_replay_retains_verified_events(tmp_path, scope_file, monkeypatch):
    _exclude(scope_file)
    store, batch_id = _make(tmp_path, [_row()])
    previous = RawNormalizer(store).normalize_batch(batch_id)
    stored = store.list_canonical_events(batch_id)
    with store.connect() as con:
        con.execute("update raw_import_batches set status='normalized' where batch_id=?", [batch_id])
    scope_file.unlink()

    def fail_insert(*args, **kwargs):
        raise RuntimeError("injected insert failure")

    with monkeypatch.context() as context:
        context.setattr(store, "_insert_canonical_events", fail_insert)
        with pytest.raises(RuntimeError, match="injected insert failure"):
            RawNormalizer(store).normalize_batch(batch_id)
    assert store.get_import_batch(batch_id).status == "loaded"
    assert store.list_canonical_events(batch_id) == stored
    assert RawNormalizer(store).normalize_batch(batch_id) == previous


@pytest.mark.parametrize("required, cleared", [(None, False), (0, False), (2, False), (1, True)])
def test_compact_solana_account_keys_need_a_matching_header(tmp_path, scope_file, required, cleared):
    row = _row()
    message = row["raw_row"]["transaction"]["message"]
    message["accountKeys"] = ["other-wallet"]
    if required is not None:
        message["header"] = {"numRequiredSignatures": required}
    store, batch_id = _make(tmp_path, [row])
    event, = RawNormalizer(store).normalize_batch(batch_id)
    assert (event.fee_quantity is None) is cleared


def test_v2_history_is_not_reclassified_by_legacy_exclusions(tmp_path, scope_file):
    _exclude(scope_file)
    row = _row(payer="local-wallet")
    row["history_mapper_version"] = "2"
    store, batch_id = _make(tmp_path, [row])
    event, = RawNormalizer(store).normalize_batch(batch_id)
    assert event.account == "local-wallet"
    assert event.fee_quantity == Decimal("0.0000067")


def test_foreign_payer_does_not_remove_token_movement(tmp_path, scope_file):
    row = _row()
    row.update(asset="USDC", quantity="23", event_type="token_transfer", side="in")
    store, batch_id = _make(tmp_path, [row])
    event, = RawNormalizer(store).normalize_batch(batch_id)
    assert event.fee_quantity is None and event.fee_asset is None
    assert event.asset == "USDC" and event.quantity == 23
    assert event.account == "local-wallet"
    assert [(e.asset, e.delta_quantity) for e in BalanceLedgerBuilder(store).rebuild()] == [("USDC", Decimal("23"))]


def test_sibling_rows_must_supply_their_own_fee_evidence(tmp_path, scope_file):
    sibling = _row()
    del sibling["raw_row"]["transaction"]["signatures"]
    store, batch_id = _make(tmp_path, [_row(), sibling])
    events = RawNormalizer(store).normalize_batch(batch_id)
    assert len(events) == 2
    assert {e.fee_quantity for e in events} == {None, Decimal("0.0000067")}


def test_changed_time_does_not_restore_neutral_marker(tmp_path, scope_file):
    _exclude(scope_file)
    store, batch_id = _make(tmp_path, [_row()])
    before, = RawNormalizer(store).normalize_batch(batch_id)
    scope_file.unlink()
    changed = dict(_row(), timestamp_utc="2023-08-03T02:11:01Z")
    with store.connect() as con:
        con.execute(
            "update raw_objects set payload_json=? where raw_object_id=?",
            [json.dumps(changed), before.raw_object_id],
        )
    after, = RawNormalizer(store).normalize_batch(batch_id)
    assert after.account == "local-wallet" and after.fee_quantity is None
