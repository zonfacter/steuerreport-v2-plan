from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import base64
import hashlib
import json
import os

import pytest
from steuerreport_v2.contracts.connections import ConnectionCreate
from steuerreport_v2.contracts.imports import ImportAssistantRequest, ImportBatchCreate, RawObjectCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.connections import ConnectionService
from steuerreport_v2.domain.import_assistant import ImportAssistantService
from steuerreport_v2.domain.import_context import bitget_import_context, timezone_from_name
from steuerreport_v2.domain.history_types import HistoryRecord, HistoryTarget
from steuerreport_v2.domain.workspace import WorkspaceService
from steuerreport_v2.domain.secret_vault import KEY_FILE_ENV
from steuerreport_v2.importers.raw_normalizer import RawNormalizer
from steuerreport_v2.importers.csv_raw_importer import CsvRawImporter
from steuerreport_v2.importers.source_history_importer import import_records


def _bitget_connection(store: DuckDbStore, tmp_path, monkeypatch) -> str:
    key = tmp_path / "vault.key"
    key.write_bytes(os.urandom(32))
    key.chmod(0o600)
    monkeypatch.setenv(KEY_FILE_ENV, str(key))
    return str(ConnectionService(store).create(ConnectionCreate(
        provider="bitget", label="Synthetic Bitget", account="fixture",
    )).id)


def test_export_timezone_supports_utc_fixed_offsets_and_iana_dst(tmp_path):
    parser = RawNormalizer(DuckDbStore(tmp_path / "timezone-parser.duckdb"))

    assert parser._parse_datetime("2025-01-02 12:00:00", timezone_from_name("UTC+01:00")) == datetime(2025, 1, 2, 11, tzinfo=timezone.utc)
    assert parser._parse_datetime("2025-01-02 12:00:00", timezone_from_name("Europe/Berlin")) == datetime(2025, 1, 2, 11, tzinfo=timezone.utc)
    assert parser._parse_datetime("2025-07-02 12:00:00", timezone_from_name("Europe/Berlin")) == datetime(2025, 7, 2, 10, tzinfo=timezone.utc)
    assert parser._parse_datetime("2025-07-02T12:00:00+05:30", timezone_from_name("UTC")) == datetime(2025, 7, 2, 6, 30, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="ambiguous"):
        parser._parse_datetime("2025-10-26 02:30:00", timezone_from_name("Europe/Berlin"))
    with pytest.raises(ValueError, match="does_not_exist"):
        parser._parse_datetime("2025-03-30 02:30:00", timezone_from_name("Europe/Berlin"))


@pytest.mark.parametrize("value", ["", "UTC+15:00", "UTC+01:75", "Not/A_Zone"])
def test_invalid_export_timezone_is_rejected(value):
    with pytest.raises(ValueError, match="import_timezone_invalid"):
        timezone_from_name(value)


def test_bitget_context_requires_pair_only_for_isolated_margin():
    context = bitget_import_context(
        export_timezone="Europe/Berlin", product_scope="isolated_margin",
        margin_pair="btc/usdt",
    )
    assert context["export_timezone"] == "Europe/Berlin"
    assert context["timezone_basis"] == "operator_selected"
    assert context["product_scope"] == "isolated_margin"
    assert context["margin_pair"] == "BTC_USDT"
    with pytest.raises(ValueError, match="bitget_margin_pair_required"):
        bitget_import_context(
            export_timezone="UTC", product_scope="isolated_margin", margin_pair=None,
        )


def test_bitget_assistant_persists_context_and_scopes_normalized_event(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "bitget-context.duckdb")
    connection_id = _bitget_connection(store, tmp_path, monkeypatch)
    content = "Date,Coin,Type,Amount\n2025-01-02 12:00:00,DEMOCOIN,deposit,4\n"
    request = ImportAssistantRequest(
        source="bitget", filename="synthetic.csv",
        content=content,
        connection_id=connection_id, export_timezone="Europe/Berlin",
        bitget_product_scope="spot",
    )

    preview = ImportAssistantService(store).preview(request)
    assert preview.can_execute is True
    assert preview.preview is not None
    assert preview.preview.file_sha256 == "sha256:" + hashlib.sha256(content.encode()).hexdigest()
    result = ImportAssistantService(store).execute(request)

    assert str(result.batch.connection_id) == connection_id
    assert result.batch.import_context == {
        "account_scope_version": "1",
        "context_version": "1",
        "export_timezone": "Europe/Berlin",
        "product_scope": "spot",
        "timezone_basis": "operator_selected",
    }
    event = store.list_canonical_events()[0]
    assert event.account == f"connection:{connection_id}:bitget:spot"
    assert event.event_time == datetime(2025, 1, 2, 11)
    source = next(row for row in WorkspaceService(store).sources().sources if row.connection_id == connection_id)
    assert source.events_count == 1
    reopened = DuckDbStore(store.path).get_import_batch(result.batch.batch_id)
    assert reopened is not None
    assert reopened.import_context == result.batch.import_context


def test_bitget_whitespace_timezone_is_missing_not_legacy_fallback(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "whitespace-timezone.duckdb")
    connection_id = _bitget_connection(store, tmp_path, monkeypatch)
    request = ImportAssistantRequest(
        source="bitget", filename="synthetic.csv",
        content="Date,Coin,Type,Amount\n2025-01-02 12:00:00,DEMOCOIN,deposit,4\n",
        connection_id=connection_id, export_timezone="   ", bitget_product_scope="spot",
    )

    preview = ImportAssistantService(store).preview(request)

    assert preview.can_execute is False
    assert preview.import_context == {}
    assert any("Exportzeitzone" in warning for warning in preview.warnings)
    assert store.list_import_batches() == []


def test_bitget_invalid_timezone_preview_does_not_claim_legacy_or_selected_timezone(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "invalid-timezone-preview.duckdb")
    connection_id = _bitget_connection(store, tmp_path, monkeypatch)
    request = ImportAssistantRequest(
        source="bitget", filename="synthetic.csv",
        content="Date,Coin,Type,Amount\n2025-01-02 12:00:00,DEMOCOIN,deposit,4\n",
        connection_id=connection_id, export_timezone="Not/A_Zone", bitget_product_scope="spot",
    )

    preview = ImportAssistantService(store).preview(request)

    assert preview.can_execute is False
    assert preview.import_context == {}
    assert preview.preview is not None
    assert preview.preview.import_context == {}
    assert preview.tax_impact.estimated_normalizable_rows is None
    assert "UTC+08:00" not in str(preview.preview.import_context)
    assert not any("ausgewaehlte Exportzeitzone gilt" in warning for warning in preview.warnings)
    assert any("Lokale Zeitwerte werden in dieser Vorschau nicht interpretiert" in warning for warning in preview.warnings)
    assert store.list_import_batches() == []


def test_bitget_source_is_canonicalized_before_context_and_normalization(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "canonical-source.duckdb")
    connection_id = _bitget_connection(store, tmp_path, monkeypatch)
    request = ImportAssistantRequest(
        source=" BITGET ", filename="synthetic.csv",
        content="Date,Coin,Type,Amount\n2025-01-02 12:00:00,DEMOCOIN,deposit,4\n",
        connection_id=connection_id, export_timezone="UTC+01:00", bitget_product_scope="spot",
    )

    assert request.source == "bitget"
    result = ImportAssistantService(store).execute(request)

    assert result.batch.source == "bitget"
    assert store.list_canonical_events()[0].account == f"connection:{connection_id}:bitget:spot"
    assert store.list_canonical_events()[0].event_time == datetime(2025, 1, 2, 11)


def test_bitget_same_provider_connections_remain_separate(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "separate-connections.duckdb")
    first_connection = _bitget_connection(store, tmp_path, monkeypatch)
    second_connection = _bitget_connection(store, tmp_path, monkeypatch)
    content = "Date,Coin,Type,Amount\n2025-01-02 12:00:00,DEMOCOIN,deposit,4\n"
    service = ImportAssistantService(store)

    first = service.execute(ImportAssistantRequest(
        source="bitget", filename="same-export.csv", content=content,
        connection_id=first_connection, export_timezone="UTC+01:00",
        bitget_product_scope="spot",
    ))
    second = service.execute(ImportAssistantRequest(
        source="bitget", filename="same-export.csv", content=content,
        connection_id=second_connection, export_timezone="UTC+01:00",
        bitget_product_scope="spot",
    ))

    assert first.batch.batch_id != second.batch.batch_id
    accounts = {event.account for event in store.list_canonical_events()}
    assert accounts == {
        f"connection:{first_connection}:bitget:spot",
        f"connection:{second_connection}:bitget:spot",
    }


def test_bitget_scopes_product_and_isolated_pair_and_preserves_legacy_account(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "bitget-products.duckdb")
    connection_id = _bitget_connection(store, tmp_path, monkeypatch)
    service = ImportAssistantService(store)
    account = f"connection:{connection_id}"
    context = bitget_import_context(export_timezone="UTC", product_scope="spot", margin_pair=None)
    legacy = store.create_import_batch_with_raw(
        ImportBatchCreate(
            source="bitget", filename="legacy.csv", file_hash="sha256:fixture-legacy",
            connection_id=connection_id, import_context=context,
        ),
        [RawObjectCreate(row_number=1, payload_json=json.dumps({
            "Date": "2025-01-02T12:00:00Z", "Coin": "DEMOCOIN", "Type": "deposit",
            "Amount": "4", "ID": "legacy-reference",
        }, sort_keys=True))],
    )
    assert RawNormalizer(store).normalize_batch(legacy.batch_id)[0].account == account

    for row_number, (scope, pair) in enumerate((
        ("spot", None), ("usdt_futures", None), ("isolated_margin", "BTC/USDT"),
        ("isolated_margin", "eth-usdt"),
    ), start=3):
        # A different export of each account can carry the same provider reference.
        result = service.execute(ImportAssistantRequest(
            source="bitget", filename=f"{scope}-{row_number}.csv",
            content=(
                "Date,Coin,Type,Amount,ID\n"
                f"2025-01-{row_number:02d}T12:00:00Z,DEMOCOIN,deposit,4,reused-reference\n"
            ),
            connection_id=connection_id, export_timezone="UTC",
            bitget_product_scope=scope, bitget_margin_pair=pair,
        ))
        assert result.batch.import_context["account_scope_version"] == "1"

    assert {event.account for event in store.list_canonical_events()} == {
        account, f"{account}:bitget:spot", f"{account}:bitget:usdt_futures",
        f"{account}:bitget:isolated_margin:BTCUSDT", f"{account}:bitget:isolated_margin:ETHUSDT",
    }
    assert RawNormalizer(store).normalize_batch(legacy.batch_id)[0].account == account
    workspace_source = next(row for row in WorkspaceService(store).sources().sources
                            if row.connection_id == connection_id)
    assert workspace_source.events_count == 5


def test_bitget_margin_pair_spellings_share_one_account_and_file_pair_must_match(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "bitget-margin-pairs.duckdb")
    connection_id = _bitget_connection(store, tmp_path, monkeypatch)
    service = ImportAssistantService(store)
    header = "Date,Coin,Type,Amount,Trading Pair,ID\n"
    original = "2025-01-02T12:00:00Z,BTC,deposit,4,BTCUSDT,first-reference\n"
    additional = "2025-01-03T12:00:00Z,BTC,deposit,3,BTC/USDT,second-reference\n"
    request = ImportAssistantRequest(
        source="bitget", filename="margin-fixture.csv", content=header + original,
        connection_id=connection_id, export_timezone="UTC", bitget_product_scope="isolated_margin",
        bitget_margin_pair="BTC_USDT",
    )
    service.execute(request)
    compact = request.model_copy(update={"content": header + additional, "bitget_margin_pair": "BTCUSDT"})
    service.execute(compact)
    batch = CsvRawImporter(store).import_text(
        "bitget", request.filename, request.content, connection_id=connection_id,
        import_context=bitget_import_context(export_timezone="UTC", product_scope="isolated_margin",
                                             margin_pair="BTCUSDT"),
    )
    assert batch.import_context["margin_pair"] == "BTC_USDT"
    assert len(store.list_import_batches()) == 2
    assert {event.account for event in store.list_canonical_events()} == {
        f"connection:{connection_id}:bitget:isolated_margin:BTCUSDT",
    }

    wrong = request.model_copy(update={
        "content": header + additional.replace("BTC/USDT", "ETHUSDT"),
        "bitget_margin_pair": "BTC/USDT",
    })
    preview = service.preview(wrong)
    assert preview.preview is not None
    assert not preview.can_execute
    assert any("Handelspaar widerspricht" in reason for reason in preview.preview.blocking_reasons)


def test_bitget_repeated_referenced_rows_are_blocked_within_one_account_only(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "bitget-file-overlap.duckdb")
    first = _bitget_connection(store, tmp_path, monkeypatch)
    second = _bitget_connection(store, tmp_path, monkeypatch)
    service = ImportAssistantService(store)
    header = "Date,Coin,Type,Amount,ID\n"
    original = "2025-01-02T12:00:00Z,BTC,deposit,4,reused-reference\n"
    additional = "2025-01-03T12:00:00Z,BTC,deposit,1,second-reference\n"
    request = ImportAssistantRequest(
        source="bitget", filename="fixture.csv", content=header + original,
        connection_id=first, export_timezone="UTC", bitget_product_scope="spot",
    )
    service.execute(request)

    overlap = request.model_copy(update={"content": header + original + additional})
    preview = service.preview(overlap)
    assert preview.preview is not None
    assert not preview.can_execute
    assert any("bereits gespeichert" in reason for reason in preview.preview.blocking_reasons)
    with pytest.raises(ValueError):
        service.execute(overlap)
    assert len(store.list_import_batches()) == 1

    copied = request.model_copy(update={"content": header + original + original})
    preview = service.preview(copied)
    assert preview.preview is not None
    assert any("mehrfach in der Datei" in reason for reason in preview.preview.blocking_reasons)

    service.execute(overlap.model_copy(update={"connection_id": second}))
    service.execute(overlap.model_copy(update={"bitget_product_scope": "usdt_futures"}))
    assert len(store.list_canonical_events()) == 5


def test_bitget_spot_api_history_and_files_share_only_the_selected_spot_account(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "bitget-history-overlap.duckdb")
    connection_id = _bitget_connection(store, tmp_path, monkeypatch)
    other_connection = _bitget_connection(store, tmp_path, monkeypatch)
    account = f"connection:{connection_id}"
    target = HistoryTarget("synthetic:spot", "Synthetic Bitget", "bitget", account,
                           connection_id=connection_id)
    for number in (1, 2):
        reference = f"api-reference-{number}"
        record = HistoryRecord(reference, "bitget", [{
            "time": f"2025-01-02T12:00:0{number}Z", "coin": "BTC", "type": "buy", "amount": "1",
            "account": account, "id": reference, "quote_asset": "EUR", "quote_quantity": "100",
        }], {"endpoint": "/api/v2/spot/trade/fills"})
        batch, = import_records(store, target, [record], f"test-job-{number}")
        assert RawNormalizer(store).normalize_batch(batch.batch_id)[0].account == f"{account}:bitget:spot"

    request = ImportAssistantRequest(
        source="bitget", filename="same-spot-asset.csv",
        content="Date,Coin,Type,Amount\n2025-01-02T12:01:00Z,BTC,deposit,1\n",
        connection_id=connection_id, export_timezone="UTC", bitget_product_scope="spot",
    )
    service = ImportAssistantService(store)
    preview = service.preview(request)
    assert preview.preview is not None
    assert not preview.can_execute
    assert any("API-Historie" in reason for reason in preview.preview.blocking_reasons)
    assert service.preview(request.model_copy(update={"connection_id": other_connection})).can_execute
    assert service.preview(request.model_copy(update={"bitget_product_scope": "usdt_futures"})).can_execute


def test_bitget_internal_transfer_reference_is_local_to_one_connection(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "bitget-transfer-accounts.duckdb")
    connection_id = _bitget_connection(store, tmp_path, monkeypatch)
    other_connection = _bitget_connection(store, tmp_path, monkeypatch)
    service = ImportAssistantService(store)
    for selected, scope, event_type, stamp in [
        (connection_id, "spot", "withdraw", "2025-01-02T12:00:00Z"),
        (connection_id, "usdt_futures", "deposit", "2025-01-02T12:00:01Z"),
        (other_connection, "spot", "deposit", "2025-01-02T12:00:02Z"),
    ]:
        service.execute(ImportAssistantRequest(
            source="bitget", filename=f"{scope}-movement.csv",
            content=f"Date,Coin,Type,Amount,ID\n{stamp},USDT,{event_type},4,provider-transfer-1\n",
            connection_id=selected, export_timezone="UTC", bitget_product_scope=scope,
        ))
    outgoing, incoming, other = sorted(store.list_canonical_events(), key=lambda event: event.event_time)
    assert outgoing.account == f"connection:{connection_id}:bitget:spot"
    assert incoming.account == f"connection:{connection_id}:bitget:usdt_futures"
    assert outgoing.quantity == -incoming.quantity == Decimal("-4")
    assert outgoing.event_type == incoming.event_type == other.event_type == "transfer"
    assert outgoing.tx_id == incoming.tx_id != other.tx_id
    assert outgoing.source_ref == incoming.source_ref == other.source_ref == "provider-transfer-1"

    service.execute(ImportAssistantRequest(
        source="bitget", filename="on-chain.csv",
        content="Date,Coin,Type,Amount,Transaction Hash(TxID)\n2025-01-02T12:01:00Z,BTC,deposit,1,on-chain-hash\n",
        connection_id=connection_id, export_timezone="UTC", bitget_product_scope="spot",
    ))
    assert any(event.tx_id == "on-chain-hash" for event in store.list_canonical_events())


@pytest.mark.parametrize("encoded", [False, True])
def test_bitget_order_details_with_native_fee_coin_import_as_evidence(tmp_path, monkeypatch, encoded):
    store = DuckDbStore(tmp_path / "bitget-order-detail.duckdb")
    connection_id = _bitget_connection(store, tmp_path, monkeypatch)
    content = (
        "Order,Trade ID,Date,Pair,Base Coin,Quote Coin,Side,Price,Amount,Total,Fee,Fee Coin\n"
        "TEST-ORDER,FILL-1,2025-01-02T12:00:00Z,BTC/USDT,BTC,USDT,buy,7,4,28,0.25,BGB\n"
    )
    fields = {"content_base64": base64.b64encode(content.encode()).decode()} if encoded else {"content": content}
    request = ImportAssistantRequest(
        source="bitget", filename="order-details.csv", connection_id=connection_id,
        export_timezone="UTC", bitget_product_scope="spot", **fields,
    )
    service = ImportAssistantService(store)
    preview = service.preview(request)
    assert preview.can_execute and preview.preview is not None
    assert preview.preview.matched_columns["asset"] == "Base Coin"
    result = service.execute(request)
    event, = store.list_canonical_events()
    assert event.source_ref == "TEST-ORDER"
    assert event.quantity == 0
    assert event.fee_quantity is None
    assert len(store.list_raw_objects(result.batch.batch_id)) == 1


def test_bitget_financial_overlap_checks_order_and_fill_across_different_exports(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "bitget-order-fill-overlap.duckdb")
    connection_id = _bitget_connection(store, tmp_path, monkeypatch)
    other_connection = _bitget_connection(store, tmp_path, monkeypatch)
    service = ImportAssistantService(store)

    def content(order_header, fill_column, fill, *, order="TEST-ORDER"):
        return (
            f"{order_header},{fill_column},Date,Coin,Type,Amount\n"
            f"{order},{fill},2025-01-02T12:00:00Z,BTC,order_dealt_in,4\n"
            f"{order},{fill},2025-01-02T12:00:00Z,USDT,order_dealt_out,-28\n"
        )

    request = ImportAssistantRequest(
        source="bitget", filename="financial.csv", connection_id=connection_id,
        export_timezone="UTC", bitget_product_scope="spot",
        content=content("Order", "Trade ID", "FILL-1"),
    )
    service.execute(request)
    for overlapping_fill in ("FILL-1", ""):
        repeated = request.model_copy(update={"content": content("Order ID", "Fill ID", overlapping_fill)})
        preview = service.preview(repeated)
        assert preview.preview is not None and not preview.can_execute
        assert any("Ausfuehrung dieser Order" in reason for reason in preview.preview.blocking_reasons)
    service.execute(request.model_copy(update={"content": content("Order ID", "Fill ID", "FILL-2")}))
    service.execute(request.model_copy(update={"connection_id": other_connection}))
    assert len([event for event in store.list_canonical_events() if event.event_type == "trade"]) == 3


def test_bitget_assistant_blocks_missing_scope_timezone_or_connection(tmp_path):
    store = DuckDbStore(tmp_path / "blocked-context.duckdb")
    request = ImportAssistantRequest(
        source="bitget", filename="synthetic.csv",
        content="Date,Coin,Type,Amount\n2025-01-02 12:00:00,DEMOCOIN,deposit,4\n",
    )

    preview = ImportAssistantService(store).preview(request)

    assert preview.can_execute is False
    assert preview.blocked_reason == "Bitget-Import benoetigt eine bestehende Verbindung, Exportzeitzone und Produktscope."
    assert any("Exportzeitzone" in warning for warning in preview.warnings)
    assert store.list_import_batches() == []


def test_bitget_preview_blocks_ambiguous_dst_time_before_any_batch_is_created(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "dst-preview.duckdb")
    connection_id = _bitget_connection(store, tmp_path, monkeypatch)
    request = ImportAssistantRequest(
        source="bitget", filename="synthetic.csv",
        content="Date,Coin,Type,Amount\n2025-10-26 02:30:00,DEMOCOIN,deposit,4\n",
        connection_id=connection_id, export_timezone="Europe/Berlin",
        bitget_product_scope="spot",
    )

    preview = ImportAssistantService(store).preview(request)

    assert preview.can_execute is False
    assert preview.preview is not None
    assert preview.preview.blocking_reasons == [
        "Zeile 1: lokale Uhrzeit ist in der ausgewaehlten Zeitzone mehrdeutig; Export mit Offset waehlen."
    ]
    assert store.list_import_batches() == []


@pytest.mark.parametrize(("timestamp", "header_offset", "selected_zone", "expected", "reason"), [
    ("2025-01-02 12:00:00", "+8", "Asia/Shanghai", True, None),
    ("2025-07-02 12:00:00", "+8", "Europe/Berlin", False, "ausgewaehlten Exportzeitzone"),
    ("2025-07-02 12:00:00", "+8", "UTC+08:00", True, None),
    ("2025-01-02 12:00:00", "+8", "UTC+01:00", False, "ausgewaehlten Exportzeitzone"),
    ("2025-01-02T12:00:00+01:00", "+8", "UTC+01:00", False, "Zeitwert widerspricht"),
    ("2025-01-02T12:00:00+08:00", "+8", "UTC+01:00", True, None),
])
def test_bitget_timezone_conflicts_are_explicit_in_preview(
    tmp_path, monkeypatch, timestamp, header_offset, selected_zone, expected, reason,
):
    store = DuckDbStore(tmp_path / "timezone-conflict.duckdb")
    connection_id = _bitget_connection(store, tmp_path, monkeypatch)
    request = ImportAssistantRequest(
        source="bitget", filename="synthetic.csv",
        content=f"Timestamp UTC{header_offset} (Completion),Coin,Type,Amount\n{timestamp},DEMOCOIN,deposit,4\n",
        connection_id=connection_id, export_timezone=selected_zone, bitget_product_scope="spot",
    )

    preview = ImportAssistantService(store).preview(request)

    assert preview.can_execute is expected
    if reason:
        assert preview.preview is not None
        assert any(reason in message for message in preview.preview.blocking_reasons)
        with pytest.raises(ValueError):
            ImportAssistantService(store).execute(request)
    assert store.list_import_batches() == []


@pytest.mark.parametrize("encoded", [False, True])
@pytest.mark.parametrize("scope", ["spot", "usdt_futures", "isolated_margin"])
@pytest.mark.parametrize(("fee", "fee_asset", "allowed"), [
    ("-0.25", "", False), ("invalid", "", False),
    ("NaN", "BGB", False), ("Infinity", "BGB", False),
    ("0", "", True), ("-0.25", "BGB", True),
])
def test_guided_bitget_fee_requires_evidenced_currency(
    tmp_path, monkeypatch, encoded, scope, fee, fee_asset, allowed,
):
    store = DuckDbStore(tmp_path / "margin-fee.duckdb")
    connection_id = _bitget_connection(store, tmp_path, monkeypatch)
    content = ("Time,Pair,Coin,Type,Amount,fee,fee_asset,Balance\n"
               f"2025-01-02 12:00:00,DEMOCOINUSDT,DEMOCOIN,buy,5,{fee},{fee_asset},25\n")
    source = {"content_base64": base64.b64encode(content.encode()).decode()} if encoded else {"content": content}
    request = ImportAssistantRequest(
        source="bitget", filename="synthetic.csv", connection_id=connection_id,
        export_timezone="UTC", bitget_product_scope=scope,
        bitget_margin_pair="DEMOCOIN_USDT" if scope == "isolated_margin" else None,
        **source,
    )

    preview = ImportAssistantService(store).preview(request)

    assert preview.can_execute is allowed
    if scope == "isolated_margin":
        assert any("falsche Auswahl" in warning for warning in preview.warnings)
    if not allowed:
        assert preview.preview is not None
        assert any("Gebuehr" in message for message in preview.preview.blocking_reasons)
        with pytest.raises(ValueError):
            ImportAssistantService(store).execute(request)
    assert store.list_import_batches() == []


@pytest.mark.parametrize("content", [
    "Date,Coin,Futures,Margin Mode,Type,Amount,Fee,Wallet balance\n"
    "2025-01-02 12:00:00,USDT,DEMOCOINUSDT,Single-asset,close_long,5,-0.25,25\n",
    "Timestamp UTC+8 (Order),Coin,Trading Pair,Action (English),Surplus/Deduction (after fee),Fee\n"
    "2025-01-02 12:00:00,USDT,DEMOCOINUSDT,close_long,5,-0.25\n",
])
def test_bitget_recognized_futures_formats_keep_the_settlement_fee(tmp_path, content):
    store = DuckDbStore(tmp_path / "futures-fee.duckdb")
    importer = CsvRawImporter(store)
    context = bitget_import_context(export_timezone="UTC+08:00", product_scope="usdt_futures", margin_pair=None)
    assert importer.preview_text("bitget", "synthetic.csv", content, import_context=context).can_import
    batch = importer.import_text("bitget", "synthetic.csv", content, import_context=context)
    event, = RawNormalizer(store).normalize_batch(batch.batch_id)
    assert event.fee_asset == "USDT" and event.fee_quantity == Decimal("-0.25")
    wrong_scope = {**context, "product_scope": "spot"}
    preview = importer.preview_text("bitget", "synthetic.csv", content, import_context=wrong_scope)
    assert not preview.can_import
    assert any("Futures-Beleg" in reason for reason in preview.blocking_reasons)


def test_bitget_futures_headers_alone_do_not_prove_a_fee_currency(tmp_path):
    importer = CsvRawImporter(DuckDbStore(tmp_path / "incomplete-futures.duckdb"))
    context = bitget_import_context(export_timezone="UTC", product_scope="usdt_futures", margin_pair=None)
    content = ("Date,Coin,Futures,Margin Mode,Type,Amount,Fee,Wallet balance\n"
               "2025-01-02 12:00:00,USDT,,,close_long,5,-0.25,25\n")
    preview = importer.preview_text("bitget", "synthetic.csv", content, import_context=context)
    assert not preview.can_import
    assert any("ohne belegte Gebuehrenwaehrung" in reason for reason in preview.blocking_reasons)


@pytest.mark.parametrize("scope", ["spot", "usdt_futures", "isolated_margin"])
def test_direct_guided_bitget_import_rejects_all_rows_before_creating_a_batch(tmp_path, scope):
    store = DuckDbStore(tmp_path / "direct-fee.duckdb")
    importer = CsvRawImporter(store)
    context = bitget_import_context(
        export_timezone="UTC", product_scope=scope,
        margin_pair="DEMOCOIN_USDT" if scope == "isolated_margin" else None,
    )
    rows = (row for row in [
        {"Time": "2025-01-02 12:00:00", "Coin": "DEMOCOIN", "Type": "buy", "Amount": "5", "Fee": "0"},
        {"Time": "2025-01-02 12:01:00", "Coin": "DEMOCOIN", "Type": "buy", "Amount": "5", "Fee": "-0.25"},
    ])
    with pytest.raises(ValueError, match="Zeile 2: .*ohne belegte Gebuehrenwaehrung"):
        importer.import_rows("bitget", "synthetic.csv", "sha256:test", rows, import_context=context)
    assert store.list_import_batches() == []
    assert store.list_raw_objects(limit=None) == []


@pytest.mark.parametrize("timestamp", ["not-a-date", ""])
def test_bitget_preview_blocks_invalid_or_missing_row_timestamp_before_batch(tmp_path, monkeypatch, timestamp):
    store = DuckDbStore(tmp_path / f"invalid-time-{hashlib.sha256(timestamp.encode()).hexdigest()[:8]}.duckdb")
    connection_id = _bitget_connection(store, tmp_path, monkeypatch)
    request = ImportAssistantRequest(
        source="bitget", filename="synthetic.csv",
        content=f"Date,Coin,Type,Amount\n{timestamp},DEMOCOIN,deposit,4\n",
        connection_id=connection_id, export_timezone="Europe/Berlin", bitget_product_scope="spot",
    )

    preview = ImportAssistantService(store).preview(request)

    assert preview.can_execute is False
    assert preview.preview is not None
    assert preview.preview.blocking_reasons
    assert "Zeile 1" in preview.preview.blocking_reasons[0]
    with pytest.raises(ValueError):
        ImportAssistantService(store).execute(request)
    assert store.list_import_batches() == []


def test_bitget_same_bytes_with_different_context_are_not_reused(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "context-dedupe.duckdb")
    importer = ImportAssistantService(store)
    connection_id = _bitget_connection(store, tmp_path, monkeypatch)
    content = "Date,Coin,Type,Amount\n2025-01-02 12:00:00,DEMOCOIN,deposit,4\n"
    request = ImportAssistantRequest(
        source="bitget", filename="synthetic.csv", content=content,
        connection_id=connection_id, export_timezone="UTC+01:00",
        bitget_product_scope="spot",
    )
    first = importer.execute(request)
    changed = ImportAssistantRequest(
        **{**request.model_dump(), "export_timezone": "Europe/Berlin"},
    )

    preview = importer.preview(changed)
    assert preview.can_execute is False
    assert preview.preview is not None
    assert preview.preview.duplicate_batch_id == first.batch.batch_id
    assert preview.preview.duplicate_batch_import_context == first.batch.import_context
    assert any("anderem oder unbekanntem Importkontext" in warning for warning in preview.warnings)
    with pytest.raises(ValueError):
        importer.execute(changed)
    with pytest.raises(ValueError, match="duplicate_import_scope_mismatch"):
        CsvRawImporter(store).import_text(
            "bitget", "synthetic.csv", content, connection_id=connection_id,
            import_context={
                "context_version": "1", "export_timezone": "Europe/Berlin",
                "timezone_basis": "operator_selected", "product_scope": "spot",
            },
        )
    assert len(store.list_import_batches()) == 1
