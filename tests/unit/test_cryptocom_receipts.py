"""Synthetische Beträge, Konten, Zeitpunkte und Transaktionsreferenzen."""

from datetime import datetime, timezone
from decimal import Decimal as D
import hashlib
import json
import shutil

import pytest

from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.flows import FlowService
from steuerreport_v2.domain.tax import TaxService
from steuerreport_v2.domain.tax_valuation import read_tax_valuation
from steuerreport_v2.domain.tax_wallet_fifo import WalletFifoPreviewService
from steuerreport_v2.domain.verified_cex_transfers import verified_cex_transfers
from steuerreport_v2.importers.cryptocom import active_routes, apply, preview
from steuerreport_v2.importers.cryptocom_evidence import ERC20, TRANSFER
from steuerreport_v2.importers.raw_normalizer import RawNormalizer
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder


def sha(data):
    return hashlib.sha256(data).hexdigest()


def at(hour, minute, second=0):
    return datetime(2022, 8, 8, hour, minute, second, tzinfo=timezone.utc)


def write(p, data):
    p.write_text(json.dumps(data), encoding="utf-8")


def create_receipts(tmp_path):
    p = tmp_path / "package"
    p.mkdir()
    r = dict(format="crypto-com-erc20-btc-v1", account="demo", token="MXC",
             deposit_at="2022-08-08T11:10:30+02:00", deposited="81.5", deposit_from="0x" + "1" * 40,
             swap_at="2022-08-08T11:12:34+02:00", spent="81", received_btc="0.004",
             withdrawal_at="2022-08-08T11:17:23+02:00", sent_btc="0.0039", fee_btc="0.0001",
             total_btc="0.004", destination="testOutputWallet0001",
             binance_deposit_file=sha(b"deposit"), binance_statement_file=sha(b"statement"))
    for name in ("deposit", "swap", "withdrawal"):
        data = b"\xff\xd8" + name.encode() + b"\xff\xd9"
        (p / (name + ".jpg")).write_bytes(data)
        r[name + "_image"] = sha(data)
    write(p / "receipt.json", r)
    eth_tx, btc_tx = "0x" + sha(b"erc20"), sha(b"bitcoin")
    log = dict(address=ERC20["MXC"][0], removed=False, transactionHash=eth_tx, logIndex="0x2",
               blockHash="AB", blockNumber="0x5", data=hex(815 * 10**17),
               topics=[TRANSFER, "0x" + "0"*24 + "1"*40, "0x" + "2"*64])
    block = dict(hash="AB", number="0x5", timestamp=hex(int(at(9, 10).timestamp())))
    write(p / "eth.json", {"log": log, "block": block})
    write(p / "tx.json", dict(txid=btc_tx, fee=693, status=dict(confirmed=True, block_time=int(at(9, 22).timestamp())),
                              vout=[dict(value=390000, scriptpubkey_address=r["destination"])]))
    for instrument, prices in (("MXC_USD", [(7, "0.5"), (11, "1.25")]),
                               ("BTC_EUR", [(11, "19000"), (16, "21000")])):
        candles = [dict(t=int(at(9, minute).timestamp()) * 1000, c=price, l=price, h=price, v="8")
                   for minute, price in prices]
        write(p / (instrument + ".json"), dict(code=0, method="public/get-candlestick",
              result=dict(interval="1m", instrument_name=instrument, data=candles)))
    (p / "ecb.csv").write_text(
        "KEY,TIME_PERIOD,OBS_STATUS,CURRENCY,CURRENCY_DENOM,OBS_VALUE\n"
        "EXR.D.USD.EUR.SP00.A,2022-08-08,A,USD,EUR,1.25\n", encoding="utf-8")
    return p, r, eth_tx, btc_tx


def seed(tmp_path):
    p, r, eth, btc = create_receipts(tmp_path)
    store = DuckDbStore(tmp_path / "example.duckdb")
    event = CanonicalEventCreate(
        source="pionex", account="pionex", event_type="trade", event_time=at(8, 0), asset="MXC",
        quantity="84", quote_asset="EUR", quote_quantity="42",
    )
    store.add_canonical_events([
        event,
        event.model_copy(update={"account": "other", "source": "other", "event_time": at(7, 0)}),
        event.model_copy(update={"account": "other", "source": "other", "asset": "BTC",
                                 "event_time": at(7, 1), "quantity": D("0.008")}),
    ])
    sources = [
        ("pionex", "deposit-withdraw.csv", "funding",
         {"date(UTC+0)": "2022-08-08 09:08:15", "coin": "MXC", "tx_type": "WITHDRAW",
          "amount": "83.5", "fee": "2", "txid": eth}),
        ("binance", "Binance-Deposit-History-(UTC+2).xlsx", "deposit",
         {"Time": "22-08-08 11:24:00", "Coin": "BTC", "Network": "BTC", "Address": r["destination"],
          "TXID": btc, "Amount": r["sent_btc"], "Status": "Completed"}),
        ("binance", "Binance-Transaction-History-(UTC+2).xlsx", "statement",
         {"Time": "22-08-08 11:24:24", "Account": "Spot", "Operation": "Deposit", "Coin": "BTC",
          "Change": r["sent_btc"], "User ID": "demo"}),
        ("manual-csv", "btc_opening_deposit_lots_demo.csv", "manual",
         {"account": "binance", "amount": r["sent_btc"], "asset": "BTC", "type": "deposit",
          "quote_asset": "EUR", "quote_quantity": "65", "time": "2022-08-08T11:24:00Z",
          "source_ref": btc, "tx_id": "temporary"}),
    ]
    for source, name, key, payload in sources:
        batch = store.create_import_batch_with_raw(
            ImportBatchCreate(source=source, filename=name, file_hash="sha256:" + sha(key.encode())),
            [RawObjectCreate(row_number=1, payload_json=json.dumps(payload))],
        )
        RawNormalizer(store).normalize_batch(batch.batch_id)
    return store, p


def check_state(store):
    events = store.list_canonical_events()
    route, = active_routes(store, events)
    assert len(verified_cex_transfers(store, events)) == 4
    evidence = WalletFifoPreviewService(store)._raw_evidence(route.trade.raw_object_id)
    assert evidence.payload["token"] == "MXC" and json.loads(evidence.payload["chain_proof"])["btc_output"] == 0
    assert all(isinstance(value, str) for value in evidence.payload.values())
    assert route.funding.quantity == D("-81.5") and route.funding.fee_quantity == 2
    assert route.trade.event_time == at(9, 12, 34).replace(tzinfo=None)
    assert route.credit.account == "Spot"
    assert len([e for e in events if e.asset == "BTC" and e.quantity == D("0.0039")]) == 1
    assert not [e for e in events if e.source == "manual-csv" and (e.quantity or e.quote_quantity)]
    balances = BalanceLedgerBuilder(store).rebuild()
    assert sum(e.delta_quantity for e in balances if e.asset == "MXC") == 85
    assert sum(e.delta_quantity for e in balances if e.asset == "BTC") == D("0.0119")
    assert len(FlowService(store).rebuild()) == 2
    result = TaxService(store).rebuild_fifo()
    assert not result.unmatched
    purchase, = [lot for lot in result.lots if lot.source_event_id == route.trade.event_id]
    assert purchase.cost_basis_eur_total == 81 and purchase.quantity_remaining == D("0.0039")
    assert sum(lot.quantity_remaining for lot in result.lots if lot.asset == "MXC") == 85
    by_event = {line.source_event_id: line for line in result.tax_lines}
    assert len(result.tax_lines) == 3
    assert by_event[route.trade.event_id].disposal_proceeds_eur == 76
    assert by_event[route.funding.event_id].disposal_proceeds_eur == D("0.8")
    fee = by_event[route.withdrawal.event_id]
    assert fee.lot_id == purchase.lot_id and fee.disposal_proceeds_eur == D("2.1")
    assert fee.acquisition_source_event_id == route.trade.event_id
    assert all(line.acquisition_source_event_id for line in result.tax_lines)
    entries = read_tax_valuation(store, route.trade.event_id).entries
    assert {e.swap_price_basis for e in entries} == {"given", "received"}
    assert all(e.price_origin == "import_snapshot" and e.price_reference_at == at(9, 12) for e in entries)
    assert len(next(e for e in entries if e.asset == "MXC").source_sha256) == 2
    for leg in (route.funding, route.withdrawal):
        entry, = read_tax_valuation(store, leg.event_id).entries
        assert entry.role == "fee" and entry.allocation == "transfer_service"
    return sorted(e.event_id for e in events)


def test_projection_reimport_rebuild_restore_and_delete(tmp_path):
    s, p = seed(tmp_path)
    before = s.list_canonical_events()
    route, prior = preview(s, p)
    assert prior is None and s.list_canonical_events() == before
    batch, created = apply(s, p, route.fingerprint())
    assert created
    ids = check_state(s)
    assert apply(s, p, route.fingerprint()) == (batch, False)
    for item in s.list_import_batches():
        RawNormalizer(s).normalize_batch(item.batch_id)
    assert check_state(s) == ids
    restored = DuckDbStore(shutil.copyfile(s.path, tmp_path / "restored.duckdb"))
    assert apply(restored, p, route.fingerprint()) == (batch, False)
    assert check_state(restored) == ids
    with pytest.raises(ValueError, match="zuerst entfernt"):
        s.delete_import_batch(route.credit.batch_id)
    assert s.delete_import_batch(batch)
    assert s.list_canonical_events() == before


def test_blockchain_proof_is_not_a_network_label_or_global_price_mapping(tmp_path):
    from steuerreport_v2.domain.asset_identity import AssetIdentityIndex
    from steuerreport_v2.domain.historical_prices import HistoricalPriceService

    s, p = seed(tmp_path)
    mappings = HistoricalPriceService(s).mappings()
    before = AssetIdentityIndex(s)
    route, _ = preview(s, p)
    apply(s, p, route.fingerprint())
    after = AssetIdentityIndex(s)
    assert "BTC" not in after.problems_for_mappings(mappings)
    assert before.native_assets == after.native_assets
    market = AssetIdentityIndex(s, market_exchange_columns=True)
    assert "BTC" in market.native_assets and "BTC" not in market.problems
    assert before.problems_for_mappings(mappings) == after.problems_for_mappings(mappings)
    assert "MXC" not in after.identities
    assert "MXC" not in after.market_products
    assert not any(key in json.loads(route.raw_payload()) for key in ("network", "chain", "chain_id"))


def test_receipt_prices_cover_only_the_bound_event_in_all_reports(tmp_path):
    from steuerreport_v2.domain.historical_prices import HistoricalPriceService
    from steuerreport_v2.domain.tax_years import TaxYearService
    from steuerreport_v2.domain.valuation import PriceCoverageService

    s, p = seed(tmp_path)
    record, _ = preview(s, p)
    apply(s, p, record.fingerprint())
    route, = active_routes(s, s.list_canonical_events())
    coverage = PriceCoverageService(s)
    for event, price in route.observations():
        assert coverage._has_acceptable_price(price.asset, event)
    assert not coverage.report().missing
    assert not coverage.requirements().requirements
    assert not TaxYearService(s)._payment_missing_price_groups_by_year()
    assert not HistoricalPriceService(s)._required_year_context()[0]
    with s.connect() as con:
        assert con.execute("select count(*) from price_ledger").fetchone()[0] == 0

    other = s.add_canonical_event(CanonicalEventCreate(
        source="other", event_type="trade", event_time=route.trade.event_time, asset="BTC",
        quantity="0.001", quote_asset="MXC", quote_quantity="20",
    ))
    assert not coverage._has_acceptable_price("MXC", other)
    missing, = coverage.report().missing
    requirement, = coverage.requirements().requirements
    assert missing.sample_event_ids == requirement.sample_event_ids == [other.event_id]
    assert TaxYearService(s)._payment_missing_price_groups_by_year() == {2022: 1}
    context, _ = HistoricalPriceService(s)._required_year_context()
    assert list(context.values()) == [{2022: 1}]

    with s.connect() as con:
        con.execute("update canonical_events set quote_quantity = 5 where event_id = ?", [route.trade.event_id])
    with pytest.raises(ValueError, match="Aktive Buchungen"):
        coverage.report()


def test_wallet_fee_is_paid_from_the_acquired_lot(tmp_path):
    s, p = seed(tmp_path)
    record, _ = preview(s, p)
    apply(s, p, record.fingerprint())
    state = WalletFifoPreviewService(s).replay(split_swap_values=True)
    assert not state.unmatched
    assert [t.fee_quantity for t in state.transfer_traces] == [D(2), D("0.0001")]
    assert len(state.tax_lines) == 3
    assert {line.disposal_proceeds_eur for line in state.tax_lines} == {D("0.8"), D("2.1"), D("76")}


@pytest.mark.parametrize(("name", "field", "replacement"), [
    ("receipt.json", "total_btc", "0.0039"),
    ("receipt.json", "fee_btc", "0.000099"),
    ("receipt.json", "destination", "mismatchedAddress"),
    ("receipt.json", "deposit_at", "2022-08-08T11:10:30"),
    ("receipt.json", "swap_at", "2022-08-08T10:35:12+02:00"),
    ("receipt.json", "token", "OTHER"),
    ("receipt.json", "spent", "98"),
    ("receipt.json", "binance_statement_file", "2" * 64),
    ("receipt.json", "swap_image", "3" * 64),
    ("tx.json", "vout", [{"value": 400000, "scriptpubkey_address": "testOutputWallet0001"}]),
    ("tx.json", "status", {"confirmed": False}),
    ("tx.json", "txid", "3" * 64),
])
def test_bad_proof_never_changes_bookings(tmp_path, name, field, replacement):
    store, p = seed(tmp_path)
    before = store.list_canonical_events()
    d = json.loads((p / name).read_bytes())
    d[field] = replacement
    write(p / name, d)
    with pytest.raises(ValueError):
        apply(store, p, "c"*64)
    assert store.list_canonical_events() == before and len(store.list_import_batches()) == 4


def test_rechecks_attachments_prices_and_source_rows(tmp_path):
    store, p = seed(tmp_path)
    before = store.list_canonical_events()
    record, _ = preview(store, p)
    expected = record.fingerprint()
    for name in ("deposit.jpg", "withdrawal.jpg", "swap.jpg", "tx.json", "eth.json",
                 "BTC_EUR.json", "MXC_USD.json", "ecb.csv"):
        path = p / name
        original = path.read_bytes()
        path.write_bytes(original + b"\n")
        with pytest.raises(ValueError):
            apply(store, p, expected)
        path.write_bytes(original)
    with store.connect() as con:
        con.execute("update raw_objects set payload_json=payload_json || ' ' where raw_object_id=?",
                    [record.funding.event.raw_object_id])
    with pytest.raises(ValueError, match="veraltet"):
        apply(store, p, expected)
    assert store.list_canonical_events() == before and len(store.list_import_batches()) == 4


def test_no_automatic_cross_account_or_double_replacement(tmp_path):
    store, p = seed(tmp_path)
    record, _ = preview(store, p)
    apply(store, p, record.fingerprint())
    r = json.loads((p / "receipt.json").read_bytes())
    r["account"] = "another"
    write(p / "receipt.json", r)
    with pytest.raises(ValueError, match="Widerspruch"):
        preview(store, p)
    assert len(active_routes(store, store.list_canonical_events())) == 1


def test_duplicate_mirror_is_ambiguous(tmp_path):
    store, p = seed(tmp_path)
    record, _ = preview(store, p)
    rows = store.list_raw_objects(record.mirror.batch_id)
    store.add_raw_object(record.mirror.batch_id, RawObjectCreate(row_number=2, payload_json=rows[0].payload_json))
    with pytest.raises(ValueError, match="nicht eindeutig"):
        apply(store, p, record.fingerprint())


def test_rolls_back_if_inserting_projection_fails(tmp_path, monkeypatch):
    s, p = seed(tmp_path)
    record, _ = preview(s, p)
    previous = s.list_canonical_events()
    monkeypatch.setattr(s, "_insert_canonical_events", lambda *_: (_ for _ in ()).throw(RuntimeError("insert")))
    with pytest.raises(RuntimeError, match="insert"):
        apply(s, p, record.fingerprint())
    assert len(s.list_import_batches()) == 4
    assert s.list_canonical_events() == previous


def test_forbid_missing_minutes_wrong_contract_or_wrong_fx_day(tmp_path):
    s, p = seed(tmp_path)
    bad = json.loads((p / "eth.json").read_bytes())
    bad["log"]["address"] = "0x" + "0"*40
    original = (p / "eth.json").read_bytes()
    write(p / "eth.json", bad)
    with pytest.raises(ValueError, match="ERC-20"):
        preview(s, p)
    (p / "eth.json").write_bytes(original)
    fx = (p / "ecb.csv").read_bytes()
    (p / "ecb.csv").write_bytes(fx.replace(b"08-08", b"08-09"))
    with pytest.raises(ValueError, match="EZB"):
        preview(s, p)
    (p / "ecb.csv").write_bytes(fx)
    data = json.loads((p / "MXC_USD.json").read_bytes())
    data["result"]["data"].pop()
    write(p / "MXC_USD.json", data)
    with pytest.raises(ValueError, match="MXC_USD"):
        preview(s, p)


def test_offline_copy_never_overwrites_its_source(tmp_path):
    from steuerreport_v2.importers.cryptocom_cli import stage

    store, p = seed(tmp_path)
    output = tmp_path / "verified.duckdb"
    digest = preview(store, p)[0].fingerprint()
    original = sha(store.path.read_bytes())
    summary = stage(store.path, p, digest, output)
    assert summary["changed"] and summary["tax_lines"] == 3
    assert sha(store.path.read_bytes()) == original
    assert preview(DuckDbStore(output), p)[1]
    with pytest.raises(ValueError, match="neu sein"):
        stage(store.path, p, digest, output)
    with pytest.raises(ValueError, match="neu sein"):
        stage(store.path, p, digest, store.path)
    assert sha(store.path.read_bytes()) == original


def test_partial_fifo_cannot_promote_an_unrelated_account(tmp_path):
    from steuerreport_v2.importers.cryptocom_cli import stage

    store, p = seed(tmp_path)
    output = tmp_path / "verified.duckdb"
    with store.connect() as con:
        con.execute("delete from canonical_events where event_type='trade' and account='pionex'")
    digest = preview(store, p)[0].fingerprint()
    with pytest.raises(ValueError, match="Anschaffungshistorie"):
        stage(store.path, p, digest, output)
    assert not output.exists()
    assert preview(store, p)[1] is None
