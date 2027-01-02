"""Sparkasse-Hauptbetrag und getrennte Entgeltangaben (#151)."""
import csv
from datetime import date
from decimal import Decimal
import io

import pytest

from steuerreport_v2.domain.sparkasse_statements import (
    SparkasseCamtInvestmentEvidence,
    SparkasseStatementDocumentService,
)


def investment(amount="1234.56", reference="b"):
    return SparkasseCamtInvestmentEvidence(
        booking_date=date(2025, 10, 13),
        provider="moonpay",
        amount_eur=Decimal(amount),
        transaction_reference_sha256=reference * 64,
    )


def parse(lines, entries=()):
    text = (
        "Kontoauszug 5 / 2025\n"
        "Kontostand am 30.09.2025 2.000,00\n"
        f"13.10.2025 Kartenzahlung MOONPAY {lines}\n"
        "Kontostand am 31.10.2025 765,44\n"
    )
    return SparkasseStatementDocumentService()._parse_text(
        text, page_texts=[text], document_sha256="a" * 64,
        size_bytes=len(text), evidence_ref="test", camt_investments=list(entries),
    )


@pytest.mark.parametrize(
    "lines",
    [
        "-1.234,56\ndavon Entgelt -12,00",
        "-1.234,56\ndavon Entgelt 12,00 EUR",
        "-1.234,56 € davon Entgelt 12,00 €",
        "davon Gebühr -12,00\n-1.234,56",
        "-1.234,56   davon Entgelt -12,00",
        "-1.234,56\nEntgelt\n-12,00",
        "−1\u202f234,56\ndavon Entgelt: EUR 12,00",
    ],
)
def test_statement_uses_main_debit_even_if_fee_has_a_camt_match(lines):
    doc = parse(lines, [investment(), investment("12.00", "c")])
    assert doc.crypto_debits_count == doc.exact_camt_matches_count == 1
    assert doc.crypto_debits_eur == Decimal("1234.56")
    debit, = doc.crypto_debits
    assert debit.amount_eur == Decimal("1234.56")
    assert debit.fee_eur == Decimal("12.00")
    assert debit.camt_match_status == "exact"
    assert debit.camt_transaction_reference_sha256 == "b" * 64
    assert debit.calculation_effect == "corroboration_only_no_duplicate_flow"


def test_fee_cannot_supply_a_missing_main_camt_match():
    debit, = parse("-1.234,56\ndavon Entgelt -12,00", [investment("12", "f")]).crypto_debits
    assert debit.amount_eur == Decimal("1234.56")
    assert debit.fee_eur == Decimal("12.00")
    assert debit.camt_match_status == "missing"
    assert debit.camt_transaction_reference_sha256 is None


def test_closing_balance_is_not_a_second_debit_and_zero_fee_is_documented():
    doc = parse("-1.234,56\ndavon Entgelt 0,00\nKontostand am 31.10.2025 -56,78", [investment()])
    debit, = doc.crypto_debits
    assert debit.amount_eur == Decimal("1234.56")
    assert debit.fee_eur == Decimal("0")
    assert debit.camt_match_status == "exact"


def test_unexplained_negatives_are_ambiguous_even_with_one_camt_candidate():
    doc = parse("-1.234,56\nweitere Angabe -12,00", [investment("12")])
    debit, = doc.crypto_debits
    assert debit.camt_match_status == "ambiguous"
    assert debit.camt_transaction_reference_sha256 is None
    assert debit.amount_eur is None and debit.fee_eur is None
    assert doc.crypto_debits_eur == Decimal("0")
    assert doc.findings and doc.exact_camt_matches_count == 0


def test_camt_duplicates_are_distinct_from_an_ambiguous_pdf_amount():
    doc = parse("-1.234,56", [investment(), investment(reference="d")])
    debit, = doc.crypto_debits
    assert debit.amount_eur == doc.crypto_debits_eur == Decimal("1234.56")
    assert debit.fee_eur is None
    assert debit.camt_match_status == "ambiguous"
    assert debit.camt_transaction_reference_sha256 is None


@pytest.mark.parametrize(
    ("text", "fee"),
    [
        ("davon Entgelt -12,00", Decimal("12")),
        ("-1.234,56\ndavon Entgelt -12,00\nProvision -2,00", None),
    ],
)
def test_missing_main_amount_or_unclear_fee_is_pending_even_with_matching_camt(text, fee):
    debit, = parse(text, [investment(), investment("12", "f")]).crypto_debits
    assert debit.amount_eur is None and debit.fee_eur == fee
    assert debit.camt_match_status == "ambiguous"
    assert debit.camt_transaction_reference_sha256 is None


def test_scan_and_csv_keep_separate_fee_and_exclude_unclear_debits(tmp_path, monkeypatch):
    docs = {
        b"a": parse("-1.234,56\ndavon Entgelt -12,00", [investment()]),
        b"b": parse("-55,00\nweitere Angabe -13,00"),
    }
    for key in docs:
        (tmp_path / f"{key.decode()}.pdf").write_bytes(key)
    service = SparkasseStatementDocumentService()
    monkeypatch.setattr(service, "_parse_document", lambda content, **kwargs: docs[content])
    report = service.scan(tmp_path, camt_investments=[])
    assert report.crypto_debits_eur == Decimal("1234.56")
    assert report.ambiguous_camt_matches_count == 1
    assert report.unresolved_amounts_count == 1
    assert report.disclosed_fees_eur == Decimal("12.00")
    assert report.duplicate_investment_flows_prevented_count == 1
    assert report.status == "partial"
    by_status = {
        row["camt_match_status"]: row
        for row in csv.DictReader(io.StringIO(service.csv(report)))
    }
    assert by_status["exact"]["amount_eur"] == "1234.56"
    assert by_status["exact"]["fee_eur"] == "12.00"
    assert by_status["ambiguous"]["amount_eur"] == ""
