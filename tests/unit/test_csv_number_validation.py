"""Abnahme von CSV-Mengen in Vorschau, Import und Wiederholung (#150)."""
import base64
from decimal import Decimal
import json

import pytest

from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.importers.csv_numbers import CsvNumberError, csv_number_errors
from steuerreport_v2.importers.csv_raw_importer import CsvRawImporter
from steuerreport_v2.importers.file_raw_importer import FileRawImporter
from steuerreport_v2.importers.raw_normalizer import RawNormalizer


@pytest.fixture
def importer(tmp_path):
    return CsvRawImporter(DuckDbStore(tmp_path / "numbers.duckdb"))


HEADER = "time,asset,amount,type,quote_asset,quote_quantity,fee_asset,fee_quantity\n"
VALID = "2025-01-16T10:00:00Z,ETH,2,buy,EUR,20,EUR,0\n"


def encoded(text):
    return base64.b64encode(text.encode()).decode()


@pytest.mark.parametrize("value", ["1.234,56", "1,234.56", "1 234,56", "8,7e.7", "unlesbar", "NaN", "Infinity"])
def test_invalid_amount_never_silently_disappears(importer, value):
    files = FileRawImporter(importer)
    content = HEADER + f'2025-01-15T10:00:00Z,BTC,"{value}",buy,EUR,70,,\n' + VALID

    preview = importer.preview_text("manual-csv", "test.csv", content)
    upload = files.preview_base64("manual-csv", "test.csv", encoded(content))
    assert not preview.can_import and not upload.can_import
    assert preview.row_count == upload.row_count == 2
    assert preview.blocking_reasons == upload.blocking_reasons
    assert any("Zeile 1" in reason and "Menge" in reason for reason in preview.blocking_reasons)
    assert all(value not in reason for reason in preview.blocking_reasons)
    with pytest.raises(ValueError, match="Zeile 1"):
        importer.import_text("manual-csv", "test.csv", content)
    with pytest.raises(ValueError, match="Zeile 1"):
        files.import_base64("manual-csv", "test.csv", encoded(content))
    assert importer.store.list_import_batches() == []


def test_preview_validates_countervalue_and_fee_past_sample(importer):
    content = (
        HEADER + VALID * 5
        + '2025-01-17T10:00:00Z,SOL,1,buy,EUR,"1.234,56",,\n'
        + '2025-01-18T10:00:00Z,SOL,1,buy,EUR,10,EUR,"1,234.56"\n'
    )
    preview = importer.preview_text("manual-csv", "test.csv", content)
    assert not preview.can_import
    assert len(preview.sample_rows) == 5
    assert any("Zeile 6" in r and "Gegenmenge" in r for r in preview.blocking_reasons)
    assert any("Zeile 7" in r and "Gebühr" in r for r in preview.blocking_reasons)


def test_decimal_replay_preserves_values_zero_and_missing_fee(importer):
    content = HEADER + '2025-01-15T10:00:00Z,BTC,"1234,56",buy,EUR,70,,\n' + VALID
    assert importer.preview_text("manual-csv", "test.csv", content).can_import
    batch = importer.import_text("manual-csv", "test.csv", content)
    normalizer = RawNormalizer(importer.store)
    first = normalizer.normalize_batch(batch.batch_id)
    again = FileRawImporter(importer).import_base64("manual-csv", "copy.csv", encoded(content))
    assert again.batch_id == batch.batch_id
    second, report = normalizer.normalize_batch_with_report(again.batch_id)
    assert report.skipped_raw_objects == 0
    assert len(importer.store.list_canonical_events(batch.batch_id)) == 2
    assert len(importer.store.list_import_batches()) == 1
    for events in first, second:
        btc, eth = sorted(events, key=lambda e: e.asset)
        assert btc.quantity == Decimal("1234.56") and btc.fee_quantity is None
        assert eth.quantity == Decimal("2") and eth.fee_quantity == Decimal("0")
    original = importer.store.list_raw_objects(batch.batch_id, limit=None)
    assert any(json.loads(row.payload_json)["amount"] == "1234,56" for row in original)


@pytest.mark.parametrize(
    ("source", "content"),
    [
        ("helium", "block;date;type;hnt_amount\n1;22.09.2022 21:17;rewards_v1;1.234,56\n"),
        ("pionex", "time;coin;amount;state;executed_qty\n2025-01-15;SOL;1;CANCELED;1,234.56\n"),
    ],
)
def test_invalid_amount_is_not_a_zero_or_unfilled_order(importer, source, content):
    preview = importer.preview_text(source, "test.csv", content)
    assert not preview.can_import
    assert any("Zeile 1" in reason for reason in preview.blocking_reasons)
    with pytest.raises(ValueError, match="Zeile 1"):
        importer.import_text(source, "test.csv", content)
    assert importer.store.list_import_batches() == []


def test_direct_routes_and_assistant_reject_the_same_row_before_any_write(importer):
    from fastapi.testclient import TestClient

    from steuerreport_v2.api.app import create_app

    content = HEADER + VALID + '2025-01-17T10:00:00Z,SOL,1,buy,EUR,"1.234,56",,\n'
    client = TestClient(create_app(importer.store))
    for mode, field, value in (("csv", "content", content), ("file", "content_base64", encoded(content))):
        body = {"source": "manual-csv", "filename": "test.csv", field: value}
        preview = client.post(f"/api/v1/import/{mode}/preview", json=body).json()
        assert preview["status"] == "warning"
        assert not preview["data"]["can_import"]
        reason, = preview["data"]["blocking_reasons"]
        assert "Zeile 2" in reason and "Gegenmenge" in reason
        assert preview["warnings"][0]["message"] == reason
        result = client.post(f"/api/v1/import/{mode}/raw", json=body).json()
        assert result["status"] == "error"
        assert result["errors"][0]["code"] == "import_preview_blocked"
        assert result["errors"][0]["message"] == reason
        guided = client.post("/api/v1/import/assistant/preview", json=body).json()["data"]
        assert not guided["can_execute"] and reason in guided["warnings"]
        assert client.post("/api/v1/import/assistant/execute", json=body).json()["status"] == "error"
    assert importer.store.list_import_batches() == []


def test_invalid_legacy_number_cannot_erase_previously_normalized_rows(importer):
    # Rekonstruiert einen unvollständig normalisierten Altimport ohne Änderung eines Originals.
    store = importer.store
    batch = store.create_import_batch(ImportBatchCreate(source="manual-csv", filename="old.csv"))
    row = {"time": "2025-01-15T10:00:00Z", "asset": "BTC", "amount": "1", "type": "deposit"}
    store.add_raw_object(batch.batch_id, RawObjectCreate(row_number=1, payload_json=json.dumps(row)))
    normalizer = RawNormalizer(store)
    normalizer.normalize_batch(batch.batch_id)
    previous = store.list_canonical_events(batch.batch_id)
    assert len(previous) == 1
    second = RawObjectCreate(row_number=2, payload_json=json.dumps(dict(row, amount="1.234,56")))
    store.add_raw_object(batch.batch_id, second)
    with pytest.raises(CsvNumberError, match="Zeile 2"):
        normalizer.normalize_batch(batch.batch_id)
    assert store.list_canonical_events(batch.batch_id) == previous
    assert len(store.list_raw_objects(batch.batch_id)) == 2


@pytest.mark.parametrize("field", ["Spend Amount", "Deposit Amount", "Withdraw Amount"])
def test_binance_fiat_fee_already_in_statement_stays_evidence_only(importer, field):
    receive = "25 USDT" if field == "Spend Amount" else "19 EUR"
    content = (
        f"Time,Method,{field},Receive Amount,Fee,Price,Status,Transaction ID\n"
        f"2025-01-15 10:00:00,Card,20.00 EUR,{receive},1.00 EUR,,Successful,synthetic-1\n"
    )
    assert importer.preview_text("binance", "test.csv", content).can_import
    batch = importer.import_text("binance", "test.csv", content)
    event, = RawNormalizer(importer.store).normalize_batch(batch.batch_id)
    assert event.quantity == Decimal(receive.split()[0])
    assert event.fee_quantity is None and event.fee_asset is None
    if field == "Spend Amount":
        assert event.quote_quantity == Decimal("20")
    raw, = importer.store.list_raw_objects(batch.batch_id)
    assert json.loads(raw.payload_json)["Fee"] == "1.00 EUR"
    for wrong in ("1.00 USD", "1 234,56", "1.00 2", "1,234.56 EUR"):
        bad = content.replace("1.00 EUR", f'"{wrong}"')
        assert not importer.preview_text("binance", "test.csv", bad).can_import


def test_only_documented_coinbase_money_formats_allow_grouping():
    for value in ("€1.234,56", "$1,234.56", "EUR 12.50", "12,50 €"):
        assert not csv_number_errors("coinbase", {"Subtotal": value}, 1)
    for value in ("abc12", "12abc34", "5.5e", "1 234,56", "1,23.456", "1,234.5.6"):
        assert csv_number_errors("coinbase", {"Subtotal": value}, 1)
    assert csv_number_errors("coinbase", {"Quantity Transacted": "1,234.56"}, 1)
    assert csv_number_errors("manual-csv", {"fee": "1 EUR"}, 1)
    assert csv_number_errors("binance", {"fee": "1 EUR"}, 1)
    assert csv_number_errors("manual-csv", {"amount": "8,7e.7"}, 1)
    assert not csv_number_errors("helium", {"hnt_amount": "8,7e.7"}, 1)


@pytest.mark.parametrize("header", ["Time,Asset,Amount,Type", "time,asset,amount,type"])
def test_unquoted_number_cannot_shift_other_columns(importer, header):
    from fastapi.testclient import TestClient

    from steuerreport_v2.api.app import create_app

    client = TestClient(create_app(importer.store))
    content = header + "\n2025-01-15T10:00:00Z,BTC,1,234.56,buy\n"
    for mode, field, value in (("csv", "content", content), ("file", "content_base64", encoded(content))):
        body = {"source": "manual-csv", "filename": "test.csv", field: value}
        for action in ("preview", "raw"):
            result = client.post(f"/api/v1/import/{mode}/{action}", json=body)
            assert result.status_code == 400
            problem, = result.json()["errors"]
            assert problem["code"] == "invalid_csv_number"
            assert "CSV-Zeile 2" in problem["message"] and "234.56" not in problem["message"]
    assert importer.store.list_import_batches() == []


def test_recognized_aliases_must_survive_empty_row_filter(importer):
    content = "datetime;token;qty;type\n2025-01-15T10:00:00Z;SOL;1,25;deposit\n"
    assert importer.preview_text("manual-csv", "test.csv", content).can_import
    batch = importer.import_text("manual-csv", "test.csv", content)
    event, = RawNormalizer(importer.store).normalize_batch(batch.batch_id)
    assert event.quantity == Decimal("1.25")


def test_legacy_helium_exponent_preserves_the_original_transfer_fee(importer, monkeypatch):
    monkeypatch.setattr(RawNormalizer, "HELIUM_MAIN_LEGACY_WALLET", "fixture-wallet")
    content = (
        "block;date;type;transaction_hash;hnt_amount;hnt_fee;payer;payee;wallet\n"
        "1;26.07.2021 23:37;payment_v2;test-payment;2,5;8,7e.7;fixture-wallet;fixture-other;\n"
    )
    assert importer.preview_text("helium", "legacy.csv", content).can_import
    batch = importer.import_text("helium", "legacy.csv", content)
    event, = RawNormalizer(importer.store).normalize_batch(batch.batch_id)
    assert event.quantity == Decimal("-2.5") and event.fee_quantity == Decimal("8.7e-7")
    raw, = importer.store.list_raw_objects(batch.batch_id)
    assert json.loads(raw.payload_json)["hnt_fee"] == "8,7e.7"


def test_legacy_scaled_binance_amount_is_stable_across_csv_and_file_reimport(importer):
    content = (
        "User_ID;UTC_Time;Account;Operation;Coin;Change;Remark\n"
        "fixture;2021-02-06 21:18:00;Spot;Deposit;EUR;9810000000;98,1\n"
    )
    batch = importer.import_text("binance", "legacy.csv", content)
    normalizer = RawNormalizer(importer.store)
    event, = normalizer.normalize_batch(batch.batch_id)
    assert event.quantity == Decimal("98.1")
    duplicate = FileRawImporter(importer).import_base64("binance", "copy.csv", encoded(content))
    assert duplicate.batch_id == batch.batch_id
    again, = normalizer.normalize_batch(duplicate.batch_id)
    assert again.quantity == event.quantity
    raw, = importer.store.list_raw_objects(batch.batch_id)
    original = json.loads(raw.payload_json)
    assert original["Change"] == "9810000000" and original["Remark"] == "98,1"
    assert len(importer.store.list_canonical_events(batch.batch_id)) == 1
