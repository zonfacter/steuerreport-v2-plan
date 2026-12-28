"""Optionale CodSpeed-Messung mit lokal erzeugten, synthetischen Datensätzen."""
import pytest

from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.ai_changes import _fingerprint
from steuerreport_v2.domain.workspace import WorkspaceService


@pytest.fixture
def synthetic_store(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    with store.connect() as con:
        con.execute("""
            insert into price_ledger
            select 'sample-' || i, 'DEMO', 1 + i / 1000,
                   timestamp '2025-01-01' + i * interval '1 minute',
                   'synthetic', 1, timestamp '2025-02-01'
            from range(12000) as t(i)
        """)
    return store


def test_annual_dashboard(benchmark, synthetic_store):
    service = WorkspaceService(synthetic_store)

    def evaluate():
        result = service.status(2025, include_dashboard_sources=True)
        assert not result.final_available and result.events_count == 0

    benchmark(evaluate)


def test_input_binding(benchmark, synthetic_store):
    with synthetic_store.connect() as con:
        expected = _fingerprint(con)

        def evaluate():
            assert _fingerprint(con) == expected

        benchmark(evaluate)
