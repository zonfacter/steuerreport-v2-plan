import base64
from decimal import Decimal
import json

import pytest

from steuerreport_v2.db.ai_corrections import CorrectionConflict, conflicts, json_text, record, update
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.importers.csv_raw_importer import CsvRawImporter
from steuerreport_v2.importers.helium_transfer_fees import CONFLICT_PREFIX
from steuerreport_v2.importers.raw_normalizer import RawNormalizer
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder


HEADER = "block;date;type;transaction_hash;hnt_amount;hnt_fee;payer;payee;wallet\n"
WALLET = "fixture-owned-helium-wallet"
OTHER = "fixture-other-helium-wallet"


def _import_batch(store, *records):
    return CsvRawImporter(store).import_text(
        source="helium", filename="helium-native.csv", content=HEADER + "\n".join(records) + "\n",
    )


def _import_native_fee_only(store, tx_id, *, fee):
    return CsvRawImporter(store).import_text(
        source="helium", filename="helium-native-fee.csv",
        content=(
            HEADER.rstrip("\n") + ";mobile_amount\n"
            f"14;26.07.2021 23:40;fee;{tx_id};0;{fee};{WALLET};;{WALLET};1\n"
        ),
    )


def test_native_outgoing_fee_keeps_existing_id_raw_bytes_and_principal(tmp_path, monkeypatch):
    monkeypatch.setattr(RawNormalizer, "HELIUM_MAIN_LEGACY_WALLET", WALLET)
    store = DuckDbStore(tmp_path / "test.duckdb")
    batch = _import_batch(
        store, f"10;26.07.2021 23:37;payment_v2;native-payment;2,5;0,031305903;{WALLET};{OTHER};",
    )
    raw_before = store.list_raw_objects(batch.batch_id)
    normalizer = RawNormalizer(store)
    with monkeypatch.context() as old:
        old.setattr(RawNormalizer, "legacy_hnt_transfer_fee", lambda *_: None)
        original, = normalizer.normalize_batch(batch.batch_id)
    first, = normalizer.normalize_batch(batch.batch_id)
    second, = normalizer.normalize_batch(batch.batch_id)

    assert first.event_id == original.event_id
    assert first == second
    assert store.list_raw_objects(batch.batch_id) == raw_before
    assert first.account == WALLET
    assert first.quantity == original.quantity == Decimal("-2.5")
    assert first.fee_asset == "HNT"
    assert first.fee_quantity == Decimal("0.031305903")
    movements = BalanceLedgerBuilder(store).rebuild()
    assert [(entry.account, entry.asset, entry.delta_quantity) for entry in movements] == [
        (WALLET, "HNT", Decimal("-2.5")),
        (WALLET, "HNT", Decimal("-0.031305903")),
    ]


def test_only_payer_wallet_has_fee_with_incoming_internal_and_fee_only_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(RawNormalizer, "HELIUM_MAIN_LEGACY_WALLET", "fixture-other-configured-wallet")
    store = DuckDbStore(tmp_path / "test.duckdb")
    batch = _import_batch(
        store,
        f"10;26.07.2021 23:37;payment_v2;internal;2;0,03;{WALLET};{OTHER};{WALLET}",
        f"10;26.07.2021 23:37;payment_v2;internal;2;0,03;{WALLET};{OTHER};{OTHER}",
        f"12;26.07.2021 23:38;payment_v2;unowned;4;0,05;{OTHER};fixture-external;fixture-unbound",
        f"13;26.07.2021 23:39;payment_v2;self;1;0,04;{WALLET};{WALLET};{WALLET}",
    )

    normalizer = RawNormalizer(store)
    events = normalizer.normalize_batch(batch.batch_id)
    internal = {event.account: event for event in events if event.tx_id == "internal"}
    assert internal[WALLET].quantity == Decimal("-2")
    assert internal[WALLET].fee_quantity == Decimal("0.03")
    assert internal[OTHER].quantity == Decimal("2")
    assert internal[OTHER].fee_quantity is None
    assert all(event.fee_quantity is None for event in events if event.tx_id != "internal")
    fee_batch = _import_native_fee_only(store, "fee-only", fee="0,15")
    fee_only, = normalizer.normalize_batch(fee_batch.batch_id)
    assert fee_only.event_type == "fee"
    assert fee_only.quantity == Decimal("-0.15")


def test_one_native_fee_for_multiple_outputs_and_replayed_second_batch(tmp_path, monkeypatch):
    monkeypatch.setattr(RawNormalizer, "HELIUM_MAIN_LEGACY_WALLET", WALLET)
    store = DuckDbStore(tmp_path / "test.duckdb")
    tx_id = base64.urlsafe_b64encode(bytes([0xFB]) * 32).decode().rstrip("=")
    alias = tx_id.replace("-", ".")
    first = _import_batch(
        store,
        f"10;26.07.2021 23:37;payment_v2;{tx_id};1;0,01;{WALLET};recipient-one;",
        f"10;26.07.2021 23:37;payment_v2;{tx_id};2;0,01;{WALLET};recipient-two;",
        f"11;26.07.2021 23:38;payment_v2;conflict;1;0,02;{WALLET};recipient-one;",
        f"11;26.07.2021 23:38;payment_v2;conflict;2;0,03;{WALLET};recipient-two;",
    )
    second = _import_batch(
        store,
        f"10;26.07.2021 23:37;payment_v2;{alias};1;0,01;{WALLET};recipient-one;",
    )
    normalizer = RawNormalizer(store)
    before = normalizer.normalize_batch(first.batch_id)
    duplicate, = normalizer.normalize_batch(second.batch_id)
    after = normalizer.normalize_batch(first.batch_id)

    assert before == after
    assert [event.fee_quantity for event in before if event.tx_id == tx_id] == [Decimal("0.01"), None]
    assert all(event.fee_quantity is None for event in before if event.tx_id == "conflict")
    assert duplicate.tx_id == alias and duplicate.fee_quantity is None


def test_existing_explicit_hnt_fee_takes_precedence_over_transfer_receipt(tmp_path, monkeypatch):
    monkeypatch.setattr(RawNormalizer, "HELIUM_MAIN_LEGACY_WALLET", WALLET)
    store = DuckDbStore(tmp_path / "test.duckdb")
    explicit = _import_native_fee_only(store, "payment", fee="0,03")
    payment = _import_batch(
        store, f"10;26.07.2021 23:37;payment_v2;payment;2;0,03;{WALLET};{OTHER};",
    )
    normalizer = RawNormalizer(store)
    fee, = normalizer.normalize_batch(explicit.batch_id)
    transfer, = normalizer.normalize_batch(payment.batch_id)

    assert fee.event_type == "fee" and fee.quantity == Decimal("-0.03")
    assert transfer.event_type == "transfer" and transfer.fee_quantity is None
    assert sum(entry.delta_quantity for entry in BalanceLedgerBuilder(store).rebuild()) == Decimal("-2.03")


def test_replay_preserves_previously_approved_fee_override(tmp_path, monkeypatch):
    monkeypatch.setattr(RawNormalizer, "HELIUM_MAIN_LEGACY_WALLET", WALLET)
    store = DuckDbStore(tmp_path / "test.duckdb")
    batch = _import_batch(
        store, f"10;26.07.2021 23:37;payment_v2;native-payment;2;0,03;{WALLET};{OTHER};",
    )
    normalizer = RawNormalizer(store)
    with monkeypatch.context() as old:
        old.setattr(RawNormalizer, "legacy_hnt_transfer_fee", lambda *_: None)
        original, = normalizer.normalize_batch(batch.batch_id)
    with store.connect() as con:
        before = record(con, "event", original.event_id)
        update(con, "event", original.event_id, {"fee_asset": "HNT", "fee_quantity": "0.02"})
        after = record(con, "event", original.event_id)
        con.execute(
            "insert into ai_correction_overrides values (?, ?, ?, ?, ?)",
            ["event", original.event_id, json_text(before), json_text(after), "fixture-change-set"],
        )

    replayed, = normalizer.normalize_batch(batch.batch_id)
    assert replayed.event_id == original.event_id
    assert replayed.fee_asset == "HNT"
    assert replayed.fee_quantity == Decimal("0.02")
    with store.connect() as con:
        assert not conflicts(con)


def _native_payment(tx, amount, fee, recipient=OTHER, *, payer=WALLET):
    return f"10;26.07.2021 23:37;payment_v2;{tx};{amount};{fee};{payer};{recipient};{payer}"


def _markers(store):
    with store.connect() as con:
        return con.execute(
            "select key, value_json, updated_at from admin_settings where starts_with(key, ?) order by key",
            [CONFLICT_PREFIX],
        ).fetchall()


def _total_hnt(store):
    return sum(entry.delta_quantity for entry in BalanceLedgerBuilder(store).rebuild() if entry.asset == "HNT")


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("encoding", ["same", "dot", "standard", "padded"])
def test_native_fee_conflict_across_batches_stays_open_after_replay(tmp_path, reverse, encoding):
    store = DuckDbStore(tmp_path / "test.duckdb")
    normalizer = RawNormalizer(store)
    signature = bytes([0xFB, 0xFF]) * 16
    native = base64.urlsafe_b64encode(signature).decode().rstrip("=")
    alias = {"same": native, "dot": native.replace("-", "."), "padded": native + "=",
             "standard": base64.b64encode(signature).decode()}[encoding]
    batches = [
        _import_batch(store, _native_payment(native, 1, "0,02")),
        _import_batch(store, _native_payment(alias, 2, "0,03", recipient="fixture-second-recipient")),
    ]
    if reverse:
        batches.reverse()
    raw_before = {batch.batch_id: store.list_raw_objects(batch.batch_id) for batch in batches}
    first, = normalizer.normalize_batch(batches[0].batch_id)
    assert first.fee_quantity == Decimal("0.03" if reverse else "0.02")
    second, = normalizer.normalize_batch(batches[1].batch_id)
    assert second.fee_quantity is None
    state = store.list_canonical_events()
    assert {e.event_id for e in state} == {first.event_id, second.event_id}
    assert {e.tx_id for e in state} == {native, alias}
    assert {e.quantity for e in state} == {Decimal("-1"), Decimal("-2")}
    assert all(e.fee_asset is None and e.fee_quantity is None for e in state)
    assert _total_hnt(store) == Decimal("-3")
    markers = _markers(store)
    assert len(markers) == 1
    assert json.loads(markers[0][1]) == {"reason": "native", "event_ids": sorted(e.event_id for e in state)}
    for batch in reversed(batches):
        normalizer.normalize_batch(batch.batch_id)
    assert store.list_canonical_events() == state
    assert _markers(store) == markers
    assert all(store.list_raw_objects(batch_id) == raw for batch_id, raw in raw_before.items())


def test_prior_unbooked_conflict_cannot_be_hidden_by_new_agreeing_claim(tmp_path):
    store = DuckDbStore(tmp_path / "test.duckdb")
    normalizer = RawNormalizer(store)
    original = _import_batch(store, _native_payment("transfer", 1, "0,02"),
                             _native_payment("transfer", 2, "0,03", recipient="second-recipient"))
    assert all(e.fee_quantity is None for e in normalizer.normalize_batch(original.batch_id))
    extra = _import_batch(store, _native_payment("transfer", 4, "0,02", recipient="third-recipient"))
    assert all(e.fee_quantity is None for e in normalizer.normalize_batch(extra.batch_id))
    assert _total_hnt(store) == Decimal("-7")
    assert len(_markers(store)) == 1


def test_deleting_explicit_batch_reconciles_surviving_native_fee_immediately(tmp_path):
    store = DuckDbStore(tmp_path / "test.duckdb")
    normalizer = RawNormalizer(store)
    transfer = _import_batch(store, _native_payment("transfer", 2, "0,03"))
    explicit = _import_native_fee_only(store, "transfer", fee="0,04")
    original, = normalizer.normalize_batch(transfer.batch_id)
    normalizer.normalize_batch(explicit.batch_id)
    assert _total_hnt(store) == Decimal("-2.04")
    assert len(_markers(store)) == 1
    assert store.delete_import_batch(explicit.batch_id)
    assert _markers(store) == []
    current, = store.list_canonical_events()
    assert current.event_id == original.event_id
    assert current.fee_quantity == Decimal("0.03")
    assert _total_hnt(store) == Decimal("-2.03")


def test_deleting_last_batch_removes_obsolete_fee_conflict(tmp_path):
    store = DuckDbStore(tmp_path / "test.duckdb")
    batch = _import_batch(store, _native_payment("transfer", 1, "0,02"),
                          _native_payment("transfer", 2, "0,03", recipient="second-recipient"))
    RawNormalizer(store).normalize_batch(batch.batch_id)
    assert len(_markers(store)) == 1
    assert store.delete_import_batch(batch.batch_id)
    assert _markers(store) == []
    assert store.list_canonical_events() == []


@pytest.mark.parametrize("explicit_first", [False, True])
@pytest.mark.parametrize("fee", ["0,03", "0,04"])
def test_explicit_fee_takes_priority_in_both_orders_without_double_debit(tmp_path, explicit_first, fee):
    store = DuckDbStore(tmp_path / "test.duckdb")
    normalizer = RawNormalizer(store)
    transfer = _import_batch(store, _native_payment("transfer", 2, "0,03"))
    explicit = _import_native_fee_only(store, "transfer", fee=fee)
    batches = [explicit, transfer] if explicit_first else [transfer, explicit]
    for batch in batches:
        normalizer.normalize_batch(batch.batch_id)
    state = store.list_canonical_events()
    markers = _markers(store)
    expected = Decimal(fee.replace(",", "."))
    assert all(e.fee_quantity is None for e in state)
    assert [e.quantity for e in state if e.event_type == "fee"] == [-expected]
    assert _total_hnt(store) == Decimal("-2") - expected
    assert len(markers) == (expected != Decimal("0.03"))
    for batch in reversed(batches):
        normalizer.normalize_batch(batch.batch_id)
    assert store.list_canonical_events() == state
    assert _markers(store) == markers


def _approve_override(store, event_id, patch):
    with store.connect() as con:
        original = record(con, "event", event_id)
        update(con, "event", event_id, patch)
        corrected = record(con, "event", event_id)
        con.execute("insert into ai_correction_overrides values (?, ?, ?, ?, ?)",
                    ["event", event_id, json_text(original), json_text(corrected), "fixture-approval"])
    return original, corrected


@pytest.mark.parametrize("approved_fee", [None, "0.04"])
def test_approved_fee_replacement_or_removal_applies_to_the_payer_scope(tmp_path, approved_fee):
    store = DuckDbStore(tmp_path / "test.duckdb")
    normalizer = RawNormalizer(store)
    first = _import_batch(store, _native_payment("transfer", 1, "0,02"))
    initial, = normalizer.normalize_batch(first.batch_id)
    fee_asset = "HNT" if approved_fee else None
    original, corrected = _approve_override(store, initial.event_id, {"fee_asset": fee_asset, "fee_quantity": approved_fee})
    second = _import_batch(store, _native_payment("transfer", 2, "0,03", recipient="second-recipient"))
    assert all(e.fee_quantity is None for e in normalizer.normalize_batch(second.batch_id))
    for batch in (second, first):
        normalizer.normalize_batch(batch.batch_id)
    assert _total_hnt(store) == Decimal("-3") - Decimal(approved_fee or "0")
    assert not _markers(store)
    with store.connect() as con:
        assert not conflicts(con)
        assert con.execute("select original_json, corrected_json from ai_correction_overrides").fetchone() == (
            json_text(original), json_text(corrected),
        )


def test_fee_removal_returning_to_the_original_row_is_still_approved(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "test.duckdb")
    normalizer = RawNormalizer(store)
    original_batch = _import_batch(store, _native_payment("transfer", 1, "0,02"))
    with monkeypatch.context() as old:
        old.setattr(RawNormalizer, "legacy_hnt_transfer_fee", lambda *_: None)
        original, = normalizer.normalize_batch(original_batch.batch_id)
    before, after = _approve_override(store, original.event_id, {"fee_asset": None, "fee_quantity": None})
    assert before == after
    decision = {"draft": {"changes": [{"kind": "event", "target_id": original.event_id,
                                       "patch": {"fee_asset": None, "fee_quantity": None}}]},
                "preview": {"selected_indices": [0]}}
    with store.connect() as con:
        con.execute("insert into ai_change_sets values (?, ?, ?, current_timestamp)",
                    ["fixture-approval", "applied", json_text(decision)])
    other_batch = _import_batch(store, _native_payment("transfer", 2, "0,03", recipient="second-recipient"))
    for batch in (other_batch, original_batch):
        normalized, = normalizer.normalize_batch(batch.batch_id)
        assert normalized.fee_quantity is None
    assert _total_hnt(store) == Decimal("-3")
    assert not _markers(store)
    with pytest.raises(CorrectionConflict, match="ai_correction_target_protected"):
        store.delete_import_batch(original_batch.batch_id)
    assert store.list_raw_objects(original_batch.batch_id)


def test_changed_principal_does_not_make_an_unconfirmed_raw_fee_eligible(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "test.duckdb")
    normalizer = RawNormalizer(store)
    original_batch = _import_batch(store, _native_payment("transfer", 1, "0,02"))
    with monkeypatch.context() as old:
        old.setattr(RawNormalizer, "legacy_hnt_transfer_fee", lambda *_: None)
        original, = normalizer.normalize_batch(original_batch.batch_id)
    _approve_override(store, original.event_id, {"quantity": "-1.00000001"})
    result, = normalizer.normalize_batch(original_batch.batch_id)
    assert result.event_id == original.event_id and result.quantity == Decimal("-1.00000001")
    assert result.fee_asset is None and result.fee_quantity is None
    assert not _markers(store)


def test_native_fee_scopes_keep_payers_and_short_references_separate(tmp_path):
    store = DuckDbStore(tmp_path / "test.duckdb")
    normalizer = RawNormalizer(store)
    rows = (_native_payment("short.id", 1, "0,02"), _native_payment("short-id", 2, "0,03"),
            _native_payment("short.id", 3, "0,04", payer="other-fixture-payer"))
    for row in rows:
        normalizer.normalize_batch(_import_batch(store, row).batch_id)
    assert sorted(e.fee_quantity for e in store.list_canonical_events()) == [Decimal("0.02"), Decimal("0.03"), Decimal("0.04")]
    assert not _markers(store)


def test_batch_and_review_reconciliation_rollback_together(tmp_path, monkeypatch):
    from steuerreport_v2.importers import helium_transfer_fees

    store = DuckDbStore(tmp_path / "test.duckdb")
    normalizer = RawNormalizer(store)
    original = _import_batch(store, _native_payment("transfer", 1, "0,02"))
    first, = normalizer.normalize_batch(original.batch_id)
    persisted_before = store.list_canonical_events()
    assert [event.event_id for event in persisted_before] == [first.event_id]
    newer = _import_batch(store, _native_payment("transfer", 2, "0,03", recipient="different-recipient"))
    stored_reconcile = helium_transfer_fees.reconcile

    def fail_after_reconcile(con, scopes, importer):
        stored_reconcile(con, scopes, importer)
        raise RuntimeError("synthetic failure after reconciliation")

    monkeypatch.setattr(helium_transfer_fees, "reconcile", fail_after_reconcile)
    with pytest.raises(RuntimeError, match="synthetic failure"):
        normalizer.normalize_batch(newer.batch_id)
    assert store.list_canonical_events() == persisted_before
    assert _total_hnt(store) == Decimal("-1.02")
    assert not _markers(store)


def test_approved_standalone_fee_reclassification_still_suppresses_automatic_debit(tmp_path):
    store = DuckDbStore(tmp_path / "test.duckdb")
    normalizer = RawNormalizer(store)
    explicit = _import_native_fee_only(store, "transfer", fee="0,03")
    initial, = normalizer.normalize_batch(explicit.batch_id)
    _approve_override(store, initial.event_id, {"event_type": "unknown", "quantity": "0"})
    transfer = _import_batch(store, _native_payment("transfer", 2, "0,03"))
    event, = normalizer.normalize_batch(transfer.batch_id)
    assert event.fee_quantity is None
    assert _total_hnt(store) == Decimal(-2)
    assert not _markers(store)


def test_deleted_batch_cannot_create_orphan_events(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "test.duckdb")
    normalizer = RawNormalizer(store)
    batch = _import_batch(store, _native_payment("transfer", 2, "0,03"))
    replace = normalizer._replace_helium_batch

    def remove_after_parsing(batch_id, rows):
        assert store.delete_import_batch(batch_id)
        return replace(batch_id, rows)

    monkeypatch.setattr(normalizer, "_replace_helium_batch", remove_after_parsing)
    with pytest.raises(ValueError, match="unknown import batch"):
        normalizer.normalize_batch(batch.batch_id)
    assert store.list_canonical_events() == []
    assert store.list_raw_objects(batch.batch_id) == []
    assert not _markers(store)


@pytest.mark.parametrize("conflicting", [False, True])
def test_manual_workflow_reconciles_automatic_fee_and_review_in_same_apply(tmp_path, conflicting):
    from steuerreport_v2.contracts.ai_changes import AiChangeApply, AiChangeDraft, AiChangePreview, AiDataTargets
    from steuerreport_v2.domain.ai_changes import AiChangeService
    from steuerreport_v2.domain.review import ReviewService

    store = DuckDbStore(tmp_path / "test.duckdb")
    normalizer = RawNormalizer(store)
    first = _import_batch(store, _native_payment("transfer", 1, "0,03"))
    second = _import_batch(store, _native_payment("transfer", 2, "0,02" if conflicting else "0,03",
                                                recipient="second-recipient"))
    for batch in (first, second):
        normalizer.normalize_batch(batch.batch_id)
    events = store.list_canonical_events()
    if conflicting:
        target, sibling = events
    else:
        sibling, = (event for event in events if event.fee_quantity)
        target, = (event for event in events if event.fee_quantity is None)
    review = ReviewService(store)
    issues = review._helium_transfer_fee_issues(events)
    assert len(issues) == conflicting and all(not issue.blocks_export for issue in issues)
    expected_before = Decimal(-3) if conflicting else Decimal("-3.03")
    assert _total_hnt(store) == expected_before
    workflow = AiChangeService(store)
    context = workflow.context_targets(AiDataTargets(targets=[{"kind": "event", "target_id": target.event_id}]))
    change = workflow.create(AiChangeDraft(summary="Bestätigte HNT-Gebühr am richtigen Ausgang", changes=[{
        "kind": "event", "target_id": target.event_id, "before_sha256": context.rows[0].revision,
        "patch": {"fee_asset": "HNT", "fee_quantity": "0.04"},
        "reason": "Synthetischer Originalbeleg mit bestätigter Gebühr", "evidence_ref": "fixture:payment-receipt",
    }]))
    preview = workflow.preview(change.change_set_id, AiChangePreview(selected_indices=[0]))
    assert _total_hnt_read_only(store) == expected_before
    assert review._helium_transfer_fee_issues(events) == issues
    applied = workflow.apply(change.change_set_id, AiChangeApply(
        actor="Test", rationale="Gebühr anhand des synthetischen Originalbelegs geprüft",
        preview_sha256=preview.preview["preview_sha256"], confirm=True, evidence_checked=True,
    ))
    assert applied.status == "applied"
    assert _total_hnt_read_only(store) == Decimal("-3.04")
    events = {event.event_id: event for event in store.list_canonical_events()}
    assert events[sibling.event_id].fee_quantity is None and events[target.event_id].fee_quantity == Decimal("0.04")
    assert not _markers(store)
    assert not review._helium_transfer_fee_issues(list(events.values()))


def _total_hnt_read_only(store):
    with store.connect() as con:
        return con.execute("select sum(delta_quantity) from balance_ledger where asset='HNT'").fetchone()[0]
