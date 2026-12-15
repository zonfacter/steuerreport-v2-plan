"""Health probes read committed metadata, without enabling concurrent store operations."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from steuerreport_v2.db.duckdb_store import DuckDbStore, SCHEMA_VERSION


def test_health_reads_live_committed_schema_during_other_work(tmp_path):
    store = DuckDbStore(tmp_path / "concurrent.duckdb")
    expected = store.health()
    assert expected["schema_version"] == SCHEMA_VERSION
    with ThreadPoolExecutor(max_workers=3) as pool:
        with store.connect() as writer:
            # Distinguish a real read from both a cached answer and the writer's uncommitted value.
            writer.execute("update schema_meta set value='2' where key='schema_version'")
            writer.execute("begin transaction")
            try:
                writer.execute("update schema_meta set value='1' where key='schema_version'")
                writer.execute("select * from range(3)")
                probes = [pool.submit(store.health) for _ in range(3)]
                for probe in probes:
                    assert probe.result(timeout=3) == {**expected, "schema_version": 2}
                assert writer.fetchall() == [(0,), (1,), (2,)]
            finally:
                writer.execute("rollback")
            writer.execute("update schema_meta set value=? where key='schema_version'", [str(SCHEMA_VERSION)])
        assert store.health() == expected


def test_explicit_exclusion_and_store_readers_still_wait(tmp_path):
    store = DuckDbStore(tmp_path / "exclusive.duckdb")
    expected = store.health()
    probe_started, reader_started = Event(), Event()

    def probe():
        probe_started.set()
        return store.health()

    def ordinary_reader():
        reader_started.set()
        with store.connect() as con:
            return con.execute("select 1").fetchone()

    with ThreadPoolExecutor(max_workers=2) as pool:
        with store.exclusive_access(), store.connect():
            health_waiter = pool.submit(probe)
            assert probe_started.wait(3)
            with pytest.raises(TimeoutError):
                health_waiter.result(timeout=0.15)
        assert health_waiter.result(timeout=3) == expected
        with store.connect():
            read_waiter = pool.submit(ordinary_reader)
            assert reader_started.wait(3)
            with pytest.raises(TimeoutError):
                read_waiter.result(timeout=0.15)
        assert read_waiter.result(timeout=3) == (1,)


def test_failed_probe_releases_parent_and_snapshots_keep_their_own_lifetime(tmp_path):
    store = DuckDbStore(tmp_path / "snapshot.duckdb")
    expected = store.health()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with store.connect() as parent:
            parent.execute("update schema_meta set value='invalid' where key='schema_version'")
            with pytest.raises(ValueError):
                pool.submit(store.health).result(timeout=3)
            parent.execute("update schema_meta set value=? where key='schema_version'", [str(SCHEMA_VERSION)])
            with store.connect() as child:
                assert pool.submit(store.health).result(timeout=3) == expected
                child.close()
            assert pool.submit(store.health).result(timeout=3) == expected
    for factory in (store.read_snapshot, store.read_existing_snapshot):
        with factory() as snapshot:
            assert snapshot.health() == expected
        with pytest.raises(RuntimeError, match="read_snapshot_closed"):
            snapshot.health()
