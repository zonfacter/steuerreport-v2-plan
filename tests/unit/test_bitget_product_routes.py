from __future__ import annotations

import base64
import json
import os
from decimal import Decimal

import pytest

from steuerreport_v2.contracts.connections import ConnectionCreate
from steuerreport_v2.contracts.imports import ImportAssistantRequest
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.connections import ConnectionService
from steuerreport_v2.domain.derivative_cash import derivative_cash, derivative_raw_rows
from steuerreport_v2.domain.import_context import bitget_import_context
from steuerreport_v2.domain.import_assistant import ImportAssistantService
from steuerreport_v2.domain.review import ReviewService
from steuerreport_v2.domain.secret_vault import KEY_FILE_ENV
from steuerreport_v2.importers.bitget_trade_evidence import normalized_bitget_row, review_bitget_trade_evidence
from steuerreport_v2.importers.csv_raw_importer import CsvRawImporter
from steuerreport_v2.importers.file_raw_importer import FileRawImporter
from steuerreport_v2.importers.raw_normalizer import RawNormalizer
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder


_FUTURES_HEADER = "Order,Date,Coin,Futures,Margin Mode,Type,Amount,Fee,Wallet balance\n"
_MARGIN_HEADER = "Time,Pair,Coin,Type,Amount,fee,Balance\n"


@pytest.fixture
def application(tmp_path, monkeypatch):
    profile = tmp_path / "profile.json"
    profile.write_text("{}")
    key = tmp_path / "vault.key"
    key.write_bytes(os.urandom(32))
    key.chmod(0o600)
    monkeypatch.setenv(KEY_FILE_ENV, str(key))
    monkeypatch.setenv("STEUERREPORT_PRIVATE_PROFILE", str(profile))
    monkeypatch.setenv("STEUERREPORT_PRIVATE_CONFIG_DIR", str(tmp_path / "config"))
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    connection = ConnectionService(store).create(ConnectionCreate(
        provider="bitget", account="synthetic", label="Synthetic Bitget",
    ))
    return store, ImportAssistantService(store), str(connection.id)


def _request(content, connection, scope, filename="native.csv", *, encoded=False):
    body = {"content_base64": base64.b64encode(content.encode()).decode()} if encoded else {"content": content}
    return ImportAssistantRequest(
        source="bitget", filename=filename, connection_id=connection, export_timezone="UTC",
        bitget_product_scope=scope, **body,
    )


@pytest.mark.parametrize("action", ["burst_close_long", "burst_close_short"])
@pytest.mark.parametrize("encoded", [False, True])
def test_native_usdt_m_liquidation_preserves_signed_cash_and_fee(application, action, encoded):
    store, service, connection = application
    content = _FUTURES_HEADER + f"FIXTURE,2025-01-02T12:00:00Z,USDT,DEMOUSDT,Single-asset,{action},-8.40,-0.15,91.45\n"
    request = _request(content, connection, "usdt_futures", encoded=encoded)
    assert service.preview(request).can_execute
    import_result = service.execute(request)
    event, = store.list_canonical_events()
    assert event.account == f"connection:{connection}:bitget:usdt_futures"
    assert (event.event_type, event.quantity, event.fee_asset, event.fee_quantity) == (
        "derivative", Decimal("-8.40"), "USDT", Decimal("-0.15"),
    )
    raw = derivative_raw_rows(store)[event.event_id]
    cash = derivative_cash(event, raw)
    assert cash.policy == "bitget_signed_separate_fee"
    assert cash.legs == (("USDT", Decimal("-8.40")), ("USDT", Decimal("-0.15")))
    assert cash.review_reason is None
    original, = store.list_raw_objects(import_result.batch.batch_id)
    assert original.row_number == 1 and original.raw_object_id == event.raw_object_id
    assert json.loads(original.payload_json)["Type"] == action
    assert not service.preview(request).can_execute
    assert len(store.list_import_batches()) == 1
    replay, = RawNormalizer(store).normalize_batch(import_result.batch.batch_id)
    assert replay.event_id == event.event_id
    assert store.list_canonical_events() == [event]
    insufficient = derivative_cash(event, {**raw, "wallet balance": ""})
    assert insufficient.legs == (("USDT", Decimal("-8.40")),)
    assert insufficient.review_reason == "liquidation_fee_currency_unproven"
    ledger = BalanceLedgerBuilder(store)
    ledger.rebuild()
    position, = ledger.positions()
    assert position.quantity == Decimal("-8.55")
    assert len(store.list_canonical_events()) == 1


@pytest.mark.parametrize("action", ["burst_close_long", "burst_close_short"])
@pytest.mark.parametrize(("filename", "coin", "symbol", "scope", "message"), [
    ("native.csv", "BTC", "DEMOUSD", "usdt_futures", "Abrechnungswaehrung widerspricht USDT-M"),
    ("native.csv", "USDC", "DEMOUSDC", "usdt_futures", "Abrechnungswaehrung widerspricht USDT-M"),
    ("Exported Coin-M Futures transactions fixture.csv", "USDT", "DEMOUSDT", "usdt_futures", "nicht unterstuetzt"),
    ("native.csv", "USDT", "DEMOUSDT", "spot", "Futures-Beleg widerspricht"),
    ("native.csv", "USDT", "DEMOUSD", "usdt_futures", "ohne belegte Gebuehrenwaehrung"),
    ("native.csv", "USDT", "USDT", "usdt_futures", "ohne belegte Gebuehrenwaehrung"),
])
def test_liquidation_fee_requires_the_proven_product_and_settlement(
    application, filename, coin, symbol, scope, message, action,
):
    store, service, connection = application
    content = _FUTURES_HEADER + f"FIXTURE,2025-01-02T12:00:00Z,{coin},{symbol},Single-asset,{action},-2,-0.2,5\n"
    preview = service.preview(_request(content, connection, scope, filename))
    assert not preview.can_execute
    assert preview.preview is not None
    assert any(message in reason for reason in preview.preview.blocking_reasons)
    assert store.list_import_batches() == []


@pytest.mark.parametrize(("action", "amount", "balance"), [
    ("burst_close_long", "-8.40", ""),
    ("burst_close_short", "-8.40", ""),
    ("burst_close_short", "-8.40", "NaN"),
    ("burst_close_short", "Infinity", "0"),
    ("burst_close_other", "-8.40", "91.45"),
    ("burst_close_short_extra", "-8.40", "91.45"),
])
def test_liquidation_without_exact_direction_and_cash_record_stays_open(application, action, amount, balance):
    store, service, connection = application
    content = _FUTURES_HEADER + f"FIXTURE,2025-01-02T12:00:00Z,USDT,DEMOUSDT,Single-asset,{action},{amount},-0.15,{balance}\n"
    preview = service.preview(_request(content, connection, "usdt_futures"))
    assert not preview.can_execute
    assert preview.preview is not None
    assert any("ohne belegte Gebuehrenwaehrung" in reason for reason in preview.preview.blocking_reasons)
    assert store.list_import_batches() == []


@pytest.mark.parametrize("encoded", [False, True])
def test_cross_margin_preserves_native_rows_on_separate_account_for_review(application, encoded):
    store, service, connection = application
    input_rows = (
        "2025-01-02T12:00:00Z,DEMOUSDT,DEMO,Buy,4,-0.1,4\n"
        "2025-01-02T12:00:00Z,DEMOUSDT,USDT,Sell,-80,0,20\n"
        "2025-01-02T12:00:01Z,DEMOUSDT,USDT,Borrow,50,0,70\n"
    )
    request = _request(_MARGIN_HEADER + input_rows, connection, "cross_margin",
                       "Export cross margin transactions fixture.csv", encoded=encoded)
    preview = service.preview(request)
    assert preview.can_execute
    assert preview.import_context["product_scope"] == "cross_margin"
    assert "margin_pair" not in preview.import_context
    assert any("als Belege zur Pruefung" in warning for warning in preview.warnings)
    result = service.execute(request)
    events = store.list_canonical_events()
    assert len(events) == 3
    assert {event.account for event in events} == {f"connection:{connection}:bitget:cross_margin"}
    assert all(event.event_type == "unknown" for event in events)
    assert sorted(event.quantity for event in events) == [0, 0, 50]
    assert all(event.fee_quantity is None and event.quote_quantity is None for event in events)
    raw_data = {json.loads(row.payload_json)["Amount"] for row in store.list_raw_objects(result.batch.batch_id)}
    assert raw_data == {"4", "-80", "50"}
    assert [row.quantity for row in BalanceLedgerBuilder(store).positions() if row.quantity] == [50]
    issues = [issue for issue in ReviewService(store).gate().issues
              if issue.code == "bitget_cross_margin_evidence_unresolved"]
    assert len(issues) == 3
    assert {event.event_id for event in RawNormalizer(store).normalize_batch(result.batch.batch_id)} == {
        event.event_id for event in events
    }


def test_genuine_margin_headers_and_unchanged_filename_guard_wrong_scope(application):
    _, service, connection = application
    content = _MARGIN_HEADER + "2025-01-02T12:00:00Z,DEMOUSDT,DEMO,Buy,4,0,11\n"
    as_spot = service.preview(_request(content, connection, "spot"))
    assert not as_spot.can_execute
    assert any("Margin-Finanzbeleg" in reason for reason in as_spot.preview.blocking_reasons)
    request = _request(content, connection, "isolated_margin",
                       "Export cross margin transactions fixture.csv", encoded=True)
    as_isolated = service.preview(request.model_copy(update={"bitget_margin_pair": "DEMO_USDT"}))
    assert not as_isolated.can_execute
    assert any("Originaldateinamen" in reason for reason in as_isolated.preview.blocking_reasons)


@pytest.mark.parametrize("encoded", [False, True])
@pytest.mark.parametrize("trailing_blank", ["", ","])
def test_native_margin_financial_requires_scope_on_preview_and_execute(application, encoded, trailing_blank):
    store, _, connection = application
    cash = _MARGIN_HEADER.rstrip() + trailing_blank + "\n"
    cash += "2025-01-02T12:00:00Z,DEMOUSDT,DEMO,Buy,4,-0.25,4" + trailing_blank + "\n"
    importer = CsvRawImporter(store)
    if encoded:
        importer = FileRawImporter(importer)
        cash = base64.b64encode(cash.encode()).decode("ascii")
        preview, execute = importer.preview_base64, importer.import_base64
    else:
        preview, execute = importer.preview_text, importer.import_text

    for fields in ({}, {"connection_id": connection}):
        result = preview("bitget", "native.csv", cash, **fields)
        assert not result.can_import
        assert any("ausgewähltes Konto" in reason for reason in result.blocking_reasons)
        with pytest.raises(ValueError, match="bitget_native_evidence_requires_scoped_account"):
            execute("bitget", "native.csv", cash, **fields)

    spot = bitget_import_context(export_timezone="UTC", product_scope="spot", margin_pair=None)
    wrong = preview("bitget", "native.csv", cash, connection_id=connection, import_context=spot)
    assert not wrong.can_import and any("Margin-Finanzbeleg" in reason for reason in wrong.blocking_reasons)
    assert store.list_import_batches() == []

    cross = bitget_import_context(export_timezone="UTC", product_scope="cross_margin", margin_pair=None)
    batch = execute("bitget", "native.csv", cash, connection_id=connection, import_context=cross)
    event, = RawNormalizer(store).normalize_batch(batch.batch_id)
    assert (event.account, event.event_type, event.fee_quantity) == (
        f"connection:{connection}:bitget:cross_margin", "unknown", None,
    )


def test_native_isolated_margin_legs_without_order_reference_remain_open(application):
    store, _, connection = application
    cash = _MARGIN_HEADER + (
        "2025-01-02T12:00:00Z,DEMOUSDT,DEMO,Buy,4,0,4\n"
        "2025-01-02T12:00:00Z,DEMOUSDT,USDT,Sell,-7,0,93\n"
    )
    context = bitget_import_context(export_timezone="UTC", product_scope="isolated_margin", margin_pair="DEMO_USDT")
    importer = CsvRawImporter(store)
    batch = importer.import_text("bitget", "native.csv", cash, connection_id=connection, import_context=context)
    normalizer = RawNormalizer(store)
    events = normalizer.normalize_batch(batch.batch_id)
    expected_cash = {"DEMO": Decimal("4"), "USDT": Decimal("-7")}
    assert {event.asset: event.quantity for event in events} == expected_cash
    assert {event.account for event in events} == {f"connection:{connection}:bitget:isolated_margin:DEMOUSDT"}
    assert all(event.event_type == "unknown" and event.quote_asset is None and event.quote_quantity is None
               and event.fee_asset is None and event.fee_quantity is None
               for event in events)
    assert len({event.tx_id for event in events}) == 2
    ledger = BalanceLedgerBuilder(store)
    ledger.rebuild()
    assert {row.asset: row.quantity for row in ledger.positions()} == expected_cash
    scopes = {f"event:{event.event_id}" for event in events}
    gate_issues = ReviewService(store).gate().issues
    assert {issue.scope for issue in gate_issues if issue.code == "bitget_trade_counterleg_unresolved"} == scopes
    assert normalizer.normalize_batch(batch.batch_id) == events

    # Der Review erkennt auch bereits vorhandene Buchungen aus dem alten Importpfad.
    raw_rows = {row.raw_object_id: normalized_bitget_row(json.loads(row.payload_json))
                for row in store.list_raw_objects(batch.batch_id)}
    older = [event.model_copy(update={"event_type": "trade", "tx_id": None}) for event in events]
    issues = review_bitget_trade_evidence(older, {event.event_id: raw_rows[event.raw_object_id] for event in older})
    assert {issue.scope for issue in issues if issue.code == "bitget_trade_counterleg_unresolved"} == scopes
