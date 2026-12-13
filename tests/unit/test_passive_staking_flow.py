import csv
from decimal import Decimal
from io import BytesIO, StringIO
import json
from zipfile import ZipFile

from fastapi.testclient import TestClient
from pypdf import PdfReader

from steuerreport_v2.api.app import create_app
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.passive_staking import PASSIVE_STAKING_DECISION_TYPE
from steuerreport_v2.domain.tax import TaxService
from steuerreport_v2.domain.tax_year_pdf_reports import TaxYearPdfReportService
from steuerreport_v2.domain.tax_years import TaxYearService
from steuerreport_v2.importers.csv_raw_importer import CsvRawImporter
from steuerreport_v2.importers.raw_normalizer import RawNormalizer


def _import_2025(tmp_path):
    store = DuckDbStore(tmp_path / "passive-staking.duckdb")
    batch = CsvRawImporter(store).import_text(
        source="synthetic-cex",
        filename="2025-rewards.csv",
        content=(
            "time,asset,amount,type,quote_asset,quote_quantity\n"
            "2025-01-03T11:00:00Z,ETH,0.05,staking,EUR,117.35\n"
            "2025-01-11T14:00:00Z,ETH,0.02,staking,EUR,44.50\n"
            "2025-02-13T12:00:00Z,SOL,0.1,staking,,\n"
            "2025-02-17T17:00:00Z,BTC,0.001,income,EUR,80\n"
            "2025-03-01T10:00:00Z,ETH,-0.05,sell,EUR,150\n"
            "2025-07-11T13:00:00Z,HNT,1,reward,EUR,7\n"
        ),
    )
    RawNormalizer(store).normalize_batch(batch.batch_id)
    TaxService(store).rebuild_fifo()
    events = {event.quote_quantity: event for event in store.list_canonical_events(batch.batch_id)}
    return store, batch, events


def _confirm(client, event_id):
    path = "/api/v1/tax/passive-staking/" + event_id
    before = client.get(path).json()["data"]
    assert before["state"] == "unreviewed"
    payload = {
        "input_sha256": before["input_sha256"],
        "action": "confirm",
        "rationale": "Privater Plattform-Reward und Wert bei Empfang im Original bestätigt.",
    }
    response = client.post(path, json=payload)
    assert response.status_code == 200, response.text
    result = response.json()["data"]
    assert result["state"] == "confirmed"
    return path, payload, result


def _csv_rows(content):
    return list(csv.DictReader(StringIO(content)))


def test_confirmed_original_staking_receipt_reaches_annual_totals_pdf_csv_and_zip(tmp_path):
    store, batch, events = _import_2025(tmp_path)
    staking = events[Decimal("117.35")]
    client = TestClient(create_app(store))
    before = client.get("/api/v1/tax-years/2025/income-guide").json()["data"]
    assert Decimal(before["confirmed_passive_staking_gross_eur"]) == 0
    assert Decimal(before["review_only_income_eur"]) == Decimal("241.85")
    assert client.get("/api/v1/tax/passive-staking/" + events[None].event_id).status_code == 409
    assert client.get("/api/v1/tax/passive-staking/" + events[Decimal("80")].event_id).status_code == 409

    path, payload, confirmation = _confirm(client, staking.event_id)
    assert confirmation["raw_object_id"] == staking.raw_object_id
    assert Decimal(confirmation["gross_eur"]) == Decimal("117.35")
    assert client.post(path, json=payload).json()["data"]["decision_id"] == confirmation["decision_id"]

    # Wiederimport und Neuberechnung dürfen denselben belegten Eingang weder
    # verdoppeln noch seine an Inhalt gebundene Entscheidung verlieren.
    RawNormalizer(store).normalize_batch(batch.batch_id)
    TaxService(store).rebuild_fifo()
    client = TestClient(create_app(store))
    years = TaxYearService(store)
    income = years.income_report(2025)
    summary = years.filing_summary(2025)
    assert income.confirmed_passive_staking_gross_eur == Decimal("117.35")
    assert income.confirmed_passive_staking_events_count == 1
    assert income.review_only_income_eur == Decimal("124.50")
    assert income.declaration_income_eur == Decimal("7")
    assert summary.confirmed_passive_staking_gross_eur == Decimal("117.35")
    assert summary.rewards_mining_staking_income_eur == Decimal("7")
    assert summary.taxable_private_disposals_eur == Decimal("32.65")
    assert any(item.amount_eur == Decimal("117.35") and item.category == "pruefen" for item in summary.checklist)
    assert len([row for row in store.list_review_decisions() if row.decision_type == PASSIVE_STAKING_DECISION_TYPE]) == 1

    response = client.get("/api/v1/export/tax-income-guide.csv", params={"year": 2025})
    assert response.status_code == 200
    rows = _csv_rows(response.text)
    confirmed = [row for row in rows if row["Klassifizierung"] == "confirmed_private_passive_staking"]
    assert len(confirmed) == 1 and Decimal(confirmed[0]["Wert_EUR"]) == Decimal("117.35")
    assert confirmed[0]["Steuerliche_Behandlung"] == "bestaetigter_bruttozufluss_paragraf_22_nummer_3"
    assert any(row["Asset"] == "ETH" and Decimal(row["Wert_EUR"]) == Decimal("44.50") and
               row["Steuerliche_Behandlung"] == "review_only_nicht_automatisch_eintragen" for row in rows)

    pdf = TaxYearPdfReportService(store)
    artifact = pdf.create(2025)
    content = pdf.get_pdf_bytes(2025, artifact.manifest.artifact_id, 1)[1]
    pages = PdfReader(BytesIO(content)).pages
    assert "Bestätigtes passives Staking (Brutto)" in pages[0].extract_text()
    assert "117.35 EUR" in pages[0].extract_text() or "117,35 EUR" in pages[0].extract_text()
    assert artifact.manifest.final_filing_allowed is False

    response = client.get("/api/v1/export/tax-years/2025/evidence-package.zip")
    assert response.status_code == 200, response.text[:200]
    with ZipFile(BytesIO(response.content)) as archive:
        assert archive.testzip() is None
        member = next(name for name in archive.namelist() if name.endswith("tax-year-2025-tax-income-guide.csv"))
        exported = _csv_rows(archive.read(member).decode("utf-8"))
        assert confirmed == [row for row in exported if row["Klassifizierung"] == "confirmed_private_passive_staking"]
        decision_member = next(name for name in archive.namelist() if name.endswith("review-decisions.json"))
        decisions = json.loads(archive.read(decision_member))
        assert confirmation["decision_id"] in {row["decision_id"] for row in decisions["decisions"]}
        assert decisions["confirmed_private_passive_staking"] == [confirmation]


def test_generic_decision_cannot_bypass_specific_proof_and_changed_input_invalidates_review(tmp_path):
    store, _, events = _import_2025(tmp_path)
    client = TestClient(create_app(store))
    event_id = events[Decimal("117.35")].event_id
    response = client.post("/api/v1/review/decisions", json={
        "decision_type": PASSIVE_STAKING_DECISION_TYPE,
        "scope": "year:2025",
        "title": "Synthetic staking",
        "rationale": "Unbound review should never confirm.",
        "affected_ids": [event_id],
    })
    assert response.status_code == 409
    path, payload, confirmation = _confirm(client, event_id)
    with store.connect() as con:
        con.execute("update canonical_events set account = 'Synthetic-other' where event_id = ?", [event_id])
    revised = client.get(path).json()["data"]
    assert revised["state"] == "stale"
    assert revised["input_sha256"] != confirmation["input_sha256"]
    assert client.post(path, json=payload).status_code == 409
    assert TaxYearService(store).income_report(2025).confirmed_passive_staking_gross_eur == 0
    approved = client.post(path, json={**payload, "input_sha256": revised["input_sha256"]}).json()["data"]
    assert approved["state"] == "confirmed"
    response = client.post(path, json={**payload, "action": "revoke", "input_sha256": revised["input_sha256"]})
    assert response.json()["data"]["state"] == "revoked"
    assert TaxYearService(store).income_report(2025).confirmed_passive_staking_gross_eur == 0
