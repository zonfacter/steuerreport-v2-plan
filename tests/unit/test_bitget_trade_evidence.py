import json
from decimal import Decimal
from uuid import uuid4

import pytest

from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.import_context import bitget_import_context
from steuerreport_v2.domain.review import ReviewService
from steuerreport_v2.domain.tax import TaxService
from steuerreport_v2.importers.bitget_trade_evidence import (
    apply_bitget_trade_evidence_columns,
    bitget_financial_keys,
)
from steuerreport_v2.importers.csv_raw_importer import CsvRawImporter
from steuerreport_v2.importers.raw_normalizer import RawNormalizer
from steuerreport_v2.importers.source_profiles import inspect_profile_columns, profile_for_source
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder


_STAMP = "2025-03-08T11:00:00+00:00"
_FINANCIAL_HEADER = "Order,Trade ID,Date,Coin,Type,Amount,Fee,Fee Asset,Available\n"
_DETAIL_HEADER = "Order,Trade ID,Date,Pair,Base Coin,Quote Coin,Side,Price,Amount,Total,Fee,Fee Asset\n"


def _context(*, scope="spot", margin_pair=None, versioned=True):
    context = bitget_import_context(export_timezone="UTC", product_scope=scope, margin_pair=margin_pair)
    return {**context, "account_scope_version": "1"} if versioned else context


def _financial_row(asset, action, amount, *, order="FIXTURE-ORDER", fill="", fee="0", fee_asset=""):
    return f"{order},{fill},{_STAMP},{asset},{action},{amount},{fee},{fee_asset},0\n"


def _pair(*, fill="", amount="4", total="28", fee="0", fee_asset=""):
    return (
        _financial_row("DEMOCOIN", "order_dealt_in", amount, fill=fill, fee=fee, fee_asset=fee_asset)
        + _financial_row("DEMOUSD", "order_dealt_out", f"-{total}", fill=fill)
    )


def _load(store, content, connection_id, *, filename="fixture.csv", context=None):
    batch = CsvRawImporter(store).import_text("bitget", filename, content, connection_id=connection_id,
                                             import_context=context or _context())
    return batch, RawNormalizer(store).normalize_batch(batch.batch_id)


def _positions(store):
    builder = BalanceLedgerBuilder(store)
    builder.rebuild()
    return {row.asset: row.quantity for row in builder.positions() if row.quantity != 0}


def _issues(store):
    return [issue for issue in ReviewService(store).gate().issues
            if issue.code in {"bitget_trade_counterleg_unresolved", "bitget_execution_evidence_unresolved"}]


def test_native_financial_amounts_and_two_raw_objects_are_preserved_with_exact_trade(tmp_path):
    store = DuckDbStore(tmp_path / "bitget-leg-pair.duckdb")
    connection = str(uuid4())
    content = _FINANCIAL_HEADER + _pair()
    batch, events = _load(store, content, connection)

    trade, evidence = sorted(events, key=lambda event: event.event_type)
    assert (trade.event_type, trade.asset, trade.quantity, trade.quote_asset, trade.quote_quantity) == (
        "trade", "DEMOUSD", Decimal("-28"), "DEMOCOIN", Decimal("4"),
    )
    assert (evidence.event_type, evidence.asset, evidence.quantity) == ("unknown", "DEMOCOIN", Decimal(0))
    assert trade.tx_id == evidence.tx_id and trade.source_ref == evidence.source_ref == "FIXTURE-ORDER"
    originals = {row.raw_object_id: json.loads(row.payload_json) for row in store.list_raw_objects(batch.batch_id)}
    assert {raw["Amount"] for raw in originals.values()} == {"4", "-28"}
    assert {trade.raw_object_id, evidence.raw_object_id} == originals.keys()
    assert _positions(store) == {"DEMOCOIN": Decimal("4"), "DEMOUSD": Decimal("-28")}
    assert not _issues(store)

    normalized_again = RawNormalizer(store).normalize_batch(batch.batch_id)
    assert {event.event_id for event in normalized_again} == {event.event_id for event in events}
    assert _positions(store) == {"DEMOCOIN": Decimal("4"), "DEMOUSD": Decimal("-28")}


def test_distinct_fill_ids_split_an_order_and_do_not_mix_accounts(tmp_path):
    store = DuckDbStore(tmp_path / "bitget-multiple-fills.duckdb")
    content = _FINANCIAL_HEADER + _pair(fill="EXEC-001") + _pair(fill="EXEC-002", amount="3", total="45")
    all_trades = []
    for connection in (str(uuid4()), str(uuid4())):
        _, events = _load(store, content, connection)
        trades = [event for event in events if event.event_type == "trade"]
        assert [(event.quantity, event.quote_quantity) for event in trades] == [(Decimal(-28), Decimal(4)), (Decimal(-45), Decimal(3))]
        all_trades.extend(trades)

    assert len({event.tx_id for event in all_trades}) == 4
    assert len({event.account for event in all_trades}) == 2
    assert not _issues(store)


def test_eur_buy_and_sell_are_not_lost_to_fiat_primary_filter(tmp_path):
    store = DuckDbStore(tmp_path / "bitget-eur-fixture.duckdb")
    purchase = (
        _financial_row("DEMOCOIN", "order_dealt", "4", order="FIXTURE-PURCHASE")
        + _financial_row("EUR", "order_dealt", "-20", order="FIXTURE-PURCHASE")
    )
    sale = (
        _financial_row("DEMOCOIN", "order_dealt_out", "-2", order="FIXTURE-SALE")
        + _financial_row("EUR", "order_dealt_in", "16", order="FIXTURE-SALE")
    ).replace("2025-03-08", "2025-03-10")
    _, events = _load(store, _FINANCIAL_HEADER + purchase + sale, str(uuid4()))
    trades = [event for event in events if event.event_type == "trade"]
    assert [(event.asset, event.quantity, event.quote_asset) for event in trades] == [
        ("DEMOCOIN", Decimal("4"), "EUR"), ("DEMOCOIN", Decimal("-2"), "EUR"),
    ]
    assert _positions(store) == {"DEMOCOIN": Decimal("2"), "EUR": Decimal("-4")}
    line, = TaxService(store).rebuild_fifo().tax_lines
    assert (line.quantity, line.acquisition_cost_eur, line.disposal_proceeds_eur) == (
        Decimal("2"), Decimal("10"), Decimal("16"),
    )


@pytest.mark.parametrize("rows, cash", [
    (_financial_row("DEMOCOIN", "order_dealt_in", "4"), {"DEMOCOIN": Decimal(4)}),
    (_pair() + _financial_row("DEMOCOIN", "order_dealt_in", "3"), {"DEMOCOIN": Decimal(7), "DEMOUSD": Decimal(-28)}),
    (_pair(fill="EXEC-001") + _pair(amount="1", total="7"), {"DEMOCOIN": Decimal(5), "DEMOUSD": Decimal(-35)}),
    (_financial_row("DEMOCOIN", "order_dealt_in", "4", order="")
     + _financial_row("DEMOUSD", "order_dealt_out", "-28", order=""), {"DEMOCOIN": Decimal(4), "DEMOUSD": Decimal(-28)}),
    (_pair(fee="-0.25", fee_asset="DEMOCOIN"), {"DEMOCOIN": Decimal(4), "DEMOUSD": Decimal(-28)}),
])
def test_missing_or_ambiguous_evidence_is_reviewable_and_keeps_known_cash(tmp_path, rows, cash):
    store = DuckDbStore(tmp_path / "bitget-unresolved-legs.duckdb")
    batch, events = _load(store, _FINANCIAL_HEADER + rows, str(uuid4()))
    assert len(store.list_raw_objects(batch.batch_id)) == len(events)
    assert all(event.event_type == "unknown" and event.quote_quantity is None for event in events)
    assert _positions(store) == cash
    issues = _issues(store)
    assert len(issues) == len(events) and all(issue.blocks_export for issue in issues)


@pytest.mark.parametrize("details_first", [False, True])
def test_order_details_and_financial_exports_preserve_all_originals_without_double_posting(tmp_path, details_first):
    store = DuckDbStore(tmp_path / "bitget-details.duckdb")
    connection = str(uuid4())
    detail = _DETAIL_HEADER + f"FIXTURE-ORDER,EXEC-1,{_STAMP},DEMOCOIN/DEMOUSD,DEMOCOIN,DEMOUSD,buy,7,4,28,0.25,BGB\n"
    financial = _FINANCIAL_HEADER + _pair(fill="EXEC-1", fee="-0.25", fee_asset="BGB")
    files = [("financial.csv", financial), ("order-details.csv", detail)]
    batches = []
    for filename, content in reversed(files) if details_first else files:
        batch, events = _load(store, content, connection, filename=filename)
        batches.append(batch)
        if details_first and filename == "order-details.csv":
            assert _positions(store) == {}
            assert [issue.code for issue in _issues(store)] == ["bitget_execution_evidence_unresolved"]
            continue
        assert _positions(store) == {"BGB": Decimal("-0.25"), "DEMOCOIN": Decimal(4), "DEMOUSD": Decimal(-28)}
        assert sum(event.event_type == "trade" for event in store.list_canonical_events()) == 1
        if filename == "order-details.csv":
            assert events[0].event_type == "unknown" and events[0].quantity == 0

    assert len({event.tx_id for event in store.list_canonical_events()}) == 1
    assert sum(len(store.list_raw_objects(batch.batch_id)) for batch in batches) == 3
    assert not _issues(store)

    _load(store, detail.replace(",28,0.25,", ",29,0.25,"), connection, filename="conflicting-details.csv")
    assert _positions(store) == {"BGB": Decimal("-0.25"), "DEMOCOIN": Decimal(4), "DEMOUSD": Decimal(-28)}
    assert [issue.code for issue in _issues(store)] == ["bitget_execution_evidence_unresolved"]


def test_prior_unversioned_financial_batch_stays_legacy_on_replay(tmp_path):
    store = DuckDbStore(tmp_path / "bitget-legacy-replay.duckdb")
    connection = uuid4()
    content = _FINANCIAL_HEADER + _pair()
    # Persist a batch in the previous release's format, before the importer
    # assigned the account scope version on creation.
    batch = store.create_import_batch_with_raw(
        ImportBatchCreate(
            source="bitget", filename="legacy.csv", file_hash=CsvRawImporter(store).hash_text(content),
            connection_id=connection, import_context=_context(versioned=False),
        ),
        [
            RawObjectCreate(row_number=index, payload_json=json.dumps(row, sort_keys=True))
            for index, row in enumerate(CsvRawImporter._dict_reader(content, "bitget"), start=1)
        ],
    )
    assert "account_scope_version" not in batch.import_context
    old = RawNormalizer(store).normalize_batch(batch.batch_id)
    rebuilt = RawNormalizer(store).normalize_batch(batch.batch_id)
    assert old == rebuilt
    assert {event.account for event in rebuilt} == {f"connection:{connection}"}
    assert all(event.event_type == "trade" and event.quote_quantity is None for event in rebuilt)
    assert _positions(store) == {"DEMOCOIN": Decimal(4), "DEMOUSD": Decimal(-28)}
    assert {issue.code for issue in _issues(store)} == {"bitget_trade_counterleg_unresolved"}


def test_only_versioned_spot_details_get_an_evidence_columns_preview():
    columns = _DETAIL_HEADER.strip().split(",")
    matched, missing = inspect_profile_columns(profile_for_source("bitget"), columns)
    assert missing == ["asset"]
    adapted, missing = apply_bitget_trade_evidence_columns(columns, matched, missing, _context())
    assert adapted["asset"] == "Base Coin" and adapted["quote_asset"] == "Quote Coin"
    assert missing == []
    assert bitget_financial_keys([
        {"Order": "'ORDER-1", "Trade ID": "0001", "Type": "order_dealt_in", "Coin": "X", "Amount": "2"},
        {"Order": "ORDER-1", "Exec ID": "0002", "Action": "order_dealt_out", "Asset": "Y", "Quantity": "-8"},
        {"Order": "ORDER-2", "Side": "buy", "Base Coin": "X", "Quote Coin": "Y", "Amount": "2"},
    ]) == {"ORDER-1": {"0001", "0002"}}
