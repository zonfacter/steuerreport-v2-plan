"""Belegte interne Transfers in beiden Korrekturpfaden (Issue #100)."""

from datetime import UTC, datetime
from decimal import Decimal
import json

import pytest

from steuerreport_v2 import __version__
from steuerreport_v2.contracts.ai_changes import AiChangeDraft, AiChangePreview, AiChangeSet, AiDataQuery
from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.db.ai_corrections import digest as ai_digest, json_text
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.ai_changes import AiChangeError, AiChangeService, DERIVED_TABLES
from steuerreport_v2.domain.fifo_methods import WALLET_DEPOT_FIFO_SCOPE
from steuerreport_v2.domain.historical_prices import digest as price_digest
from steuerreport_v2.domain.history_storage import HistoryStorage
from steuerreport_v2.domain.pipeline import PipelineService
from steuerreport_v2.importers.source_history_importer import canonical_json
from test_ai_changes import approval as approve_ai, prepare as prepare_ai
from test_historical_price_workflow import BASE, approval, data, error, manual_price_request, seed
from test_historical_price_workflow import workflow as workflow
from test_verified_cex_transfers import BUY_DATES, _transfer_projection, seed_verified_cex_transfer


def use_wallet_fifo(store):
    with store.connect() as con:
        con.execute("update tax_run_summaries set fifo_method=?", [WALLET_DEPOT_FIFO_SCOPE])
    PipelineService(store).rebuild_ledgers()


def assert_transfer_preserved(store, transfer):
    outgoing, incoming, legs, flows = _transfer_projection(store, transfer)
    assert legs == [
        (outgoing.event_id, transfer.source.account, Decimal(-80)),
        (incoming.event_id, transfer.bitget_spot_account, Decimal(80)),
    ]
    assert flows == [(incoming.event_id, transfer.source.account, transfer.bitget_spot_account, "USDT", Decimal(80))]
    with store.connect() as con:
        lots = con.execute(
            """select target.acquired_at, target.quantity_remaining, target.cost_basis_eur_total, origin.source_event_id
               from tax_lots target join tax_lots origin on origin.lot_id = target.origin_lot_id
               where target.asset = 'USDT' and target.pool_id = ? and target.quantity_remaining > 0
               order by target.acquired_at""",
            [f"bitget:{transfer.bitget_spot_account}"],
        ).fetchall()
    assert lots == [
        (BUY_DATES[0].replace(tzinfo=None), Decimal(50), Decimal(45), transfer.acquisitions[0].event_id),
        (BUY_DATES[1].replace(tzinfo=None), Decimal(30), Decimal(24), transfer.acquisitions[1].event_id),
    ]


def financial_state(store):
    tables = ("raw_import_batches", "raw_objects", "canonical_events", "review_decisions",
              "ai_correction_overrides", *DERIVED_TABLES)
    with store.connect() as con:
        return {name: con.execute(f"select * from {name} order by all").fetchall() for name in tables}


def original_path(store, record):
    storage = HistoryStorage(store)
    job, = [job for job in storage.jobs() if record.identity in job["_records"]]
    return storage.directory(job["id"]) / "records" / f"{job['_records'][record.identity]}.json"


def assert_original_change_rejected(store, receipt, apply_invalid, *, remove=False):
    before = financial_state(store)
    content = receipt.read_bytes()
    try:
        if remove:
            receipt.unlink()
        else:
            receipt.write_bytes(content + b"\n")
        apply_invalid()
        assert financial_state(store) == before
    finally:
        receipt.write_bytes(content)


def test_historical_price_correction_preserves_verified_transfer_and_checks_originals(workflow):
    store = workflow.store
    transfer = seed_verified_cex_transfer(store)
    seed(workflow)
    use_wallet_fifo(store)
    assert_transfer_preserved(store, transfer)

    preview = data(workflow.client.post(BASE + "/manual-previews", json=manual_price_request(workflow)))
    assert preview["prices_count"] == 1
    assert preview["verified_cex_transfer_evidence"]["sha256"]
    directory = workflow.service._directory(preview["id"])
    with DuckDbStore(directory / "calculation.prepared").read_existing_snapshot() as prepared:
        assert_transfer_preserved(prepared, transfer)
    apply_url = BASE + f"/previews/{preview['id']}/apply"
    before = financial_state(store)
    preview_path = directory / "preview.json"
    legacy = json.loads(preview_path.read_bytes())
    assert legacy["software_version"] == __version__
    legacy.pop("verified_cex_transfer_evidence")
    legacy.pop("preview_sha256")
    legacy["preview_sha256"] = price_digest(legacy)
    preview_path.chmod(0o600)
    preview_path.write_text(canonical_json(legacy), encoding="ascii")
    detail = data(workflow.client.get(BASE + "/previews/" + preview["id"], params={"include_applicability": "true"}))
    assert detail["applicability"] == "stale"
    error(workflow.client.post(apply_url, json=approval(legacy)), "historical_price_preview_stale")
    assert financial_state(store) == before

    rebuilt = data(workflow.client.post(BASE + "/manual-previews", json=manual_price_request(workflow)))
    assert rebuilt["id"] != preview["id"]
    apply_url = BASE + f"/previews/{rebuilt['id']}/apply"
    assert_original_change_rejected(store, original_path(store, transfer.outbound_record), lambda: error(
        workflow.client.post(apply_url, json=approval(rebuilt)), "historical_price_transfer_evidence_changed",
    ))
    error(workflow.client.post(apply_url, json=approval(rebuilt)), "historical_price_preview_stale")
    assert financial_state(store) == before
    assert not workflow.applied_callbacks

    fresh = data(workflow.client.post(BASE + "/manual-previews", json=manual_price_request(workflow)))
    assert fresh["id"] not in {preview["id"], rebuilt["id"]}
    assert data(workflow.client.post(BASE + f"/previews/{fresh['id']}/apply", json=approval(fresh)))["applied"]
    assert_transfer_preserved(store, transfer)


def test_ai_correction_preserves_verified_transfer_and_checks_originals(tmp_path):
    store = DuckDbStore(tmp_path / "ai.duckdb")
    transfer = seed_verified_cex_transfer(store)
    event = store.add_canonical_event(CanonicalEventCreate(
        source="fixture", account="fixture-account", event_type="trade", asset="BTC", quantity=Decimal("0.1"),
        quote_quantity=Decimal(100), quote_asset="EUR", event_time=datetime(2025, 2, 1, tzinfo=UTC),
    ))
    use_wallet_fifo(store)
    assert_transfer_preserved(store, transfer)
    service = AiChangeService(store)
    row, = service.context(AiDataQuery(kind="event", asset="BTC")).rows
    draft = AiChangeDraft(summary="Synthetische Korrektur eines separaten Bitcoin-Kaufs", changes=[{
        "kind": "event", "target_id": row.target_id, "before_sha256": row.revision,
        "patch": {"quote_quantity": "110"}, "reason": "Der synthetische Beleg bestätigt 110 EUR.",
        "evidence_ref": "fixture:unrelated-btc",
    }])
    item = prepare_ai(service, draft)
    assert item.preview["verified_cex_transfer_evidence"]["sha256"]
    path, = service._root().glob("*/preview.duckdb")
    with DuckDbStore(path).read_existing_snapshot() as prepared:
        assert_transfer_preserved(prepared, transfer)

    def apply_invalid():
        with pytest.raises(AiChangeError, match="^ai_change_transfer_evidence_changed$"):
            service.apply(item.change_set_id, approve_ai(item))
        assert service.get(item.change_set_id) == item

    before = financial_state(store)
    with store.connect() as con:
        current, = con.execute("select data_json from ai_change_sets where change_set_id=?",
                               [item.change_set_id]).fetchone()
        legacy = json.loads(current)
        assert legacy["preview"]["software_version"] == __version__
        legacy["preview"].pop("verified_cex_transfer_evidence")
        legacy["preview"].pop("preview_sha256")
        legacy["preview"]["preview_sha256"] = ai_digest(legacy["preview"])
        con.execute("update ai_change_sets set data_json=? where change_set_id=?",
                    [json_text(legacy), item.change_set_id])
    try:
        with pytest.raises(AiChangeError, match="^ai_change_preview_required$"):
            service.apply(item.change_set_id, approve_ai(AiChangeSet.model_validate(legacy)))
        assert financial_state(store) == before
    finally:
        with store.connect() as con:
            con.execute("update ai_change_sets set data_json=? where change_set_id=?", [current, item.change_set_id])

    assert_original_change_rejected(store, original_path(store, transfer.inbound_record), apply_invalid, remove=True)
    with pytest.raises(AiChangeError, match="^ai_change_preview_required$"):
        service.apply(item.change_set_id, approve_ai(item))
    assert financial_state(store) == before

    fresh = service.preview(item.change_set_id, AiChangePreview(selected_indices=[0]))
    assert fresh.preview["preview_sha256"] != item.preview["preview_sha256"]
    assert service.apply(fresh.change_set_id, approve_ai(fresh)).status == "applied"
    assert next(row for row in store.list_canonical_events() if row.event_id == event.event_id).quote_quantity == 110
    assert_transfer_preserved(store, transfer)
