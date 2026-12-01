import importlib.util
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from steuerreport_v2.contracts.prices import PricePoint, PricePointCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.price_evidence import price_point_fingerprint
from steuerreport_v2.domain.price_policy import as_utc
from steuerreport_v2.domain.valuation import PriceQualityService

SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts/import_evidence_price_package_v2.py"
SCRIPT_SPEC = importlib.util.spec_from_file_location("import_evidence_price_package_v2", SCRIPT_PATH)
assert SCRIPT_SPEC is not None and SCRIPT_SPEC.loader is not None
PRICE_PACKAGE_SCRIPT = importlib.util.module_from_spec(SCRIPT_SPEC)
SCRIPT_SPEC.loader.exec_module(PRICE_PACKAGE_SCRIPT)

UTC_MIDNIGHT = datetime(2025, 6, 13, tzinfo=UTC)
BERLIN_MIDNIGHT_UTC = UTC_MIDNIGHT.astimezone(ZoneInfo("Europe/Berlin"))
OTHER_OFFSET_MIDNIGHT_UTC = UTC_MIDNIGHT.astimezone(timezone(timedelta(hours=-3, minutes=-30)))
UTC_NAIVE = UTC_MIDNIGHT.replace(tzinfo=None)


@pytest.fixture(params=["UTC", "Europe/Berlin"])
def store_in_timezone(tmp_path, monkeypatch, request) -> DuckDbStore:
    store = DuckDbStore(tmp_path / "price-storage.duckdb")
    connect = store.connect

    def connect_in_timezone():
        con = connect()
        con.execute("set TimeZone = ?", [request.param])
        return con

    monkeypatch.setattr(store, "connect", connect_in_timezone)
    return store


def price(priced_at: datetime, source: str = "synthetic-price") -> PricePointCreate:
    return PricePointCreate(asset="HNT", price_eur=Decimal("4.125"), priced_at=priced_at, source=source)


def receipt_fingerprint(point: PricePoint) -> str:
    # Import evidence/admission reads explicitly attach UTC to ledger timestamps.
    return price_point_fingerprint(point.model_copy(update={"priced_at": as_utc(point.priced_at)}))


@pytest.mark.parametrize("instant", [UTC_MIDNIGHT, BERLIN_MIDNIGHT_UTC, OTHER_OFFSET_MIDNIGHT_UTC, UTC_NAIVE])
def test_price_write_round_trips_as_utc_naive_with_same_evidence_identity(store_in_timezone, instant):
    point = store_in_timezone.add_price_point(price(instant))
    [stored] = store_in_timezone.list_price_points()

    assert point.priced_at.isoformat() == instant.isoformat()
    assert stored.priced_at == UTC_NAIVE
    assert receipt_fingerprint(stored) == receipt_fingerprint(point)


def test_mixed_legacy_and_aware_backfill_uses_one_utc_instant(store_in_timezone):
    store = store_in_timezone
    assert store.reserve_historical_price_backfill("synthetic-utc-backfill")
    payloads = [price(instant, f"synthetic:{index}") for index, instant in enumerate(
        [UTC_MIDNIGHT, BERLIN_MIDNIGHT_UTC, OTHER_OFFSET_MIDNIGHT_UTC, UTC_NAIVE]
    )]

    created = store.prepare_price_backfill("synthetic-utc-backfill", "historical", payloads)

    stored = {point.price_id: point for point in store.list_price_points()}
    assert len(stored) == len(created) == 4
    assert {point.priced_at for point in stored.values()} == {UTC_NAIVE}
    assert all(receipt_fingerprint(stored[point.price_id]) == receipt_fingerprint(point) for point in created)


def test_exact_price_cutoff_includes_unshifted_legacy_timestamp(store_in_timezone):
    store = store_in_timezone
    point = store.add_price_point(price(UTC_NAIVE))
    after = price(UTC_NAIVE + timedelta(microseconds=1), "synthetic:later")
    store.add_price_point(after)

    for instant in (UTC_MIDNIGHT, BERLIN_MIDNIGHT_UTC, OTHER_OFFSET_MIDNIGHT_UTC, UTC_NAIVE):
        assert store.price_point_at_or_before("HNT", instant - timedelta(microseconds=1)) is None
        assert store.price_point_at_or_before("HNT", instant).price_id == point.price_id


def test_existing_price_dedup_uses_utc_naive_database_timestamp(store_in_timezone):
    store = store_in_timezone
    point = store.add_price_point(price(UTC_NAIVE))
    for instant in (UTC_MIDNIGHT, BERLIN_MIDNIGHT_UTC, OTHER_OFFSET_MIDNIGHT_UTC, UTC_NAIVE):
        assert PriceQualityService(store)._price_point_exists(asset="HNT", priced_at=instant, source=point.source)
        missing, matched, conflicts = PRICE_PACKAGE_SCRIPT.classify_existing(store, [price(instant)])
        assert not missing and len(matched) == 1 and not conflicts
