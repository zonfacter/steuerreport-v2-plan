from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import io
import json
import zipfile

from fastapi.testclient import TestClient
import pytest

from steuerreport_v2.api.app import create_app
from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.prices import PricePointCreate
from steuerreport_v2.contracts.tax_filing_snapshots import TaxFilingSnapshotCaptureRequest
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.derivatives import DerivativesManager
from steuerreport_v2.domain.tax import TaxService
from steuerreport_v2.domain.tax_filing_audit import TaxFilingAuditError, TaxFilingAuditService
from steuerreport_v2.domain.tax_years import TaxYearService
from test_tax_filing_audit import _package


YEAR = 2025
QUERY_TIME = datetime(2026, 9, 27, 12, 0, tzinfo=timezone.utc)
DETAILS = {
    "tax-lines.csv": b"Datum_Verkauf,Asset,Menge,Anschaffungskosten_EUR,Veraeusserungserloes_EUR,Gewinn_Verlust_EUR\n",
    "tax-income-guide.csv": b"Jahr,Asset,Event_Typ,Klassifizierung,Menge,Wert_EUR,Steuerliche_Behandlung,Quellen\n",
    "derivative-lines.csv": b"Datum,Quelle,Referenz,Konto,Asset,Menge,Preis_EUR,Ergebnis_EUR,Preisquelle\n",
}
POSITIONS = {
    "tax-lines.csv": "tax_line", "tax-income-guide.csv": "reward_income_position",
    "derivative-lines.csv": "derivative_line",
}
AGGREGATES = {
    "private_disposals": ("tax-lines.csv", "10"), "tax_free_disposals": ("tax-lines.csv", "0"),
    "disposal_proceeds": ("tax-lines.csv", "20"), "acquisition_costs": ("tax-lines.csv", "10"),
    "rewards_mining_staking": ("tax-income-guide.csv", "2"), "derivatives": ("derivative-lines.csv", "5"),
}


def _reference_package(details, *, unbound=None):
    manifest_path = "00_Manifest/year-evidence-manifest.json"
    with zipfile.ZipFile(io.BytesIO(_package(empty_filing=True))) as base:
        members = {name: base.read(name) for name in base.namelist()}
    manifest = json.loads(members[manifest_path])
    for suffix, payload in details.items():
        name = f"02_Steuerliche_CSVs/tax-year-{YEAR}-{suffix}"
        members[name] = payload
        if suffix != unbound:
            manifest["files"].append({
                "path": name, "size_bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest(),
            })
    members[manifest_path] = json.dumps(manifest).encode("utf-8")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)
    return output.getvalue()


def _capture(service, package):
    return service.snapshots.capture_package(
        year=YEAR, package_bytes=package, request=TaxFilingSnapshotCaptureRequest(state="reference"),
        source_kind="synthetic-test",
    ).snapshot


@pytest.fixture
def comparison(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic-detail-coverage.duckdb")
    store.add_canonical_events([
        CanonicalEventCreate(source="binance", source_ref="purchase", account="synthetic-spot", event_type="trade",
                             event_time=datetime(YEAR, 1, 2, 12, tzinfo=timezone.utc),
                             asset="SYNTH", quantity=Decimal("1"), quote_asset="EUR", quote_quantity=Decimal("10")),
        CanonicalEventCreate(source="binance", source_ref="sale", account="synthetic-spot", event_type="trade",
                             event_time=datetime(YEAR, 2, 2, 12, tzinfo=timezone.utc),
                             asset="SYNTH", quantity=Decimal("-1"), quote_asset="EUR", quote_quantity=Decimal("20")),
        CanonicalEventCreate(source="helium", source_ref="reward", account="synthetic-mining", event_type="mining",
                             event_time=datetime(YEAR, 3, 2, 12, tzinfo=timezone.utc),
                             asset="HNT", quantity=Decimal("1"), quote_asset="EUR", quote_quantity=Decimal("2")),
        CanonicalEventCreate(source="bitget", source_ref="settlement", account="synthetic-futures", event_type="derivative",
                             event_time=datetime(YEAR, 4, 2, 12, tzinfo=timezone.utc), asset="EUR", quantity=Decimal("5")),
    ])
    assert len(TaxService(store).rebuild_fifo().tax_lines) == 1
    assert len(DerivativesManager(store).rebuild().lines) == 1
    return store, TaxFilingAuditService(store)


def test_filing_reward_detail_uses_the_saved_lot_value_after_new_price_arrives(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic-reward-price.duckdb")
    event_time = datetime(YEAR, 3, 2, 12, tzinfo=timezone.utc)
    store.add_canonical_events([
        CanonicalEventCreate(
            source="helium", source_ref="reward", account="synthetic-mining",
            event_type="mining", event_time=event_time, asset="HNT", quantity=Decimal("1"),
        ),
        CanonicalEventCreate(
            source="binance", source_ref="exchange-earn", account="synthetic-earn",
            event_type="staking", event_time=event_time, asset="SYNTH", quantity=Decimal("1"),
            quote_asset="EUR", quote_quantity=Decimal("5"),
        ),
    ])
    original_value = Decimal("10.0001")
    fresh_value = Decimal("10.0002")
    store.add_price_point(PricePointCreate(
        asset="HNT", price_eur=original_value, source="synthetic-archive",
        priced_at=event_time.replace(hour=9),
    ))
    TaxService(store).rebuild_fifo()
    service = TaxFilingAuditService(store)
    package = _reference_package({"tax-income-guide.csv": DETAILS["tax-income-guide.csv"]})
    snapshot = _capture(service, package)
    store.add_price_point(PricePointCreate(
        asset="HNT", price_eur=fresh_value, source="synthetic-fresh",
        priced_at=event_time.replace(hour=11),
    ))
    income = TaxYearService(store).income_report(YEAR)
    assert next(item for item in income.assets if item.asset == "HNT").income_eur == fresh_value
    before = store.path.read_bytes()

    report = service.build(YEAR, query_time=QUERY_TIME, materialize=False)

    delta, = report.deltas
    assert (delta.position_kind, delta.asset) == ("reward_income_position", "HNT")
    assert delta.new_value_eur == original_value
    reward = next(row for row in report.reconciliation if row.key == "rewards_mining_staking")
    assert reward.current_value_eur == reward.individual_delta_eur == original_value
    assert reward.status == "reconciled" and reward.residual_eur == 0
    assert store.path.read_bytes() == before
    assert service.snapshots.read_package(snapshot.snapshot_id) == package


@pytest.mark.parametrize("mode", ["aggregate_only", "none", "partial", "authenticated_empty"])
def test_missing_detail_csv_and_authenticated_empty_csv_are_distinct(comparison, mode):
    store, service = comparison
    details = {
        "authenticated_empty": DETAILS,
        "partial": {"tax-income-guide.csv": DETAILS["tax-income-guide.csv"]},
    }.get(mode, {})
    unbound_tax = mode == "partial"
    package = _reference_package(
        details | ({"tax-lines.csv": DETAILS["tax-lines.csv"]} if unbound_tax else {}),
        unbound="tax-lines.csv" if unbound_tax else None,
    )
    baseline = _capture(service, package) if mode != "none" else None
    before = store.path.read_bytes()
    report = service.build(YEAR, query_time=QUERY_TIME, materialize=False)

    assert report.tax_line_count_current == 1
    assert report.tax_line_count_reference == (0 if "tax-lines.csv" in details else None)
    assert report.detail_comparison_status == ("partial" if details else "not_available")
    assert sorted((delta.position_kind, delta.change_kind) for delta in report.deltas) == sorted(
        (POSITIONS[suffix], "added") for suffix in details
    )
    for row in report.reconciliation:
        suffix, amount = AGGREGATES[row.key]
        assert row.current_value_eur == Decimal(amount)
        assert row.aggregate_delta_eur == (Decimal(amount) if baseline else None)
        if suffix in details:
            assert row.status == "reconciled" and row.residual_eur == 0
            assert row.individual_delta_eur == Decimal(amount)
        else:
            assert row.status == "not_available"
            assert row.individual_delta_eur is row.residual_eur is None
    assert not report.reproducibility.sums_identical

    if mode == "partial":
        client = TestClient(create_app(store))
        base = f"/api/v1/tax-years/{YEAR}/filing-audit-report"
        response = client.get(base + ".json", params={"expected_report_id": report.report_id})
        assert response.status_code == 200 and response.headers["x-steuerreport-audit-immutable"] == "true"
        payload = response.json()
        assert [row["position_kind"] for row in payload["deltas"]] == ["reward_income_position"]
        assert next(row for row in payload["reconciliation"] if row["key"] == "private_disposals")["individual_delta_eur"] is None
        markdown = client.get(base + ".md", params={"expected_report_id": report.report_id})
        assert markdown.status_code == 200
        assert "Ermittelte Positionsdeltas" in markdown.text
        assert "Referenzexport tax-lines.csv fehlt" in markdown.text
        assert "| tax_line | Nur im aktuellen Vergleich" not in markdown.text

    assert store.path.read_bytes() == before
    if baseline:
        assert service.snapshots.read_package(baseline.snapshot_id) == package


@pytest.mark.parametrize("contents", [b"", b"wrong,header\n", DETAILS["tax-lines.csv"] + b"nonsense,SYNTH,1,1,2,1\n"])
def test_malformed_hash_bound_tax_csv_is_not_an_empty_register(tmp_path, contents):
    service = TaxFilingAuditService(DuckDbStore(tmp_path / "synthetic-detail-coverage.duckdb"))
    package = _reference_package({"tax-lines.csv": contents})
    snapshot = _capture(service, package)
    with pytest.raises(TaxFilingAuditError, match="Referenzdetails"):
        service.build(YEAR, query_time=QUERY_TIME)
    assert service.snapshots.read_package(snapshot.snapshot_id) == package
    assert not service.archive_root.exists()


def test_current_annual_derivative_export_with_a_row_is_not_read_as_empty(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic-detail-coverage.duckdb")
    store.add_canonical_event(CanonicalEventCreate(
        source="bitget", source_ref="settlement", account="synthetic-futures", event_type="derivative",
        event_time=datetime(YEAR, 4, 2, 12, tzinfo=timezone.utc), asset="EUR", quantity=Decimal("5"),
    ))
    DerivativesManager(store).rebuild()
    csv_response = TestClient(create_app(store)).get("/api/v1/export/derivative-lines.csv")
    assert csv_response.status_code == 200 and b"Ergebnis_EUR" in csv_response.content

    empty_store = DuckDbStore(tmp_path / "synthetic-empty-current.duckdb")
    service = TaxFilingAuditService(empty_store)
    _capture(service, _reference_package({"derivative-lines.csv": csv_response.content}))
    report = service.build(YEAR, query_time=QUERY_TIME, materialize=False)
    delta, = report.deltas
    assert (delta.position_kind, delta.change_kind, delta.old_value_eur) == ("derivative_line", "removed", Decimal("5"))
    assert delta.review_required
    assert report.status == "reconciliation_failed", "The declared zero aggregate conflicts with that archived detail."
    assert report.reproducibility.sums_identical, "Matching aggregates do not resolve a conflicting detail list."


def test_archived_tax_line_without_event_and_lot_ids_keeps_identity_open(comparison):
    _, service = comparison
    absent_identity = DETAILS["tax-lines.csv"] + b"2025-02-02T12:00:00+00:00,SYNTH,1,10,20,10\n"
    _capture(service, _reference_package({"tax-lines.csv": absent_identity}))

    report = service.build(YEAR, query_time=QUERY_TIME, materialize=False)
    assert sorted(row.change_kind for row in report.deltas) == ["added", "removed"]
    assert all(row.review_required and row.cause == "unknown" for row in report.deltas)
    assert any("Ereignis-, Lot- oder Anschaffungs-ID" in item for item in report.open_review_points)
    markdown = service._markdown(report)
    assert "Nur im aktuellen Vergleich (added)" in markdown
    assert "Nur im Referenzvergleich (removed)" in markdown
