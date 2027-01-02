"""Regressionsfälle für die Jahre außerhalb historischer Berichtszeiträume."""

import json
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from steuerreport_v2.api.app import create_app
from steuerreport_v2.contracts.admin import AdminSettingWrite
from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain import filing_binding, tax_years
from steuerreport_v2.domain.filing_binding import current_filing_binding
from steuerreport_v2.domain.tax import TaxService
from steuerreport_v2.domain.tax_methodology import TaxMethodologyService
from steuerreport_v2.domain.tax_wallet_fifo import WalletFifoPreviewService
from steuerreport_v2.domain.tax_years import TaxYearService
from steuerreport_v2.importers.csv_raw_importer import CsvRawImporter
from steuerreport_v2.importers.raw_normalizer import RawNormalizer


def _import(store, rows):
    batch = CsvRawImporter(store).import_text(
        source="binance",
        filename="synthetic.csv",
        content="time,asset,amount,type,quote_asset,quote_quantity\n" + rows,
    )
    RawNormalizer(store).normalize_batch(batch.batch_id)


@pytest.mark.parametrize("event", ["BTC,1,buy,EUR,10", "HNT,2,mining,EUR,4"])
@pytest.mark.parametrize("year", [2027, 2034])
def test_year_selectable_without_sale_or_price_gap(tmp_path, event, year):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    _import(store, f"{year - 1}-12-31T23:15:00Z,{event}\n")

    # New imports must already be selectable while awaiting the next FIFO run.
    assert year in TaxYearService(store).summary().available_years
    TaxService(store).rebuild_fifo()
    service = TaxYearService(store)
    summary = service.summary()
    payments = service.payment_overview()
    assert summary.available_years == [row.year for row in payments.rows]
    row = next(item for item in summary.years if item.year == year)
    assert row.tax_lines_count == 0
    assert row.rewards_events_count == int(event.startswith("HNT"))


def test_berlin_year_turn_adds_current_year_without_database_activity(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2032, 12, 31, 23, 0, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(tax_years, "datetime", Clock)
    service = TaxYearService(DuckDbStore(tmp_path / "empty.duckdb"))
    assert service.summary().available_years == list(range(2020, 2034))
    assert [r.year for r in service.payment_overview().rows] == list(range(2020, 2034))


@pytest.mark.parametrize("view", ["reward_trading", "bmf_filing_readiness", "bmf_closure_backlog"])
def test_default_reports_include_2026_and_match_explicit_selection(tmp_path, view):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    _import(
        store,
        "2026-03-01T10:00:00Z,BTC,1,buy,EUR,10\n"
        "2026-04-01T10:00:00Z,BTC,-1,sell,EUR,14\n"
        "2026-05-01T10:00:00Z,HNT,2,mining,EUR,4\n",
    )
    TaxService(store).rebuild_fifo()
    service = TaxMethodologyService(store)
    before = current_filing_binding(store)
    if view == "reward_trading":
        rewards = service.tax_years.reward_trading_separation
        rows = [r for r in rewards().rows if r.year == 2026]
        assert rows == rewards(years=[2026]).rows
        assert next(r for r in rows if r.asset == "HNT").reward_income_eur == Decimal("4")
    else:
        report = getattr(service, view)
        result = report()
        assert 2026 in result.available_years
        assert [r for r in result.years if r.year == 2026] == report(year=2026).years
    assert current_filing_binding(store) == before


def test_carried_lot_has_its_own_acquisition_year(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    _import(store, "2024-01-03T10:00:00Z,BTC,1,buy,EUR,10\n")
    TaxService(store).rebuild_fifo()
    # A carry-over may have an earlier acquisition date than its destination event.
    with store.connect() as con:
        con.execute("update tax_lots set acquired_at = timestamp '2017-12-31 23:15:00'")
    service = TaxYearService(store)
    assert 2018 in service.summary().available_years
    assert 2018 in [row.year for row in service.payment_overview().rows]
    assert 2017 not in service.summary().available_years
    status = TestClient(create_app(store)).get("/api/v1/workspace/status?year=2018")
    assert status.status_code == 200
    data = status.json()["data"]
    assert data["available_years"] == service.summary().available_years
    assert data["events_count"] == 1
    assert data["year_events_count"] == 0


def test_limited_snapshot_never_truncates_live_report_or_changes_on_get(
    tmp_path, monkeypatch
):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    _import(store, "2027-01-02T10:00:00Z,BTC,1,buy,EUR,10\n")
    TaxService(store).rebuild_fifo()
    folder = tmp_path / "var" / "bmf_filing_readiness"
    monkeypatch.setattr(TaxMethodologyService, "DEFAULT_BMF_FILING_READINESS_DIR", folder)
    service = TaxMethodologyService(store)
    latest = service.write_bmf_filing_readiness_snapshot(scope="years_2021_2026")
    files = {path: path.read_bytes() for path in folder.glob("*.json")}
    client = TestClient(create_app(store))
    endpoint = "/api/v1/tax-methodology/bmf-filing-readiness"
    snapshot = endpoint + "-snapshot"
    frozen = client.get(snapshot).json()["data"]
    assert frozen["binding_status"] == "current"
    assert frozen["available_years"] == list(range(2021, 2027))
    recalculated = []
    original = TaxMethodologyService.report

    def track(self, year, **kwargs):
        recalculated.append(year)
        return original(self, year, **kwargs)

    monkeypatch.setattr(TaxMethodologyService, "report", track)
    report = client.get(endpoint).json()["data"]
    assert 2027 in report["available_years"]
    assert recalculated == [year for year in report["available_years"] if year > 2026]
    assert {path: path.read_bytes() for path in folder.glob("*.json")} == files

    result = client.post(snapshot, json={
        "scope": "available_years",
        "expected_input_binding_sha256": report["input_binding_sha256"],
        "expected_latest_tax_run_id": report["latest_tax_run_id"],
    })
    assert result.status_code == 200, result.text
    data = result.json()["data"]
    assert data["report"]["available_years"] == report["available_years"]
    assert data["final_approval_granted"] is False
    assert data["tax_data_changed"] is False
    assert data["external_provider_calls_made"] is False
    assert all(path.read_bytes() == content for path, content in files.items() if path != latest)
    assert len(list(folder.glob("*Z_*_bmf_filing_readiness_available_years.json"))) == 1
    recalculated.clear()
    assert client.get(endpoint).json()["data"] == data["report"]
    assert not recalculated


def test_binding_endpoint_and_empty_years_do_not_replay_wallet(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    service = TaxMethodologyService(store)

    def unexpected(*args, **kwargs):
        pytest.fail("No full report or wallet replay expected")

    monkeypatch.setattr(WalletFifoPreviewService, "replay", unexpected)
    assert all(r.filing_status == "empty" for r in service.bmf_filing_readiness().years)
    for row in service.bmf_closure_backlog().years:
        assert row.status == "empty" and row.blocker_items_count == 0
        assert [item.blocker_type for item in row.items] == ["no_tax_year_activity"]
    monkeypatch.setattr(TaxMethodologyService, "bmf_filing_readiness", unexpected)
    monkeypatch.setattr(TaxMethodologyService, "report", unexpected)
    result = TestClient(create_app(store)).get("/api/v1/tax-methodology/bmf-filing-readiness-inputs")
    assert result.status_code == 200
    digest, run_id = current_filing_binding(store)
    assert result.json()["data"] == {
        "input_binding_sha256": digest, "latest_tax_run_id": run_id,
    }
    assert not list(tmp_path.rglob("*.json"))


def test_active_years_use_one_full_wallet_history(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    _import(
        store,
        "2025-12-01T10:00:00Z,BTC,1,buy,EUR,10\n"
        "2026-04-01T10:00:00Z,BTC,-1,sell,EUR,14\n",
    )
    TaxService(store).rebuild_fifo()
    calls = []
    replay = WalletFifoPreviewService.replay

    def track(self, **kwargs):
        calls.append(kwargs)
        return replay(self, **kwargs)

    monkeypatch.setattr(WalletFifoPreviewService, "replay", track)
    service = TaxMethodologyService(store)
    years = {row.year: row for row in service.bmf_filing_readiness().years}
    assert [2025, 2026] == [y for y, row in years.items() if row.filing_status != "empty"]
    assert len(calls) == 1
    assert calls[0]["split_swap_values"] is True and calls[0].get("as_of") is None
    assert years[2026].taxable_private_disposals_eur == Decimal("4")
    assert years[2026] == service.bmf_filing_readiness(year=2026).years[0]


@pytest.mark.parametrize("view", ["bmf_filing_readiness", "bmf_closure_backlog"])
def test_open_inflow_uses_the_same_bound_provenance_for_the_annual_appendix(tmp_path, monkeypatch, view):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    store.add_canonical_events([
        CanonicalEventCreate(
            source="binance", event_time=datetime(2024, 1, 2, tzinfo=timezone.utc),
            event_type="transfer", asset="JUP", quantity=Decimal("10"),
            account="Spot", tx_id="synthetic-without-evidence",
        )
    ])
    TaxService(store).rebuild_fifo()
    calls = []
    original = WalletFifoPreviewService._provenance_closure

    def track(self, year, *, limit=500, preview=None):
        calls.append((year, limit, preview is not None))
        return original(self, year, limit=limit, preview=preview)

    monkeypatch.setattr(WalletFifoPreviewService, "_provenance_closure", track)
    service = TaxMethodologyService(store)
    row = getattr(service, view)(year=2024).years[0]
    assert not row.bmf_ready
    assert calls == [(2024, 500, True)]
    appendix = service.tax_years.bmf_closure_appendix(2024)
    assert calls == [(2024, 500, True)]
    independent = TaxYearService(store).bmf_closure_appendix(2024)
    assert appendix.items == independent.items
    assert appendix.status == independent.status
    assert calls[-1] == (2024, 500, False)


def test_large_provenance_preview_reuses_only_bound_complete_history(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    store.add_canonical_events([
        CanonicalEventCreate(
            source="binance", event_time=datetime(2024, 1, 2, tzinfo=timezone.utc),
            event_type="transfer", asset="JUP", quantity=Decimal("10"),
            account="Spot", tx_id="synthetic-last-inflow",
        )
    ])
    wallet = WalletFifoPreviewService(store, shared_preview_cache=False, share_year_replay=True)
    state = wallet.replay(split_swap_values=True)
    last, = state.transfer_traces
    state.transfer_traces = [
        last.model_copy(update={"tx_id": f"previous-{i}", "status": "matched"})
        for i in range(1000)
    ] + [last]
    replays = []

    def replay(**kwargs):
        replays.append(kwargs)
        return state

    monkeypatch.setattr(wallet, "replay", replay)
    display = wallet.preview(year=2024)
    assert len(display.transfer_traces) == 1000 and display.transfer_traces_count == 1001
    complete = wallet._provenance_preview(2024, display)
    assert complete.transfer_traces[-1] == last and len(complete.transfer_traces) == 1001
    assert len(display.transfer_traces) == 1000 and len(replays) == 1

    # A cached display without a bound chronology must be replayed independently.
    unbound = WalletFifoPreviewService(store, shared_preview_cache=False, share_year_replay=True)
    monkeypatch.setattr(unbound, "replay", replay)
    assert unbound._provenance_preview(2024, display).transfer_traces[-1] == last
    assert len(replays) == 2 and replays[-1]["split_swap_values"] is True
    cutoff = datetime(2024, 12, 31, tzinfo=timezone.utc)
    wallet._provenance_preview(2024, display.model_copy(update={"as_of": cutoff}))
    assert len(replays) == 3 and replays[-1]["as_of"] == cutoff

    # All three checks apply equally to a replay that was already available.
    for changes in (
        {"transfer_traces_count": 1002},
        {"unresolved_inbound_provenance_count": 0},
        {"transfer_traces": [last, *display.transfer_traces[1:]]},
    ):
        with pytest.raises(ValueError, match="FIFO-Vorschau"):
            wallet._provenance_preview(2024, display.model_copy(update=changes))
    assert len(replays) == 3
    _import(store, "2024-06-03T10:00:00Z,BTC,1,buy,EUR,20\n")
    with pytest.raises(ValueError, match="filing_readiness_inputs_changed"):
        wallet._provenance_preview(2024, display)


def test_price_gaps_block_methodology_without_inventing_a_missing_transfer(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    _import(
        store,
        "2024-11-30T12:00:00Z,JUP,2,buy,EUR,6\n"
        "2024-12-01T12:00:00Z,JUP,-2,sell,SOL,10\n"
        "2025-01-03T12:00:00Z,SOL,-6,sell,EUR,24\n",
    )
    TaxService(store).rebuild_fifo()
    service = TaxMethodologyService(store)
    for year in [2024, 2025]:
        report = service.report(year, include_gain_evidence=False)
        gaps = {gap.code: gap for gap in report.gaps}
        assert gaps["fifo_valuation_pending"].count == 1
        assert gaps["fifo_valuation_pending"].blocks_bmf_ready
        assert "Teilsummen" in gaps["fifo_valuation_pending"].message
        assert "wallet_fifo_preview_unmatched" not in gaps
        assert "wallet_fifo_evidence_overlay_ok" not in gaps
        row = service.bmf_filing_readiness(year=year).years[0]
        assert row.filing_status == "blocked" and not row.bmf_ready
        assert "fifo_valuation_pending" in row.blocking_gap_codes
        assert not row.can_file_with_conservative_appendix


def test_shared_replay_keeps_historical_cutoffs_separate_and_rejects_changed_events(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    _import(store, "2024-12-01T10:00:00Z,BTC,1,buy,EUR,10\n")
    service = WalletFifoPreviewService(store, shared_preview_cache=False, share_year_replay=True)
    full = service.preview(year=2024)
    previous = service.preview(year=2024, as_of=datetime(2024, 10, 1, tzinfo=timezone.utc))
    assert full.lots_count == 1
    assert previous.lots_count == 0
    _import(store, "2025-01-03T10:00:00Z,BTC,1,buy,EUR,20\n")
    with pytest.raises(ValueError, match="filing_readiness_inputs_changed"):
        service.preview(year=2025)


def test_mutated_invalid_or_stale_snapshot_must_not_determine_live_values(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    service = TaxMethodologyService(store)
    monkeypatch.setattr(service, "_available_years", lambda: [2025])
    latest = service.write_bmf_filing_readiness_snapshot(
        output_dir=tmp_path / "var" / "bmf_filing_readiness",
    )
    content = latest.read_bytes()
    assert service._archived_filing_report() is not None
    mutated = json.loads(content)
    mutated["years"][0]["taxable_private_disposals_eur"] = "999999"
    latest.write_text(json.dumps(mutated, indent=2, ensure_ascii=False), encoding="utf-8")
    assert service.current_filing_readiness().years[0].taxable_private_disposals_eur == 0
    # The input digest covers the ledger. It cannot certify a changed EUR total.
    archive = next(latest.parent.glob("*Z_*_bmf_filing_readiness_*.json"))
    archive.write_bytes(latest.read_bytes())
    assert service.current_filing_readiness().years[0].taxable_private_disposals_eur == 0
    archive.write_bytes(content)
    latest.write_bytes(b"corrupt")
    assert service.current_filing_readiness().years[0].taxable_private_disposals_eur == 0
    latest.write_bytes(content)
    store.upsert_admin_setting(AdminSettingWrite(key="test.synthetic", value_json='"different"'))
    assert service._archived_filing_report() is None
    fresh = service.current_filing_readiness()
    assert fresh.input_binding_sha256 != mutated["input_binding_sha256"]
    assert fresh.input_binding_sha256 == current_filing_binding(store)[0]
    assert latest.read_bytes() == content


def test_live_report_refreshes_open_year_on_berlin_rollover_without_rewriting_snapshot(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    service = TaxMethodologyService(store)
    monkeypatch.setattr(service, "_available_years", lambda: [2025, 2026, 2027])
    called = []

    def eligible(year, **kwargs):
        called.append(year)
        return SimpleNamespace(gaps=[], status="ok", bmf_ready=True)

    monkeypatch.setattr(service, "report", eligible)
    monkeypatch.setattr(service, "_now", lambda: "2026-12-31T22:59:59+00:00")
    latest = service.write_bmf_filing_readiness_snapshot(output_dir=tmp_path / "var" / "bmf_filing_readiness")
    original = latest.read_bytes()
    assert json.loads(original)["blocked_years"] == [2026, 2027]
    called.clear()
    monkeypatch.setattr(service, "_now", lambda: "2026-12-31T23:00:00+00:00")
    current = service.current_filing_readiness()
    assert current.ready_years == [2025, 2026] and current.blocked_years == [2027]
    assert called == [2026]
    assert latest.read_bytes() == original


def test_current_report_checks_binding_again_after_reuse(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    service = TaxMethodologyService(store)
    monkeypatch.setattr(service, "_available_years", lambda: [2025])
    service.write_bmf_filing_readiness_snapshot(output_dir=tmp_path / "var" / "bmf_filing_readiness")
    bindings = iter([current_filing_binding(store), ("0" * 64, None)])
    monkeypatch.setattr(filing_binding, "current_filing_binding", lambda _store: next(bindings))
    with pytest.raises(ValueError, match="filing_readiness_inputs_changed"):
        service.current_filing_readiness()
    bindings = iter([current_filing_binding(store), ("0" * 64, None)])
    response = TestClient(create_app(store)).get("/api/v1/tax-methodology/bmf-filing-readiness")
    assert response.status_code == 409
    assert response.json()["errors"][0]["code"] == "filing_readiness_inputs_changed"
    assert response.json()["data"] is None
