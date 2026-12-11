from decimal import Decimal

from steuerreport_v2.contracts.prices import PricePointCreate
from steuerreport_v2.domain import historical_prices as module
from steuerreport_v2.domain.historical_prices import HistoricalPriceService
from test_historical_price_recent_acceptance import AT, URL, _preview, _rewrite, _snapshot, _verified
from test_historical_price_recent_acceptance import env  # noqa: F401


def test_applicability_tracks_current_database_without_changing_originals(request, monkeypatch):
    case = request.getfixturevalue("env")
    applied = _preview(case, 1, applied=True)
    empty = _preview(case, 2, count=0)
    _rewrite(empty, status="no_prices")
    current = _preview(case, 3)
    other_current = _preview(case, 4)
    old_version = _preview(case, 5)
    legacy_calculation = _preview(case, 6)
    revision = case.service._revision()
    for preview in (current, other_current, old_version):
        version = "previous-release" if preview is old_version else module.__version__
        _rewrite(preview, software_version=version, database_revision=revision,
                 verified_cex_transfer_evidence={"version": 1, "sha256": None})
    _rewrite(legacy_calculation, software_version=module.__version__, database_revision=revision)
    original = current.path.read_bytes()
    calculate_revision = HistoricalPriceService._revision
    checks = []

    def checked_revision(service):
        checks.append(True)
        return calculate_revision(service)

    monkeypatch.setattr(HistoricalPriceService, "_revision", checked_revision)
    rows = {row["id"]: row for row in case.client.get(URL, params={"include_applicability": "true"}).json()["data"]}
    assert len(checks) == 1
    assert {key: value["applicability"] for key, value in rows.items()} == {
        applied.id: "not_applicable", empty.id: "not_applicable", current.id: "current",
        other_current.id: "current", old_version.id: "stale", legacy_calculation.id: "stale",
    }
    detail_url = URL + "/" + current.id + "?include_applicability=true"
    detail = case.client.get(detail_url)
    assert detail.status_code == 200 and detail.json()["data"]["applicability"] == "current"

    case.store.add_price_point(PricePointCreate(
        asset="SECOND", price_eur=Decimal("20.00"), priced_at=AT, source="synthetic-recent",
    ))
    before_read = _snapshot(case)
    rows = {row["id"]: row for row in case.client.get(URL, params={"include_applicability": "true"}).json()["data"]}
    assert rows[current.id]["applicability"] == "stale"
    _verified(rows[current.id], current)
    detail = case.client.get(detail_url)
    assert detail.status_code == 200 and detail.json()["data"]["applicability"] == "stale"
    assert detail.json()["data"]["preview_sha256"] == current.document["preview_sha256"]
    assert current.path.read_bytes() == original
    assert _snapshot(case) == before_read
