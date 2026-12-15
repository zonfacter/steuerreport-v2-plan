"""Trennung von Hotspot-Ausschüttungen und Delegationen, nur mit Testdaten."""

from copy import deepcopy
from datetime import datetime
from decimal import Decimal
import json

import pytest

from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.helium_claims import claim_source, pending_delegations
from steuerreport_v2.domain.pipeline import PipelineService
from steuerreport_v2.domain.review import ReviewService
from steuerreport_v2.importers.csv_raw_importer import CsvRawImporter

# Öffentliche Programme laut Helium-Protokoll. Keine Wallet-Adressen.
SUB = "hdaoVTCqhfHHo75XdAMxBKdUqvq1i5bF23sisBqVgGR"
LAZY = "1azyuavdMyvsivtNxPoz6SucD18eDHeXzFCUPq5XU7w"
MINT = {
    "IOT": "iotEVVZLEywoTn1QdwNPddxPWszn3zFhEot3MfL9fns",
    "MOBILE": "mb1eu7TzEc71KxDpsmsKoucSSuuoGLv1drys1oP2jh6",
}


def _reward(asset, subtype, qty, *, nested=False):
    year = 2025 if asset == "HNT" else 2024
    sig = f"synthetic-{asset}-{subtype}"
    when = f"{year}-03-20T14:00:00+00:00"
    delegating = subtype == "delegation"
    instruction = (
        "ClaimRewardsV1" if asset == "HNT" else "ClaimRewardsV0"
    ) if delegating else "DistributeCompressionRewardsV0"
    program = SUB if delegating else LAZY
    entry = {
        "timestamp_utc": when, "event_type": "reward", "asset": asset,
        "quantity": str(qty), "side": "in", "tx_id": sig, "wallet_address": "fixture",
    }
    if nested:
        entry.update(
            event_type="token_transfer", defi_label="staking",
            raw_row=repr({
                "blockTime": int(datetime.fromisoformat(when).timestamp()),
                "meta": {
                    "err": None, "logMessages": [
                        f"Program {program} invoke [1]", f"Program log: Instruction: {instruction}",
                        f"Program {program} success",
                    ],
                    "fee": 0, "preBalances": [1, 0, 0], "postBalances": [1, 0, 0],
                    "preTokenBalances": [],
                    "postTokenBalances": [{
                        "accountIndex": 2, "owner": "fixture", "mint": MINT[asset],
                        "uiTokenAmount": {"amount": str(qty * 10**6), "decimals": 6},
                    }],
                },
                "transaction": {
                    "signatures": [sig], "message": {"accountKeys": [
                        {"pubkey": "fixture", "signer": True}, {"pubkey": program, "signer": False},
                        {"pubkey": "fixture-token", "signer": False},
                    ], "instructions": [{"programId": program}]},
                },
            }),
        )
    else:
        entry.update(program_ids=f"token-program|{program}",
                     instruction_labels=f"Transfer|{instruction}|TransferV0")
    return entry


def _insert(store, asset, mining, rows, *, chain_first=False):
    year = 2025 if asset == "HNT" else 2024
    operations = [
        ("helium", [{
            "time": f"{year}-03-01T00:00:00Z", "asset": asset,
            "amount": str(mining), "type": "mining", "quote_asset": "EUR",
            "quote_quantity": "10", "account": "legacy",
        }]),
        ("solana_rpc", rows),
    ]
    if chain_first:
        operations.reverse()
    for source, inputs in operations:
        CsvRawImporter(store).import_rows(
            source=source, filename=source + ".csv", file_hash=source, rows=inputs,
        )


def _summary(store):
    with store.connect() as con:
        events = con.execute(
            "select tx_id, event_type, quantity from canonical_events where source='solana_rpc' order by 1"
        ).fetchall()
        derived = con.execute(
            "select e.event_type, l.quantity_total from tax_lots l join canonical_events e "
            "on l.source_event_id=e.event_id order by 1, 2"
        ).fetchall()
        raw = con.execute("select raw_object_id, payload_json from raw_objects order by 1").fetchall()
        ledger = con.execute(
            "select e.tx_id, b.delta_quantity from balance_ledger b join canonical_events e using(event_id) "
            "where e.source='solana_rpc' order by 1, 2"
        ).fetchall()
    return events, derived, raw, ledger


@pytest.mark.parametrize("asset,nested", [("HNT", False), ("IOT", True), ("MOBILE", True)])
def test_protect_delegation_when_annual_totals_match(tmp_path, asset, nested):
    store = DuckDbStore(tmp_path / "check.duckdb")
    reward = _reward(asset, "delegation", 3, nested=nested)
    hotspot = _reward(asset, "distribution", 100, nested=nested)
    _insert(store, asset, 100, [reward, hotspot], chain_first=nested)
    svc = PipelineService(store)
    svc.rebuild_all()
    before = _summary(store)
    svc.rebuild_all()
    assert _summary(store) == before
    events, lots, raw, ledger = before
    expected = ("unknown", 0) if asset == "HNT" else ("transfer", 100)
    assert events == [(reward["tx_id"], "reward", 3), (hotspot["tx_id"], *expected)]
    assert lots == [("mining", 100), ("reward", 3)]
    assert len(raw) == 3 and sum(reward["tx_id"] in obj for _, obj in raw) == 1
    assert (reward["tx_id"], Decimal(3)) in ledger


@pytest.mark.parametrize("amount,other,skip", [(100, 40, True), (80, 20, False)])
def test_delegation_never_helps_or_prevents_hotspot_match(tmp_path, amount, other, skip):
    store = DuckDbStore(tmp_path / "sample.duckdb")
    a = _reward("HNT", "delegation", other)
    b = _reward("HNT", "distribution", amount)
    _insert(store, "HNT", 100, [b, a])
    PipelineService(store).rebuild_all()
    events, lots, raw, _ = _summary(store)
    assert events[0] == (a["tx_id"], "reward", other)
    assert events[1] == (b["tx_id"], "unknown" if skip else "reward", 0 if skip else amount)
    assert len(lots) == (2 if skip else 3)
    assert sorted(str(json.loads(payload).get("quantity")) for _, payload in raw) == sorted(
        [str(amount), str(other), "None"]
    )


def _source(p, *, owner="fixture", signature=None, qty=3):
    return claim_source(
        datetime.fromisoformat(p["timestamp_utc"]).replace(tzinfo=None),
        p["asset"], Decimal(qty), signature or p["tx_id"], owner, json.dumps(p),
    )


@pytest.mark.parametrize("asset,nested", [("HNT", False), ("IOT", True), ("MOBILE", True)])
def test_claim_origin_is_bound_to_source_and_wallet(asset, nested):
    p = _reward(asset, "delegation", 3, nested=nested)
    assert _source(p) == "delegation"
    assert _source(p, owner="unrelated-wallet") == "unknown"
    assert _source(p, qty=2) == "unknown"
    assert _source(p, signature="unrelated-tx") == "unknown"
    assert _source({**p, "timestamp_utc": p["timestamp_utc"][:19]}) == "unknown"
    assert _source({**p, "side": "out"}) == "unknown"
    assert _source(_reward(asset, "distribution", 3, nested=nested)) == "hotspot"


@pytest.mark.parametrize("change", [
    {"program_ids": SUB}, {"program_ids": LAZY.lower()}, {"program_ids": None},
    {"instruction_labels": "ClaimRewardsV1|DistributeCompressionRewardsV0"},
    {"instruction_labels": "not-DistributeCompressionRewardsV0"},
    {"instruction_labels": ["Transfer"]}, {"program_ids": [LAZY, SUB]},
    {"event_type": "trade"}, {"asset_address": "foreign"},
    {"logMessages": ["Program log: Instruction: ClaimRewardsV1"]},
    {"reward_instruction_logs": "ClaimRewardsV1"},
    {"raw_row": "unlesbar"}, {"raw_row": {}}, {"quantity": "NaN"},
])
def test_partial_or_mixed_source_is_not_silently_removed(change):
    row = _reward("HNT", "distribution", 3)
    assert _source({**row, **change}) == "unknown"


def test_revalidate_rpc_wrapper_and_native_amount():
    import ast

    row = _reward("IOT", "distribution", 3, nested=True)
    tx = ast.literal_eval(row["raw_row"])
    assert _source({**row, "raw_row": json.dumps(tx)}) == "hotspot"
    for path, value in (
        (("transaction", "signatures", 0), "unrelated-tx"),
        (("blockTime",), tx["blockTime"] + 1),
        (("meta", "err"), "failed"),
        (("meta", "logMessages", 2), "Program caution: failed"),
        (("transaction", "message", "instructions", 0, "programId"), SUB),
        (("meta", "postTokenBalances", 0, "owner"), "other"),
        (("meta", "postTokenBalances", 0, "mint"), MINT["IOT"].lower()),
        (("meta", "postTokenBalances", 0, "uiTokenAmount", "amount"), "1"),
        (("meta", "logMessages"), ["Program log: Instruction: ClaimRewardsV0"]),
    ):
        changed = deepcopy(tx)
        item = changed
        for key in path[:-1]:
            item = item[key]
        item[path[-1]] = value
        assert _source({**row, "raw_row": changed}) == "unknown"


def test_old_rule_does_not_spread_to_other_years(tmp_path):
    store = DuckDbStore(tmp_path / "year.duckdb")
    reward = _reward("HNT", "distribution", 5)
    reward["timestamp_utc"] = "2026-03-20T14:00:00+00:00"
    inp = CsvRawImporter(store)
    for name, row in [("helium", {
        "type": "mining", "asset": "HNT", "amount": "5", "time": "2026-03-10T00:00:00Z",
    }), ("solana_rpc", reward)]:
        batch = inp.import_rows(source=name, filename=name + ".csv", file_hash=name, rows=[row])
        PipelineService(store).rebuild_after_import(batch.batch_id)
    assert _summary(store)[0] == [(reward["tx_id"], "reward", 5)]


def test_old_wrapped_mint_alone_does_not_override_conflicting_evidence():
    row = _reward("IOT", "distribution", 3, nested=True)
    when = datetime.fromisoformat(row["timestamp_utc"])
    for asset, kind in [
        (MINT["IOT"].upper(), "hotspot"), ("MOBILE", "unknown"), (MINT["IOT"].lower(), "unknown"),
    ]:
        payload = json.dumps({**row, "asset": asset})
        assert claim_source(when, "IOT", Decimal(3), row["tx_id"], "fixture", payload) == kind
    assert _source({**row, "program_ids": SUB, "instruction_labels": "ClaimRewardsV0"}) == "unknown"
    assert _source({**row, "program_ids": None}) == "unknown"


def _partial(store, source, tag, row):
    batch = CsvRawImporter(store).import_rows(
        source=source, filename=tag + ".csv", file_hash=tag, rows=[row],
    )
    PipelineService(store).rebuild_after_import(batch.batch_id)
    return batch.batch_id


@pytest.mark.parametrize("extra,carried", [(5, True), (35, False)])
def test_partial_reimport_rechecks_previously_neutralised_claims(tmp_path, extra, carried):
    store = DuckDbStore(tmp_path / "year-batches.duckdb")
    _partial(store, "helium", "mining", {
        "type": "mining", "asset": "HNT", "time": "2025-03-10T00:00:00Z", "amount": "100",
    })
    first = _reward("HNT", "distribution", 100)
    _partial(store, "solana_rpc", "start", first)
    assert _summary(store)[0] == [(first["tx_id"], "unknown", 0)]
    addition = {**_reward("HNT", "distribution", extra), "tx_id": "second-receipt"}
    second = _partial(store, "solana_rpc", "next", addition)
    _partial(store, "solana_rpc", "delegated", _reward("HNT", "delegation", 1))
    before = _summary(store)
    assert len(before[2]) == 4
    assert sum(amt for _, code, amt in before[0] if code == "reward") == (1 if carried else 101 + extra)
    PipelineService(store).rebuild_after_import(second)
    assert _summary(store) == before
    PipelineService(store).rebuild_all()
    assert _summary(store) == before


def test_identical_year_total_for_multiple_wallets_is_not_proof(tmp_path):
    store = DuckDbStore(tmp_path / "accounts.duckdb")
    first = _reward("HNT", "distribution", 40)
    next_wallet = {**_reward("HNT", "distribution", 60), "wallet_address": "second-wallet", "tx_id": "abc"}
    _insert(store, "HNT", 100, [first, next_wallet])
    PipelineService(store).rebuild_all()
    assert all(t == "reward" for _, t, _ in _summary(store)[0])


def test_non_blocking_review_summarizes_coexisting_mining_and_claims(tmp_path):
    store = DuckDbStore(tmp_path / "overlap.duckdb")
    _partial(store, "helium", "monthly", {
        "type": "mining", "asset": "HNT", "amount": "5", "time": "2026-03-10T00:00:00Z",
    })
    row = _reward("HNT", "distribution", 5)
    del row["program_ids"], row["instruction_labels"]
    row.update(
        timestamp_utc="2026-03-12T08:00:00Z", event_type="token_transfer",
        reward_instruction_detected="True",
        reward_instruction_logs="['Program log: Instruction: DistributeCompressionRewardsV0']",
    )
    _partial(store, "solana_rpc", "chain", row)
    _partial(store, "solana_rpc", "chain-next", {**row, "tx_id": "another", "quantity": "1"})
    _partial(store, "solana_rpc", "delegation", {
        **_reward("HNT", "delegation", 3), "timestamp_utc": "2026-03-12T08:10:00Z",
    })
    before = _summary(store)
    issues = [i for i in ReviewService(store).gate().issues if i.code == "helium_mining_claim_overlap"]
    issue, = issues
    assert issue.tax_year == 2026 and not issue.blocks_export
    assert issue.severity == "medium"
    assert issue.scope == "helium:claims:asset:HNT:year:2026"
    assert "2" in issue.message and "6 HNT" in issue.message and "5 HNT" in issue.message
    assert all(ref not in issue.message for ref in ("fixture", "another", "synthetic-"))
    assert _summary(store) == before
    assert len(before[0]) == 3 and all(t == "reward" for _, t, _ in before[0])


def test_delegation_alone_with_mining_does_not_produce_hotspot_warning(tmp_path):
    store = DuckDbStore(tmp_path / "no-overlap.duckdb")
    _insert(store, "HNT", 3, [_reward("HNT", "delegation", 3)])
    PipelineService(store).rebuild_all()
    assert not any(i.code == "helium_mining_claim_overlap" for i in ReviewService(store).gate().issues)


def test_report_uses_berlin_year_even_for_monthly_utc_input(tmp_path):
    store = DuckDbStore(tmp_path / "december.duckdb")
    _partial(store, "helium", "monthly", {
        "type": "mining", "asset": "HNT", "amount": "7.12345678", "time": "2025-12-31T23:59:59Z",
    })
    payout = {**_reward("HNT", "distribution", 8), "timestamp_utc": "2026-01-02T10:00:00Z"}
    _partial(store, "solana_rpc", "next-year", payout)
    service = ReviewService(store)
    issue, = [i for i in service.gate().issues if i.code == "helium_mining_claim_overlap"]
    assert issue.tax_year == 2026 and "7,12345678 HNT" in issue.message
    task = service._task_from_issue(issue)
    assert task.category == "reconciliation" and task.asset == "HNT" and not task.blocks_export
    assert task.action_path == "/api/v1/tax-years/2026/income-guide"
    assert "Helium" in task.title


def test_another_program_cannot_supply_a_forged_instruction_name():
    import ast

    row = _reward("IOT", "distribution", 3, nested=True)
    tx = ast.literal_eval(row["raw_row"])
    logs = tx["meta"]["logMessages"]
    logs[1:2] = ["Program Other invoke [2]", logs[1], "Program Other success"]
    assert _source({**row, "raw_row": tx}) == "unknown"


def test_repeated_input_leaves_raw_and_fifo_unchanged(tmp_path):
    store = DuckDbStore(tmp_path / "repeat.duckdb")
    _partial(store, "helium", "mining", {
        "type": "mining", "asset": "IOT", "time": "2024-02-01T10:00:00Z", "amount": "100",
    })
    _partial(store, "solana_rpc", "distribution", _reward("IOT", "distribution", 100, nested=True))
    batch = _partial(store, "solana_rpc", "delegated", _reward("IOT", "delegation", 5, nested=True))
    first = _summary(store)
    assert len(first[2]) == 3 and first[1] == [("mining", 100), ("reward", 5)]
    PipelineService(store).rebuild_after_import(batch)
    assert _summary(store) == first
    PipelineService(store).rebuild_all()
    assert _summary(store) == first


def test_documented_helium_month_keeps_its_own_reporting_year(tmp_path):
    store = DuckDbStore(tmp_path / "period.duckdb")
    _partial(store, "helium", "december", {
        "type": "mining", "asset": "HNT", "amount": "5", "time": "2025-12-31T23:59:59Z",
        "Period Start (UTC)": "01.12.25",
    })
    payout = {**_reward("HNT", "distribution", 8), "timestamp_utc": "2026-01-02T10:00:00Z"}
    _partial(store, "solana_rpc", "next-year", payout)
    assert not any(i.code == "helium_mining_claim_overlap" for i in ReviewService(store).gate().issues)


def test_archived_logs_must_be_structured_and_unambiguous():
    row = _reward("HNT", "distribution", 3)
    del row["program_ids"], row["instruction_labels"]
    row.update(event_type="token_transfer", defi_label="helium_reward")
    logs = ["Program log: Instruction: SetCurrentRewardsWrapperV1"]
    for raw in (logs, json.dumps(logs), repr(logs)):
        assert _source({**row, "logMessages": raw}) == "legacy"
    for raw in (logs[0], "prefix" + repr(logs), repr(logs + ["Program log: Instruction: ClaimRewardsV1"])):
        assert _source({**row, "logMessages": raw}) == "unknown"


@pytest.mark.parametrize("asset,suppressed,qty,year", [("IOT","transfer",3,2024),("HNT","unknown",0,2025)])
def test_old_delegation_has_advice_until_user_recalculates(tmp_path, asset, suppressed, qty, year):
    store = DuckDbStore(tmp_path / "existing.duckdb")
    _insert(store, asset, 10, [_reward(asset, "delegation", 3, nested=asset == "IOT")])
    PipelineService(store).rebuild_all()
    with store.connect() as con:
        con.execute("""update canonical_events set event_type=?,quantity=?,confidence=0.85
            where source='solana_rpc' and asset=?""", [suppressed, qty, asset])
        before = con.execute("select * from canonical_events order by all").fetchall()
        pending, = pending_delegations(con)
        assert pending.code == "helium_delegation_rebuild_pending" and "Dashboard" in pending.message
        assert not pending.blocks_export and pending.tax_year == year
        assert con.execute("select * from canonical_events order by all").fetchall() == before
    PipelineService(store).rebuild_all()
    with store.connect() as con:
        assert pending_delegations(con) == []


def test_partial_reimport_rechecks_secondary_year_and_asset_of_mixed_source(tmp_path):
    store = DuckDbStore(tmp_path / "mixed.duckdb")
    imp = CsvRawImporter(store)
    for asset, year in (("IOT", 2024), ("HNT", 2025)):
        imp.import_rows(source="helium", filename=asset + ".csv", file_hash=asset, rows=[{
            "type": "mining", "asset": asset, "time": f"{year}-03-10T00:00:00Z", "amount": "100",
        }])
    first = _reward("HNT", "distribution", 40)
    second = {**_reward("HNT", "distribution", 60), "tx_id": "other-hnt"}
    imp.import_rows(source="solana_rpc", filename="mix.csv", file_hash="mix", rows=[
        _reward("IOT", "distribution", 100), first,
    ])
    imp.import_rows(source="solana_rpc", filename="remaining.csv", file_hash="remaining", rows=[second])
    pipeline = PipelineService(store)
    pipeline.rebuild_all()
    _partial(store, "solana_rpc", "extra-iot", {
        **_reward("IOT", "distribution", 3), "tx_id": "other-iot",
    })
    actual = _summary(store)
    pipeline.rebuild_all()
    assert [row[2] for row in _summary(store)[0] if row[0] in (first["tx_id"], second["tx_id"])] == [0, 0]
    assert actual == _summary(store)


@pytest.mark.parametrize("kind", ["delegation", "distribution", "unrelated", "contradiction"])
def test_direct_solana_history_recognizes_only_proved_subdao_delegations(tmp_path, kind):
    import ast

    from steuerreport_v2.importers.solana_history_mapper import transaction_rows

    store = DuckDbStore(tmp_path / "direct.duckdb")
    original = _reward("IOT", "distribution" if kind == "distribution" else "delegation", 5, nested=True)
    tx = ast.literal_eval(original["raw_row"])
    sig, wallet = "1" * 64, "1" * 32
    tx["transaction"]["signatures"] = [sig]
    tx["transaction"]["message"]["accountKeys"][0]["pubkey"] = wallet
    tx["meta"]["postTokenBalances"][0]["owner"] = wallet
    if kind == "unrelated":
        tx["transaction"]["message"]["instructions"][0]["programId"] = LAZY
    row, = transaction_rows(wallet, sig, tx, {MINT["IOT"]: "IOT"})
    if kind == "contradiction":
        row["raw_history_record"] = "{}"
    batch = CsvRawImporter(store).import_rows(
        source="solana_rpc", filename="direct.json", file_hash="direct", rows=[row],
    )
    svc = PipelineService(store)
    for rebuild in (lambda: svc.rebuild_after_import(batch.batch_id), svc.rebuild_all):
        rebuild()
        with store.connect() as con:
            expected = "reward" if kind == "delegation" else "transfer"
            assert con.execute("select event_type,quantity from canonical_events").fetchall() == [(expected, 5)]
            assert con.execute("select sum(delta_quantity) from balance_ledger").fetchone() == (5,)
            assert pending_delegations(con) == []
