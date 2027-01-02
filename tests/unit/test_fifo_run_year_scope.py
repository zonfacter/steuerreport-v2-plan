"""Default periods of wallet comparisons and BMF staging must follow the cutoff."""

from datetime import datetime, timezone
from decimal import Decimal

from fastapi.testclient import TestClient
import pytest
from pydantic import ValidationError

from steuerreport_v2.api.app import create_app
from steuerreport_v2.contracts.bmf_fifo_staging import BmfFifoStagingRunRequest
from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.wallet_fifo_runs import WalletFifoParallelRunRequest
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain import bmf_fifo_staging, wallet_fifo_runs
from steuerreport_v2.domain.bmf_fifo_staging import BmfCombinedFifoStagingService
from steuerreport_v2.domain.tax import TaxService
from steuerreport_v2.domain.wallet_fifo_runs import WalletFifoParallelRunService


@pytest.fixture(params=["wallet", "staging"])
def fifo_run(request, tmp_path):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    directory = tmp_path / "reports"
    if request.param == "wallet":
        return WalletFifoParallelRunService(store, artifact_root=directory), WalletFifoParallelRunRequest
    return BmfCombinedFifoStagingService(store, artifact_root=directory), BmfFifoStagingRunRequest


def test_default_period_follows_current_berlin_year(fifo_run, monkeypatch):
    service, request_type = fifo_run

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2032, 12, 31, 23, 5, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(wallet_fifo_runs, "datetime", Clock)
    monkeypatch.setattr(bmf_fifo_staging, "datetime", Clock)
    report = service.run(request_type())
    assert report.years == list(range(2021, 2034))
    assert report.as_of == Clock.now(timezone.utc)
    assert service.latest().years == report.years


def test_default_period_respects_exact_historical_cutoff_and_preserves_old_artifacts(fifo_run):
    service, request_type = fifo_run
    cutoff = datetime(2024, 12, 31, 23, 0, tzinfo=timezone.utc)
    explicit = service.run(request_type(years=[2024, 2022], as_of=cutoff))
    assert explicit.years == [2022, 2024]
    assert explicit.as_of == cutoff
    artifacts = {
        file: file.read_bytes() for file in service.artifact_root.rglob("*")
        if file.is_file() and (explicit.run_id in file.parts or file.stem == explicit.run_id)
    }
    assert artifacts
    request = request_type(as_of=cutoff)
    if isinstance(service, WalletFifoParallelRunService):
        assert service.find_reusable_run(request) is None
    report = service.run(request)
    assert report.years == [2021, 2022, 2023, 2024, 2025]
    assert report.as_of == cutoff
    if isinstance(service, WalletFifoParallelRunService):
        assert service.find_reusable_run(request).run_id == report.run_id
    assert all(path.read_bytes() == content for path, content in artifacts.items())


def test_api_default_period_contains_only_trades_through_the_cutoff(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    store.add_canonical_events([
        CanonicalEventCreate(
            source="binance", account="Spot", event_type="trade",
            event_time=datetime(2024, 12, 31, hour, minute, tzinfo=timezone.utc),
            asset="BTC", quantity=Decimal(quantity),
            quote_asset="EUR", quote_quantity=Decimal(amount),
        )
        for hour, minute, quantity, amount in [(22, 30, 2, 20), (23, 1, -1, 15), (23, 6, -1, 30)]
    ])
    TaxService(store).rebuild_fifo()
    client = TestClient(create_app(store))
    cutoff = {"as_of": "2024-12-31T23:05:00Z"}
    for endpoint in ("wallet-fifo-runs", "bmf-combined-fifo-staging/run"):
        response = client.post("/api/v1/tax/" + endpoint, json=cutoff)
        assert response.status_code == 200, response.text
        report = response.json()["data"]
        assert report["years"] == [2021, 2022, 2023, 2024, 2025]
        if endpoint == "wallet-fifo-runs":
            final = report["year_results"][-1]
            assert final["year"] == 2025
            assert Decimal(final["global_gain_loss_eur"]) == Decimal(final["wallet_gain_loss_eur"]) == 5
        else:
            final = report["year_rows"][-1]
            assert final["year"] == 2025
            assert Decimal(final["active_global"]["gain_loss_eur"]) == 5
            assert Decimal(final["active_wallet"]["gain_loss_eur"]) == 5


def test_prior_and_invalid_cutoffs_remain_separate(fifo_run):
    service, request_type = fifo_run
    cutoff = datetime(2019, 8, 1, tzinfo=timezone.utc)
    assert service.run(request_type(as_of=cutoff)).years == [2019]
    with pytest.raises(ValidationError):
        request_type(years=[])
    with pytest.raises(ValueError, match="Steuerjahr"):
        service.run(request_type(years=[2021], as_of=cutoff))
    with pytest.raises(ValueError, match="Steuerjahr"):
        service.run(request_type(as_of=datetime(2008, 1, 1, tzinfo=timezone.utc)))
    with pytest.raises(ValueError, match="Zukunft"):
        service.run(request_type(as_of=datetime(2099, 1, 1, tzinfo=timezone.utc)))
