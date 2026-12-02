from datetime import datetime, timezone
from decimal import Decimal
from io import BytesIO

from pypdf import PdfReader

from steuerreport_v2.contracts.admin import AdminSettingWrite
from steuerreport_v2.contracts.exports import PdfExportRequest
from steuerreport_v2.contracts.parity import V1ReferenceMetricCreate
from steuerreport_v2.contracts.prices import PricePointCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.exports import ExportService
from steuerreport_v2.domain.tax import TaxService
from steuerreport_v2.importers.csv_raw_importer import CsvRawImporter
from steuerreport_v2.importers.raw_normalizer import RawNormalizer
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder


def _clean_store(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    batch = CsvRawImporter(store).import_text(
        source="pionex",
        filename="pionex.csv",
        content="time,coin,change,type\n2021-04-28T10:00:00Z,USDT,10,deposit\n",
    )
    RawNormalizer(store).normalize_batch(batch.batch_id)
    BalanceLedgerBuilder(store).rebuild()
    store.add_price_point(
        PricePointCreate(
            asset="USDT",
            price_eur=Decimal("0.90"),
            priced_at=datetime(2021, 4, 28, tzinfo=timezone.utc),
            source="manual-test",
        )
    )
    return store


def test_legacy_status_pdf_ignores_estimated_page_input(tmp_path):
    store = _clean_store(tmp_path)

    result = ExportService(store).create_pdf_packages(
        PdfExportRequest(label="test", estimated_pages=230)
    )

    assert result.blocked is False
    assert len(result.packages) == 1
    assert result.packages[0].page_count == 1
    assert result.packages[0].report_type == "technical_status"


def test_pdf_export_and_download_with_open_review_findings(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    batch = CsvRawImporter(store).import_text(
        source="pionex",
        filename="pionex.csv",
        content="time,coin,change,type\n2021-04-28T10:00:00Z,BTC,1,deposit\n",
    )
    RawNormalizer(store).normalize_batch(batch.batch_id)
    BalanceLedgerBuilder(store).rebuild()

    service = ExportService(store)
    readiness = service.readiness()
    result = service.create_pdf_packages(PdfExportRequest(label="vorschau"))

    assert readiness.allow_export and readiness.technical_export_allowed
    assert not readiness.final_filing_allowed
    assert readiness.review_blocking_issues_open > 0
    assert result.blocked is False
    assert result.warnings == readiness.warnings
    assert any(warning.code != "tax_calculation_missing" for warning in result.warnings)
    assert result.packages[0].status == "created"
    assert result.packages[0].page_count == 1
    assert result.packages[0].filing_status == "preview"
    rendered = service.render_pdf_package(result.packages[0].package_id)
    assert rendered is not None
    text = PdfReader(BytesIO(rendered[1]), strict=True).pages[0].extract_text()
    assert "Offene Prüfpunkte beim Export" in text
    assert "KEINE FINALE JAHRESFREIGABE" in text


def test_export_packages_are_listed(tmp_path):
    store = _clean_store(tmp_path)
    service = ExportService(store)
    service.create_pdf_packages(PdfExportRequest(label="test", estimated_pages=101))

    packages = service.list_packages()

    assert len(packages) == 1
    assert {package.label for package in packages} == {"test"}


def test_export_package_pdf_can_be_rendered(tmp_path):
    store = _clean_store(tmp_path)
    service = ExportService(store)
    label = "Prüfung (EUR) \\v2"
    result = service.create_pdf_packages(PdfExportRequest(label=label, estimated_pages=1))

    rendered = service.render_pdf_package(result.packages[0].package_id)

    assert rendered is not None
    package, content = rendered
    assert package.package_id == result.packages[0].package_id
    assert content.startswith(b"%PDF-1.4")
    pages = PdfReader(BytesIO(content), strict=True).pages
    assert len(pages) == package.page_count == 1
    assert label in pages[0].extract_text()
    assert b"Technisches Statuspaket" in content
    assert b"Technischer Export" in content
    assert b"Review aktuell offen: 0" in content
    assert b"Review historisch offen: 0" in content
    assert b"Review blockierend: 0" in content
    assert b"V1/V2 Parity releasebereit: ja" in content
    assert b"V1/V2 Parity blockierend: 0" in content
    assert b"FIFO Steuerzeilen: 0" in content
    assert b"Derivate Zeilen: 0" in content
    assert b"direkte ERiC-Uebertragung nein" in content


def test_export_package_can_be_deleted(tmp_path):
    store = _clean_store(tmp_path)
    service = ExportService(store)
    package = service.create_pdf_packages(
        PdfExportRequest(label="test", estimated_pages=1)
    ).packages[0]

    assert service.delete_package(package.package_id) is True
    assert service.delete_package("missing") is False
    assert service.get_package(package.package_id) is None


def test_legacy_blocked_export_entry_can_be_regenerated(tmp_path):
    store = _clean_store(tmp_path)
    service = ExportService(store)
    legacy = service.create_pdf_packages(PdfExportRequest(label="bericht")).packages[0]
    with store.connect() as con:
        con.execute(
            "update export_packages set status='blocked', page_count=0 where package_id=?",
            [legacy.package_id],
        )

    assert service.render_pdf_package(legacy.package_id) is None
    recreated = service.create_pdf_packages(PdfExportRequest(label=legacy.label)).packages[0]
    assert recreated.package_id != legacy.package_id
    assert service.render_pdf_package(recreated.package_id) is not None


def test_export_readiness_reports_gate_and_tax_state(tmp_path):
    store = _clean_store(tmp_path)

    readiness = ExportService(store).readiness()

    assert readiness.allow_export is True
    assert readiness.review_issues_open == 0
    assert readiness.parity_release_ready is True
    assert readiness.parity_blocking_groups == 0
    assert readiness.parity_blocking_difference_eur == "0"
    assert readiness.tax_lines_count == 0
    assert readiness.derivative_lines_count == 0
    assert readiness.derivative_realized_pnl_eur == "0"
    assert readiness.derivative_missing_price_count == 0
    assert readiness.unmatched_disposals == 0
    assert readiness.max_pdf_pages_per_file == 100


def test_export_warns_when_an_import_is_newer_than_the_tax_calculation(tmp_path):
    store = _clean_store(tmp_path)
    TaxService(store).rebuild_fifo()
    CsvRawImporter(store).import_text(
        source="pionex",
        filename="additional-import.csv",
        content="time,coin,change,type\n2021-04-29T10:00:00Z,USDT,5,deposit\n",
    )

    service = ExportService(store)
    result = service.create_pdf_packages(PdfExportRequest(label="vorschau"))

    assert not result.blocked
    assert "stale_tax_calculation" in {warning.code for warning in result.warnings}
    rendered = service.render_pdf_package(result.packages[0].package_id)
    assert rendered is not None
    text = PdfReader(BytesIO(rendered[1]), strict=True).pages[0].extract_text()
    assert "Seit der letzten Steuerberechnung wurden Daten importiert." in text


def test_export_readiness_separates_historical_review_issues(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    store.upsert_admin_setting(
        AdminSettingWrite(
            key="runtime.review.closed_tax_years",
            value_json="[2020, 2021, 2022]",
        )
    )
    batch = CsvRawImporter(store).import_text(
        source="binance",
        filename="bnb.csv",
        content=(
            "time,asset,amount,type,quote_asset,quote_quantity\n"
            "2021-04-27T00:00:00Z,BNB,2.235,transfer,,\n"
            "2021-04-28T07:53:14Z,BNB,-2.47,sell,EUR,1136.09\n"
            "2021-04-29T00:00:00Z,BNB,0.235,transfer,,\n"
        ),
    )
    RawNormalizer(store).normalize_batch(batch.batch_id)
    BalanceLedgerBuilder(store).rebuild()
    store.add_price_point(
        PricePointCreate(
            asset="BNB",
            price_eur=Decimal("460"),
            priced_at=datetime(2021, 4, 28, tzinfo=timezone.utc),
            source="manual-test",
        )
    )
    TaxService(store).rebuild_fifo()

    readiness = ExportService(store).readiness()

    assert readiness.allow_export is True
    assert readiness.review_issues_open == 0
    assert readiness.review_issues_current_open == 0
    assert readiness.review_issues_historical_open == 1
    assert readiness.review_issues_open_total == 1
    assert readiness.review_blocking_issues_open == 0
    assert readiness.unmatched_disposals == 1


def test_export_readiness_warns_about_unresolved_v1_v2_parity_group(tmp_path):
    store = _clean_store(tmp_path)
    store.add_v1_reference_metric(
        V1ReferenceMetricCreate(
            scope="year:2021:asset:USDT",
            metric="gain_loss_eur",
            unit="EUR",
            value=Decimal("12.34"),
            year=2021,
            asset="USDT",
            source="test",
            note="parity remains an open review finding",
        )
    )

    service = ExportService(store)
    readiness = service.readiness()
    result = service.create_pdf_packages(PdfExportRequest(label="vorschau"))

    assert readiness.allow_export is True
    assert readiness.review_blocking_issues_open == 0
    assert readiness.parity_release_ready is False
    assert readiness.parity_unresolved_groups == 1
    assert readiness.parity_blocking_groups == 1
    assert result.blocked is False
    assert any(item.code == "parity_review_open" for item in result.warnings)
    assert service.render_pdf_package(result.packages[0].package_id) is not None
