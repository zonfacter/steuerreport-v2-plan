import base64
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
from io import BytesIO
import json
import os
from shutil import copy2
import sqlite3

import pytest
from openpyxl import Workbook

from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
from steuerreport_v2.contracts.prices import PricePointCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.legacy_booking_comparison import (
    Booking,
    BookingComparisonError,
    _match_events,
    compare_bookings,
    main,
)
from steuerreport_v2.domain.tax import TaxService
from steuerreport_v2.importers.csv_raw_importer import CsvRawImporter
from steuerreport_v2.importers.file_raw_importer import FileRawImporter
from steuerreport_v2.importers.raw_normalizer import RawNormalizer


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _store(path, *, proceeds="80", file_hash="a" * 64, imported_v1=False, extra_prior_lot=False,
           buy_fee=(None, None), sale_fee=(None, None), fee_price=None):
    store = DuckDbStore(path)
    source = "solana_rpc" if imported_v1 else "synthetic"
    batch = store.create_import_batch(ImportBatchCreate(source=source, file_hash=file_hash))
    entries = [(2024, 12, "10", "100"), (2025, 6, "-4", proceeds)]
    if extra_prior_lot:
        entries.append((2024, 12, "10", "100"))
    for index, (year, month, quantity, quote) in enumerate(entries, 1):
        payload = {"original_synthetic_row": index}
        if imported_v1:
            payload = {"raw_row": payload, "source": source, "v1_unique_event_id": f"v1:{index}", "v1_row_index": index}
        raw = store.add_raw_object(batch.batch_id, RawObjectCreate(
            row_number=index, payload_json=json.dumps(payload),
        ))
        fee_asset, fee_quantity = {1: buy_fee, 2: sale_fee}.get(index, (None, None))
        store.add_canonical_event(CanonicalEventCreate(
            source=source, source_ref=f"stable-synthetic-provider-{index}", account="synthetic-account",
            event_time=datetime(year, month, 15, 12, tzinfo=timezone.utc), event_type="trade",
            asset="SYNTH", quantity=Decimal(quantity), quote_asset="EUR", quote_quantity=Decimal(quote),
            raw_object_id=raw.raw_object_id, fee_asset=fee_asset,
            fee_quantity=Decimal(fee_quantity) if fee_quantity is not None else None,
        ))
    if fee_price is not None:
        store.add_price_point(PricePointCreate(asset=sale_fee[0], price_eur=Decimal(fee_price),
            priced_at=datetime(2025, 6, 15, 10, tzinfo=timezone.utc), source="synthetic:historical-trade-fee"))
    TaxService(store).rebuild_fifo()
    return store


def _lineage(legacy, docker, manifest, evidence):
    evidence.write_bytes(b"Synthetic independently verified copy lineage")
    manifest.write_text(json.dumps({
        "version": 1, "legacy_sha256": _sha(legacy), "docker_sha256": _sha(docker), "evidence_sha256": _sha(evidence),
    }), encoding="utf-8")
    return {"lineage_manifest": manifest, "lineage_evidence": evidence}


def test_normal_csv_and_unprefixed_legacy_sha_share_the_same_original_identity(tmp_path):
    raw = "UTC Time,Operation,Coin,Change,Account,ID\n2025-01-02T12:00:00Z,Deposit,SYNTH,10,synthetic,original-1\n"
    legacy = DuckDbStore(tmp_path / "legacy.duckdb")
    docker = DuckDbStore(tmp_path / "docker.duckdb")
    for store in (legacy, docker):
        batch = CsvRawImporter(store).import_text("binance", "synthetic_utc.csv", raw)
        assert batch.file_hash == "sha256:" + hashlib.sha256(raw.encode()).hexdigest()
        event, = RawNormalizer(store).normalize_batch(batch.batch_id)
        assert event.source_ref == "original-1"

    assert compare_bookings(legacy.path, docker.path)["summary"]["matched_events"] == 1
    with legacy.connect() as con:
        con.execute("update raw_import_batches set file_hash = ?", [batch.file_hash.removeprefix("sha256:")])
    report = compare_bookings(legacy.path, docker.path)
    assert report["summary"]["bindings"] == {"identical_raw_file_row_and_reference": 1}
    matched, = report["matched_booking_details"]
    assert matched["common_original_reference"][2] == batch.file_hash.removeprefix("sha256:")
    assert matched["changes"] == {}


def test_normal_xlsx_import_preserves_sheet_identity_with_identical_rows(tmp_path):
    workbook = Workbook()
    workbook.active.title = "Shared"
    workbook.create_sheet("Separate")
    for sheet in workbook.worksheets:
        sheet.append(["UTC Time", "Operation", "Coin", "Change", "Account", "ID"])
        sheet.append(["2025-01-02T12:00:00Z", "Deposit", "SYNTH", "10", "synthetic", "original-1"])
    buffer = BytesIO()
    workbook.save(buffer)
    workbook.close()
    content = base64.b64encode(buffer.getvalue()).decode("ascii")
    legacy = DuckDbStore(tmp_path / "legacy.duckdb")
    docker = DuckDbStore(tmp_path / "docker.duckdb")
    for store, sheets in ((legacy, ("Shared",)), (docker, ("Shared", "Separate"))):
        importer = FileRawImporter(CsvRawImporter(store))
        for sheet in sheets:
            batch = importer.import_base64("binance", "synthetic.xlsx", content, sheet_name=sheet)
            assert batch.file_hash.endswith("#sheet=" + sheet)
            event, = RawNormalizer(store).normalize_batch(batch.batch_id)
            assert event.source_ref == "original-1"

    report = compare_bookings(legacy.path, docker.path)
    assert report["summary"]["matched_events"] == 1
    assert report["summary"]["unresolved"] == {"legacy": {}, "docker": {"no_exact_counterpart": 1}}
    matched, = report["matched_booking_details"]
    assert matched["common_original_reference"][2].endswith("#sheet=Shared")


def test_offline_booking_comparison_explains_cross_year_fifo_and_separate_eur_deltas(tmp_path, capsys):
    legacy = _store(tmp_path / "legacy.duckdb")
    docker = _store(tmp_path / "docker.duckdb", proceeds="90")
    original = [_sha(legacy.path), _sha(docker.path)]
    report = compare_bookings(legacy.path, docker.path, year=2025)
    assert compare_bookings(legacy.path, docker.path, year=2025) == report
    status = report["summary"]
    assert status["matched_events"] == 2 and status["changed_matched_events"] == 1
    assert status["bindings"] == {"identical_raw_file_row_and_reference": 2}
    assert status["reconciliation"] == "exact" and status["tax_approval"] is False
    changed, = [item["changes"] for item in report["matched_booking_details"] if item["changes"]]
    assert changed == {"quote_quantity": {"legacy": Decimal("80"), "docker": Decimal("90")}}
    group, = report["tax_line_comparisons"]
    assert group["legacy"][0]["acquired_at"].year == 2024
    assert group["legacy"][0]["quantity"] == Decimal("4")
    assert group["metrics"]["acquisition_cost_eur"]["legacy_known"] == Decimal("40")
    assert group["metrics"]["acquisition_cost_eur"]["delta"] == Decimal("0")
    assert group["metrics"]["disposal_proceeds_eur"]["delta"] == Decimal("10")
    assert group["metrics"]["gain_loss_eur"]["delta"] == Decimal("10")
    annual, = report["annual_asset_comparisons"]
    assert annual["metrics"] == group["metrics"]
    lot, = report["lot_comparisons_all_years"]
    assert lot["same"] is True and lot["legacy"][0]["quantity_remaining"] == Decimal("6")
    out = tmp_path / "details.json"
    assert main(["--legacy-db", str(legacy.path), "--docker-db", str(docker.path), "--year", "2025",
                 "--private-report", str(out)]) == 0
    stdout = capsys.readouterr().out
    assert json.loads(stdout) == status
    assert "SYNTH" not in stdout and "stable-synthetic" not in stdout and "source_event_id" not in stdout
    assert json.loads(out.read_bytes())["annual_asset_comparisons"][0]["metrics"]["gain_loss_eur"]["delta"] == "10"
    if os.name == "posix":
        assert out.stat().st_mode & 0o777 == 0o600
    assert [_sha(legacy.path), _sha(docker.path)] == original


def test_offline_booking_comparison_detects_different_stored_holding_days(tmp_path):
    legacy = _store(tmp_path / "legacy.duckdb")
    docker = _store(tmp_path / "docker.duckdb")
    with docker.connect() as con:
        con.execute("update tax_lines set holding_days = holding_days + 1")
    original = [_sha(legacy.path), _sha(docker.path)]

    report = compare_bookings(legacy.path, docker.path, year=2025)

    group, = report["tax_line_comparisons"]
    assert group["same"] is False
    assert group["docker"][0]["holding_days"] == group["legacy"][0]["holding_days"] + 1
    assert group["metrics"]["gain_loss_eur"]["delta"] == Decimal("0")
    assert report["summary"]["tax_groups_with_deltas"] == 1
    assert [_sha(legacy.path), _sha(docker.path)] == original


def test_offline_trade_fee_bridge_uses_saved_fee_price_once_and_ties_to_fifo(tmp_path, capsys):
    inputs = {"buy_fee": ("EUR", "1.20"), "sale_fee": ("BNB", "0.1")}
    legacy = _store(tmp_path / "legacy.duckdb", fee_price="14.20", **inputs)
    docker = _store(tmp_path / "docker.duckdb", fee_price="15.20", **inputs)
    original = [_sha(legacy.path), _sha(docker.path)]

    report = compare_bookings(legacy.path, docker.path, year=2025)
    fee, = report["trade_fee_comparisons"]
    assert fee["binding"] == "identical_raw_file_row_and_reference"
    assert fee["status"] == "comparable" and fee["delta_eur"] == Decimal("0.10")
    for side, expected in (("legacy", "1.42"), ("docker", "1.52")):
        assert fee[side]["asset"] == "BNB" and fee[side]["quantity"] == Decimal("0.1")
        assert fee[side]["amount_eur"] == Decimal(expected) and fee[side]["status"] == "recorded_eur"
        valuation = fee[side]["valuation"]
        assert valuation["method"] == "historical_price" and valuation["allocation"] == "disposal_cost"
        assert valuation["price_id"] and valuation["price_source"] == "synthetic:historical-trade-fee"
    annual, = report["annual_trade_fee_comparisons"]
    assert annual == {"year": 2025, "amount_eur": {"legacy_known": Decimal("1.42"), "docker_known": Decimal("1.52"),
                      "legacy_missing": 0, "docker_missing": 0, "delta": Decimal("0.10")},
                      "comparable_pairs": 1, "incomparable_rows": 0, "comparable_delta_eur": Decimal("0.10")}
    sale_group, = report["tax_line_comparisons"]
    assert sale_group["legacy"][0]["acquired_at"].year == 2024
    assert sale_group["metrics"]["acquisition_cost_eur"]["legacy_known"] == Decimal("40.48")
    assert sale_group["metrics"]["disposal_proceeds_eur"]["delta"] == Decimal("-0.10")
    all_years = compare_bookings(legacy.path, docker.path)["annual_trade_fee_comparisons"]
    assert all_years[0]["year"] == 2024 and all_years[0]["amount_eur"]["legacy_known"] == Decimal("1.20")
    assert all_years[1] == annual
    assert compare_bookings(legacy.path, docker.path, year=2025) == report
    assert [_sha(legacy.path), _sha(docker.path)] == original

    assert main(["--legacy-db", str(legacy.path), "--docker-db", str(docker.path), "--year", "2025"]) == 0
    stdout = capsys.readouterr().out
    assert json.loads(stdout)["trade_fee_comparison_status_counts"] == {"comparable": 1}
    assert "1.42" not in stdout and "BNB" not in stdout and "annual_trade_fee_comparisons" not in stdout


def test_offline_trade_fees_distinguish_quantity_only_missing_price_and_unbound_eur(tmp_path):
    inputs = {"buy_fee": ("SYNTH", "0.5"), "sale_fee": ("BNB", "0.1")}
    legacy = _store(tmp_path / "legacy.duckdb", **inputs)
    docker = _store(tmp_path / "docker.duckdb", fee_price="15.20", **inputs)
    report = compare_bookings(legacy.path, docker.path)
    fees = {row["legacy"]["year"]: row for row in report["trade_fee_comparisons"]}
    assert fees[2024]["legacy"]["quantity"] == Decimal("0.5") and fees[2024]["legacy"]["status"] == "quantity_only"
    assert fees[2025]["legacy"]["status"] == "missing_price" and fees[2025]["docker"]["amount_eur"] == Decimal("1.52")
    assert report["summary"]["trade_fee_comparison_status_counts"] == {"fee_eur_unproven": 2}
    assert all(row["amount_eur"]["delta"] is None and row["comparable_delta_eur"] is None
               for row in report["annual_trade_fee_comparisons"])

    with docker.connect() as con:
        con.execute("update raw_import_batches set file_hash = ?", ["b" * 64])
    unbound = compare_bookings(legacy.path, docker.path, year=2025)
    assert unbound["summary"]["trade_fee_comparison_status_counts"] == {"no_bound_counterpart": 2}
    annual, = unbound["annual_trade_fee_comparisons"]
    assert annual["incomparable_rows"] == 2 and annual["amount_eur"]["delta"] is None
    assert annual["amount_eur"]["docker_known"] == Decimal("1.52") and annual["amount_eur"]["legacy_missing"] == 1


def test_offline_trade_fees_refuse_changed_evidence_basis_and_absent_old_evidence(tmp_path):
    legacy = _store(tmp_path / "legacy.duckdb", sale_fee=("EUR", "1.20"))
    docker = _store(tmp_path / "docker.duckdb", sale_fee=("EUR", "1.20"))
    with docker.connect() as con:
        query = "select v.event_id, v.entries_json from tax_event_valuation_evidence v join canonical_events e using(event_id) where e.fee_asset='EUR'"
        event_id, payload = con.execute(query).fetchone()
        entries = json.loads(payload)
        fee, = [entry for entry in entries if entry["role"] == "fee"]
        fee["quantity"] = "12"
        con.execute("update tax_event_valuation_evidence set entries_json=? where event_id=?", [json.dumps(entries), event_id])
    report = compare_bookings(legacy.path, docker.path, year=2025)
    fee, = report["trade_fee_comparisons"]
    assert fee["status"] == "fee_eur_unproven" and fee["docker"]["status"] == "fee_valuation_conflicting"
    assert fee["docker"]["quantity"] == Decimal("1.20") and fee["docker"]["amount_eur"] is None

    with legacy.connect() as con:
        con.execute("drop table tax_event_valuation_evidence")
    report = compare_bookings(legacy.path, docker.path, year=2025)
    fee, = report["trade_fee_comparisons"]
    assert fee["legacy"]["status"] == "fee_valuation_unavailable" and fee["legacy"]["amount_eur"] is None
    assert report["summary"]["reconciliation"] == "exact"

    with legacy.connect() as con:
        con.execute("create table tax_event_valuation_evidence (run_id varchar, event_id varchar)")
    report = compare_bookings(legacy.path, docker.path, year=2025)
    fee, = report["trade_fee_comparisons"]
    assert fee["legacy"]["status"] == "fee_valuation_unavailable"
    assert report["summary"]["legacy_valuation_evidence_rows"] == 0

    with legacy.connect() as con:
        con.execute("alter table tax_event_valuation_evidence drop column run_id")
    report = compare_bookings(legacy.path, docker.path, year=2025)
    fee, = report["trade_fee_comparisons"]
    assert fee["legacy"]["status"] == "fee_valuation_unavailable"
    assert report["summary"]["legacy_valuation_evidence_rows"] is None


def test_offline_trade_fee_does_not_count_an_inconsistent_stored_historical_amount(tmp_path):
    legacy = _store(tmp_path / "legacy.duckdb", sale_fee=("BNB", "0.1"), fee_price="14.20")
    docker = copy2(legacy.path, tmp_path / "docker.duckdb")
    with DuckDbStore(docker).connect() as con:
        query = "select v.event_id, v.entries_json from tax_event_valuation_evidence v join canonical_events e using(event_id) where e.fee_asset='BNB'"
        event_id, payload = con.execute(query).fetchone()
        entries = json.loads(payload)
        fee, = [entry for entry in entries if entry["role"] == "fee"]
        fee["amount_eur"] = "4.20"
        con.execute("update tax_event_valuation_evidence set entries_json=? where event_id=?", [json.dumps(entries), event_id])

    report = compare_bookings(legacy.path, docker, year=2025)
    fee, = report["trade_fee_comparisons"]
    assert fee["legacy"]["amount_eur"] == Decimal("1.42")
    assert fee["docker"]["status"] == "fee_valuation_conflicting"
    assert fee["docker"]["amount_eur"] is None and fee["delta_eur"] is None


def test_copied_ids_require_bound_lineage_and_unchanged_raw_links(tmp_path):
    legacy = _store(tmp_path / "legacy.duckdb", file_hash=None)
    docker = tmp_path / "docker.duckdb"
    copy2(legacy.path, docker)
    manifest, evidence = tmp_path / "lineage.json", tmp_path / "receipt.txt"
    assert compare_bookings(legacy.path, docker)["summary"]["matched_events"] == 0
    boundary = _lineage(legacy.path, docker, manifest, evidence)
    report = compare_bookings(legacy.path, docker, **boundary)
    assert report["summary"]["bindings"] == {"operator_bound_copy_lineage": 2}
    assert report["summary"]["changed_matched_events"] == 0

    with DuckDbStore(docker).connect() as con:
        con.execute("update raw_objects set payload_json=? where row_number=1", ['{"changed_synthetic_original":true}'])
    with pytest.raises(BookingComparisonError, match="^lineage_evidence_mismatch$"):
        compare_bookings(legacy.path, docker, **boundary)
    report = compare_bookings(legacy.path, docker, **_lineage(legacy.path, docker, manifest, evidence))
    assert report["summary"]["matched_events"] == 1
    assert report["summary"]["tax_groups_with_deltas"] == 2
    assert report["summary"]["reconciliation"] == "exact"


def test_duplicate_anchors_and_equal_economic_values_do_not_create_identity():
    values = {"quantity": Decimal("1"), "event_time": datetime(2025, 1, 1, tzinfo=timezone.utc)}
    original = ("synthetic", "account", "a" * 64, 1, "b" * 64, "ref")
    left = {"identical-id": Booking(values, None, original), "another": Booking(values, None, original)}
    right = {"identical-id": Booking(values, None, original), "settled-no-anchor": Booking(values, None, None)}
    matches, unresolved = _match_events(left, right, None)
    assert matches == {}
    assert [row["reason"] for row in unresolved["legacy"]] == ["ambiguous_original_binding"] * 2
    assert {row["reason"] for row in unresolved["docker"]} == {"no_comparable_original_binding", "ambiguous_original_binding"}


def test_absent_lot_link_is_flagged_even_when_old_eur_total_is_still_available(tmp_path):
    legacy = _store(tmp_path / "legacy.duckdb")
    docker = _store(tmp_path / "docker.duckdb")
    with docker.connect() as con:
        con.execute("delete from tax_lots")
    report = compare_bookings(legacy.path, docker.path, year=2025)
    assert report["summary"]["docker_tax_lines_with_missing_basis_evidence"] == 1
    assert report["summary"]["legacy_tax_lines_with_missing_basis_evidence"] == 0
    assert report["summary"]["tax_groups_with_deltas"] >= 1
    raw_aggregate, = report["annual_asset_comparisons"]
    assert raw_aggregate["metrics"]["acquisition_cost_eur"]["docker_known"] == Decimal("40")
    assert report["summary"]["tax_approval"] is False


def test_redirected_partial_disposal_to_another_identical_valued_lot_is_conflicting(tmp_path):
    legacy = _store(tmp_path / "legacy.duckdb", extra_prior_lot=True)
    docker = DuckDbStore(tmp_path / "docker.duckdb")
    copy2(legacy.path, docker.path)
    assert compare_bookings(legacy.path, docker.path, year=2025)["summary"]["tax_groups_with_deltas"] == 0
    with docker.connect() as con:
        con.execute("""update tax_lines t set acquisition_source_event_id=used.source_event_id,
            acquired_at=used.acquired_at, lot_id=other.lot_id
            from tax_lots used, tax_lots other
            where t.lot_id=used.lot_id and other.lot_id<>used.lot_id""")

    report = compare_bookings(legacy.path, docker.path, year=2025)
    assert report["summary"]["matched_events"] == 3
    assert report["summary"]["tax_groups_with_deltas"] == 2
    assert report["summary"]["docker_tax_lines_with_conflicting_basis_evidence"] == 1
    line, = [line for group in report["tax_line_comparisons"] for line in group["docker"]]
    assert line["basis_evidence_issues"] == ["acquisition_event_mismatch"]
    annual, = report["annual_asset_comparisons"]
    assert {field: metric["delta"] for field, metric in annual["metrics"].items()} == {
        "quantity": Decimal("0"), "acquisition_cost_eur": Decimal("0"),
        "disposal_proceeds_eur": Decimal("0"), "gain_loss_eur": Decimal("0"),
    }
    duplicated_conflict = compare_bookings(docker.path, docker.path, year=2025)
    assert duplicated_conflict["summary"]["tax_groups_with_deltas"] == 1
    assert duplicated_conflict["tax_line_comparisons"][0]["same"] is False


def test_fragment_origin_compares_original_without_using_technical_lot_ids(tmp_path):
    legacy = _store(tmp_path / "legacy.duckdb", extra_prior_lot=True)
    with legacy.connect() as con:
        con.execute("""update tax_lots used set origin_lot_id=original.lot_id
            from tax_lines t, tax_lots original
            where used.lot_id=t.lot_id and original.lot_id<>t.lot_id""")
    docker = DuckDbStore(tmp_path / "docker.duckdb")
    copy2(legacy.path, docker.path)
    with docker.connect() as con:
        con.execute("update tax_lots set lot_id='new-generated-id' where origin_lot_id is null")
        con.execute("update tax_lots set origin_lot_id='new-generated-id' where origin_lot_id is not null")

    report = compare_bookings(legacy.path, docker.path, year=2025)
    assert report["summary"]["tax_groups_with_deltas"] == 0
    assert report["summary"]["lot_groups_with_deltas"] == 0
    line, = report["tax_line_comparisons"]
    assert line["legacy"][0]["origin_acquisition_identity"] == line["docker"][0]["origin_acquisition_identity"]

    with docker.connect() as con:
        con.execute("delete from tax_lots where lot_id='new-generated-id'")
    report = compare_bookings(legacy.path, docker.path, year=2025)
    assert report["summary"]["docker_tax_lines_with_missing_basis_evidence"] == 1
    assert report["summary"]["docker_tax_lines_with_conflicting_basis_evidence"] == 0
    group, = report["tax_line_comparisons"]
    assert group["docker"][0]["basis_evidence_issues"] == ["origin_lot_reference_missing"]
    assert group["same"] is False


def test_prior_schema_uses_lot_source_and_acquisition_date_when_not_repeated(tmp_path):
    legacy = _store(tmp_path / "legacy.duckdb")
    docker = DuckDbStore(tmp_path / "docker.duckdb")
    copy2(legacy.path, docker.path)
    with legacy.connect() as con:
        con.execute("alter table tax_lines drop column acquisition_source_event_id")
        con.execute("alter table tax_lines drop column acquired_at")

    report = compare_bookings(legacy.path, docker.path, year=2025)
    assert report["summary"]["legacy_tax_lines_with_missing_basis_evidence"] == 0
    assert report["summary"]["legacy_tax_lines_with_conflicting_basis_evidence"] == 0
    assert report["summary"]["tax_groups_with_deltas"] == 0
    group, = report["tax_line_comparisons"]
    assert group["legacy"][0]["acquired_at"].year == 2024


def test_pending_database_sidecar_is_refused_without_output_or_mutation(tmp_path, capsys):
    legacy = tmp_path / "synthetic-legacy.duckdb"
    legacy.write_bytes(b"synthetic unopened source")
    sidecar = legacy.with_suffix(".duckdb.wal")
    sidecar.write_bytes(b"synthetic pending state")
    private = tmp_path / "private-report.json"
    result = main(["--legacy-db", str(legacy), "--docker-db", str(tmp_path / "docker.duckdb"),
                   "--private-report", str(private)])
    assert result == 2
    assert json.loads(capsys.readouterr().out) == {"status": "refused", "reason": "source_pending_state"}
    assert legacy.read_bytes() == b"synthetic unopened source" and sidecar.read_bytes() == b"synthetic pending state"
    assert not private.exists()


def test_v1_adapter_binds_explicit_job_and_only_the_proven_private_fifo_slice(tmp_path):
    legacy = tmp_path / "legacy.sqlite"
    with sqlite3.connect(legacy) as con:
        con.executescript("""
            create table source_files (source_file_id text, source_name text);
            create table raw_events (unique_event_id text, source_file_id text, row_index integer, payload_json text);
            create table processing_queue (job_id text, tax_year int, ruleset_id text, ruleset_version text,
                config_hash text, status text, result_json text);
            create table tax_lines (job_id text, asset text, qty text, buy_timestamp_utc text, sell_timestamp_utc text,
                cost_basis_eur text, proceeds_eur text, gain_loss_eur text, source_event_id text, lot_source_event_id text,
                tax_status text, tax_domain text, lot_domain text);
            insert into source_files values ('synthetic-source-file', 'solana_rpc');
        """)
        for index, date, qty in [(1, "2024-12-15T12:00:00Z", "10"), (2, "2025-06-15T12:00:00Z", "-4")]:
            payload = json.dumps({"source": "solana_rpc", "raw_row": {"original_synthetic_row": index},
                                  "timestamp_utc": date, "quantity": qty, "asset": "SYNTH"})
            con.execute("insert into raw_events values (?, 'synthetic-source-file', ?, ?)", (f"v1:{index}", index, payload))
        job_result = json.dumps({"tax_year": 2025, "ruleset_id": "test", "ruleset_version": "1", "tax_line_count": 2})
        con.execute("insert into processing_queue values ('selected', 2025, 'test', '1', 'synthetic', 'completed', ?)",
                    (job_result,))
        con.executemany("insert into tax_lines values (?,?,?,?,?,?,?,?,?,?,?,?,?)", [
            ("selected", "SYNTH", "4", "2024-12-15T12:00:00Z", "2025-06-15T12:00:00Z", "40", "80", "40",
             "v1:2", "v1:1", "taxable", "private_veraeusserung", "private"),
            ("selected", "SYNTH", "3", "2024-12-15T12:00:00Z", "2025-06-15T12:00:00Z", "10", "11", "1",
             "v1:2", "v1:1", "taxable", "business", "business"),
            ("older", "SYNTH", "9000", "2024-12-15T12:00:00Z", "2025-06-15T12:00:00Z", "1", "80", "79",
             "v1:2", "v1:1", "taxable", "private_veraeusserung", "private"),
        ])
    before = _sha(legacy)
    docker = _store(tmp_path / "docker.duckdb", file_hash="v1-sqlite:synthetic", imported_v1=True)
    # Der separate V2-Derivatelauf liegt außerhalb des privaten V1-Adapters.
    with docker.connect() as con:
        con.execute("insert into derivative_run_summaries values ('unrelated',1,0,0,current_timestamp)")
    report = compare_bookings(legacy, docker.path, legacy_job="selected", year=2025)
    assert report["summary"]["matched_events"] == 2
    assert report["summary"]["bindings"] == {"embedded_v1_original_reference": 2}
    assert report["summary"]["legacy_v1_tax_rows_outside_comparison"] == 1
    assert report["summary"]["legacy_tax_lines"] == 1
    assert report["summary"]["lot_comparison_available"] is False
    assert report["summary"]["derivative_comparison_available"] is False
    assert report["derivative_comparisons"] == report["annual_derivative_comparisons"] == []
    assert report["summary"]["legacy_lots"] is None
    assert report["summary"]["trade_fee_comparison_status_counts"] is None
    assert report["trade_fee_comparisons"] == report["annual_trade_fee_comparisons"] == []
    tax_group, = report["tax_line_comparisons"]
    assert tax_group["legacy"][0]["acquired_at"].year == 2024
    assert tax_group["metrics"]["gain_loss_eur"]["delta"] == Decimal("0")
    assert tax_group["legacy"][0]["v1_classification"]["tax_domain"] == "private_veraeusserung"
    with pytest.raises(BookingComparisonError, match="^legacy_job_unbound$"):
        compare_bookings(legacy, docker.path, legacy_job="older", year=2025)
    assert _sha(legacy) == before
