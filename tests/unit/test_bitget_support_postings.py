from __future__ import annotations

import base64
import csv
import io
import json
import os
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from steuerreport_v2.contracts.connections import ConnectionCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.connections import ConnectionService
from steuerreport_v2.domain.import_context import bitget_import_context
from steuerreport_v2.domain.secret_vault import KEY_FILE_ENV
from steuerreport_v2.importers.bitget_trade_evidence import normalized_bitget_row, review_bitget_trade_evidence
from steuerreport_v2.importers.csv_raw_importer import CsvRawImporter
from steuerreport_v2.importers.file_raw_importer import FileRawImporter
from steuerreport_v2.importers.raw_normalizer import RawNormalizer
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder


COLUMNS = [
    "Order no.", "UID", "Coin", "Type", "Action", "Quantity", "Amount (USDT)", "Fee (Coin quantity)", "Fee (USDT)",
    "Balance before action (Coin quantity)", "Balance before action (USDT)",
    "Balance after action (Coin quantity)", "Balance after action (USDT)",
    "Amount before freeze (Coin quantity)", "Amount before freeze (USDT)",
    "Amount after freeze (Coin quantity)", "Amount after freeze (USDT)",
    "Pre-lock amount (Coin quantity)", "Pre-lock amount (USDT)", "Amount locked (Coin quantity)",
    "Amount locked (USDT)", "Creation timestamp (+8 UTC)",
]
CHANGE = "Balance after action (Coin quantity)"
FROZEN = "Amount after freeze (Coin quantity)"
LOCKED = "Amount locked (Coin quantity)"
FEE = "Fee (Coin quantity)"


def _credit(**updates):
    return {
        **dict.fromkeys(COLUMNS, "0"),
        "Order no.": "'101", "UID": "309", "Coin": "DEMO", "Type": "Trading",
        "Action": "ORDER_DEALT_IN", "Quantity": "5", "Amount (USDT)": "30",
        FEE: "-0.005", "Fee (USDT)": "-0.03", CHANGE: "4.995",
        "Balance before action (Coin quantity)": "11", "Creation timestamp (+8 UTC)": "2025-01-01 03:00:00",
        **updates,
    }


def _rounded():
    return _credit(**{
        "Order no.": "102", "Coin": "USDT", "Quantity": "12.345678912", "Amount (USDT)": "12.345678912",
        FEE: "-0.012345679", "Fee (USDT)": "-0.012345679", CHANGE: "12.33333323",
        "Balance before action (USDT)": "11", "Balance after action (USDT)": "12.33333323",
    })


def _file(*rows):
    data = io.StringIO(newline="")
    writer = csv.writer(data)
    writer.writerow(["Spot Financial Record", *([""] * (len(COLUMNS) - 1))])
    writer.writerow(COLUMNS)
    writer.writerows([row[key] for key in COLUMNS] for row in rows)
    return base64.b64encode(data.getvalue().encode()).decode()


@pytest.fixture
def bound(tmp_path, monkeypatch):
    key = tmp_path / "key"
    key.write_bytes(os.urandom(32))
    key.chmod(0o600)
    monkeypatch.setenv(KEY_FILE_ENV, str(key))
    db = DuckDbStore(tmp_path / "test.duckdb")
    account = ConnectionService(db).create(ConnectionCreate(provider="bitget", label="Demo", account="demo")).id
    config = bitget_import_context(export_timezone="UTC+08:00", product_scope="spot", margin_pair=None)
    return db, FileRawImporter(CsvRawImporter(db)), dict(
        filename="Spot Financial Record.csv", source="bitget", import_context=config, connection_id=account,
    )


def test_native_postings_keep_fees_and_outgoing_usdt_without_inventing_trade_pairs(bound):
    db, tool, kw = bound
    debit = _credit(**{
        "Order no.": "103", "Coin": "USDT", "Action": "ORDER_DEALT_FROZEN_OUT", "Quantity": "-30",
        "Amount (USDT)": "-30", CHANGE: "0", FROZEN: "-30", FEE: "0", "Fee (USDT)": "0",
        "Balance before action (USDT)": "11", "Amount after freeze (USDT)": "-30",
    })
    freeze = _credit(**{
        "Order no.": "104", "Coin": "USDT", "Type": "Withdrawal", "Action": "WITHDRAW_FROZEN",
        "Quantity": "0", "Amount (USDT)": "0", FEE: "0", "Fee (USDT)": "0", CHANGE: "-10.5", FROZEN: "10.5",
        "Balance before action (USDT)": "11", "Balance after action (USDT)": "-10.5", "Amount after freeze (USDT)": "10.5",
    })
    send = {**freeze, "Order no.": "105", "Action": "WITHDRAW", "Quantity": "-10", "Amount (USDT)": "-10",
            "Amount after freeze (USDT)": "-10.5", "Balance after action (USDT)": "0",
            FEE: "-0.5", "Fee (USDT)": "-0.5", CHANGE: "0", FROZEN: "-10.5"}
    kw["content_base64"] = _file(_credit(), debit, _rounded(), freeze, send)
    assert tool.preview_base64(**kw).can_import
    batch = tool.import_base64(**kw)
    normalizer = RawNormalizer(db)
    for _ in range(2):
        assert tool.import_base64(**kw).batch_id == batch.batch_id
        normalizer.normalize_batch(batch.batch_id)
        events = db.list_canonical_events()
        by_ref = {event.source_ref: event for event in events}
        assert len(by_ref) == len(events) == len(db.list_raw_objects(batch.batch_id)) == 5
        assert {event.account for event in events} == {f"connection:{kw['connection_id']}:bitget:spot"}
        stored = by_ref["101"].event_time
        utc = stored.replace(tzinfo=timezone.utc) if stored.tzinfo is None else stored.astimezone(timezone.utc)
        assert utc == datetime(2024, 12, 31, 19, tzinfo=timezone.utc)
        assert all(e.quote_asset is None and e.quote_quantity is None for e in events)
        assert {ref for ref, e in by_ref.items() if e.event_type == "unknown"} == {"101", "102", "103"}
        assert {ref for ref, e in by_ref.items() if e.event_type == "transfer"} == {"104", "105"}
        assert by_ref["101"].quantity == 5
        assert by_ref["103"].quantity == -30
        assert by_ref["102"].quantity == Decimal("12.345678912")
        assert by_ref["104"].quantity == 0
        assert by_ref["105"].quantity == -10
        assert {ref: (e.fee_asset, e.fee_quantity) for ref, e in by_ref.items() if e.fee_quantity} == {
            "101": ("DEMO", Decimal("-0.005")),
            "102": ("USDT", Decimal("-0.012345679")),
            "105": ("USDT", Decimal("-0.5")),
        }
        rows = {r.raw_object_id: normalized_bitget_row(json.loads(r.payload_json)) for r in db.list_raw_objects(batch.batch_id)}
        reviews = review_bitget_trade_evidence(events, {e.event_id: rows[e.raw_object_id] for e in events})
        assert [x.code for x in reviews] == ["bitget_trade_counterleg_unresolved"] * 3
        totals = defaultdict(Decimal)
        for entry in BalanceLedgerBuilder(db).rebuild():
            totals[entry.asset] += entry.delta_quantity
        assert totals == {"DEMO": Decimal("4.995"), "USDT": Decimal("-28.166666767")}
    assert len(db.list_import_batches()) == 1


@pytest.mark.parametrize("changes", [
    {"UID": ""}, {"UID": "309x"}, {"Order no.": "'"}, {"Coin": ""}, {"Type": "Deposit"},
    {"Action": "ORDER_DEALT_OUT"}, {FEE: "0.005", CHANGE: "5.005"}, {FEE: "-5", CHANGE: "0"},
    {FEE: "0", CHANGE: "4.995"}, {FEE: "-1e9999"}, {FEE: "NaN"}, {FEE: "x"}, {FEE: ""},
    {CHANGE: "4.995000001"}, {CHANGE: "0", FROZEN: "4.995"}, {LOCKED: "0.000001"},
    {"Quantity": "NaN"}, {"Amount (USDT)": "NaN"}, {"Fee (USDT)": "Infinity"},
    {"Fee currency": "EUR"}, {"Balance after action (USDT)": "invalid"},
    {"Type": "Withdrawal", "Action": "WITHDRAW", "Quantity": "-1", CHANGE: "0", FROZEN: "-1.005"},
])
def test_bad_proof_never_authorizes_a_fee(changes):
    context = bitget_import_context(export_timezone="UTC+08:00", product_scope="spot", margin_pair=None)
    validate = CsvRawImporter(None)._bitget_row_validator("bitget", {**context, "account_scope_version": "1"})
    assert validate({**_credit(), **changes}, 2)


@pytest.mark.parametrize("changes", [
    {CHANGE: "12.33333324"}, {CHANGE: "12.3333332"}, {"Fee (USDT)": "-0.012345670"},
    {"Amount (USDT)": "12.34"}, {"Coin": "DEMO"}, {"Coin": "USDC"},
])
def test_rounding_is_limited_to_the_reported_precision_with_an_independent_usdt_match(changes):
    context = bitget_import_context(export_timezone="UTC+08:00", product_scope="spot", margin_pair=None)
    validate = CsvRawImporter(None)._bitget_row_validator("bitget", {**context, "account_scope_version": "1"})
    assert not validate(_rounded(), 1)
    if CHANGE in changes:
        changes["Balance after action (USDT)"] = changes[CHANGE]
    assert validate({**_rounded(), **changes}, 1)


def test_wrong_product_mixed_or_repeated_uid_records_and_changed_amounts_fail_before_insertion(bound):
    db, tool, kw = bound
    other = {**_credit(), "Order no.": "201", "UID": "411"}
    for rows in [
        (_credit(), other), (_credit(), {**_credit(), "Order no.": "101", "Amount (USDT)": "31"}),
        (_credit(), {**_rounded(), CHANGE: "12.33333322"}),
    ]:
        bad = dict(kw, content_base64=_file(*rows))
        assert not tool.preview_base64(**bad).can_import
        with pytest.raises(ValueError):
            tool.import_base64(**bad)
    wrong = dict(kw, filename="ledger.csv", content_base64=_file(_credit()), import_context=bitget_import_context(
        export_timezone="UTC+08:00", product_scope="cross_margin", margin_pair=None,
    ))
    assert not tool.preview_base64(**wrong).can_import
    with pytest.raises(ValueError):
        tool.import_base64(**wrong)
    assert db.list_import_batches() == []
    second = ConnectionService(db).create(ConnectionCreate(provider="bitget", label="Demo 2", account="second")).id
    tool.import_base64(**kw, content_base64=_file(_credit()))
    for account, row in [(second, _credit()), (second, {**_credit(), "Amount (USDT)": "31"}), (kw["connection_id"], other)]:
        bad = dict(kw, connection_id=account, content_base64=_file(row))
        assert not tool.preview_base64(**bad).can_import
        with pytest.raises(ValueError):
            tool.import_base64(**bad)
    assert tool.preview_base64(**{**kw, "connection_id": second}, content_base64=_file(other)).can_import
    assert len(db.list_import_batches()) == 1

FILL_COLUMNS = [
    "id", "UID", "Trading pair", "Coin", "Action", "Type", "Executed price", "Quantity",
    "Transacted amount", "Fee deducted in", "Fee", "Fee (in USDT)",
    "Timestamp UTC+8 (Created)", "Timestamp UTC+8 (Updated)",
]


def _fill(**changes):
    return {
        "id": "'888", "UID": "309", "Trading pair": "DEMOUSDT", "Coin": "DEMO",
        "Action": "buy", "Type": "Spot trade", "Executed price": "6", "Quantity": "5",
        "Transacted amount": "30", "Fee deducted in": "DEMO", "Fee": "0.005", "Fee (in USDT)": "0.03",
        "Timestamp UTC+8 (Created)": "2025-01-01 03:00:00", "Timestamp UTC+8 (Updated)": "2025-01-01 03:00:01",
        **changes,
    }


def _fills(*rows):
    data = io.StringIO(newline="")
    writer = csv.writer(data)
    writer.writerow(["Spot Trading History", *([""] * (len(FILL_COLUMNS) - 1))])
    writer.writerow(FILL_COLUMNS)
    writer.writerows([row[key] for key in FILL_COLUMNS] for row in rows)
    return data.getvalue()


def _debit():
    return _credit(**{
        "Order no.": "103", "Coin": "USDT", "Action": "ORDER_DEALT_FROZEN_OUT", "Quantity": "-30",
        "Amount (USDT)": "-30", CHANGE: "0", FROZEN: "-30", FEE: "0", "Fee (USDT)": "0",
        "Balance before action (USDT)": "11", "Amount after freeze (USDT)": "-30",
    })


def _totals(db):
    result = defaultdict(Decimal)
    for entry in BalanceLedgerBuilder(db).rebuild():
        result[entry.asset] += entry.delta_quantity
    return {k: v for k, v in result.items() if v}


def _issues(db):
    rows = {r.raw_object_id: normalized_bitget_row(json.loads(r.payload_json))
            for batch in db.list_import_batches() for r in db.list_raw_objects(batch.batch_id)}
    events = db.list_canonical_events()
    return [i.code for i in review_bitget_trade_evidence(events, {e.event_id: rows[e.raw_object_id] for e in events})]


def _history(kw, *rows):
    return dict(kw, filename="Spot Trading History.csv", content_base64=base64.b64encode(_fills(*rows).encode()).decode())


@pytest.mark.parametrize("history_first", [False, True])
def test_execution_proves_trade_only_with_complete_financial_book_for_same_account(bound, history_first):
    db, tool, kw = bound
    fill = _history(kw, _fill())
    book = dict(kw, content_base64=_file(_credit(), _debit()))
    expected = {"DEMO": Decimal("4.995"), "USDT": Decimal("-30")}
    first, second = (fill, book) if history_first else (book, fill)
    assert tool.preview_base64(**first).can_import
    batch = tool.import_base64(**first)
    RawNormalizer(db).normalize_batch(batch.batch_id)
    original_ids = {e.event_id for e in db.list_canonical_events()}
    assert _totals(db) == ({} if history_first else expected)
    assert _issues(db) == (
        ["bitget_execution_evidence_unresolved"] if history_first else ["bitget_trade_counterleg_unresolved"] * 2
    )
    text = base64.b64decode(second["content_base64"]).decode()
    request = dict(kw, filename=second["filename"], content=text)
    csv_tool = CsvRawImporter(db)
    assert csv_tool.preview_text(**request).can_import
    other = csv_tool.import_text(**request)
    ids = None
    for candidate in (other, batch, other):
        RawNormalizer(db).normalize_batch(candidate.batch_id)
        events = db.list_canonical_events()
        current_ids = {e.event_id for e in events}
        assert original_ids < current_ids and len(current_ids) == 3
        assert ids is None or ids == current_ids
        ids = current_ids
        assert _totals(db) == expected
        assert _issues(db) == []
        trade, = (e for e in events if e.event_type == "trade")
        assert (trade.asset, trade.quantity, trade.quote_asset, trade.quote_quantity) == ("DEMO", 5, "USDT", 30)
        assert (trade.fee_asset, trade.fee_quantity, trade.source_ref) == ("DEMO", Decimal("-0.005"), "888")
        assert all(not e.quantity and not e.fee_quantity for e in events if e != trade)
        assert tool.import_base64(**first).batch_id == batch.batch_id
        assert tool.import_base64(**second).batch_id == other.batch_id
    assert len(db.list_import_batches()) == 2


def test_equal_outgoing_amounts_do_not_invent_individual_matches_or_merge_fill_prices(bound):
    db, tool, kw = bound
    legs, fills = [], []
    for num, price in enumerate([8, 10, 12]):
        legs.extend([
            _credit(**{"Order no.": str(301 + num), "Action": "ORDER_DEALT_FROZEN_OUT",
                       "Quantity": "-1", "Amount (USDT)": "-11", FEE: "0", "Fee (USDT)": "0",
                       CHANGE: "0", FROZEN: "-1"}),
            _credit(**{"Order no.": str(401 + num), "Coin": "USDT", "Quantity": str(price),
                       "Amount (USDT)": str(price), "Balance before action (USDT)": "11",
                       FEE: "-0.01", "Fee (USDT)": "-0.01", CHANGE: str(Decimal(price) - Decimal(".01")),
                       "Balance after action (USDT)": str(Decimal(price) - Decimal(".01"))}),
        ])
        fills.append(_fill(**{"id": str(501 + num), "Action": "Sell", "Executed price": str(price),
                              "Quantity": "1", "Transacted amount": str(price), "Fee deducted in": "USDT",
                              "Fee": "0.01", "Fee (in USDT)": "0.01"}))
    for file in (_history(kw, *reversed(fills)), dict(kw, content_base64=_file(*legs))):
        RawNormalizer(db).normalize_batch(tool.import_base64(**file).batch_id)
    events = db.list_canonical_events()
    assert len(events) == 9
    trades = [e for e in events if e.event_type == "trade"]
    assert {e.source_ref: e.quote_quantity for e in trades} == {"501": 8, "502": 10, "503": 12}
    assert len({e.tx_id for e in trades}) == 3
    assert len({e.tx_id.rsplit(":", 1)[0] for e in events}) == 1
    assert all((e.asset, e.quantity, e.quote_asset, e.fee_asset, e.fee_quantity) ==
               ("DEMO", -1, "USDT", "USDT", Decimal("-.01")) for e in trades)
    assert _totals(db) == {"USDT": Decimal("29.97"), "DEMO": -3}
    assert _issues(db) == []


@pytest.mark.parametrize("change", [
    {"Timestamp UTC+8 (Created)": "2025-01-01 02:59:59"},
    {"Fee": "0.01"}, {"Transacted amount": "31", "Executed price": "6.2"},
])
def test_near_matches_are_only_evidence_and_never_credited_twice(bound, change):
    db, tool, kw = bound
    for file in (dict(kw, content_base64=_file(_credit(), _debit())), _history(kw, _fill(**change))):
        RawNormalizer(db).normalize_batch(tool.import_base64(**file).batch_id)
    assert all(e.event_type != "trade" for e in db.list_canonical_events())
    assert _totals(db) == {"DEMO": Decimal("4.995"), "USDT": -30}
    assert len(_issues(db)) == 3


def test_unbound_foreign_duplicated_and_inconsistent_fills_are_refused_in_preview_and_on_write(bound):
    db, tool, kw = bound
    for bad in [
        _history({**kw, "connection_id": None}, _fill()),
        _history(kw, _fill(), _fill(**{"id": "888", "Fee": "0.003"})),
        _history(kw, _fill(), _fill(**{"id": "889", "UID": "310"})),
        _history(kw, _fill(**{"Fee deducted in": "EUR"})),
        _history(kw, _fill(**{"Executed price": "6.1"})),
        _history(kw, _fill(**{"Timestamp UTC+8 (Updated)": "2024-12-29 12:00:00"})),
        _history(kw, _fill(**{"UID": ""})),
        _history(kw, _fill(**{"Fee": "0.0000000000000000001"})),
        _history(kw, _fill(**{"Type": "forbidden"})),
    ]:
        assert not tool.preview_base64(**bad).can_import
        with pytest.raises(ValueError):
            tool.import_base64(**bad)
    assert not db.list_import_batches()
    tool.import_base64(**_history(kw, _fill()))
    for bad in [_history(kw, _fill(**{"Fee": "0.004"})), dict(kw, content_base64=_file(_credit(UID="502")))]:
        assert not tool.preview_base64(**bad).can_import
        with pytest.raises(ValueError):
            tool.import_base64(**bad)
    assert len(db.list_import_batches()) == 1


def _original_import(db, content):
    import hashlib

    from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate

    parsed = csv.reader(io.StringIO(content.decode("utf-8-sig"), newline=""))
    next(parsed)
    columns = next(parsed)
    rows = [
        RawObjectCreate(row_number=n, payload_json=json.dumps(dict(zip(columns, row)), sort_keys=True))
        for n, row in enumerate(parsed, 1)
    ]
    batch = db.create_import_batch_with_raw(ImportBatchCreate(
        source="bitget", filename="Spot Financial Record.csv",
        file_hash="sha256:" + hashlib.sha256(content).hexdigest(),
    ), rows)
    RawNormalizer(db).normalize_batch(batch.batch_id)
    return batch.batch_id


@pytest.fixture
def legacy(tmp_path):
    from steuerreport_v2.domain.bitget_spot_archive import BOOK, FILLS

    db = DuckDbStore(tmp_path / "legacy.duckdb")
    book = base64.b64decode(_file(_credit(**{"Amount (USDT)": "29"}), _debit()))
    fills = _fills(_fill()).encode()
    refs = tmp_path / "evidence"
    refs.mkdir()
    (refs / BOOK).write_bytes(book)
    (refs / FILLS).write_bytes(fills)
    batch_id = _original_import(db, book)
    return db, book, fills, refs, batch_id


def test_archived_book_has_bound_preview_and_preserves_every_original_on_rebuild(legacy):
    from steuerreport_v2.bitget_spot_archive import _run_plan, evaluate_copy
    from steuerreport_v2.domain.bitget_spot_archive import plan_spot_archive

    db, book, fills, folder, batch = legacy
    old_ids = {e.event_id for e in db.list_canonical_events()}
    assert _totals(db) == {"DEMO": Decimal("4.995"), "USDT": -29}
    raw = db.list_raw_objects(batch)
    first = evaluate_copy(db.path, folder)
    assert first["trades"] == first["groups"] == first["pending"] == 1
    assert first["applied"] is False
    with pytest.raises(ValueError, match="isolated_copy_required"):
        evaluate_copy(db.path, folder, apply_plan=first["plan_sha256"])
    simulation = evaluate_copy(db.path, folder, simulate=True)
    assert simulation["plan_sha256"] == first["plan_sha256"]
    assert Decimal(simulation["usdt_delta"]) == -1
    assert evaluate_copy(db.path, folder) == first
    with db.connect() as con:
        plan = plan_spot_archive(con, book, fills)
        assert not con.execute("select 1 from ai_change_sets").fetchone()
    assert len(plan.corrections) == 1
    change, = plan.corrections[0].changes
    assert plan.book_hash in change.evidence_ref and plan.executions_hash in change.evidence_ref
    _run_plan(db, plan)
    for _ in range(2):
        RawNormalizer(db).normalize_batch(batch)
        assert _totals(db) == {"DEMO": Decimal("4.995"), "USDT": -30}
        assert old_ids == {e.event_id for e in db.list_canonical_events()}
        assert db.list_raw_objects(batch) == raw
        status = evaluate_copy(db.path, folder)
        assert status["pending"] == 0 and status["verified_corrections"] == 1


@pytest.mark.parametrize("changes", [
    {"Timestamp UTC+8 (Created)": "2025-01-01 02:59:59"},
    {"UID": "920"}, {"Fee": "0.001"}, {"Fee deducted in": "USDT"},
    {"Executed price": "5.5"}, {"Quantity": "9", "Transacted amount": "54"},
])
def test_archive_refuses_different_owner_time_fee_amount_and_price(legacy, changes):
    from steuerreport_v2.domain.bitget_spot_archive import plan_spot_archive

    db, book, _, _, _ = legacy
    with db.connect() as con, pytest.raises(ValueError):
        plan_spot_archive(con, book, _fills(_fill(**changes)).encode())


def test_archive_refuses_incomplete_raw_content_stale_proof_and_manual_corrections(legacy):
    from steuerreport_v2.bitget_spot_archive import evaluate_copy
    from steuerreport_v2.domain.bitget_spot_archive import FILLS, plan_spot_archive

    db, book, fills, folder, batch = legacy
    plan = evaluate_copy(db.path, folder)
    (folder / FILLS).write_bytes(fills.replace(b"888", b"889"))
    with pytest.raises(ValueError, match="plan_changed"):
        evaluate_copy(db.path, folder, apply_plan=plan["plan_sha256"])
    with db.connect() as con:
        with pytest.raises(ValueError, match="missing_or_ambiguous_book"):
            plan_spot_archive(con, book + b"\n", fills)
        with pytest.raises(ValueError, match="foreign_or_duplicate_fill"):
            plan_spot_archive(con, book, _fills(_fill(), _fill()).encode())
        con.execute("""insert into ai_correction_overrides
                       select 'event',event_id,'{}','{"prior":true}','manual' from canonical_events limit 1""")
        with pytest.raises(ValueError, match="manual_correction"):
            plan_spot_archive(con, book, fills)
        con.execute("delete from ai_correction_overrides")
        con.execute("update raw_objects set payload_json='{}' where batch_id=? and row_number=1", [batch])
        with pytest.raises(ValueError, match="raw_mismatch"):
            plan_spot_archive(con, book, fills)
        assert not con.execute("select 1 from ai_change_sets").fetchone()


def test_archive_corruption_after_preview_does_not_replace_database(legacy, monkeypatch):
    from steuerreport_v2 import bitget_spot_archive as workflow
    from steuerreport_v2.domain.bitget_spot_archive import FILLS

    db, _, fills, folder, _ = legacy
    initial = workflow._sha(db.path)

    def substitute_during_calculation(store, plan):
        assert store.path != db.path
        (folder / FILLS).write_bytes(fills.replace(b"888", b"889"))
        raise ValueError("isolated_failure")

    monkeypatch.setattr(workflow, "_run_plan", substitute_during_calculation)
    with pytest.raises(ValueError, match="isolated_failure"):
        workflow.evaluate_copy(db.path, folder, simulate=True)
    assert workflow._sha(db.path) == initial
    assert not list(db.path.parent.glob(".spot-*"))


def test_spot_buy_uses_same_quoted_currency_and_derived_rate_as_archived_book(bound, legacy):
    from steuerreport_v2.bitget_spot_archive import _run_plan
    from steuerreport_v2.contracts.prices import PricePointCreate
    from steuerreport_v2.domain.bitget_spot_archive import plan_spot_archive
    from steuerreport_v2.domain.derived_prices import DerivedPriceService

    fresh, tool, kw = bound
    old, book, fills, _, _ = legacy
    for args in (dict(kw, content_base64=base64.b64encode(book).decode()), _history(kw, _fill())):
        batch = tool.import_base64(**args)
        RawNormalizer(fresh).normalize_batch(batch.batch_id)
    with old.connect() as con:
        plan = plan_spot_archive(con, book, fills)
    _run_plan(old, plan)

    def amounts(db):
        for asset, price in (("USDT", "0.9"), ("DEMO", "5")):
            db.add_price_point(PricePointCreate(
                asset=asset, price_eur=Decimal(price), source="unit:price",
                priced_at=datetime(2024, 12, 31, 16, tzinfo=timezone.utc),
            ))
        DerivedPriceService(db).rebuild_from_event_quotes()
        trade, = (e for e in db.list_canonical_events() if e.event_type == "trade")
        with db.connect() as con:
            rates = con.execute(
                "select asset, price_eur from price_ledger where source='derived:event_quote' order by all"
            ).fetchall()
        return (rates, trade.asset, trade.quantity, trade.quote_asset, trade.quote_quantity,
                trade.fee_asset, abs(trade.fee_quantity), _totals(db))

    # Der Empfang von DEMO zum Paar DEMOUSDT leitet keinen künstlichen USDT-Kurs ab.
    assert amounts(fresh) == amounts(old) == (
        [("DEMO", Decimal("5.4"))], "DEMO", 5, "USDT", 30, "DEMO", Decimal("0.005"),
        {"DEMO": Decimal("4.995"), "USDT": -30},
    )


def test_support_time_rejects_an_offset_outside_the_utc_range():
    from steuerreport_v2.importers.bitget_support import support_time

    with pytest.raises(ValueError):
        support_time("0001-01-01 01:00:00")


def test_archive_checks_each_account_before_exchange_and_keeps_all_digits():
    from steuerreport_v2.bitget_spot_archive import _deltas

    before = {"balances": [("A", "USDT", 12), ("B", "USDT", 8)], "years": {}, "missing": 0}
    after = {**before, "balances": [("A", "USDT", 11), ("B", "USDT", 9)]}
    with pytest.raises(ValueError, match="unexpected_asset_change"):
        _deltas(before, after, "A")
    amount = Decimal("12345678901234567890.123456789012345678")
    after = {**before, "balances": [("A", "USDT", amount), ("B", "USDT", 8)]}
    assert _deltas(before, after, "A")["usdt_delta"] == "12345678901234567878.123456789012345678"


@pytest.mark.parametrize(("selected", "suffix"), [
    ("UTC", ""), ("Europe/Berlin", ""), ("UTC+08:30", ""), ("UTC+08:00", "+01:00"),
])
def test_spot_header_rejects_conflicting_offset_before_writing(bound, selected, suffix):
    db, tool, kw = bound
    kw["import_context"] = bitget_import_context(export_timezone=selected, product_scope="spot", margin_pair=None)
    row = _credit(**{"Creation timestamp (+8 UTC)": "2025-01-01 03:00:00" + suffix})
    kw["content_base64"] = _file(row)
    assert not tool.preview_base64(**kw).can_import
    with pytest.raises(ValueError):
        tool.import_base64(**kw)
    assert db.list_import_batches() == db.list_canonical_events() == []


@pytest.mark.parametrize(("selected", "suffix"), [
    ("Asia/Shanghai", ""), ("UTC+08:00", ""), ("UTC", "+08:00"), ("UTC", "+0800"),
])
def test_spot_header_respects_local_date_microseconds_and_matching_explicit_offset(bound, selected, suffix):
    db, tool, kw = bound
    kw["import_context"] = bitget_import_context(export_timezone=selected, product_scope="spot", margin_pair=None)
    row = _credit(**{"Creation timestamp (+8 UTC)": "2025-01-01 03:00:00.123456" + suffix})
    kw["content_base64"] = _file(row)
    assert tool.preview_base64(**kw).can_import
    batch = tool.import_base64(**kw)
    RawNormalizer(db).normalize_batch(batch.batch_id)
    event, = db.list_canonical_events()
    assert event.event_time == datetime(2024, 12, 31, 19, 0, 0, 123456)


def test_spot_header_replay_repairs_stored_times_without_losing_ids_or_counting_twice(bound):
    db, tool, kw = bound
    deposit = _credit(**{
        "Order no.": "104", "Type": "Deposit", "Action": "RECHARGE", FEE: "0", "Fee (USDT)": "0", CHANGE: "5",
    })
    book = tool.import_base64(**kw, content_base64=_file(_credit(), _debit(), deposit))
    normalizer = RawNormalizer(db)
    normalizer.normalize_batch(book.batch_id)
    originals = {e.event_id: e.raw_object_id for e in db.list_canonical_events()}
    assert len(originals) == 3
    with db.connect() as con:
        # Früher mit UTC importiert. Die unveränderten Rohzeilen tragen den Offset +8 UTC.
        con.execute("update canonical_events set event_time='2025-01-01 03:00:00'")
        con.execute("""update raw_import_batches
                       set import_context_json=json_merge_patch(import_context_json, '{"export_timezone":"UTC"}')
                       where batch_id=?""", [book.batch_id])
    history = tool.import_base64(**_history(kw, _fill()))
    for batch in (history, book, history):
        normalizer.normalize_batch(batch.batch_id)
        events = db.list_canonical_events()
        assert len(events) == 4
        assert originals.items() < {e.event_id: e.raw_object_id for e in events}.items()
        assert {e.event_time for e in events} == {datetime(2024, 12, 31, 19)}
        assert [e.source_ref for e in events if e.event_type == "trade"] == ["888"]
        assert [e.source_ref for e in events if e.event_type == "transfer"] == ["104"]
        assert _totals(db) == {"DEMO": Decimal("9.995"), "USDT": Decimal("-30")}
        assert _issues(db) == []
    assert len(db.list_import_batches()) == 2


def test_spot_header_replay_preserves_a_manual_adjustment_and_protects_the_receipt_group(bound):
    db, tool, kw = bound
    book = tool.import_base64(**kw, content_base64=_file(_credit(), _debit()))
    normalizer = RawNormalizer(db)
    normalizer.normalize_batch(book.batch_id)
    with db.connect() as con:
        con.execute("""insert into ai_correction_overrides
                       select 'event',event_id,'{"event_time":"2024-12-31T19:00:00Z"}',
                              '{"event_time":"2024-12-31T19:00:02Z"}','manual'
                       from canonical_events where source_ref='101'""")
        con.execute("update canonical_events set event_time='2024-12-31 19:00:02' where source_ref='101'")
    before = {e.event_id: e for e in db.list_canonical_events()}
    history = tool.import_base64(**_history(kw, _fill()))
    normalizer.normalize_batch(history.batch_id)
    normalizer.normalize_batch(book.batch_id)
    events = db.list_canonical_events()
    assert len(events) == 3 and not any(e.event_type == "trade" for e in events)
    assert {e.event_id: e for e in events if e.event_id in before} == before
    assert _totals(db) == {"DEMO": Decimal("4.995"), "USDT": Decimal("-30")}


def test_spot_header_replay_aborts_atomically_if_manual_origin_conflicts_with_receipt(bound):
    db, tool, kw = bound
    book = tool.import_base64(**kw, content_base64=_file(_credit(), _debit()))
    normalizer = RawNormalizer(db)
    normalizer.normalize_batch(book.batch_id)
    with db.connect() as con:
        con.execute("""insert into ai_correction_overrides
                       select 'event',event_id,'{"event_time":"2025-01-01T03:00:00Z"}',
                              '{"event_time":"2025-01-01T03:00:02Z"}','manual'
                       from canonical_events where source_ref='101'""")
        con.execute("update canonical_events set event_time='2025-01-01 03:00:02' where source_ref='101'")
    before = {e.event_id: e for e in db.list_canonical_events()}
    history = tool.import_base64(**_history(kw, _fill()))
    with pytest.raises(ValueError, match="manuellen Bitget-Korrektur"):
        normalizer.normalize_batch(history.batch_id)
    assert {e.event_id: e for e in db.list_canonical_events()} == before
    assert len(db.list_raw_objects(history.batch_id)) == 1
