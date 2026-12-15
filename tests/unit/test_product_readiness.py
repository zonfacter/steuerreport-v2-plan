from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

from fastapi.testclient import TestClient

from steuerreport_v2.api.app import create_app
from steuerreport_v2.contracts.portfolio import PortfolioLiveBalanceSnapshot
from steuerreport_v2.contracts.prices import PricePointCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.portfolio import PortfolioService
from steuerreport_v2.domain.product_readiness import ProductReadinessService
from steuerreport_v2.importers.csv_raw_importer import CsvRawImporter
from steuerreport_v2.importers.raw_normalizer import RawNormalizer
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder


def _seed_binance_position(store: DuckDbStore) -> None:
    batch = CsvRawImporter(store).import_text(
        source="binance",
        filename="product-readiness.csv",
        content=(
            "time,asset,amount,type,account\n"
            "2026-01-01T00:00:00Z,USDT,10,deposit,Spot\n"
        ),
    )
    RawNormalizer(store).normalize_batch(batch.batch_id)
    BalanceLedgerBuilder(store).rebuild()
    priced_at = datetime(2026, 1, 2, tzinfo=timezone.utc)
    store.add_price_point(
        PricePointCreate(
            asset="USDT",
            price_eur=Decimal("1"),
            priced_at=priced_at,
            source="manual-test",
        )
    )
    PortfolioService(store)._replace_live_balance_snapshots(
        [
            PortfolioLiveBalanceSnapshot(
                snapshot_id="binance:USDT:test",
                connector_id="binance",
                asset="USDT",
                quantity=Decimal("10"),
                source="unit-test",
                fetched_at=priced_at,
            )
        ]
    )


def test_product_readiness_reports_existing_sources_and_setup_blockers(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    _seed_binance_position(store)

    report = ProductReadinessService(store).report()

    assert report.overall_status == "setup_required"
    assert report.can_prepare_tax_report is False
    assert any(check.key == "sources_connected" and check.status == "blocker" for check in report.checks)
    assert any(source.source_id == "binance" for source in report.sources)
    assert report.setup_required_sources >= 1
    assert "keine Connectoren abgefragt" in report.methodology


def test_readiness_rechecks_any_positive_binding_and_never_promotes_a_stale_snapshot(tmp_path, monkeypatch):
    from steuerreport_v2.contracts.tax_methodology import TaxBmfFilingReadinessReport, TaxBmfFilingReadinessSnapshot
    from steuerreport_v2.domain import product_readiness
    from steuerreport_v2.domain.tax_methodology import TaxMethodologyService

    store = DuckDbStore(tmp_path / "readiness.duckdb")
    service = ProductReadinessService(store)
    report = TaxBmfFilingReadinessReport(
        generated_at="2025-01-01T00:00:00Z", ready_years=[2024], ascii_table="", methodology="Synthetic",
    )
    snapshot = TaxBmfFilingReadinessSnapshot(
        generated_at=report.generated_at, artifact_path="synthetic", snapshot_exists=True,
        status="available", binding_status="stale", report=report, note="Synthetic",
    )
    monkeypatch.setattr(TaxMethodologyService, "bmf_filing_readiness_snapshot", lambda self: snapshot)
    calls = []

    def recheck(actual_store, candidate):
        assert actual_store is store and candidate == report
        calls.append(candidate)
        return "stale"

    monkeypatch.setattr(product_readiness, "snapshot_binding_status", recheck)
    for status, expected in (("stale", 0), ("unbound", 0), ("current", 1), (None, 2)):
        snapshot.binding_status = status
        result = service.report()
        assert len(calls) == expected
        assert result.snapshot_binding_status == ("unbound" if status == "unbound" else "stale")
        assert not result.can_file_without_review
        assert next(c for c in result.checks if c.key == "tax_years").status == "warning"


def test_product_readiness_api_route_returns_report(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    app = create_app(store)
    client = TestClient(app)

    response = client.get("/api/v1/product/readiness")

    assert response.status_code == 200
    payload = response.json()["data"]
    assert payload["overall_status"] in {"ready", "review", "blocked", "setup_required"}
    assert "checks" in payload
    assert "sources" in payload


def test_product_readiness_treats_conservative_ready_years_as_info(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    service = ProductReadinessService(store)

    check = service._tax_years_check(
        "available",
        SimpleNamespace(
            blocked_years=[],
            review_years=[],
            conservative_appendix_years=[2021, 2022, 2023, 2024, 2025],
            ready_years=[],
        ),
    )

    assert check.status == "info"
    assert check.count == 0
    assert "konservativ abgabefaehig" in check.detail


def test_open_calendar_year_alone_does_not_block_completed_years(tmp_path):
    service = ProductReadinessService(DuckDbStore(tmp_path / "steuerreport_v2.duckdb"))
    year = SimpleNamespace(year=2026, filing_status="blocked", blocking_gap_codes=["filing_year_open"])
    report = SimpleNamespace(
        blocked_years=[2026], review_years=[], conservative_appendix_years=[], ready_years=[2025], years=[year],
    )
    assert service._tax_years_check("current", report).status == "ok"
    year.blocking_gap_codes.append("wallet_fifo_unmatched")
    assert service._tax_years_check("current", report).status == "blocker"
