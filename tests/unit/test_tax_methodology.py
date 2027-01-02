from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from threading import Event, Thread
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from steuerreport_v2.api.app import create_app
from steuerreport_v2.contracts.admin import AdminSettingWrite
from steuerreport_v2.contracts.tax_methodology import (
    TaxBmfClosureBacklogReport,
    TaxBmfFilingReadinessReport,
)
from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
from steuerreport_v2.contracts.prices import PricePointCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.tax import TaxService
from steuerreport_v2.domain.filing_binding import BINDING_VERSION, current_filing_binding, snapshot_binding_status
from steuerreport_v2.domain.tax_methodology import TaxMethodologyService
from steuerreport_v2.domain.tax_time import reporting_tax_year
from steuerreport_v2.domain.tax_wallet_fifo import WalletFifoPreviewService
from steuerreport_v2.domain.tax_years import TaxYearService
from steuerreport_v2.importers.csv_raw_importer import CsvRawImporter
from steuerreport_v2.importers.raw_normalizer import RawNormalizer


def _import_trade_csv(store: DuckDbStore, content: str) -> None:
    batch = CsvRawImporter(store).import_text(
        source="binance",
        filename="trades.csv",
        content=content,
    )
    RawNormalizer(store).normalize_batch(batch.batch_id)
    TaxService(store).rebuild_fifo()


def test_tax_methodology_report_marks_clean_year_as_bmf_ready_with_evidence_overlay(
    tmp_path,
):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    _import_trade_csv(
        store,
        (
            "time,asset,amount,type,quote_asset,quote_quantity\n"
            "2024-01-01T00:00:00Z,BTC,1,buy,EUR,10000\n"
            "2024-06-01T00:00:00Z,BTC,-0.5,sell,EUR,8000\n"
        ),
    )

    report = TaxMethodologyService(store).report(2024)

    assert report.status == "ok"
    assert report.bmf_ready is True
    assert (
        report.policy.fifo_scope == "global_asset_with_wallet_fifo_evidence_overlay_v1"
    )
    assert report.tax_lines_count == 1
    assert report.traceability_score == Decimal("100")
    assert [gap.code for gap in report.gaps] == [
        "wallet_fifo_evidence_overlay_ok",
        "asset_fifo_quote_attribution_documented",
    ]
    assert all(gap.blocks_bmf_ready is False for gap in report.gaps)
    assert any(
        metric.key == "asset_fifo_correction_candidates" for metric in report.metrics
    )
    assert any(
        metric.key == "gain_evidence_event_level_reconciliation"
        and metric.status == "ok"
        for metric in report.metrics
    )


def test_tax_methodology_report_blocks_unmatched_disposals(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    _import_trade_csv(
        store,
        (
            "time,asset,amount,type,quote_asset,quote_quantity\n"
            "2024-06-01T00:00:00Z,HNT,-2,sell,EUR,10\n"
        ),
    )

    report = TaxMethodologyService(store).report(2024)

    assert report.status == "blocked"
    assert report.bmf_ready is False
    assert any(gap.code == "unmatched_disposals" for gap in report.gaps)
    assert any(gap.code == "wallet_fifo_preview_unmatched" for gap in report.gaps)
    assert any(gap.blocks_bmf_ready for gap in report.gaps)


def test_tax_methodology_separates_provider_basis_gap_from_unknown_origin(tmp_path):
    service = TaxMethodologyService(DuckDbStore(tmp_path / "steuerreport_v2.duckdb"))

    gaps = service._gaps(
        year=2024,
        tax_lines_count=1,
        income_events_count=0,
        derivative_lines_count=0,
        unmatched_disposals=0,
        missing_price_groups=0,
        review_issues_count=0,
        external_review_count=0,
        external_unmatched_count=0,
        traceability={
            "activity_count": 1,
            "tax_lines_without_event_count": 0,
            "lots_without_event_count": 0,
            "tax_lines_with_event_trace": 1,
        },
        wallet_fifo_unmatched_count=10,
        wallet_fifo_exchange_sequencing_count=0,
        wallet_fifo_delta_eur=Decimal("0"),
        wallet_fifo_unresolved_provenance_count=0,
        wallet_fifo_documented_non_live_count=0,
        wallet_fifo_documented_fiat_purchase_count=0,
        wallet_fifo_documented_legacy_cex_deposit_count=0,
        wallet_fifo_documented_legacy_cex_deposit_mirror_count=0,
        wallet_fifo_documented_fairspot_staking_return_count=0,
        wallet_fifo_documented_legacy_counterparty_mirror_count=0,
        wallet_fifo_documented_exchange_deposit_history_count=0,
        wallet_fifo_documented_legacy_hnt_external_payment_count=0,
        wallet_fifo_documented_token_redenomination_count=0,
        wallet_fifo_documented_manual_cex_deposit_count=0,
        wallet_fifo_documented_external_or_unknown_count=0,
        wallet_fifo_documented_unverified_cex_count=0,
        wallet_fifo_documented_service_swap_count=0,
        asset_fifo_possible_recalculation_count=0,
        asset_fifo_attribution_review_count=0,
        wallet_fifo_provider_basis_gap_count=10,
        wallet_fifo_unexplained_unmatched_count=0,
    )

    provider_gap = next(
        gap for gap in gaps if gap.code == "wallet_fifo_provider_basis_pending"
    )
    assert provider_gap.count == 10
    assert provider_gap.blocks_bmf_ready is True
    assert not any(gap.code == "wallet_fifo_preview_unmatched" for gap in gaps)
    assert not any(gap.code == "wallet_fifo_evidence_overlay_ok" for gap in gaps)


def test_tax_methodology_documents_small_exchange_sequencing_gap_without_blocker(
    tmp_path,
):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    store.add_canonical_events(
        [
            CanonicalEventCreate(
                source="binance",
                event_time=datetime(2022, 1, 1, tzinfo=timezone.utc),
                event_type="trade",
                asset="HNT",
                quantity=Decimal("1"),
                quote_asset="EUR",
                quote_quantity=Decimal("20"),
                account="Spot",
            ),
            CanonicalEventCreate(
                source="pionex",
                event_time=datetime(2022, 9, 9, 4, 16, tzinfo=timezone.utc),
                event_type="trade",
                asset="HNT",
                quantity=Decimal("1"),
                quote_asset="EUR",
                quote_quantity=Decimal("5"),
                account="pionex",
            ),
            CanonicalEventCreate(
                source="pionex",
                event_time=datetime(2022, 9, 9, 4, 17, tzinfo=timezone.utc),
                event_type="trade",
                asset="HNT",
                quantity=Decimal("-1.03"),
                quote_asset="EUR",
                quote_quantity=Decimal("6"),
                account="pionex",
            ),
            CanonicalEventCreate(
                source="pionex",
                event_time=datetime(2022, 9, 9, 4, 18, tzinfo=timezone.utc),
                event_type="trade",
                asset="HNT",
                quantity=Decimal("0.1"),
                quote_asset="EUR",
                quote_quantity=Decimal("0.5"),
                account="pionex",
            ),
        ]
    )
    TaxService(store).rebuild_fifo()

    report = TaxMethodologyService(store).report(2022)

    assert report.status == "review"
    assert not any(gap.code == "wallet_fifo_preview_unmatched" for gap in report.gaps)
    sequencing_gap = next(
        gap
        for gap in report.gaps
        if gap.code == "wallet_fifo_exchange_sequencing_documented"
    )
    assert sequencing_gap.count == 1
    assert sequencing_gap.blocks_bmf_ready is False


def test_tax_methodology_bmf_action_plan_lists_blockers(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    _import_trade_csv(
        store,
        (
            "time,asset,amount,type,quote_asset,quote_quantity\n"
            "2024-06-01T00:00:00Z,HNT,-2,sell,EUR,10\n"
        ),
    )

    plan = TaxMethodologyService(store).bmf_action_plan()

    assert 2024 in plan.blocked_years
    assert plan.blocking_items_count >= 1
    assert any(item.code == "wallet_fifo_preview_unmatched" for item in plan.items)
    assert any(item.category == "wallet_fifo" for item in plan.items)


def test_bmf_filing_readiness_surfaces_conservative_appendix_without_ready_flag(
    tmp_path,
):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    service = TaxMethodologyService(store)
    service._available_years = lambda: [2024]
    service.report = lambda year, **kwargs: SimpleNamespace(
        year=year,
        status="blocked",
        bmf_ready=False,
        gaps=[
            SimpleNamespace(
                code="wallet_fifo_unresolved_inbound_provenance",
                severity="blocker",
                blocks_bmf_ready=True,
            )
        ],
    )
    service.tax_years.payment_overview = lambda years: SimpleNamespace(
        rows=[
            SimpleNamespace(
                year=2024,
                private_disposals_gain_loss_eur=Decimal("18490.205"),
                rewards_mining_staking_income_eur=Decimal("1097.06"),
                derivative_pnl_eur=Decimal("-71.90"),
            )
        ]
    )
    service.tax_years.bmf_closure_appendix = lambda year: SimpleNamespace(
        status="review",
        items_count=3,
        manual_evidence_required_count=2,
        can_file_with_conservative_appendix=True,
    )

    report = service.bmf_filing_readiness()
    row = report.years[0]

    assert report.conservative_appendix_years == [2024]
    assert row.filing_status == "conservative_appendix"
    assert row.bmf_ready is False
    assert row.can_file_with_conservative_appendix is True
    assert row.blocking_gap_codes == ["wallet_fifo_unresolved_inbound_provenance"]
    assert "2024 | Konservativ belegbar | 18490.20 EUR" in report.ascii_table


def test_bmf_filing_readiness_treats_documented_review_only_year_as_conservative(
    tmp_path,
):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    service = TaxMethodologyService(store)
    service._available_years = lambda: [2025]
    service.report = lambda year, **kwargs: SimpleNamespace(
        year=year,
        status="review",
        bmf_ready=False,
        gaps=[
            SimpleNamespace(
                code="wallet_fifo_delta_present",
                severity="warning",
                blocks_bmf_ready=False,
            ),
            SimpleNamespace(
                code="wallet_fifo_evidence_overlay_ok",
                severity="info",
                blocks_bmf_ready=False,
            ),
        ],
    )
    service.tax_years.payment_overview = lambda years: SimpleNamespace(
        rows=[
            SimpleNamespace(
                year=2025,
                private_disposals_gain_loss_eur=Decimal("-923.63"),
                rewards_mining_staking_income_eur=Decimal("45.43"),
                derivative_pnl_eur=Decimal("0"),
            )
        ]
    )
    service.tax_years.bmf_closure_appendix = lambda year: SimpleNamespace(
        status="ready",
        items_count=0,
        manual_evidence_required_count=0,
        can_file_with_conservative_appendix=False,
    )

    report = service.bmf_filing_readiness()
    row = report.years[0]

    assert report.conservative_appendix_years == [2025]
    assert report.review_years == []
    assert row.filing_status == "conservative_appendix"
    assert row.can_file_with_conservative_appendix is False
    assert "Nicht-blockierende Review-Hinweise" in row.next_action


def test_bmf_filing_readiness_snapshot_roundtrip(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    service = TaxMethodologyService(store)
    binding, run_id = current_filing_binding(store)
    service.bmf_filing_readiness = lambda **_kw: TaxBmfFilingReadinessReport(
        generated_at="2026-06-21T00:00:00+00:00",
        input_binding_sha256=binding,
        binding_version="filing_state_binding_v1",
        latest_tax_run_id=run_id,
        years=[],
        available_years=[2021, 2022, 2023, 2024, 2025],
        ready_years=[],
        conservative_appendix_years=[2024],
        review_years=[2025],
        blocked_years=[2021, 2022, 2023],
        empty_years=[],
        ascii_table="Jahr | Status",
        methodology="unit",
    )

    latest = service.write_bmf_filing_readiness_snapshot(output_dir=tmp_path / "bmf")
    snapshot = service.bmf_filing_readiness_snapshot(artifact_path=latest)

    assert latest.name == "latest_bmf_filing_readiness_2021_2025.json"
    assert snapshot.status == "available"
    assert snapshot.snapshot_exists is True
    assert snapshot.report is not None
    assert snapshot.years_count == 0
    assert snapshot.available_years == [2021, 2022, 2023, 2024, 2025]
    assert snapshot.blocked_years == [2021, 2022, 2023]
    assert snapshot.binding_status == "current"


def test_bmf_filing_readiness_snapshot_defaults_to_database_state_volume(tmp_path):
    state_root = tmp_path / "private-state"
    store = DuckDbStore(state_root / "data" / "steuerreport_v2.duckdb")
    service = TaxMethodologyService(store)
    binding, run_id = current_filing_binding(store)
    service.bmf_filing_readiness = lambda **_kw: TaxBmfFilingReadinessReport(
        generated_at="2026-10-29T00:00:00+00:00",
        input_binding_sha256=binding,
        binding_version="filing_state_binding_v1",
        latest_tax_run_id=run_id,
        years=[],
        available_years=[],
        ready_years=[],
        conservative_appendix_years=[],
        review_years=[],
        blocked_years=[],
        empty_years=[],
        ascii_table="Jahr | Status",
        methodology="synthetic state-volume path test",
    )

    latest = service.write_bmf_filing_readiness_snapshot(scope="years_2021_2025")

    assert latest == state_root / "var/bmf_filing_readiness/latest_bmf_filing_readiness_2021_2025.json"
    assert latest.is_file()
    archived = list(latest.parent.glob("*Z_*_bmf_filing_readiness_2021_2025.json"))
    assert len(archived) == 1


def test_bmf_finalization_matrix_combines_filing_correction_rewards_and_fx(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    service = TaxMethodologyService(store)
    service.bmf_filing_readiness_snapshot = lambda: SimpleNamespace(
        status="missing",
        report=None,
    )
    service.bmf_filing_readiness = lambda year=None: SimpleNamespace(
        years=[
            SimpleNamespace(
                year=2024,
                filing_status="conservative_appendix",
                status_label="Konservativ belegbar",
                methodology_status="review",
                bmf_ready=False,
                can_file_with_conservative_appendix=True,
                appendix_status="ready",
                appendix_items_count=2,
                appendix_manual_evidence_required_count=0,
                taxable_private_disposals_eur=Decimal("18490.21"),
                rewards_mining_staking_income_eur=Decimal("1097.06"),
                derivative_pnl_eur=Decimal("-71.90"),
                blocking_gap_codes=[],
                review_gap_codes=["wallet_fifo_delta_present"],
                next_action="Appendix beilegen.",
                methodology_endpoint="/api/v1/tax-years/2024/methodology",
                filing_summary_endpoint="/api/v1/tax-years/2024/filing-summary",
                bmf_closure_appendix_endpoint="/api/v1/tax-years/2024/bmf-closure-appendix",
                evidence_package_endpoint="/api/v1/export/tax-years/2024/evidence-package.zip",
                display_line="2024 | Konservativ belegbar",
            ),
            SimpleNamespace(
                year=2025,
                filing_status="blocked",
                status_label="Blockiert",
                methodology_status="blocked",
                bmf_ready=False,
                can_file_with_conservative_appendix=False,
                appendix_status="blocked",
                appendix_items_count=1,
                appendix_manual_evidence_required_count=1,
                taxable_private_disposals_eur=Decimal("-923.63"),
                rewards_mining_staking_income_eur=Decimal("45.43"),
                derivative_pnl_eur=Decimal("0"),
                blocking_gap_codes=["missing_price_groups"],
                review_gap_codes=[],
                next_action="Blocker schliessen.",
                methodology_endpoint="/api/v1/tax-years/2025/methodology",
                filing_summary_endpoint="/api/v1/tax-years/2025/filing-summary",
                bmf_closure_appendix_endpoint="/api/v1/tax-years/2025/bmf-closure-appendix",
                evidence_package_endpoint="/api/v1/export/tax-years/2025/evidence-package.zip",
                display_line="2025 | Blockiert",
            ),
        ]
    )
    service.tax_years.filing_matrix = lambda years=None: SimpleNamespace(
        rows=[
            SimpleNamespace(
                year=2024,
                action_status="conservative_ready",
                next_action="Konservativ belegbar.",
                tax_free_private_disposals_eur=Decimal("100.00"),
            ),
            SimpleNamespace(
                year=2025,
                action_status="blocked",
                next_action="Blocker klaeren.",
                tax_free_private_disposals_eur=Decimal("0"),
            ),
        ]
    )
    service.tax_years.correction_map = lambda years=None: SimpleNamespace(
        years=[
            SimpleNamespace(
                year=2024,
                amendment_review_recommended=True,
                amendment_reason="Vorjahr pruefen.",
            ),
            SimpleNamespace(
                year=2025,
                amendment_review_recommended=True,
                amendment_reason="Blocker pruefen.",
            ),
        ]
    )
    service.reward_bmf_recheck = lambda: SimpleNamespace(
        years=[
            SimpleNamespace(year=2024, consistency_status="ok", flags=[]),
            SimpleNamespace(
                year=2025, consistency_status="review", flags=["missing_income_value"]
            ),
        ]
    )
    from steuerreport_v2.domain.valuation import PriceQualityService

    original_anchor = PriceQualityService.stablecoin_fx_anchor_preview_latest
    PriceQualityService.stablecoin_fx_anchor_preview_latest = lambda self: (
        SimpleNamespace(
            groups=[
                SimpleNamespace(year=2025, status="ready_for_review"),
            ]
        )
    )
    try:
        matrix = service.bmf_finalization_matrix(
            years=[2024, 2025], include_reward_recheck=True
        )
    finally:
        PriceQualityService.stablecoin_fx_anchor_preview_latest = original_anchor

    assert matrix.conservative_ready_years == [2024]
    assert matrix.blocked_years == [2025]
    assert matrix.total_taxable_private_disposals_eur == Decimal("17566.58")
    year_2024 = matrix.years[0]
    year_2025 = matrix.years[1]
    assert year_2024.can_submit_conservative is True
    assert year_2024.correction_review_recommended is True
    assert any(
        item.key == "transfers_provenance" and item.status == "review"
        for item in year_2024.requirements
    )
    assert any(
        item.key == "prices_fx" and item.status == "blocked"
        for item in year_2025.requirements
    )
    assert any(
        item.key == "income_rewards_mining" and item.status == "review"
        for item in year_2025.requirements
    )
    assert "Jahr | Status" in matrix.ascii_table


def test_bmf_finalization_matrix_endpoint(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    # Route smoke test uses the real app/service path on an empty DB.
    response = TestClient(create_app(store)).get(
        "/api/v1/tax-methodology/bmf-finalization-matrix"
    )

    assert response.status_code == 200
    assert response.json()["data"]["available_years"] == list(
        range(2021, reporting_tax_year(datetime.now(timezone.utc)) + 1)
    )


def test_bmf_submission_guide_combines_finalization_and_closure(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    service = TaxMethodologyService(store)
    service.bmf_finalization_matrix = lambda years=None: SimpleNamespace(
        years=[
            SimpleNamespace(
                year=2024,
                finalization_status="conservative_ready",
                status_label="Konservativ einreichbar",
                can_submit=False,
                can_submit_conservative=True,
                correction_review_recommended=True,
                taxable_private_disposals_eur=Decimal("18490.21"),
                rewards_mining_staking_income_eur=Decimal("1091.64"),
                derivative_pnl_eur=Decimal("-71.90"),
                tax_free_private_disposals_eur=Decimal("200.00"),
                blocking_count=0,
                review_count=4,
                next_action="Belegpaket beilegen.",
                filing_summary_endpoint="/api/v1/tax-years/2024/filing-summary",
                correction_map_endpoint="/api/v1/tax-years/2024/correction-map",
                evidence_package_endpoint="/api/v1/export/tax-years/2024/evidence-package.zip",
                requirements=[
                    SimpleNamespace(key="fifo_traceability", status="review"),
                    SimpleNamespace(key="transfers_provenance", status="review"),
                    SimpleNamespace(key="prices_fx", status="ok"),
                    SimpleNamespace(key="evidence_package", status="review"),
                ],
            )
        ]
    )
    service.tax_years.filing_closure_overview = lambda years=None: SimpleNamespace(
        rows=[
            SimpleNamespace(
                year=2024,
                declaration_bucket="Anlage SO + Rewards/Mining",
                where_to_enter="Anlage SO und Reward-Einnahmen",
                private_disposals_gain_loss_eur=Decimal("18490.21"),
                rewards_mining_staking_income_eur=Decimal("1091.64"),
                derivative_pnl_eur=Decimal("-71.90"),
                tax_free_private_disposals_eur=Decimal("200.00"),
                eintragen_count=3,
                beilegen_count=2,
                pruefen_count=1,
                archivieren_count=4,
                amendment_review_recommended=True,
                amendment_reason=(
                    "V2 enthaelt eintragungsrelevante Jahreswerte. Wenn die urspruengliche Erklaerung davon "
                    "abweicht oder diese Werte fehlten, Korrektur/Nachreichung pruefen."
                ),
                next_action="Mit Appendix einreichen.",
                filing_summary_endpoint="/api/v1/tax-years/2024/filing-summary",
                filing_checklist_csv_endpoint="/api/v1/export/tax-years/2024/filing-checklist.csv",
                correction_map_endpoint="/api/v1/tax-years/2024/correction-map",
                correction_map_csv_endpoint="/api/v1/export/tax-years/2024/correction-map.csv",
                evidence_package_endpoint="/api/v1/export/tax-years/2024/evidence-package.zip",
            )
        ]
    )

    guide = service.bmf_submission_guide(years=[2024])

    assert guide.conservative_ready_years == [2024]
    assert guide.amendment_review_years == [2024]
    assert guide.total_taxable_private_disposals_eur == Decimal("18490.21")
    row = guide.years[0]
    assert row.can_submit_conservative is True
    assert row.enter_count == 3
    assert row.attach_count == 2
    assert row.review_requirements_count == 4
    assert row.technical_review_requirements_count == 2
    assert row.declaration_compare_required is True
    assert row.amendment_reason == (
        "V2 enthaelt eintragungsrelevante Jahreswerte. Wenn die urspruengliche Erklaerung davon "
        "abweicht oder diese Werte fehlten, Korrektur/Nachreichung pruefen."
    )
    assert "Anlage SO + Rewards/Mining" in row.filing_sentence
    assert "Belegpaket" in row.attachment_sentence
    assert "2 fachliche" in row.review_sentence
    assert "2024 | Konservativ einreichbar" in guide.ascii_table


def test_bmf_submission_guide_endpoint(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    response = TestClient(create_app(store)).get(
        "/api/v1/tax-methodology/bmf-submission-guide"
    )

    assert response.status_code == 200
    payload = response.json()["data"]
    assert payload["available_years"] == list(
        range(2021, reporting_tax_year(datetime.now(timezone.utc)) + 1)
    )
    assert "ascii_table" in payload


def test_bmf_prior_filing_comparison_marks_missing_declared_values(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    service = TaxMethodologyService(store)
    service.bmf_submission_guide = lambda years=None: SimpleNamespace(
        years=[
            SimpleNamespace(
                year=2021,
                status="conservative_ready",
                taxable_private_disposals_eur=Decimal("-7341.45"),
                rewards_mining_staking_income_eur=Decimal("6630.73"),
                derivative_pnl_eur=Decimal("0"),
                tax_free_private_disposals_eur=Decimal("0"),
                filing_summary_endpoint="/summary",
                correction_map_endpoint="/correction",
                evidence_package_endpoint="/evidence.zip",
            )
        ]
    )

    comparison = service.bmf_prior_filing_comparison(years=[2021])

    assert comparison.setting_exists is False
    assert comparison.missing_declared_years == [2021]
    assert comparison.years[0].status == "missing_declared_values"
    assert comparison.years[0].amendment_review_recommended is True


def test_bmf_prior_filing_comparison_calculates_delta_from_admin_setting(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    store.upsert_admin_setting(
        AdminSettingWrite(
            key="tax.prior_filing.declared_amounts",
            value_json=(
                '{"years":{"2021":{'
                '"taxable_private_disposals_eur":"0.00",'
                '"rewards_mining_staking_income_eur":"11000.00",'
                '"derivative_pnl_eur":"0.00",'
                '"tax_free_private_disposals_eur":"0.00"'
                "}}}"
            ),
        )
    )
    service = TaxMethodologyService(store)
    service.bmf_submission_guide = lambda years=None: SimpleNamespace(
        years=[
            SimpleNamespace(
                year=2021,
                status="conservative_ready",
                taxable_private_disposals_eur=Decimal("-7341.45"),
                rewards_mining_staking_income_eur=Decimal("6630.73"),
                derivative_pnl_eur=Decimal("0"),
                tax_free_private_disposals_eur=Decimal("0"),
                filing_summary_endpoint="/summary",
                correction_map_endpoint="/correction",
                evidence_package_endpoint="/evidence.zip",
            )
        ]
    )

    comparison = service.bmf_prior_filing_comparison(years=[2021])

    row = comparison.years[0]
    assert comparison.setting_exists is True
    assert comparison.delta_review_years == [2021]
    assert row.declared_values_configured is True
    assert row.delta_taxable_private_disposals_eur == Decimal("-7341.45")
    assert row.delta_rewards_mining_staking_income_eur == Decimal("-4369.27")
    assert row.absolute_delta_eur == Decimal("11710.72")
    assert "2021 | Abweichung pruefen" in comparison.ascii_table


def test_bmf_prior_filing_comparison_keeps_probably_wrong_values_untrusted(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    store.upsert_admin_setting(
        AdminSettingWrite(
            key="tax.prior_filing.declared_amounts",
            value_json=(
                '{"years":{"2021":{'
                '"declared_values_status":"probably_wrong",'
                '"note":"damals vermutlich falsch eingetragen",'
                '"taxable_private_disposals_eur":"0.00",'
                '"rewards_mining_staking_income_eur":"11000.00",'
                '"derivative_pnl_eur":"0.00",'
                '"tax_free_private_disposals_eur":"0.00"'
                "}}}"
            ),
        )
    )
    service = TaxMethodologyService(store)
    service.bmf_submission_guide = lambda years=None: SimpleNamespace(
        years=[
            SimpleNamespace(
                year=2021,
                status="conservative_ready",
                taxable_private_disposals_eur=Decimal("-7341.45"),
                rewards_mining_staking_income_eur=Decimal("6630.73"),
                derivative_pnl_eur=Decimal("0"),
                tax_free_private_disposals_eur=Decimal("0"),
                filing_summary_endpoint="/summary",
                correction_map_endpoint="/correction",
                evidence_package_endpoint="/evidence.zip",
            )
        ]
    )

    comparison = service.bmf_prior_filing_comparison(years=[2021])

    row = comparison.years[0]
    assert comparison.untrusted_declared_years == [2021]
    assert comparison.delta_review_years == []
    assert row.status == "declared_values_untrusted"
    assert row.declared_values_status == "probably_wrong"
    assert row.declared_values_note == "damals vermutlich falsch eingetragen"
    assert row.delta_rewards_mining_staking_income_eur is None
    assert row.amendment_review_recommended is True


def test_bmf_prior_filing_comparison_endpoint(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    response = TestClient(create_app(store)).get(
        "/api/v1/tax-methodology/bmf-prior-filing-comparison"
    )

    assert response.status_code == 200
    payload = response.json()["data"]
    assert payload["setting_key"] == "tax.prior_filing.declared_amounts"
    assert payload["available_years"] == list(
        range(2021, reporting_tax_year(datetime.now(timezone.utc)) + 1)
    )


def test_bmf_prior_filing_declared_amounts_write_roundtrip(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    service = TaxMethodologyService(store)
    service.bmf_submission_guide = lambda years=None: SimpleNamespace(
        years=[
            SimpleNamespace(
                year=2021,
                status="conservative_ready",
                taxable_private_disposals_eur=Decimal("-7341.45"),
                rewards_mining_staking_income_eur=Decimal("6630.73"),
                derivative_pnl_eur=Decimal("0"),
                tax_free_private_disposals_eur=Decimal("0"),
                filing_summary_endpoint="/summary",
                correction_map_endpoint="/correction",
                evidence_package_endpoint="/evidence.zip",
            )
        ]
    )

    result = service.write_bmf_prior_filing_declared_amounts(
        SimpleNamespace(
            years=[
                SimpleNamespace(
                    year=2021,
                    declared_values_status="declared_values",
                    note=None,
                    taxable_private_disposals_eur=Decimal("0"),
                    rewards_mining_staking_income_eur=Decimal("11000"),
                    derivative_pnl_eur=Decimal("0"),
                    tax_free_private_disposals_eur=Decimal("0"),
                )
            ]
        )
    )
    declared = service.bmf_prior_filing_declared_amounts()

    assert result.written_years == [2021]
    assert result.comparison.delta_review_years == [2021]
    assert declared.years[0].year == 2021
    assert declared.years[0].rewards_mining_staking_income_eur == Decimal("11000")
    stored = {
        setting.key: setting.value_json for setting in store.list_admin_settings()
    }
    assert "tax.prior_filing.declared_amounts" in stored


def test_bmf_prior_filing_declared_amounts_endpoint_writes_setting(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    client = TestClient(create_app(store))

    response = client.put(
        "/api/v1/tax-methodology/bmf-prior-filing-declared-amounts",
        json={
            "years": [
                {
                    "year": 2021,
                    "taxable_private_disposals_eur": "0.00",
                    "rewards_mining_staking_income_eur": "11000.00",
                    "derivative_pnl_eur": "0.00",
                    "tax_free_private_disposals_eur": "0.00",
                }
            ]
        },
    )
    get_response = client.get(
        "/api/v1/tax-methodology/bmf-prior-filing-declared-amounts"
    )

    assert response.status_code == 200
    assert response.json()["data"]["written_years"] == [2021]
    assert get_response.status_code == 200
    assert get_response.json()["data"]["years"][0]["year"] == 2021


def test_bmf_amendment_worklist_prioritizes_untrusted_prior_filings(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    service = TaxMethodologyService(store)
    service.bmf_submission_guide = lambda years=None: SimpleNamespace(
        years=[
            SimpleNamespace(
                year=2021,
                taxable_private_disposals_eur=Decimal("-7341.45"),
                rewards_mining_staking_income_eur=Decimal("6630.73"),
                derivative_pnl_eur=Decimal("0"),
                tax_free_private_disposals_eur=Decimal("0"),
                technical_review_requirements_count=3,
                correction_review_recommended=True,
                amendment_reason="V2 enthaelt eintragungsrelevante Jahreswerte.",
                blocking_count=0,
                filing_summary_endpoint="/summary",
                correction_map_endpoint="/correction",
                correction_map_csv_endpoint="/correction.csv",
                evidence_package_endpoint="/evidence.zip",
            )
        ]
    )
    service.bmf_prior_filing_comparison = lambda years=None: SimpleNamespace(
        years=[
            SimpleNamespace(
                year=2021,
                declared_values_status="probably_wrong",
                status="declared_values_untrusted",
                amendment_review_recommended=True,
                v2_taxable_private_disposals_eur=Decimal("-7341.45"),
                v2_rewards_mining_staking_income_eur=Decimal("6630.73"),
                v2_derivative_pnl_eur=Decimal("0"),
                v2_tax_free_private_disposals_eur=Decimal("0"),
            )
        ]
    )

    worklist = service.bmf_amendment_worklist(years=[2021])

    row = worklist.years[0]
    assert worklist.correction_review_years == [2021]
    assert row.status == "prepare_correction_review"
    assert row.priority == 1
    assert row.prior_filing_status == "probably_wrong"
    assert row.v2_rewards_mining_staking_income_eur == Decimal("6630.73")
    assert "vermutlich falsch" in row.correction_reason
    assert "Original-Steuererklaerung" in row.next_action


def test_bmf_amendment_worklist_endpoint(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    response = TestClient(create_app(store)).get(
        "/api/v1/tax-methodology/bmf-amendment-worklist"
    )

    assert response.status_code == 200
    payload = response.json()["data"]
    assert payload["available_years"] == list(
        range(2021, reporting_tax_year(datetime.now(timezone.utc)) + 1)
    )
    assert "years" in payload


def test_bmf_amendment_worklist_csv_endpoint(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    client = TestClient(create_app(store))

    response = client.get("/api/v1/export/tax-methodology/bmf-amendment-worklist.csv")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "Year,Status,Prior_Filing_Status" in response.text
    assert "V2_Taxable_Private_Disposals_EUR" in response.text


def test_bmf_closure_backlog_prioritizes_technical_and_fifo_blockers(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    service = TaxMethodologyService(store)
    service._available_years = lambda: [2023]
    service.report = lambda year, **kwargs: SimpleNamespace(
        year=year,
        status="blocked",
        bmf_ready=False,
        gaps=[
            SimpleNamespace(
                code="wallet_fifo_unresolved_inbound_provenance",
                severity="blocker",
                count=8,
                blocks_bmf_ready=True,
                action="Herkunft klaeren.",
                evidence_ref="/origin",
            ),
            SimpleNamespace(
                code="asset_fifo_possible_recalculation",
                severity="blocker",
                count=1,
                blocks_bmf_ready=True,
                action="Asset-FIFO Review.",
                evidence_ref="/asset-fifo",
            ),
            SimpleNamespace(
                code="wallet_fifo_delta_present",
                severity="warning",
                count=1,
                blocks_bmf_ready=False,
                action="Delta dokumentieren.",
                evidence_ref="/delta",
            ),
        ],
    )
    service.tax_years.bmf_closure_appendix = lambda year: SimpleNamespace(
        items=[
            SimpleNamespace(
                closure_status="solana_batch_incomplete",
                manual_evidence_required=True,
                asset="SOL",
                source="solana_rpc",
                pool_id="solana:wallet",
                events_count=4,
                quantity_total=Decimal("55.29"),
                carried_cost_basis_eur_total=Decimal("1000"),
                recommended_action="Solana Batch erneuern.",
                evidence_refs=["/batch"],
            ),
            SimpleNamespace(
                closure_status="documented_non_live_opening_balance",
                manual_evidence_required=False,
                asset="USDT",
                source="opening-balance",
                pool_id="opening:wallet",
                events_count=1,
                quantity_total=Decimal("3"),
                carried_cost_basis_eur_total=Decimal("3"),
                recommended_action="Archivieren.",
                evidence_refs=["/opening"],
            ),
        ]
    )

    report = service.bmf_closure_backlog()
    year = report.years[0]

    assert report.next_year_to_close == 2023
    assert year.blocker_items_count == 2
    assert year.review_items_count == 1
    assert [item.blocker_type for item in year.items[:2]] == [
        "solana_batch_incomplete",
        "asset_fifo_possible_recalculation",
    ]
    assert all(
        item.blocker_type != "documented_non_live_opening_balance"
        for item in year.items
    )
    assert year.items[0].required_evidence.startswith("Solana-Provenance-Batch")


def test_bmf_closure_backlog_snapshot_roundtrip(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    service = TaxMethodologyService(store)
    service.bmf_closure_backlog = lambda year=None: TaxBmfClosureBacklogReport(
        generated_at="2026-06-22T00:00:00+00:00",
        available_years=[2021, 2022, 2023, 2024, 2025],
        years=[],
        blocker_items_count=23,
        review_items_count=6,
        total_exposure_eur=Decimal("73299.96"),
        next_year_to_close=2021,
        methodology="unit",
    )

    latest = service.write_bmf_closure_backlog_snapshot(output_dir=tmp_path / "backlog")
    snapshot = service.bmf_closure_backlog_snapshot(artifact_path=latest)

    assert latest.name == "latest_bmf_closure_backlog_2021_2025.json"
    assert snapshot.status == "available"
    assert snapshot.snapshot_exists is True
    assert snapshot.report is not None
    assert snapshot.report.blocker_items_count == 23
    assert snapshot.report.next_year_to_close == 2021


def test_tax_methodology_blocks_unresolved_wallet_fifo_inbound_provenance(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    store.add_canonical_events(
        [
            CanonicalEventCreate(
                source="binance",
                event_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
                event_type="transfer",
                asset="JUP",
                quantity=Decimal("10"),
                account="Spot",
                tx_id="external-inbound",
            ),
            CanonicalEventCreate(
                source="binance",
                event_time=datetime(2024, 2, 1, tzinfo=timezone.utc),
                event_type="trade",
                asset="USDT",
                quantity=Decimal("20"),
                quote_asset="JUP",
                quote_quantity=Decimal("10"),
                account="Spot",
            ),
        ]
    )
    TaxService(store).rebuild_fifo()

    report = TaxMethodologyService(store).report(2024)

    assert report.status == "blocked"
    assert report.bmf_ready is False
    gap = next(
        gap
        for gap in report.gaps
        if gap.code == "wallet_fifo_unresolved_inbound_provenance"
    )
    assert gap.count == 1
    assert gap.blocks_bmf_ready is True


def test_tax_methodology_does_not_block_documented_fiat_purchase_provenance(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    batch = store.create_import_batch(
        ImportBatchCreate(
            source="binance",
            filename="Binance-Fiat-Buy-History.xlsx",
            file_hash="methodology-fiat-buy",
        )
    )
    raw = store.add_raw_object(
        batch.batch_id,
        RawObjectCreate(
            row_number=1,
            payload_json='{"Spend Amount":"1000.00 EUR","Receive Amount":"1169.434027 USDT","Transaction ID":"fiat-buy-tx"}',
        ),
    )
    store.add_canonical_events(
        [
            CanonicalEventCreate(
                source="binance",
                event_time=datetime(2021, 4, 19, 17, 16, 48, tzinfo=timezone.utc),
                event_type="transfer",
                asset="USDT",
                quantity=Decimal("1169.434027"),
                quote_asset="EUR",
                quote_quantity=Decimal("1000"),
                account="binance",
                tx_id="fiat-buy-tx",
                raw_object_id=raw.raw_object_id,
            ),
            CanonicalEventCreate(
                source="binance",
                event_time=datetime(2021, 4, 20, tzinfo=timezone.utc),
                event_type="trade",
                asset="HNT",
                quantity=Decimal("10"),
                quote_asset="USDT",
                quote_quantity=Decimal("100"),
                account="binance",
            ),
        ]
    )
    TaxService(store).rebuild_fifo()

    report = TaxMethodologyService(store).report(2021)

    assert any(
        gap.code == "wallet_fifo_fiat_purchase_documented" for gap in report.gaps
    )
    assert not any(
        gap.code == "wallet_fifo_unresolved_inbound_provenance" for gap in report.gaps
    )


@pytest.mark.parametrize(
    ("source", "documented_asset", "quote", "expected_status"),
    [
        ("binance", "USDT", "EUR", "resolved_by_documented_fiat_purchase"),
        ("binance", "JUP", "USD", "resolved_by_documented_fiat_purchase"),
        ("opening-balance", "HNT", None, "resolved_by_documented_opening_balance"),
    ],
)
def test_resolved_inflow_does_not_clear_another_provenance_gap(
    tmp_path, source, documented_asset, quote, expected_status,
):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    store.add_canonical_events(
        [
            CanonicalEventCreate(
                source=source,
                event_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
                event_type="transfer",
                asset=documented_asset,
                quantity=Decimal("10"),
                quote_asset=quote,
                quote_quantity=Decimal("12") if quote else None,
                account="Spot",
                tx_id="record-with-evidence",
            ),
            CanonicalEventCreate(
                source="binance",
                event_time=datetime(2024, 1, 2, tzinfo=timezone.utc),
                event_type="transfer",
                asset="JUP",
                quantity=Decimal("10"),
                account="Spot",
                tx_id="still-unknown",
            ),
        ]
    )
    TaxService(store).rebuild_fifo()
    preview = WalletFifoPreviewService(store).preview(year=2024)
    assert preview.unresolved_inbound_provenance_count == 1
    assert {t.status for t in preview.transfer_traces} == {
        expected_status, "unresolved_inbound_provenance",
    }
    report = TaxMethodologyService(store).report(2024)
    blocking = {
        g.code: g.count for g in report.gaps if g.blocks_bmf_ready
    }
    assert blocking.get("wallet_fifo_unresolved_inbound_provenance") == 1
    assert not report.bmf_ready
    if quote:
        assert any(
            g.code == "wallet_fifo_fiat_purchase_documented" and g.count == 1
            for g in report.gaps
        )


@pytest.mark.parametrize(
    ("source", "asset", "proof_id", "expected_remaining"),
    [
        ("pionex", "USDT", "correct-id", 1),
        ("pionex", "USDT", "unrelated-id", 2),
        ("binance", "SOL", "correct-id", 1),
        ("binance", "SOL", "unrelated-id", 2),
    ],
)
def test_deposit_proof_only_covers_its_own_open_inflow(
    tmp_path, source, asset, proof_id, expected_remaining,
):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    filename = "Binance-Deposit-History.xlsx" if source == "binance" else "deposit-withdraw.csv"
    batch = store.create_import_batch(
        ImportBatchCreate(source=source, filename=filename, file_hash="proof")
    )
    receipt = (
        {
            "Address": "test-deposit", "Coin": asset, "Amount": "4",
            "Network": "SOL", "TXID": proof_id, "Time": "24-01-02 00:00:00",
            "Status": "Completed",
        } if source == "binance" else {
            "coin": asset, "amount": "4", "network": "TRC20",
            "tx_type": "DEPOSIT", "txid": proof_id,
            "date(UTC+0)": "2024-01-02 00:00:00",
        }
    )
    raw = store.add_raw_object(
        batch.batch_id, RawObjectCreate(row_number=1, payload_json=json.dumps(receipt))
    )
    store.add_canonical_events([
        CanonicalEventCreate(
            source=source, event_time=datetime(2024, 1, 2, tzinfo=timezone.utc),
            event_type="transfer", asset=asset, quantity=Decimal("4"),
            account=source, tx_id=tx, raw_object_id=raw.raw_object_id if i == 0 else None,
        )
        for i, tx in enumerate(("correct-id", "unknown-id"))
    ])
    TaxService(store).rebuild_fifo()
    wallet = WalletFifoPreviewService(store)
    preview = wallet.preview(year=2024)
    assert preview.unresolved_inbound_provenance_count == 2
    report, covered = wallet._provenance_closure(2024, preview=preview)
    own_event = next(e for e in store.list_canonical_events() if e.tx_id == "correct-id")
    assert covered == ({own_event.event_id} if expected_remaining == 1 else set())
    assert "covered" not in report.model_dump()
    methodology = TaxMethodologyService(store).report(2024)
    gap = next(
        g for g in methodology.gaps
        if g.code == "wallet_fifo_unresolved_inbound_provenance"
    )
    assert gap.count == expected_remaining
    assert gap.blocks_bmf_ready


@pytest.mark.parametrize(
    ("origin", "event_type", "destination", "tx_id"),
    [
        ("solana_rpc", "fee", "solana_rpc", "other"),
        ("solana_rpc", "transfer", "solana_rpc", "other"),
        ("binance", "income", "solana_rpc", None),
        ("binance", "trade", "solana_rpc", None),
        ("binance", "trade", "binance", "other"),
        ("binance", "transfer", "binance", None),
    ],
)
def test_inference_does_not_invent_a_wallet_debit(
    tmp_path, origin, event_type, destination, tx_id,
):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    store.add_canonical_events([
        CanonicalEventCreate(
            source=origin, event_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
            event_type="trade", asset="SOL", quantity=Decimal("3"),
            quote_asset="EUR", quote_quantity=Decimal("30"), account="Funding",
        ),
        CanonicalEventCreate(
            source=origin, event_time=datetime(2024, 1, 2, tzinfo=timezone.utc),
            event_type=event_type, asset="SOL", quantity=Decimal("1"),
            quote_asset="EUR" if event_type == "trade" else None,
            quote_quantity=Decimal("15") if event_type == "trade" else None,
            account="Funding", tx_id="first",
        ),
        CanonicalEventCreate(
            source=destination, event_time=datetime(2024, 1, 3, tzinfo=timezone.utc),
            event_type="transfer", asset="SOL", quantity=Decimal("1"),
            account="Spot", tx_id=tx_id,
        ),
    ])
    report = WalletFifoPreviewService(store).preview(year=2024)
    incoming = [t for t in report.transfer_traces if t.target_pool_id == f"{destination}:Spot"]
    assert len(incoming) == 1
    assert incoming[0].status == "unresolved_inbound_provenance"


def test_duplicate_deposit_reference_across_accounts_is_not_credited(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    batch = store.create_import_batch(
        ImportBatchCreate(source="pionex", filename="deposit-withdraw.csv", file_hash="dep")
    )
    raw = store.add_raw_object(
        batch.batch_id, RawObjectCreate(
            row_number=1,
            payload_json=json.dumps({
                "coin": "USDT", "amount": "5", "network": "TRC20", "txid": "shared",
                "tx_type": "DEPOSIT", "date(UTC+0)": "2024-01-02 00:00:00",
            }),
        )
    )
    store.add_canonical_events([
        CanonicalEventCreate(
            source="pionex", event_type="transfer", asset="USDT",
            event_time=datetime(2024, 1, 2, tzinfo=timezone.utc),
            tx_id="shared", quantity=Decimal("5"), account=account,
            raw_object_id=raw.raw_object_id if account == "primary" else None,
        )
        for account in ("primary", "secondary")
    ])
    wallet = WalletFifoPreviewService(store)
    preview = wallet.preview(year=2024)
    assert preview.unresolved_inbound_provenance_count == 2
    _, covered = wallet._provenance_closure(2024, preview=preview)
    assert not covered


def test_provenance_includes_the_last_inflow_after_display_limit(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    store.add_canonical_events([
        CanonicalEventCreate(
            source="binance", event_time=datetime(2024, 1, 2, tzinfo=timezone.utc),
            event_type="transfer", asset="JUP", quantity=Decimal("4"),
            account="Spot", tx_id="last-tx",
        )
    ])
    wallet = WalletFifoPreviewService(store)
    actual = wallet.preview(year=2024)
    last, = actual.transfer_traces
    earlier = [
        last.model_copy(update={"tx_id": f"previous-{i}", "status": "matched"})
        for i in range(1000)
    ]
    displayed = actual.model_copy(update={
        "transfer_traces": earlier, "transfer_traces_count": 1001,
    })
    state = SimpleNamespace(transfer_traces=earlier + [last])
    monkeypatch.setattr(wallet, "preview", lambda **kwargs: displayed)
    monkeypatch.setattr(wallet, "replay", lambda **kwargs: state)
    summary = wallet.provenance_priorities(year=2024)
    assert summary.groups_count == 1
    assert summary.groups[0].samples[0].event_id == last.target_event_id
    assert len(displayed.transfer_traces) == 1000
    state.transfer_traces[50] = last
    with pytest.raises(ValueError, match="FIFO-Vorschau"):
        wallet.provenance_priorities(year=2024)


def test_documented_totals_do_not_clear_unrelated_open_provenance(tmp_path):
    service = TaxMethodologyService(DuckDbStore(tmp_path / "steuerreport_v2.duckdb"))

    gaps = service._gaps(
        year=2021,
        tax_lines_count=1,
        income_events_count=0,
        derivative_lines_count=0,
        unmatched_disposals=0,
        missing_price_groups=0,
        review_issues_count=0,
        external_review_count=0,
        external_unmatched_count=0,
        traceability={
            "activity_count": 1,
            "tax_lines_without_event_count": 0,
            "lots_without_event_count": 0,
            "tax_lines_with_event_trace": 1,
        },
        wallet_fifo_unmatched_count=0,
        wallet_fifo_exchange_sequencing_count=0,
        wallet_fifo_delta_eur=Decimal("0"),
        wallet_fifo_unresolved_provenance_count=13,
        wallet_fifo_documented_non_live_count=1,
        wallet_fifo_documented_fiat_purchase_count=2,
        wallet_fifo_documented_legacy_cex_deposit_count=3,
        wallet_fifo_documented_legacy_cex_deposit_mirror_count=1,
        wallet_fifo_documented_fairspot_staking_return_count=1,
        wallet_fifo_documented_legacy_counterparty_mirror_count=1,
        wallet_fifo_documented_exchange_deposit_history_count=1,
        wallet_fifo_documented_legacy_hnt_external_payment_count=1,
        wallet_fifo_documented_token_redenomination_count=1,
        wallet_fifo_documented_manual_cex_deposit_count=1,
        wallet_fifo_documented_external_or_unknown_count=1,
        wallet_fifo_documented_unverified_cex_count=1,
        wallet_fifo_documented_service_swap_count=1,
        asset_fifo_possible_recalculation_count=0,
        asset_fifo_attribution_review_count=0,
    )
    by_code = {gap.code: gap for gap in gaps}

    assert by_code["wallet_fifo_non_live_opening_balance_documented"].count == 1
    assert by_code["wallet_fifo_fiat_purchase_documented"].count == 2
    assert by_code["wallet_fifo_legacy_cex_deposit_documented"].count == 3
    assert by_code["wallet_fifo_legacy_cex_deposit_mirror_documented"].count == 1
    assert by_code["wallet_fifo_fairspot_staking_return_documented"].count == 1
    assert by_code["wallet_fifo_legacy_counterparty_mirror_documented"].count == 1
    assert by_code["wallet_fifo_exchange_deposit_history_documented"].count == 1
    assert by_code["wallet_fifo_legacy_hnt_external_payment_documented"].count == 1
    assert by_code["wallet_fifo_token_redenomination_documented"].count == 1
    assert by_code["wallet_fifo_manual_cex_deposit_documented"].count == 1
    assert by_code["wallet_fifo_external_or_unknown_origin_documented"].count == 1
    assert by_code["wallet_fifo_unverified_cex_deposit_documented"].count == 1
    assert by_code["wallet_fifo_service_swap_tax_mapping_review"].count == 1
    assert by_code["wallet_fifo_unresolved_inbound_provenance"].count == 13
    assert by_code["wallet_fifo_unresolved_inbound_provenance"].blocks_bmf_ready


def test_tax_methodology_report_blocks_asset_fifo_recalculation_candidates(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    _import_trade_csv(
        store,
        (
            "time,asset,amount,type,quote_asset,quote_quantity\n"
            "2024-01-01T00:00:00Z,BTC,1,buy,EUR,10000\n"
            "2024-06-01T00:00:00Z,BTC,-0.5,sell,EUR,8000\n"
        ),
    )
    service = TaxMethodologyService(store)
    service.tax_years.asset_fifo_correction_review = lambda *args, **kwargs: (
        SimpleNamespace(
            possible_recalculation_assets_count=1,
            attribution_review_assets_count=0,
        )
    )

    report = service.report(2024)

    assert report.status == "blocked"
    assert report.bmf_ready is False
    assert any(gap.code == "asset_fifo_possible_recalculation" for gap in report.gaps)
    assert any(gap.blocks_bmf_ready for gap in report.gaps)


def test_tax_methodology_report_blocks_external_solana_inflow_review(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    store.add_canonical_events(
        [
            CanonicalEventCreate(
                source="solana_rpc",
                event_time=datetime(2024, 3, 1, tzinfo=timezone.utc),
                event_type="income",
                asset="JUP",
                quantity=Decimal("10"),
                account="wallet-1",
                tx_id="airdrop-1",
            )
        ]
    )

    report = TaxMethodologyService(store).report(2024)

    assert report.status == "blocked"
    assert any(gap.code == "external_inflows_need_evidence" for gap in report.gaps)


def test_tax_reward_bmf_recheck_matches_income_guide_and_flags_review_context(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    store.add_canonical_events(
        [
            CanonicalEventCreate(
                source="helium",
                event_time=datetime(2025, 1, 31, tzinfo=timezone.utc),
                event_type="mining",
                asset="IOT",
                quantity=Decimal("100"),
                account="helium-wallet",
            ),
            CanonicalEventCreate(
                source="binance_simple_earn_api",
                event_time=datetime(2025, 2, 1, tzinfo=timezone.utc),
                event_type="reward",
                asset="JUP",
                quantity=Decimal("10"),
                account="Binance Earn Flexible JUP001",
            ),
        ]
    )
    store.add_price_point(
        PricePointCreate(
            asset="IOT",
            price_eur=Decimal("0.01"),
            priced_at=datetime(2025, 1, 31, tzinfo=timezone.utc),
            source="unit",
        )
    )
    store.add_price_point(
        PricePointCreate(
            asset="JUP",
            price_eur=Decimal("0.5"),
            priced_at=datetime(2025, 2, 1, tzinfo=timezone.utc),
            source="unit",
        )
    )
    TaxService(store).rebuild_fifo()

    report = TaxMethodologyService(store).reward_bmf_recheck()
    year = next(item for item in report.years if item.year == 2025)

    assert report.years_with_rewards_count == 1
    assert year.reward_income_eur == Decimal("1.000000000000000000")
    assert year.income_guide_reward_eur == year.reward_income_eur
    assert year.reward_events_count == 1
    assert year.reward_income_candidate_count == 1
    assert year.exchange_or_wrapper_review_count == 1
    assert year.consistency_status == "review"
    assert "exchange_earn_or_wrapper_review_present" in year.flags


def test_tax_methodology_api_endpoints(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    _import_trade_csv(
        store,
        (
            "time,asset,amount,type,quote_asset,quote_quantity\n"
            "2024-01-01T00:00:00Z,SOL,1,buy,EUR,50\n"
            "2024-02-01T00:00:00Z,SOL,-1,sell,EUR,75\n"
        ),
    )
    client = TestClient(create_app(store))

    summary = client.get("/api/v1/tax-methodology/summary")
    summary_year = client.get("/api/v1/tax-methodology/summary?year=2024")
    reward_recheck = client.get("/api/v1/tax-years/reward-bmf-recheck")
    action_plan = client.get("/api/v1/tax-methodology/bmf-action-plan?year=2024")
    filing_readiness = client.get(
        "/api/v1/tax-methodology/bmf-filing-readiness?year=2024"
    )
    detail = client.get("/api/v1/tax-years/2024/methodology")
    status = client.get("/api/v1/tax-years/2024/compliance-status")

    assert summary.status_code == 200
    assert summary_year.status_code == 200
    assert reward_recheck.status_code == 200
    assert action_plan.status_code == 200
    assert filing_readiness.status_code == 200
    assert detail.status_code == 200
    assert status.status_code == 200
    assert 2024 in summary.json()["data"]["available_years"]
    assert summary_year.json()["data"]["available_years"] == [2024]
    assert 2024 in reward_recheck.json()["data"]["available_years"]
    assert action_plan.json()["data"]["available_years"] == [2024]
    assert filing_readiness.json()["data"]["available_years"] == [2024]
    assert (
        detail.json()["data"]["policy"]["method_version"]
        == "bmf_readiness_v3_provider_basis_classification"
    )
    assert (
        status.json()["data"]["methodology_endpoint"]
        == "/api/v1/tax-years/2024/methodology"
    )


def _filing_readiness_refresh_payload(store: DuckDbStore) -> dict[str, object]:
    binding, run_id = current_filing_binding(store)
    return {
        "scope": "years_2021_2025",
        "expected_input_binding_sha256": binding,
        "expected_latest_tax_run_id": run_id,
    }


def test_filing_readiness_snapshot_is_read_only_until_explicit_refresh(
    tmp_path, monkeypatch
):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    _import_trade_csv(
        store,
        "time,asset,amount,type,quote_asset,quote_quantity\n"
        "2024-01-01T00:00:00Z,SOL,1,buy,EUR,50\n",
    )
    output_dir = tmp_path / "private-state" / "var" / "bmf_filing_readiness"
    monkeypatch.setattr(
        TaxMethodologyService,
        "DEFAULT_BMF_FILING_READINESS_DIR",
        output_dir,
    )
    client = TestClient(create_app(store))

    before = current_filing_binding(store)
    read = client.get("/api/v1/tax-methodology/bmf-filing-readiness-snapshot")
    assert read.status_code == 200
    assert read.json()["data"]["status"] == "missing"
    assert not output_dir.exists()

    payload = _filing_readiness_refresh_payload(store)
    created = client.post(
        "/api/v1/tax-methodology/bmf-filing-readiness-snapshot",
        json=payload,
    )
    assert created.status_code == 200, created.text
    body = created.json()["data"]
    assert body["scope"] == "years_2021_2025"
    assert body["status"] == "completed"
    assert body["binding_status"] == "current"
    assert body["report"]["input_binding_sha256"] == payload[
        "expected_input_binding_sha256"
    ]
    assert body["final_approval_granted"] is False
    assert body["tax_data_changed"] is False
    assert body["external_provider_calls_made"] is False
    assert current_filing_binding(store) == before
    assert (
        output_dir / "latest_bmf_filing_readiness_2021_2025.json"
    ).is_file()

    read_after = client.get("/api/v1/tax-methodology/bmf-filing-readiness-snapshot")
    assert read_after.json()["data"]["binding_status"] == "current"


def test_filing_readiness_snapshot_expands_scope_and_checks_berlin_calendar_boundary(
    tmp_path, monkeypatch
):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    output_dir = tmp_path / "private-state" / "var" / "bmf_filing_readiness"
    monkeypatch.setattr(TaxMethodologyService, "DEFAULT_BMF_FILING_READINESS_DIR", output_dir)
    monkeypatch.setattr(TaxMethodologyService, "_available_years", lambda self: [2025, 2026, 2027])
    monkeypatch.setattr(
        TaxMethodologyService, "report",
        lambda self, year, **kwargs: SimpleNamespace(gaps=[], status="ok", bmf_ready=True),
    )
    monkeypatch.setattr(TaxYearService, "payment_overview", lambda self, **kwargs: SimpleNamespace(rows=[]))
    monkeypatch.setattr(TaxMethodologyService, "_now", lambda self: "2026-12-31T22:59:59+00:00")
    client = TestClient(create_app(store))
    route = "/api/v1/tax-methodology/bmf-filing-readiness-snapshot"
    payload = _filing_readiness_refresh_payload(store)
    baseline = current_filing_binding(store)

    legacy = client.post(route, json=payload)
    assert legacy.status_code == 200, legacy.text
    assert legacy.json()["data"]["report"]["available_years"] == [2025]
    payload["scope"] = "years_2021_2026"
    extended = client.post(route, json=payload)
    assert extended.status_code == 200, extended.text
    result = extended.json()["data"]
    report = result["report"]
    assert result["scope"] == "years_2021_2026"
    assert result["binding_status"] == "current"
    assert report["available_years"] == [2025, 2026]
    assert report["ready_years"] == [2025]
    assert report["blocked_years"] == [2026]
    assert report["years"][1]["blocking_gap_codes"] == ["filing_year_open"]
    assert report["years"][1]["can_file_with_conservative_appendix"] is False
    assert result["final_approval_granted"] is False
    assert client.get(route).json()["data"]["report"]["available_years"] == [2025, 2026]
    readiness = client.get("/api/v1/product/readiness").json()["data"]
    assert readiness["blocked_years"] == [2026]
    assert next(check for check in readiness["checks"] if check["key"] == "tax_years")["status"] == "ok"

    monkeypatch.setattr(TaxMethodologyService, "_now", lambda self: "2026-12-31T23:00:00+00:00")
    closed = client.post(route, json=payload)
    assert closed.status_code == 200, closed.text
    assert closed.json()["data"]["report"]["ready_years"] == [2025, 2026]
    assert closed.json()["data"]["final_approval_granted"] is False
    assert current_filing_binding(store) == baseline


def test_filing_binding_tracks_official_solana_provenance_bytes_only(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    directory = tmp_path / "solana_provenance_batches"
    monkeypatch.setattr(WalletFifoPreviewService, "DEFAULT_SOLANA_PROVENANCE_BATCH_DIR", directory)
    baseline = current_filing_binding(store)
    directory.mkdir()
    (directory / "archived_2026_SOL_provenance_classification.json").write_text("{}", encoding="utf-8")
    (directory / "latest_2026_SOL_provenance_classification.json.tmp").write_text("{}", encoding="utf-8")
    assert current_filing_binding(store) == baseline

    latest = directory / "latest_2026_SOL_provenance_classification.json"
    latest.write_text('{"total":1}', encoding="utf-8")
    proof_bound = current_filing_binding(store)
    assert proof_bound[0] != baseline[0]
    assert proof_bound[1] == baseline[1]
    report = SimpleNamespace(binding_version=BINDING_VERSION, input_binding_sha256=proof_bound[0],
                             latest_tax_run_id=proof_bound[1])
    assert snapshot_binding_status(store, report) == "current"

    latest.write_text('{"total":2}', encoding="utf-8")
    assert snapshot_binding_status(store, report) == "stale"
    latest.unlink()
    assert current_filing_binding(store) == baseline
    external = tmp_path / "outside.json"
    external.write_text("{}", encoding="utf-8")
    try:
        latest.symlink_to(external)
    except OSError:
        pytest.skip("Creating symlinks requires elevated permissions on this host")
    with pytest.raises(ValueError, match="filing_provenance_input_not_regular"):
        current_filing_binding(store)


def test_filing_binding_tracks_only_referenced_solana_rpc_originals(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    directory = tmp_path / "solana_provenance_batches"
    monkeypatch.setattr(WalletFifoPreviewService, "DEFAULT_SOLANA_PROVENANCE_BATCH_DIR", directory)
    directory.mkdir()
    content = b'{"result":{"meta":{"fee":5000}}}'
    reference = hashlib.sha256(content).hexdigest()
    latest = directory / "latest_2026_SOL_provenance_classification.json"
    latest.write_text(json.dumps({"classifications": [{"rpc_original_sha256": reference}]}), encoding="utf-8")
    missing = current_filing_binding(store)
    missing_report = SimpleNamespace(binding_version=BINDING_VERSION, input_binding_sha256=missing[0],
                                     latest_tax_run_id=missing[1])
    assert snapshot_binding_status(store, missing_report) == "current"

    originals = directory / "rpc_originals"
    originals.mkdir()
    (originals / f"{'9' * 64}.json").write_bytes(b"unreferenced")
    assert snapshot_binding_status(store, missing_report) == "current"

    blob = originals / f"{reference}.json"
    blob.write_bytes(content)
    bound = current_filing_binding(store)
    assert snapshot_binding_status(store, missing_report) == "stale"
    bound_report = SimpleNamespace(binding_version=BINDING_VERSION, input_binding_sha256=bound[0],
                                   latest_tax_run_id=bound[1])
    assert snapshot_binding_status(store, bound_report) == "current"

    blob.write_bytes(b"tampered")
    tampered = current_filing_binding(store)
    assert tampered not in (missing, bound)
    assert snapshot_binding_status(store, bound_report) == "stale"
    blob.unlink()
    assert current_filing_binding(store) == missing


@pytest.mark.parametrize("scope", ["years_2021_2025", "years_2021_2026", "available_years"])
def test_filing_readiness_snapshot_rejects_stale_expected_binding(
    tmp_path, monkeypatch, scope
):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    output_dir = tmp_path / "private-state" / "var" / "bmf_filing_readiness"
    monkeypatch.setattr(
        TaxMethodologyService,
        "DEFAULT_BMF_FILING_READINESS_DIR",
        output_dir,
    )
    client = TestClient(create_app(store))
    payload = _filing_readiness_refresh_payload(store)
    payload["scope"] = scope
    store.upsert_admin_setting(
        AdminSettingWrite(key="runtime.synthetic.changed", value_json='"after-read"')
    )

    response = client.post(
        "/api/v1/tax-methodology/bmf-filing-readiness-snapshot",
        json=payload,
    )

    assert response.status_code == 409
    assert response.json()["errors"][0]["code"] == "filing_readiness_inputs_changed"
    assert not output_dir.exists()


def test_filing_readiness_snapshot_reports_change_during_write_as_stale(
    tmp_path, monkeypatch
):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    output_dir = tmp_path / "private-state" / "var" / "bmf_filing_readiness"
    monkeypatch.setattr(
        TaxMethodologyService,
        "DEFAULT_BMF_FILING_READINESS_DIR",
        output_dir,
    )
    client = TestClient(create_app(store))
    payload = _filing_readiness_refresh_payload(store)
    original = TaxMethodologyService.write_bmf_filing_readiness_snapshot

    def write_then_change_inputs(self, *, output_dir=None, expected_binding=None, scope="years_2021_2025"):
        result = original(
            self,
            output_dir=output_dir,
            expected_binding=expected_binding,
            scope=scope,
        )
        self.store.upsert_admin_setting(
            AdminSettingWrite(
                key="runtime.synthetic.concurrent_change",
                value_json='"during-write"',
            )
        )
        return result

    monkeypatch.setattr(
        TaxMethodologyService,
        "write_bmf_filing_readiness_snapshot",
        write_then_change_inputs,
    )

    response = client.post(
        "/api/v1/tax-methodology/bmf-filing-readiness-snapshot",
        json=payload,
    )

    assert response.status_code == 200
    assert response.json()["data"]["status"] == "stale"
    assert response.json()["data"]["binding_status"] == "stale"
    stale_read = client.get("/api/v1/tax-methodology/bmf-filing-readiness-snapshot")
    assert stale_read.json()["data"]["binding_status"] == "stale"
    fresh_readiness = client.get("/api/v1/tax-methodology/bmf-filing-readiness")
    assert fresh_readiness.json()["data"]["input_binding_sha256"] == current_filing_binding(
        store
    )[0]


def test_tax_year_read_models_ignore_stale_bound_readiness_snapshot(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    _import_trade_csv(
        store,
        "time,asset,amount,type,quote_asset,quote_quantity\n"
        "2025-01-01T00:00:00Z,SOL,1,buy,EUR,50\n",
    )
    report = TaxMethodologyService(store).bmf_filing_readiness()
    snapshot_path = (
        tmp_path
        / "var"
        / "bmf_filing_readiness"
        / "latest_bmf_filing_readiness_2021_2025.json"
    )
    snapshot_path.parent.mkdir(parents=True)
    snapshot_path.write_text(
        json.dumps(report.model_dump(mode="json")),
        encoding="utf-8",
    )
    store.upsert_admin_setting(
        AdminSettingWrite(key="runtime.synthetic.after_snapshot", value_json='"changed"')
    )

    service = TaxYearService(store)

    assert service._readiness_snapshot_binding_is_current_or_legacy(
        report.model_dump(mode="json")
    ) is False
    assert service._filing_matrix_from_readiness_snapshot() is None
    assert service._correction_map_from_readiness_snapshot() is None


def test_filing_readiness_snapshot_rejects_concurrent_refresh(tmp_path, monkeypatch):
    from steuerreport_v2.domain import filing_binding

    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    output_dir = tmp_path / "private-state" / "var" / "bmf_filing_readiness"
    monkeypatch.setattr(
        TaxMethodologyService,
        "DEFAULT_BMF_FILING_READINESS_DIR",
        output_dir,
    )
    client = TestClient(create_app(store))
    payload = _filing_readiness_refresh_payload(store)
    expected_binding = (
        payload["expected_input_binding_sha256"],
        payload["expected_latest_tax_run_id"],
    )
    # Bindungsänderungen werden separat getestet. Dieser Test prüft die Sperre.
    monkeypatch.setattr(filing_binding, "current_filing_binding", lambda store: expected_binding)
    entered = Event()
    release = Event()
    original = TaxMethodologyService.write_bmf_filing_readiness_snapshot

    def held_write(self, *, output_dir=None, expected_binding=None, scope="years_2021_2025"):
        entered.set()
        if not release.wait(timeout=5):
            raise TimeoutError("synthetic writer release timed out")
        return original(
            self,
            output_dir=output_dir,
            expected_binding=expected_binding,
            scope=scope,
        )

    monkeypatch.setattr(
        TaxMethodologyService,
        "write_bmf_filing_readiness_snapshot",
        held_write,
    )
    first_result: list[object] = []

    def run_first_request() -> None:
        first_result.append(
            client.post(
                "/api/v1/tax-methodology/bmf-filing-readiness-snapshot",
                json=payload,
            )
        )

    thread = Thread(target=run_first_request, daemon=True)
    thread.start()
    try:
        assert entered.wait(timeout=3)
        duplicate = client.post(
            "/api/v1/tax-methodology/bmf-filing-readiness-snapshot",
            json=payload,
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["errors"][0]["code"] == (
            "filing_readiness_snapshot_refresh_running"
        )
    finally:
        release.set()
        thread.join(timeout=6)

    assert not thread.is_alive()
    assert len(first_result) == 1
    assert first_result[0].status_code == 200
    assert first_result[0].json()["data"]["binding_status"] == "current"
