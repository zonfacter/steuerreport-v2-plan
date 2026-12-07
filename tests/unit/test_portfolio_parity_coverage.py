from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.parity import V1ReferenceMetricCreate
from steuerreport_v2.contracts.prices import PricePointCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.parity import V1ParityService
from steuerreport_v2.domain.portfolio import PortfolioService
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder


WALLET = "synthetic-wallet"
QUOTE_AT = datetime(2020, 1, 2, tzinfo=timezone.utc)


def _hold(store, asset, account=WALLET):
    store.add_canonical_event(CanonicalEventCreate(
        source="synthetic", source_ref=f"{account}-{asset}",
        event_time=QUOTE_AT - timedelta(days=1), event_type="transfer",
        asset=asset, quantity=Decimal("1"), account=account,
    ))


def _price(store, asset, amount, source="independent"):
    store.add_price_point(PricePointCreate(
        asset=asset, price_eur=Decimal(amount), priced_at=QUOTE_AT,
        source=source, confidence=Decimal("1"),
    ))


def _reference(store, metric, value, *, unit="EUR", asset=None, source=None, year=None):
    reference = store.add_v1_reference_metric(V1ReferenceMetricCreate(
        scope="portfolio", metric=metric, unit=unit, value=Decimal(value),
        asset=asset, source=source, year=year,
    ))
    return reference.reference_id


def _missing(row):
    assert row.status == "missing_v2"
    assert row.v2_value is row.difference is row.absolute_difference is None


@pytest.mark.parametrize("missing_quote", ["absent", "inadmissible", "conflict"])
def test_partial_portfolio_has_no_comparable_eur_total(tmp_path, missing_quote):
    store = DuckDbStore(tmp_path / "portfolio.duckdb")
    _hold(store, "PRICED")
    _hold(store, "UNPRICED")
    _price(store, "PRICED", "100")
    if missing_quote == "inadmissible":
        _price(store, "UNPRICED", "10", source="derived:event_quote:trade")
    elif missing_quote == "conflict":
        _price(store, "UNPRICED", "10")
        _price(store, "UNPRICED", "11", source="other-independent")
    BalanceLedgerBuilder(store).rebuild()
    exact_total = _reference(store, "total_value_eur", "100")
    labelled_total = _reference(store, "total_value_eur", "100", source="reference-label")
    unknown_value = _reference(store, "value_eur", "0", asset="UNPRICED", source=WALLET)
    known_value = _reference(store, "value_eur", "100", asset="PRICED", source=WALLET)
    quantity = _reference(store, "quantity", "1", unit="UNPRICED", asset="UNPRICED", source=WALLET)

    snapshot = PortfolioService(store).snapshot()
    assert snapshot.valuation_coverage_status == "partial"
    assert snapshot.total_value_eur == Decimal("100")
    rows = {row.reference.reference_id: row for row in V1ParityService(store).compare().rows}
    for reference in (exact_total, labelled_total, unknown_value):
        _missing(rows[reference])
    assert rows[known_value].status == rows[quantity].status == "match"


def test_missing_zero_eur_is_consistent_across_parity_reports(tmp_path):
    store = DuckDbStore(tmp_path / "portfolio.duckdb")
    _hold(store, "UNPRICED")
    BalanceLedgerBuilder(store).rebuild()
    _reference(store, "total_value_eur", "0", source="reference-label")
    _reference(store, "total_value_eur", "0", asset="EUR", year=2025, source="reference-label")
    _reference(store, "value_eur", "0", asset="UNPRICED", year=2025, source=WALLET)
    _reference(store, "value_eur", "0", asset="UNPRICED")

    service = V1ParityService(store)
    for row in service.compare().rows:
        _missing(row)
    diagnostics = service.diagnostics()
    assert diagnostics.missing_v2 == 4
    assert not service.release_readiness().release_ready
    for group in diagnostics.groups:
        detail = service.group_detail(group.scope)
        assert detail.status == "missing_v2" and detail.decision_status == "unreviewed"
        assert len(detail.metrics) == group.issue_count > 0
        assert all(metric.v2_value is metric.difference is metric.absolute_difference is None
                   for metric in detail.metrics)


@pytest.mark.parametrize("reverse", [False, True])
def test_unpriced_alias_blocks_eur_value_in_either_position_order(tmp_path, monkeypatch, reverse):
    store = DuckDbStore(tmp_path / "portfolio.duckdb")
    _hold(store, "HNT")
    _hold(store, "HNT2")
    _price(store, "HNT", "100")
    BalanceLedgerBuilder(store).rebuild()
    value = _reference(store, "value_eur", "100", asset="HNT2", source=WALLET)
    quantity = _reference(store, "quantity", "2", unit="HNT2", asset="HNT2", source=WALLET)
    snapshot = PortfolioService(store).snapshot()
    assert [(row.asset, row.value_eur) for row in snapshot.positions] == [("HNT", Decimal("100")), ("HNT2", None)]
    if reverse:
        reversed_snapshot = snapshot.model_copy(update={"positions": list(reversed(snapshot.positions))})
        monkeypatch.setattr(PortfolioService, "snapshot", lambda self: reversed_snapshot)

    rows = {row.reference.reference_id: row for row in V1ParityService(store).compare().rows}
    _missing(rows[value])
    assert rows[quantity].status == "match"
    assert rows[quantity].v2_value == Decimal("2")


def test_complete_total_ignores_excluded_unpriced_positions(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "portfolio.duckdb")
    _hold(store, "PRICED")
    _hold(store, "UNPRICED", account="excluded-wallet")
    _price(store, "PRICED", "100")
    BalanceLedgerBuilder(store).rebuild()
    monkeypatch.setattr(PortfolioService, "_is_portfolio_excluded_account",
                        lambda self, account: account == "excluded-wallet")
    matching = _reference(store, "total_value_eur", "100", source="reference-label")
    different = _reference(store, "total_value_eur", "90")

    snapshot = PortfolioService(store).snapshot()
    assert snapshot.valuation_coverage_status == "complete"
    assert snapshot.missing_price_assets == ["UNPRICED"]
    rows = {row.reference.reference_id: row for row in V1ParityService(store).compare().rows}
    assert rows[matching].status == "match"
    assert rows[different].status == "diff" and rows[different].difference == Decimal("10")
