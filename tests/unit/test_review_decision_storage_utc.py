from datetime import UTC, datetime

import duckdb
import pytest

from steuerreport_v2.contracts.review import ReviewDecision, ReviewDecisionCreate
from steuerreport_v2.db import duckdb_store
from steuerreport_v2.db.duckdb_store import DuckDbStore

CREATED = datetime(2025, 6, 13, 0, 0, 0, 123456, tzinfo=UTC)
UPDATED = datetime(2025, 6, 13, 0, 0, 1, 654321, tzinfo=UTC)


@pytest.fixture(params=["UTC", "Europe/Berlin"])
def store_with_ambient_timezone(tmp_path, monkeypatch, request) -> DuckDbStore:
    driver_connect = duckdb.connect

    def connect(*args, **kwargs):
        # Emulate the ambient driver timezone before handing the connection to
        # the store. Its managed setup must still take precedence.
        con = driver_connect(*args, **kwargs)
        con.execute("set TimeZone = ?", [request.param])
        return con

    monkeypatch.setattr(duckdb, "connect", connect)
    return DuckDbStore(tmp_path / "review-decisions.duckdb")


def test_review_write_and_edit_store_the_same_instants_as_the_payload(store_with_ambient_timezone, monkeypatch):
    store = store_with_ambient_timezone
    timestamps = iter((CREATED, UPDATED))

    class DecisionClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return next(timestamps).astimezone(tz)

    monkeypatch.setattr(duckdb_store, "datetime", DecisionClock)
    decision = store.add_review_decision(ReviewDecisionCreate(
        decision_type="synthetic", scope="synthetic", title="Synthetic review", rationale="Synthetic original",
    ))
    updated = store.update_review_decision(decision.model_copy(update={"rationale": "Synthetic amendment"}))

    with store.connect() as con:
        payload, created_at, updated_at = con.execute(
            "select payload_json, created_at, updated_at from review_decisions where id=?",
            [decision.decision_id],
        ).fetchone()

    assert updated.created_at == CREATED and updated.updated_at == UPDATED
    assert ReviewDecision.model_validate_json(payload) == updated
    assert (created_at, updated_at) == (CREATED.replace(tzinfo=None), UPDATED.replace(tzinfo=None))


def test_initialized_read_snapshot_casts_aware_parameters_in_utc(store_with_ambient_timezone):
    store = store_with_ambient_timezone
    old_column = datetime(2025, 6, 13, 2, 0, 0, 123456)
    old_record = ReviewDecision(
        decision_id="synthetic-legacy", decision_type="synthetic", scope="synthetic", title="Synthetic legacy review",
        rationale="Synthetic historical timestamp mismatch", created_at=CREATED,
    ).model_dump_json()
    with store.connect() as con:
        con.execute("insert into review_decisions values (?, ?, ?, ?)",
                    ["synthetic-legacy", old_record, old_column, None])
    before = store.path.read_bytes()

    with store.read_initialized_snapshot() as snapshot, snapshot.connect() as con:
        zone, timestamp = con.execute("select current_setting('TimeZone'), cast(? as timestamp)", [CREATED]).fetchone()
        preserved = con.execute("select payload_json, created_at from review_decisions").fetchall()

    assert (zone, timestamp) == ("UTC", CREATED.replace(tzinfo=None))
    assert preserved == [(old_record, old_column)]
    assert store.path.read_bytes() == before
