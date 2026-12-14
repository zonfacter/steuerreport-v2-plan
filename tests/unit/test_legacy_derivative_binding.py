"""Gespeicherte Derivate und Übernahmebelege in isolierten V2-Kopien."""
import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from shutil import copy2

import pytest

from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
from steuerreport_v2.contracts.prices import PricePointCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.derivatives import DerivativesManager
from steuerreport_v2.domain.legacy_booking_comparison import (
    BookingComparisonError,
    compare_bookings,
    main,
)


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fixture(tmp_path, *, price="0.000000000000000006", amounts=("0.1", "0.1")):
    store = DuckDbStore(tmp_path / "legacy.duckdb")
    batch = store.create_import_batch(ImportBatchCreate(source="synthetic", file_hash="a" * 64))
    when = datetime(2024, 12, 31, 23, 0, tzinfo=UTC)
    if price is not None:
        store.add_price_point(PricePointCreate(
            asset="SYNTH", price_eur=Decimal(price), priced_at=when, source="synthetic-valuation",
        ))
    for i, qty in enumerate(amounts, 1):
        raw = store.add_raw_object(batch.batch_id, RawObjectCreate(
            row_number=i, payload_json=json.dumps({"synthetic": i}),
        ))
        store.add_canonical_event(CanonicalEventCreate(
            source="synthetic", source_ref=f"fixture-{i}", event_time=when, event_type="derivative",
            asset="SYNTH", quantity=Decimal(qty), account="synthetic-derivatives", raw_object_id=raw.raw_object_id,
        ))
    DerivativesManager(store).rebuild()
    return store.path, copy2(store.path, tmp_path / "docker.duckdb")


def _lineage(legacy, docker):
    evidence = legacy.parent / "evidence.txt"
    evidence.write_text("Testnachweis für unverändertes Kopieren")
    manifest = legacy.parent / "lineage.json"
    manifest.write_text(json.dumps({
        "version": 1, "legacy_sha256": _sha(legacy), "docker_sha256": _sha(docker),
        "evidence_sha256": _sha(evidence),
    }))
    return {"lineage_manifest": manifest, "lineage_evidence": evidence}


def test_stored_derivatives_prove_one_final_round_without_erasing_the_residual(tmp_path, capsys):
    legacy, docker = _fixture(tmp_path)
    with DuckDbStore(docker).connect() as con:
        con.execute("update derivative_lines set derivative_line_id = uuid()")
    before = (_sha(legacy), _sha(docker))
    report = compare_bookings(legacy, docker, year=2025)
    assert compare_bookings(legacy, docker, year=2025) == report
    assert report["summary"]["derivative_groups_with_deltas"] == 0
    for side in ("legacy", "docker"):
        run = report[side]["derivative_run"]
        assert run["reconciliation"] == "single_rounding_of_products"
        assert run["stored_row_total_eur"] == Decimal("2e-18")
        assert run["stored_run_total_eur"] == Decimal("1e-18")
        assert run["run_minus_rows_eur"] == Decimal("-1e-18")
    assert len(report["derivative_comparisons"]) == 2
    annual, = report["annual_derivative_comparisons"]
    assert annual["year"] == 2025
    assert annual["metrics"]["amount_eur"]["delta"] == Decimal(0)
    assert compare_bookings(legacy, docker, year=2024)["derivative_comparisons"] == []
    assert main(["--legacy-db", str(legacy), "--docker-db", str(docker), "--year", "2025"]) == 0
    public = capsys.readouterr().out
    assert json.loads(public) == report["summary"]
    assert all(term not in public for term in ("SYNTH", "synthetic-derivatives", "fixture-", "run_minus_rows_eur"))
    assert (_sha(legacy), _sha(docker)) == before


def test_derivative_cash_legs_and_offsetting_deltas_are_not_net_only(tmp_path):
    legacy, docker = _fixture(tmp_path, price="2.00", amounts=("-2", "2"))
    with DuckDbStore(docker).connect() as con:
        con.execute("update derivative_lines set price_eur=3, value_eur=3*quantity")
    report = compare_bookings(legacy, docker)
    assert report["summary"]["derivative_groups_with_deltas"] == 2
    assert sorted(g["metrics"]["amount_eur"]["delta"] for g in report["derivative_comparisons"]) == [-2, 2]
    annual, = report["annual_derivative_comparisons"]
    assert annual["metrics"]["amount_eur"]["delta"] == 0
    assert report["docker"]["derivative_run"]["reconciliation"] == "exact"
    with DuckDbStore(docker).connect() as con:
        con.execute("update derivative_lines set source_ref='different' where quantity>0")
    changed = compare_bookings(legacy, docker)
    assert changed["docker"]["derivative_run"]["reconciliation"] == "reconciliation_failed"
    assert changed["annual_derivative_comparisons"][0]["metrics"]["amount_eur"]["delta"] is None


def test_unpriced_derivative_and_unavailable_old_run_are_never_zero_evidence(tmp_path):
    legacy, docker = _fixture(tmp_path, price=None)
    report = compare_bookings(legacy, docker)
    assert report["legacy"]["derivative_run"]["reconciliation"] == "missing_price"
    assert report["summary"]["derivative_groups_with_deltas"] == 2
    annual, = report["annual_derivative_comparisons"]
    assert annual["metrics"]["amount_eur"]["legacy_missing"] == 2
    assert annual["metrics"]["amount_eur"]["delta"] is None
    with DuckDbStore(legacy).connect() as con:
        con.execute("drop table derivative_run_summaries")
    incomplete = compare_bookings(legacy, docker)
    assert incomplete["summary"]["derivative_comparison_available"] is False
    assert incomplete["summary"]["derivative_groups_with_deltas"] is None
    assert incomplete["annual_derivative_comparisons"] == []


def test_derivative_summary_conflict_is_never_explained_by_an_arbitrary_tolerance(tmp_path):
    legacy, docker = _fixture(tmp_path)
    with DuckDbStore(docker).connect() as con:
        con.execute("update derivative_run_summaries set realized_pnl_eur=0")
    report = compare_bookings(legacy, docker)
    assert report["docker"]["derivative_run"]["reconciliation"] == "reconciliation_failed"
    assert report["summary"]["reconciliation"] == "reconciliation_failed"
    with DuckDbStore(docker).connect() as con:
        con.execute("update derivative_run_summaries set derivative_lines_count=0")
    with pytest.raises(BookingComparisonError, match="^derivative_run_unbound$"):
        compare_bookings(legacy, docker)


def test_bound_copy_inventory_finds_changes_even_outside_selected_year_and_without_events(tmp_path):
    legacy, docker = _fixture(tmp_path)
    assert compare_bookings(legacy, docker)["copy_inventory"] is None
    for db in (legacy, docker):
        with DuckDbStore(db).connect() as con:
            con.execute("""insert into review_decisions values ('decision-1', '{}', current_timestamp, null)""")
            con.execute("""insert into raw_objects select 'unlinked', batch_id, 3, '{}', current_timestamp
                           from raw_import_batches""")
    with DuckDbStore(docker).connect() as con:
        con.execute("update review_decisions set payload_json = '{\"payload_only_marker\":true}'")
        con.execute("delete from raw_objects where raw_object_id='unlinked'")
        con.execute("update price_ledger set price_eur=1")
        con.execute("insert into price_ledger select 'added',asset,price_eur,priced_at,source,confidence,created_at from price_ledger")
    options = _lineage(legacy, docker)
    report = compare_bookings(legacy, docker, year=2022, **options)
    table = report["copy_inventory"]
    assert table["raw_import_batches"]["preserved"] == 1
    assert table["raw_objects"]["preserved"] == 2
    assert table["raw_objects"]["missing_keys"] == [["unlinked"]]
    assert table["review_decisions"]["changed_keys"] == [["decision-1"]]
    assert table["price_ledger"]["added_keys"] == [["added"]]
    assert len(table["price_ledger"]["changed_keys"]) == 1
    assert table["tax_filing_snapshots"]["status"] == "no_legacy_rows"
    assert report["summary"]["same_method_verified"] is report["summary"]["tax_approval"] is False
    assert "payload_only_marker" not in json.dumps(table)
    manifest = options["lineage_manifest"]
    manifest.write_text('{"version":2,' + manifest.read_text()[1:])
    with pytest.raises(BookingComparisonError, match="^lineage_evidence_invalid$"):
        compare_bookings(legacy, docker, **options)


def test_identical_new_quote_key_is_never_assumed_to_be_the_same_price_id(tmp_path):
    legacy, docker = _fixture(tmp_path)
    with DuckDbStore(legacy).connect() as con:
        con.execute("""insert into price_ledger select 'derived-old',asset,price_eur,priced_at,
                    'derived:event_quote',confidence,created_at from price_ledger""")
    with DuckDbStore(docker).connect() as con:
        con.execute("""insert into price_ledger select 'derived-new',asset,price_eur,priced_at,
                    'derived:event_quote',confidence,created_at from price_ledger""")
        con.execute("drop table historical_price_origins")
    report = compare_bookings(legacy, docker, **_lineage(legacy, docker))
    inventory = report["copy_inventory"]
    assert inventory["price_ledger"]["missing_keys"] == [["derived-old"]]
    assert inventory["price_ledger"]["added_keys"] == [["derived-new"]]
    assert inventory["prices_without_event_quotes"]["status"] == "preserved"
    assert inventory["historical_price_origins"] == {"status": "unavailable"}
    assert report["summary"]["copy_inventory_status"]["price_ledger"] == "differences"


def test_two_cash_legs_on_same_event_remain_distinct_without_raw_binding(tmp_path):
    legacy, docker = _fixture(tmp_path, price="2.00", amounts=("-1",))
    for db in (legacy, docker):
        with DuckDbStore(db).connect() as con:
            con.execute("""insert into derivative_lines select uuid(),event_id,source,source_ref,event_time,
                        account,asset,-0.1,price_eur,-0.2,price_source,created_at from derivative_lines""")
            con.execute("update derivative_run_summaries set derivative_lines_count=2, realized_pnl_eur=-2.2")
    bound, = compare_bookings(legacy, docker)["derivative_comparisons"]
    assert bound["same"] is True and len(bound["legacy"]) == len(bound["docker"]) == 2
    assert bound["metrics"]["amount_eur"]["legacy_known"] == Decimal("-2.2")
    with DuckDbStore(docker).connect() as con:
        con.execute("update raw_import_batches set file_hash=?", ["b" * 64])
    unbound = compare_bookings(legacy, docker)
    assert unbound["summary"]["derivative_groups_with_deltas"] == 2
    assert all(not row["same"] and not (row["legacy"] and row["docker"]) for row in unbound["derivative_comparisons"])
    assert unbound["annual_derivative_comparisons"][0]["metrics"]["amount_eur"]["delta"] == 0


def test_berlin_year_boundary_keeps_the_complete_run_and_separates_changed_years(tmp_path):
    legacy, docker = _fixture(tmp_path, price="2.00", amounts=("-2", "2"))
    with DuckDbStore(docker).connect() as con:
        for table in ("derivative_lines", "canonical_events"):
            con.execute(f"update {table} set event_time='2024-12-31 22:59:59' where quantity>0")
    for year, delta in ((2024, 4), (2025, -4)):
        report = compare_bookings(legacy, docker, year=year)
        assert report["summary"]["matched_events"] == 2
        assert report["summary"]["derivative_groups_with_deltas"] == 1
        assert report["docker"]["derivative_run"]["line_count"] == 2
        assert report["docker"]["derivative_run"]["reconciliation"] == "exact"
        selected, = report["annual_derivative_comparisons"]
        assert selected["year"] == year and selected["metrics"]["amount_eur"]["delta"] == delta


def test_stale_derivative_lines_are_not_bound_by_count_and_total_alone(tmp_path):
    legacy, docker = _fixture(tmp_path)
    with DuckDbStore(docker).connect() as con:
        for table in ("derivative_run_summaries", "derivative_lines"):
            con.execute(f"update {table} set created_at=created_at + interval 1 day")
    assert compare_bookings(legacy, docker)["summary"]["derivative_groups_with_deltas"] == 0
    with DuckDbStore(docker).connect() as con:
        con.execute("""update derivative_lines set created_at=created_at - interval 1 microsecond
                       where source_ref='fixture-1'""")
    with pytest.raises(BookingComparisonError, match="^derivative_run_unbound$"):
        compare_bookings(legacy, docker, year=2024)


@pytest.mark.parametrize("table", ["derivative_run_summaries", "derivative_lines"])
def test_old_derivative_tables_without_run_time_do_not_imply_a_match(tmp_path, table):
    legacy, docker = _fixture(tmp_path)
    with DuckDbStore(legacy).connect() as con:
        con.execute(f"alter table {table} drop column created_at")
    report = compare_bookings(legacy, docker)
    assert report["summary"]["matched_events"] == 2
    assert report["summary"]["derivative_run_reconciliation"]["legacy"] == "timestamp_unavailable"
    assert report["summary"]["derivative_comparison_available"] is False
    assert report["summary"]["derivative_groups_with_deltas"] is None
    assert report["annual_derivative_comparisons"] == []


def test_exact_storage_of_decimal_context_product_is_not_misclassified(tmp_path):
    legacy, docker = _fixture(tmp_path, price="1", amounts=("123456789012.345678901234567890",))
    report = compare_bookings(legacy, docker)
    assert report["legacy"]["derivative_run"]["reconciliation"] == "exact"
    assert report["summary"]["derivative_groups_with_deltas"] == 0
    with DuckDbStore(docker).connect() as con:
        con.execute("update derivative_lines set value_eur = value_eur + 0.000000000000000001")
    inconsistent = compare_bookings(legacy, docker)
    assert inconsistent["docker"]["derivative_run"]["reconciliation"] == "reconciliation_failed"
