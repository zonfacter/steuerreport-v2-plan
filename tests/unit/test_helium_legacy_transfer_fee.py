import base64
from decimal import Decimal

from steuerreport_v2.db.ai_corrections import conflicts, json_text, record, update
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.importers.csv_raw_importer import CsvRawImporter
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
