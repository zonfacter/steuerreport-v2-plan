import sqlite3
import hashlib
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
from urllib.parse import unquote

from fastapi.testclient import TestClient
import httpx

from steuerreport_v2.api.app import create_app
from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.exports import PdfExportRequest
from steuerreport_v2.contracts.imports import ImportBatchCreate, RawObjectCreate
from steuerreport_v2.contracts.prices import PricePointCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.external_price_backfill import ExternalPriceBackfillService
from steuerreport_v2.domain.exports import ExportService
from steuerreport_v2.domain.pipeline import PipelineService
from steuerreport_v2.domain.tax import TaxService
from steuerreport_v2.domain.v1_fx_cache_importer import V1FxCacheImporter
from steuerreport_v2.importers.csv_raw_importer import CsvRawImporter
from steuerreport_v2.ledger.balance import BalanceLedgerBuilder


def test_demo_seed_builds_visible_pipeline(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")

    result = PipelineService(store).seed_demo()

    assert result.imported_rows == 5
    assert result.pipeline.balance_entries == 7
    assert result.pipeline.flow_entries == 3
    assert result.pipeline.tax_lines == 1
    assert result.pipeline.derivative_lines == 0
    assert result.pipeline.allow_export is True


def test_demo_seed_replaces_previous_demo_data(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    service = PipelineService(store)

    service.seed_demo()
    second = service.seed_demo()
    counts = store.table_counts(["raw_import_batches", "raw_objects", "canonical_events"])

    assert second.imported_rows == 5
    assert counts["raw_import_batches"] == 1
    assert counts["raw_objects"] == 5
    assert counts["canonical_events"] == 5


def test_net_flows_endpoint_filters_by_year(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    PipelineService(store).seed_demo()
    client = TestClient(create_app(store))

    response = client.get("/api/v1/flows/net?year=2021")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["year"] == 2021
    assert data["available_years"] == [2021]
    assert len(data["edges"]) == 1
    assert data["edges"][0]["source_node"] == "external"
    assert data["edges"][0]["target_node"] == "pionex-demo"


def test_export_package_pdf_download_endpoint(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    PipelineService(store).seed_demo()
    package = ExportService(store).create_pdf_packages(
        PdfExportRequest(label="test", estimated_pages=1)
    ).packages[0]
    client = TestClient(create_app(store))

    response = client.get(f"/api/v1/export/packages/{package.package_id}/download.pdf")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.content.startswith(b"%PDF-1.4")


def test_tax_lots_endpoint_lists_fifo_lots(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    PipelineService(store).seed_demo()
    client = TestClient(create_app(store))

    response = client.get("/api/v1/tax/lots")

    assert response.status_code == 200
    lots = response.json()["data"]
    assert len(lots) == 2
    by_asset = {lot["asset"]: lot for lot in lots}
    assert by_asset["BTC"]["quantity_remaining"] == "0.600000000000000000"
    assert by_asset["USDT"]["quantity_remaining"] == "1000.000000000000000000"


def test_export_package_delete_endpoint(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    PipelineService(store).seed_demo()
    package = ExportService(store).create_pdf_packages(
        PdfExportRequest(label="test", estimated_pages=1)
    ).packages[0]
    client = TestClient(create_app(store))

    response = client.delete(f"/api/v1/export/packages/{package.package_id}")

    assert response.status_code == 200
    assert response.json()["data"] == {"package_id": package.package_id, "deleted": True}
    assert ExportService(store).get_package(package.package_id) is None


def test_export_package_delete_endpoint_warns_for_missing_package(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    client = TestClient(create_app(store))

    response = client.delete("/api/v1/export/packages/missing")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "warning"
    assert body["data"] == {"package_id": "missing", "deleted": False}
    assert body["warnings"][0]["code"] == "export_package_not_found"


def test_pipeline_rebuild_is_idempotent_for_canonical_events(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    service = PipelineService(store)
    service.seed_demo()

    first = service.rebuild_all()
    second = service.rebuild_all()

    assert second.normalized_events == first.normalized_events
    assert second.balance_entries == first.balance_entries


def test_pipeline_suppresses_solana_rpc_duplicate_reward_income_from_overlapping_sources(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    importer = CsvRawImporter(store)
    base_row = {
        "timestamp_utc": "2026-05-07T14:53:43+00:00",
        "event_type": "token_transfer",
        "asset": "HNT",
        "quantity": "0.40107403",
        "side": "in",
        "tx_id": "same-hnt-reward-tx",
        "wallet_address": "wallet-1",
    }
    importer.import_rows(
        source="solana_rpc",
        filename="wbr-wallet-solscan-safe.json",
        file_hash="solscan-discovery",
        rows=[
            {
                **base_row,
                "defi_label": "transfer",
                "source": "solscan_wallet_discovery",
            }
        ],
    )
    importer.import_rows(
        source="solana_rpc",
        filename="helium-reward-evidence.json",
        file_hash="helium-reward-evidence",
        rows=[
            {
                **base_row,
                "source": "helium_solana_reward_rpc_evidence",
                "logMessages": ["Program log: Instruction: SetCurrentRewardsWrapperV1"],
            }
        ],
    )

    PipelineService(store).rebuild_all()

    with store.connect() as con:
        rows = con.execute(
            """
            select event_type, asset, quantity, tx_id
            from canonical_events
            where tx_id = 'same-hnt-reward-tx'
            order by event_type
            """
        ).fetchall()

    assert rows == [
        ("reward", "HNT", Decimal("0.401074030000000000"), "same-hnt-reward-tx"),
        ("unknown", "HNT", Decimal("0E-18"), "same-hnt-reward-tx"),
    ]


def test_pipeline_carries_exact_defi_position_principal_without_taxable_roundtrip(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    wallet = "wallet-1"
    position_mint = "PositionMint111111111111111111111111111111"
    batch = store.create_import_batch(
        ImportBatchCreate(
            source="solana_rpc",
            filename="defi-position-principal.json",
            file_hash="unit:defi-position-principal-pipeline",
        )
    )
    raw = store.add_raw_objects(
        batch.batch_id,
        [
            RawObjectCreate(
                row_number=1,
                payload_json=json.dumps(
                    {
                        "event_type": "swap_in_aggregated",
                        "raw_row": str(
                            {
                                "from_asset": "HNT_MINT",
                                "from_quantity": "800",
                                "jupiter_aggregated": True,
                                "to_asset": position_mint,
                                "to_quantity": "1",
                            }
                        ),
                    }
                ),
            ),
            RawObjectCreate(
                row_number=2,
                payload_json=json.dumps(
                    {
                        "event_type": "swap_in_aggregated",
                        "raw_row": str(
                            {
                                "from_asset": position_mint,
                                "from_quantity": "1",
                                "jupiter_aggregated": True,
                                "to_asset": "HNT_MINT",
                                "to_quantity": "800",
                            }
                        ),
                    }
                ),
            ),
        ],
    )
    store.add_canonical_events(
        [
            CanonicalEventCreate(
                source="solana_rpc",
                event_time=datetime(2023, 1, 1, tzinfo=timezone.utc),
                event_type="income",
                asset="HNT",
                quantity=Decimal("1000"),
                account=wallet,
            ),
            CanonicalEventCreate(
                source="solana_rpc",
                event_time=datetime(2023, 8, 1, tzinfo=timezone.utc),
                event_type="trade",
                asset="HNT",
                quantity=Decimal("-800"),
                account=wallet,
                tx_id="position-lock",
                raw_object_id=raw[0].raw_object_id,
            ),
            CanonicalEventCreate(
                source="solana_rpc",
                event_time=datetime(2024, 4, 25, tzinfo=timezone.utc),
                event_type="income",
                asset="HNT",
                quantity=Decimal("800"),
                account=wallet,
                tx_id="position-return",
                raw_object_id=raw[1].raw_object_id,
            ),
        ]
    )

    changed = PipelineService(store)._carry_forward_solana_defi_position_principal()
    tax = TaxService(store).rebuild_fifo()

    assert changed == 2
    with store.connect() as con:
        rows = con.execute(
            """
            select tx_id, event_type from canonical_events
            where tx_id in ('position-lock', 'position-return') order by tx_id
            """
        ).fetchall()
    assert rows == [("position-lock", "transfer"), ("position-return", "transfer")]
    assert tax.tax_lines == []
    assert len(tax.lots) == 1
    assert tax.lots[0].quantity_remaining == Decimal("1000.000000000000000000")


def test_pipeline_carries_forward_solana_helium_claim_when_legacy_mining_matches(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    importer = CsvRawImporter(store)
    importer.import_rows(
        source="helium",
        filename="legacy-iot-mining.csv",
        file_hash="legacy-iot-mining",
        rows=[
            {
                "time": "2024-01-31T23:59:59Z",
                "asset": "IOT",
                "amount": "1000",
                "type": "mining",
                "quote_asset": "EUR",
                "quote_quantity": "10",
                "account": "legacy-wallet",
            }
        ],
    )
    importer.import_rows(
        source="solana_rpc",
        filename="solana-iot-claim.json",
        file_hash="solana-iot-claim",
        rows=[
            {
                "timestamp_utc": "2024-02-01T00:00:00+00:00",
                "event_type": "token_transfer",
                "asset": "IOT",
                "quantity": "980",
                "side": "in",
                "tx_id": "claim-iot-on-solana",
                "wallet_address": "wallet-1",
                "defi_label": "staking",
            }
        ],
    )

    PipelineService(store).rebuild_all()

    with store.connect() as con:
        events = con.execute(
            """
            select source, event_type, asset, quantity, tx_id
            from canonical_events
            order by source, event_time
            """
        ).fetchall()
        lots = con.execute(
            """
            select e.source, e.event_type, l.asset, l.quantity_total, l.cost_basis_eur_total
            from tax_lots l
            join canonical_events e on e.event_id = l.source_event_id
            order by e.source
            """
        ).fetchall()

    assert events == [
        ("helium", "mining", "IOT", Decimal("1000.000000000000000000"), None),
        ("solana_rpc", "transfer", "IOT", Decimal("980.000000000000000000"), "claim-iot-on-solana"),
    ]
    assert lots == [
        (
            "helium",
            "mining",
            "IOT",
            Decimal("1000.000000000000000000"),
            Decimal("10.000000000000000000"),
        )
    ]


def test_pipeline_carries_forward_2025_hnt_claim_when_legacy_mining_matches(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    importer = CsvRawImporter(store)
    importer.import_rows(
        source="helium",
        filename="legacy-hnt-mining-2025.csv",
        file_hash="legacy-hnt-mining-2025",
        rows=[
            {
                "time": "2025-12-31T23:59:59Z",
                "asset": "HNT",
                "amount": "105.53273133",
                "type": "mining",
                "quote_asset": "EUR",
                "quote_quantity": "100",
                "account": "legacy-wallet",
            }
        ],
    )
    importer.import_rows(
        source="solana_rpc",
        filename="solana-hnt-claim-2025.json",
        file_hash="solana-hnt-claim-2025",
        rows=[
            {
                "timestamp_utc": "2025-12-26T21:13:31+00:00",
                "event_type": "token_transfer",
                "asset": "HNT",
                "quantity": "105.777024",
                "side": "in",
                "tx_id": "claim-hnt-on-solana-2025",
                "wallet_address": "wallet-1",
                "defi_label": "helium_reward",
                "logMessages": ["Program log: Instruction: SetCurrentRewardsWrapperV1"],
            }
        ],
    )

    PipelineService(store).rebuild_all()

    with store.connect() as con:
        event = con.execute(
            "select event_type, asset, quantity from canonical_events where tx_id = 'claim-hnt-on-solana-2025'"
        ).fetchone()

    assert event == ("unknown", "HNT", Decimal("0E-18"))


def test_pipeline_keeps_solana_helium_reward_without_legacy_match_taxable(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    CsvRawImporter(store).import_rows(
        source="solana_rpc",
        filename="solana-hnt-reward.json",
        file_hash="solana-hnt-reward-no-legacy",
        rows=[
            {
                "timestamp_utc": "2026-05-07T14:53:43+00:00",
                "event_type": "token_transfer",
                "asset": "HNT",
                "quantity": "3.5",
                "side": "in",
                "tx_id": "real-hnt-reward",
                "wallet_address": "wallet-1",
                "logMessages": ["Program log: Instruction: SetCurrentRewardsWrapperV1"],
            }
        ],
    )

    PipelineService(store).rebuild_all()

    with store.connect() as con:
        event = con.execute(
            "select event_type, asset, quantity from canonical_events where tx_id = 'real-hnt-reward'"
        ).fetchone()
        lots = con.execute("select asset, quantity_total from tax_lots").fetchall()

    assert event == ("reward", "HNT", Decimal("3.500000000000000000"))
    assert lots == [("HNT", Decimal("3.500000000000000000"))]


def test_rebuild_after_import_runs_full_pipeline(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    batch = CsvRawImporter(store).import_text(
        source="manual-csv",
        filename="import.csv",
            content=(
                "time,asset,amount,type,quote_asset,quote_quantity,account\n"
                "2020-12-31T23:59:00Z,EUR,10000,deposit,,,test\n"
                "2021-01-01T00:00:00Z,BTC,1,buy,EUR,10000,test\n"
                "2021-06-01T00:00:00Z,BTC,-0.5,sell,EUR,8000,test\n"
            ),
    )
    store.add_price_point(
        PricePointCreate(
            asset="BTC",
            price_eur=Decimal("16000"),
            priced_at=datetime(2021, 6, 1, tzinfo=timezone.utc),
            source="manual-test",
        )
    )

    result = PipelineService(store).rebuild_after_import(batch.batch_id)

    assert result.imported_rows == 3
    assert result.normalized_events == 3
    assert result.skipped_raw_objects == 0
    assert result.pipeline.balance_entries == 5
    assert result.pipeline.flow_entries == 1
    assert result.pipeline.tax_lines == 1
    assert result.pipeline.allow_export is True


def test_delete_import_and_rebuild_removes_batch_effects(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    batch = CsvRawImporter(store).import_text(
        source="manual-csv",
        filename="import.csv",
        content="time,asset,amount,type,quote_asset,quote_quantity,account\n"
        "2021-01-01T00:00:00Z,USDT,10,deposit,EUR,9,test\n",
    )
    service = PipelineService(store)
    service.rebuild_after_import(batch.batch_id)

    result = service.delete_import_and_rebuild(batch.batch_id)

    assert result.deleted is True
    assert result.pipeline.normalized_events == 0
    assert result.pipeline.balance_entries == 0
    assert result.pipeline.flow_entries == 0
    assert store.list_import_batches() == []


def test_delete_import_endpoint_rebuilds_pipeline(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    batch = CsvRawImporter(store).import_text(
        source="manual-csv",
        filename="import.csv",
        content="time,asset,amount,type,quote_asset,quote_quantity,account\n"
        "2021-01-01T00:00:00Z,USDT,10,deposit,EUR,9,test\n",
    )
    PipelineService(store).rebuild_after_import(batch.batch_id)
    client = TestClient(create_app(store))

    response = client.delete(f"/api/v1/import/batches/{batch.batch_id}")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["data"]["deleted"] is True
    assert body["data"]["pipeline"]["balance_entries"] == 0


def test_raw_and_canonical_trace_endpoints_expose_import_state(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    PipelineService(store).seed_demo()
    client = TestClient(create_app(store))

    raw_response = client.get("/api/v1/raw/objects")
    canonical_response = client.get("/api/v1/events/canonical")

    assert raw_response.status_code == 200
    assert canonical_response.status_code == 200
    raw_objects = raw_response.json()["data"]
    canonical_events = canonical_response.json()["data"]
    assert len(raw_objects) == 5
    assert len(canonical_events) == 5
    assert raw_objects[0]["batch_id"]
    assert canonical_events[0]["raw_object_id"]


def test_import_batch_trace_json_download_contains_raw_and_canonical(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    result = PipelineService(store).seed_demo()
    client = TestClient(create_app(store))

    response = client.get(f"/api/v1/import/batches/{result.batch_id}/trace.json")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    payload = response.json()
    assert payload["batch"]["batch_id"] == result.batch_id
    assert len(payload["raw_objects"]) == 5
    assert len(payload["canonical_events"]) == 5


def test_tax_lines_csv_uses_acquisition_date_not_lot_id(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    PipelineService(store).seed_demo()
    client = TestClient(create_app(store))

    response = client.get("/api/v1/export/tax-lines.csv")

    assert response.status_code == 200
    assert "Datum_Kauf,Datum_Verkauf,Asset" in response.text
    assert "Steuerpflichtig,Steuerliche_Behandlung" in response.text
    assert "2021-01-01T00:00:00" in response.text
    assert "BTC" in response.text


def test_import_profiles_endpoint_lists_known_sources(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    client = TestClient(create_app(store))

    response = client.get("/api/v1/import/profiles")

    assert response.status_code == 200
    sources = {profile["source"] for profile in response.json()["data"]}
    assert {"binance", "helium", "manual-csv", "pionex"}.issubset(sources)


def test_get_import_batch_endpoint_returns_metadata(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    batch = CsvRawImporter(store).import_text(
        source="manual-csv",
        filename="deposit.csv",
        content="time,asset,amount,type\n2021-01-01T00:00:00Z,BTC,1,deposit\n",
    )
    client = TestClient(create_app(store))

    response = client.get(f"/api/v1/import/batches/{batch.batch_id}")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["batch_id"] == batch.batch_id
    assert data["raw_object_count"] == 1


def test_get_import_batch_endpoint_reports_missing_batch(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    client = TestClient(create_app(store))

    response = client.get("/api/v1/import/batches/missing")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "error"
    assert body["data"] is None
    assert body["errors"][0]["code"] == "import_batch_not_found"


def test_prices_endpoint_lists_price_points(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    store.add_price_point(
        PricePointCreate(
            asset="USDT",
            price_eur=Decimal("0.90"),
            priced_at=datetime(2021, 4, 29, tzinfo=timezone.utc),
            source="manual-test",
        )
    )
    client = TestClient(create_app(store))

    response = client.get("/api/v1/prices")

    assert response.status_code == 200
    prices = response.json()["data"]
    assert len(prices) == 1
    assert prices[0]["asset"] == "USDT"


def test_add_price_endpoint_rebuilds_pipeline(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    batch = CsvRawImporter(store).import_text(
        source="manual-csv",
        filename="deposit.csv",
        content="time,asset,amount,type,account\n2021-04-28T10:00:00Z,USDT,100,deposit,pionex\n",
    )
    PipelineService(store).rebuild_after_import(batch.batch_id)
    client = TestClient(create_app(store))

    response = client.post(
        "/api/v1/prices",
        json={
            "asset": "usdt",
            "price_eur": "0.90",
            "priced_at": "2021-04-29T00:00:00Z",
            "source": "manual-test",
            "confidence": "1.0",
        },
    )

    assert response.status_code == 200
    body = response.json()["data"]
    assert body["price"]["asset"] == "USDT"
    assert body["pipeline"]["review_issues_open"] == 0


def test_price_csv_preview_reports_invalid_rows(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    client = TestClient(create_app(store))

    response = client.post(
        "/api/v1/prices/import/csv/preview",
        json={
            "content": "asset,price_eur,priced_at\nMOBILE,not-a-price,2021-05-15\n",
            "default_source": "unit-test",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "warning"
    assert body["data"]["can_import"] is False
    assert body["data"]["invalid_rows"] == 1
    assert "price_eur_invalid_decimal" in body["data"]["rows"][0]["errors"]


def test_price_csv_import_rebuilds_pipeline(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    batch = CsvRawImporter(store).import_text(
        source="manual-csv",
        filename="deposit.csv",
        content="time,asset,amount,type,account\n2021-05-15T10:00:00Z,MOBILE,100,deposit,wallet\n",
    )
    PipelineService(store).rebuild_after_import(batch.batch_id)
    client = TestClient(create_app(store))

    response = client.post(
        "/api/v1/prices/import/csv",
        json={
            "content": "asset,price_eur,priced_at,source\nMOBILE,0.001,2021-05-15,unit-test\n",
            "default_source": "unit-test",
        },
    )

    assert response.status_code == 200
    body = response.json()["data"]
    assert body["imported_prices"] == 1
    assert body["pipeline"]["review_issues_open"] == 0
    prices = store.list_price_points()
    assert prices[0].asset == "MOBILE"
    assert prices[0].source == "unit-test"


def test_v1_fx_cache_preview_is_candidate_only_and_import_is_blocked(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    store.add_canonical_event(
        CanonicalEventCreate(
            source="manual-test",
            source_ref="synthetic-btc-reward",
            event_time=datetime(2024, 1, 1, 12, tzinfo=timezone.utc),
            event_type="reward",
            asset="BTC",
            quantity=Decimal("100"),
        )
    )
    BalanceLedgerBuilder(store).rebuild()
    v1_db = tmp_path / "v1.db"
    with sqlite3.connect(v1_db) as con:
        con.execute(
            """
            create table fx_cache (
                rate_date text,
                base_ccy text,
                quote_ccy text,
                rate text,
                source text,
                source_rate_date text,
                updated_at_utc text,
                primary key(rate_date, base_ccy, quote_ccy)
            )
            """
        )
        con.execute(
            "insert into fx_cache values (?, ?, ?, ?, ?, ?, ?)",
            ("2024-01-01", "BTC", "USD", "0.002", "yahoo_finance_history:UNRELATED-USD", "2024-01-02", "now"),
        )
        con.execute(
            "insert into fx_cache values (?, ?, ?, ?, ?, ?, ?)",
            ("2023-12-29", "USD", "EUR", "0.91", "ecb", "2023-12-29", "now"),
        )
    client = TestClient(create_app(store))
    assert "409" in client.get("/openapi.json").json()["paths"]["/api/v1/prices/import/v1-fx-cache"]["post"]["responses"]
    source_hash = hashlib.sha256(v1_db.read_bytes()).hexdigest()

    def snapshot():
        with store.connect() as con:
            tables = con.execute("select table_name from information_schema.tables where table_schema='main' and table_type='BASE TABLE' order by 1").fetchall()
            return {name: con.execute('select * from "' + name.replace('"', '""') + '" order by all').fetchall() for (name,) in tables}

    before = snapshot()

    preview_response = client.post(
        "/api/v1/prices/import/v1-fx-cache/preview",
        json={"db_path": str(v1_db), "confidence": "1.0"},
    )
    assert preview_response.status_code == 200
    preview = preview_response.json()
    assert preview["status"] == "warning"
    assert preview["data"]["importable_count"] == 0 and preview["data"]["importable"] == []
    assert preview["data"]["candidate_only"] is True and preview["data"]["import_allowed"] is False
    assert preview["data"]["block_code"] == preview["warnings"][0]["code"] == "v1_fx_cache_import_blocked_unverified"
    rejected, = preview["data"]["missing"]
    assert rejected == {
        "asset": "BTC", "price_date": "2024-01-01", "status": "review_only",
        "reason": "asset_source_day_future", "identity_reason": "asset_provider_id_mismatch",
        "source_day_reason": "asset_source_day_future",
        "asset_source": "yahoo_finance_history:UNRELATED-USD", "asset_source_rate_date": "2024-01-02",
    }
    missing_preview = client.post("/api/v1/prices/import/v1-fx-cache/preview", json={"db_path": str(tmp_path / "missing.db")}).json()
    assert missing_preview["status"] == "warning" and missing_preview["data"]["candidate_only"] is True
    assert missing_preview["data"]["import_allowed"] is False
    assert missing_preview["data"]["missing"][0]["reason"] == "v1_db_missing"

    def unexpected(*args, **kwargs):
        raise AssertionError("Der gesperrte Import darf keinen Rechenkern oder Schreibpfad aufrufen")

    monkeypatch.setattr(V1FxCacheImporter, "to_price_points", unexpected)
    monkeypatch.setattr(store, "add_price_points", unexpected)
    monkeypatch.setattr(PipelineService, "rebuild_all", unexpected)
    for path in (v1_db, tmp_path / "missing.db"):
        response = client.post("/api/v1/prices/import/v1-fx-cache", json={"db_path": str(path), "confidence": "1.0"})
        assert response.status_code == 409
        body = response.json()
        assert body["status"] == "error" and body["data"] is None
        assert body["errors"][0]["code"] == "v1_fx_cache_import_blocked_unverified"
        assert all(word in body["errors"][0]["message"] for word in ("Beleg", "Kurszeit", "Identitaet", "Snapshot"))
    assert snapshot() == before
    assert hashlib.sha256(v1_db.read_bytes()).hexdigest() == source_hash
    assert not (tmp_path / "missing.db").exists()


def test_v1_fx_cache_preview_separates_cache_claims_from_computable_candidates(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    cases = [
        ("2024-06-26", "coingecko_history", "2024-06-26", "asset_provider_id_missing"),
        ("2024-06-27", "yahoo_finance_history:ETH-USD", "2024-06-27", "asset_provider_id_mismatch"),
        ("2024-06-28", "yahoo_finance_history:BTC-USD", "2024-06-29", "asset_source_day_future"),
        ("2024-06-29", "yahoo_finance_history:BTC-USD", "2024-06-29", None),
        ("2024-06-30", "coingecko_history:bitcoin", "20240630", "asset_source_day_invalid"),
        ("2024-07-01", "coingecko_history:bitcoin", None, "asset_source_day_missing"),
    ]
    store.add_canonical_events([CanonicalEventCreate(
        source="synthetic", source_ref=day, event_type="reward", asset="BTC", quantity=Decimal("1"),
        event_time=datetime.fromisoformat(day + "T12:00:00+00:00"),
    ) for day, _, _, _ in cases])
    path = tmp_path / "synthetic #1.sqlite"
    with sqlite3.connect(path) as con:
        con.execute("create table fx_cache (rate_date text, base_ccy text, quote_ccy text, rate text, source text, source_rate_date text)")
        con.executemany("insert into fx_cache values (?, 'BTC', 'USD', '100', ?, ?)",
                        [(day, source, source_day) for day, source, source_day, _ in cases])
        con.execute("insert into fx_cache values ('2024-06-25', 'USD', 'EUR', '0.9', 'ecb', '2024-06-25')")
    before = path.read_bytes()
    preview = V1FxCacheImporter(store).preview(str(path))
    assert preview.requirements_count == len(cases)
    assert {row["price_date"]: row["reason"] for row in preview.missing} == {
        day: expected for day, _, _, expected in cases if expected
    }
    assert all(row["status"] == "review_only" for row in preview.missing)
    assert preview.importable_count == 1 and preview.import_allowed is False
    row, = preview.importable
    assert row.price_date.isoformat() == "2024-06-29"
    assert row.price_eur == Decimal("90") and row.source_rate_date == "2024-06-25"
    assert path.read_bytes() == before and not store.list_price_points()


def test_v1_fx_cache_preview_binds_committed_wal_and_v2_requirements(tmp_path):
    store = DuckDbStore(tmp_path / "v2.duckdb")
    timestamp = datetime(2024, 6, 25, 12, tzinfo=timezone.utc)
    reward = CanonicalEventCreate(
        source="synthetic", source_ref="btc-reward", event_type="reward", asset="BTC",
        quantity=Decimal("1"), event_time=timestamp,
    )
    store.add_canonical_event(reward)
    client = TestClient(create_app(store))
    source = tmp_path / "with wal.sqlite"
    wal = source.with_name(source.name + "-wal")
    preview_endpoint = "/api/v1/prices/import/v1-fx-cache/preview"
    payload = {"db_path": str(source)}

    with closing(sqlite3.connect(source)) as con:
        assert con.execute("pragma journal_mode=wal").fetchone() == ("wal",)
        con.execute("create table fx_cache (rate_date text, base_ccy text, quote_ccy text, rate text, source text, source_rate_date text)")
        con.execute("insert into fx_cache values ('2024-06-25', 'BTC', 'USD', '100', 'coingecko_history:bitcoin', '2024-06-25')")
        con.execute("insert into fx_cache values ('2024-06-25', 'USD', 'EUR', '0.9', 'ecb', '2024-06-25')")
        con.commit()
        original_db, original_wal = source.read_bytes(), wal.read_bytes()

        first_response = client.post(preview_endpoint, json=payload)
        assert first_response.status_code == 200
        first = first_response.json()["data"]
        assert Decimal(first["importable"][0]["price_eur"]) == Decimal("90")
        assert first["binding"]["version"] == 1 and first["source_issue"] is None
        assert client.post(preview_endpoint, json=payload).json()["data"]["binding"] == first["binding"]
        assert (source.read_bytes(), wal.read_bytes()) == (original_db, original_wal)

        con.execute("update fx_cache set rate='110' where base_ccy='BTC'")
        uncommitted = client.post(preview_endpoint, json=payload).json()["data"]
        assert uncommitted["binding"] == first["binding"]
        con.commit()
        assert source.read_bytes() == original_db and wal.read_bytes() != original_wal
        second = client.post(preview_endpoint, json=payload).json()["data"]
        assert Decimal(second["importable"][0]["price_eur"]) == Decimal("99")
        assert second["binding"]["sqlite_snapshot_sha256"] != first["binding"]["sqlite_snapshot_sha256"]
        assert second["binding"]["requirements_sha256"] == first["binding"]["requirements_sha256"]
        assert second["binding"]["provider_mapping_sha256"] == first["binding"]["provider_mapping_sha256"]

        store.add_canonical_event(reward.model_copy(update={"asset": "ETH", "source_ref": "eth-reward"}))
        third = client.post(preview_endpoint, json=payload).json()["data"]
        assert third["binding"]["sqlite_snapshot_sha256"] == second["binding"]["sqlite_snapshot_sha256"]
        assert third["binding"]["requirements_sha256"] != second["binding"]["requirements_sha256"]
        assert third["requirements_count"] == 2
        assert client.post("/api/v1/prices/import/v1-fx-cache", json=payload).status_code == 409

    assert not store.list_price_points()


def test_v1_fx_cache_preview_keeps_valid_rows_with_ambiguous_or_invalid_cache_values(tmp_path):
    store = DuckDbStore(tmp_path / "v2.duckdb")
    rows = [
        ("2024-06-24", "kein Kurs", "asset_usd_rate_invalid"),
        ("2024-06-25", "NaN", "asset_usd_rate_invalid"),
        ("2024-06-26", "Infinity", "asset_usd_rate_invalid"),
        ("2024-06-27", "1e100", "price_out_of_range"),
        ("2024-06-28", "1e-100", "price_out_of_range"),
        ("2024-06-29", "100", "asset_usd_ambiguous"),
        ("2024-06-30", "100", None),
        ("2024-07-07", "100", "usd_eur_missing"),
    ]
    store.add_canonical_events([
        CanonicalEventCreate(
            source="synthetic", source_ref=day, event_type="reward", asset="BTC", quantity=Decimal("1"),
            event_time=datetime.fromisoformat(day + "T12:00:00+00:00"),
        )
        for day, _, _ in rows
    ])
    source = tmp_path / "v1.sqlite"
    with sqlite3.connect(source) as con:
        con.execute("create table fx_cache (rate_date text, base_ccy text, quote_ccy text, rate text, source text, source_rate_date text)")
        con.executemany("insert into fx_cache values (?, 'BTC', 'USD', ?, 'coingecko_history:bitcoin', ?)",
                        [(day, rate, day) for day, rate, _ in rows] +
                        [("2024-06-29", "110", "2024-06-29"), ("2024-06-30", "100", "2024-06-30")])
        con.executemany("insert into fx_cache values (?, 'USD', 'EUR', ?, ?, ?)", [
            ("2024-06-24", "0.9", "ecb", "2024-06-24"),
            ("2024-06-30", "0.99", "  ", "2024-06-30"),
        ])
    original = source.read_bytes()
    client = TestClient(create_app(store))
    response = client.post("/api/v1/prices/import/v1-fx-cache/preview", json={"db_path": str(source)})

    assert response.status_code == 200
    preview = response.json()["data"]
    assert preview["binding"] and preview["candidate_only"] is True and preview["import_allowed"] is False
    assert {row["price_date"]: row["reason"] for row in preview["missing"]} == {
        day: reason for day, _, reason in rows if reason is not None
    }
    assert all(row["status"] == "review_only" for row in preview["missing"])
    candidate, = preview["importable"]
    assert candidate["price_date"] == "2024-06-30" and Decimal(candidate["price_eur"]) == Decimal("90")
    assert candidate["source_rate_date"] == "2024-06-24"
    assert source.read_bytes() == original and not store.list_price_points()


def test_v1_fx_cache_preview_marks_failed_snapshot_without_candidates(tmp_path):
    store = DuckDbStore(tmp_path / "v2.duckdb")
    source = tmp_path / "invalid.sqlite"
    source.write_bytes(b"not a SQLite database")

    preview = V1FxCacheImporter(store).preview(str(source))

    assert preview.binding is None and preview.source_issue == "v1_db_snapshot_unavailable"
    assert preview.importable == [] and preview.import_allowed is False
    assert source.read_bytes() == b"not a SQLite database"


def test_v1_fx_cache_legacy_calculation_preserves_fx_source_metadata(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic.duckdb")
    store.add_canonical_event(CanonicalEventCreate(
        source="synthetic", source_ref="reward", event_time=datetime(2024, 1, 1, 12, tzinfo=timezone.utc),
        event_type="reward", asset="MOBILE", quantity=Decimal("100"),
    ))
    path = tmp_path / "synthetic-v1.sqlite"
    with sqlite3.connect(path) as con:
        con.execute("create table fx_cache (rate_date text, base_ccy text, quote_ccy text, rate text, source text, source_rate_date text)")
        con.execute("insert into fx_cache values ('2024-01-01', 'MOBILE', 'USD', '0.002', 'coingecko_history', '2024-01-01')")
        con.execute("insert into fx_cache values ('2023-12-29', 'USD', 'EUR', '0.91', 'ecb', '2023-12-29')")
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    preview, prices = V1FxCacheImporter(store).to_price_points(str(path), Decimal("1"))
    assert preview.candidate_only is True and preview.import_allowed is False
    assert len(prices) == 1 and prices[0].price_eur == Decimal("0.001820000000000000")
    prefix = "v1_fx_cache:coingecko_history:usd_eur:ecb:fxref:"
    assert prices[0].source.startswith(prefix)
    assert json.loads(unquote(prices[0].source.removeprefix(prefix))) == {
        "base": "USD", "quote": "EUR", "rate": "0.91", "source": "ecb",
        "reference_date": "2023-12-29", "policy_id": "fx_reference_on_or_before_max_7_calendar_days_v1"}
    assert not store.list_price_points() and hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_v1_fx_cache_candidate_preview_may_initialize_cold_store(tmp_path):
    store = DuckDbStore(tmp_path / "cold.duckdb")
    assert not store._schema_ready and not store.path.exists()
    preview = V1FxCacheImporter(store).preview(str(tmp_path / "missing.sqlite"))
    assert preview.candidate_only is True and preview.import_allowed is False
    assert store._schema_ready and store.path.exists()
    assert not store.list_price_points() and not store.list_canonical_events()


def test_external_price_backfill_dry_run_plans_configured_requirements(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    store.add_canonical_event(
        CanonicalEventCreate(
            source="manual-test",
            source_ref="mobile-reward",
            event_time=datetime(2024, 1, 1, 12, tzinfo=timezone.utc),
            event_type="reward",
            asset="MOBILE",
            quantity=Decimal("100"),
        )
    )
    config = tmp_path / "prices.json"
    config.write_text(
        '{"assets":[{"symbol":"MOBILE","coingecko_id":"helium-mobile","store_keys":["MOBILE"],"aliases":["MOBILE"]}]}',
        encoding="utf-8",
    )
    v1_db = tmp_path / "v1.db"
    with sqlite3.connect(v1_db) as con:
        con.execute(
            """
            create table fx_cache (
                rate_date text,
                base_ccy text,
                quote_ccy text,
                rate text,
                source text,
                source_rate_date text,
                updated_at_utc text,
                primary key(rate_date, base_ccy, quote_ccy)
            )
            """
        )
        con.execute(
            "insert into fx_cache values (?, ?, ?, ?, ?, ?, ?)",
            ("2024-01-01", "USD", "EUR", "0.91", "ecb", "2023-12-31", "now"),
        )
    client = TestClient(create_app(store))

    response = client.post(
        "/api/v1/prices/backfill/external",
        json={
            "config_path": str(config),
            "v1_fx_db_path": str(v1_db),
            "provider": "auto",
            "max_requests": 5,
            "dry_run": True,
        },
    )

    assert response.status_code == 200
    body = response.json()["data"]
    assert body["dry_run"] is True
    assert body["requirements_count"] == 1
    assert body["attempted"] == 1
    assert body["imported_prices"] == 0
    assert body["jobs"][0]["status"] == "planned"
    assert body["jobs"][0]["provider_id"] == "helium-mobile"


def test_external_price_backfill_asset_filter_limits_attempts(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    store.add_canonical_event(
        CanonicalEventCreate(
            source="manual-test",
            source_ref="mobile-reward",
            event_time=datetime(2024, 1, 1, 12, tzinfo=timezone.utc),
            event_type="reward",
            asset="MOBILE",
            quantity=Decimal("100"),
        )
    )
    store.add_canonical_event(
        CanonicalEventCreate(
            source="manual-test",
            source_ref="bttc-reward",
            event_time=datetime(2024, 1, 2, 12, tzinfo=timezone.utc),
            event_type="reward",
            asset="BTTC",
            quantity=Decimal("100"),
        )
    )
    config = tmp_path / "prices.json"
    config.write_text(
        """
        {
          "assets": [
            {"symbol":"MOBILE","coingecko_id":"helium-mobile","store_keys":["MOBILE"],"aliases":["MOBILE"]},
            {"symbol":"BTTC","coingecko_id":"bittorrent","store_keys":["BTTC"],"aliases":["BTTC"]}
          ]
        }
        """,
        encoding="utf-8",
    )
    v1_db = tmp_path / "v1.db"
    with sqlite3.connect(v1_db) as con:
        con.execute(
            """
            create table fx_cache (
                rate_date text,
                base_ccy text,
                quote_ccy text,
                rate text,
                source text,
                source_rate_date text,
                updated_at_utc text,
                primary key(rate_date, base_ccy, quote_ccy)
            )
            """
        )
        con.execute(
            "insert into fx_cache values (?, ?, ?, ?, ?, ?, ?)",
            ("2024-01-01", "USD", "EUR", "0.91", "ecb", "2024-01-01", "now"),
        )
    client = TestClient(create_app(store))

    response = client.post(
        "/api/v1/prices/backfill/external",
        json={
            "config_path": str(config),
            "v1_fx_db_path": str(v1_db),
            "provider": "auto",
            "assets": ["bttc"],
            "max_requests": 5,
            "dry_run": True,
        },
    )

    assert response.status_code == 200
    body = response.json()["data"]
    assert body["requirements_count"] == 2
    assert body["asset_filter"] == ["BTTC"]
    assert body["attempted"] == 1
    assert [job["asset"] for job in body["jobs"]] == ["BTTC"]


def test_external_price_backfill_never_backdates_first_available_following_price(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    store.add_canonical_event(
        CanonicalEventCreate(
            source="manual-test",
            source_ref="iot-launch-claim",
            event_time=datetime(2023, 4, 20, 12, tzinfo=timezone.utc),
            event_type="reward",
            asset="IOT",
            quantity=Decimal("100"),
        )
    )
    config = tmp_path / "prices.json"
    config.write_text(
        '{"assets":[{"symbol":"IOT","coingecko_id":"helium-iot","store_keys":["IOT"],"aliases":["IOT"]}]}',
        encoding="utf-8",
    )
    v1_db = tmp_path / "v1.db"
    with sqlite3.connect(v1_db) as con:
        con.execute(
            """
            create table fx_cache (
                rate_date text,
                base_ccy text,
                quote_ccy text,
                rate text,
                source text,
                source_rate_date text,
                updated_at_utc text,
                primary key(rate_date, base_ccy, quote_ccy)
            )
            """
        )
        con.execute(
            "insert into fx_cache values (?, ?, ?, ?, ?, ?, ?)",
            ("2023-04-20", "USD", "EUR", "0.90", "ecb", "2023-04-19", "now"),
        )
        con.execute(
            "insert into fx_cache values (?, ?, ?, ?, ?, ?, ?)",
            ("2023-04-23", "USD", "EUR", "0.92", "ecb", "2023-04-23", "now"),
        )

    requested_dates = []
    def fake_fetch(self, *, client, coingecko_id, date_str, provider):
        requested_dates.append(date_str)
        if date_str == "2023-04-23":
            return Decimal("0.50"), "defillama_coingecko_history"
        return Decimal("0"), ""

    monkeypatch.setattr(ExternalPriceBackfillService, "_fetch_price_usd", fake_fetch)
    client = TestClient(create_app(store))

    response = client.post(
        "/api/v1/prices/backfill/external",
        json={
            "config_path": str(config),
            "v1_fx_db_path": str(v1_db),
            "provider": "auto",
            "max_requests": 5,
            "dry_run": False,
        },
    )

    assert response.status_code == 200
    body = response.json()["data"]
    assert body["imported_prices"] == 0
    assert body["jobs"][0]["reason"] == "asset_usd_missing"
    assert store.latest_price_points() == {}
    assert requested_dates == ["2023-04-20"]
    readiness = ExportService(store).readiness()
    assert readiness.allow_export
    assert not readiness.final_filing_allowed
    assert any(item.code == "missing_event_price" for item in readiness.warnings)


def test_current_portfolio_price_backfill_imports_live_price(tmp_path, monkeypatch):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    store.add_canonical_event(
        CanonicalEventCreate(
            source="manual-test",
            source_ref="hnt-balance",
            event_time=datetime(2026, 5, 24, 12, tzinfo=timezone.utc),
            event_type="transfer",
            asset="HNT",
            quantity=Decimal("10"),
            account="wallet",
        )
    )
    BalanceLedgerBuilder(store).rebuild()
    config = tmp_path / "prices.json"
    config.write_text(
        '{"assets":[{"symbol":"HNT","coingecko_id":"helium","store_keys":["HNT"],"aliases":["HNT"]}]}',
        encoding="utf-8",
    )

    def fake_fetch(self, client, coingecko_ids):
        assert coingecko_ids == ["helium"]
        return {"helium": Decimal("3.21")}

    monkeypatch.setattr(
        ExternalPriceBackfillService,
        "_fetch_coingecko_simple_prices_eur",
        fake_fetch,
    )
    client = TestClient(create_app(store))

    response = client.post(
        "/api/v1/prices/backfill/current-portfolio",
        json={
            "config_path": str(config),
            "assets": ["HNT"],
            "max_requests": 5,
            "dry_run": False,
        },
    )

    assert response.status_code == 200
    body = response.json()["data"]
    assert body["imported_prices"] == 1
    assert body["jobs"][0]["status"] == "imported"
    assert body["jobs"][0]["price_eur"] == "3.21"
    latest = store.latest_price_points()["HNT"]
    assert latest.price_eur == Decimal("3.210000000000000000")
    assert latest.source == "coingecko:simple-price:eur"


def test_current_portfolio_price_backfill_blocks_spam_review_token(
    tmp_path,
    monkeypatch,
):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    store.add_canonical_event(
        CanonicalEventCreate(
            source="manual-test",
            source_ref="cbdc-balance",
            event_time=datetime(2026, 5, 24, 12, tzinfo=timezone.utc),
            event_type="transfer",
            asset="CBDC",
            quantity=Decimal("1000000"),
            account="wallet",
        )
    )
    BalanceLedgerBuilder(store).rebuild()
    now = datetime.now(timezone.utc)
    with store.connect() as con:
        con.execute(
            """
            insert into jupiter_token_metadata_cache (
                mint, symbol, name, decimals, icon, token_program, is_verified,
                organic_score, organic_score_label, holder_count, liquidity_usd,
                usd_price, market_cap_usd, risk_status, source,
                discovered_sources_json, refreshed_at, jupiter_updated_at
            ) values (
                'fakeMint1111111111111111111111111111111111', 'CBDC',
                'Central Bank Digital Currency', 6, null, null, false,
                1, 'low', 1, 0, 0, 0, 'spam_review', 'unit', '[]', ?, null
            )
            """,
            [now],
        )
    config = tmp_path / "prices.json"
    config.write_text(
        json.dumps(
            {
                "assets": [
                    {
                        "symbol": "CBDC",
                        "defillama_id": (
                            "solana:fakeMint1111111111111111111111111111111111"
                        ),
                        "store_keys": ["CBDC"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        ExternalPriceBackfillService,
        "_fetch_defillama_current_prices_usd",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("spam_review must be blocked before provider access")
        ),
    )

    result = ExternalPriceBackfillService(store).run_current_portfolio(
        config_path=str(config),
        provider="coingecko",
        assets_filter=["CBDC"],
        max_requests=5,
        timeout_seconds=5,
        confidence=Decimal("0.95"),
        dry_run=False,
    )

    assert result.imported_prices == 0
    assert result.attempted == 0
    assert result.skipped == 1
    assert result.jobs[0].status == "skipped"
    assert result.jobs[0].reason == "token_risk_spam_review"
    assert "CBDC" not in store.latest_price_points()


def test_current_portfolio_price_backfill_prefers_exact_defillama_mint(
    tmp_path,
    monkeypatch,
):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    store.add_canonical_event(
        CanonicalEventCreate(
            source="manual-test",
            source_ref="jlwsol-balance",
            event_time=datetime(2026, 5, 24, 12, tzinfo=timezone.utc),
            event_type="transfer",
            asset="JLWSOL",
            quantity=Decimal("2"),
            account="wallet",
        )
    )
    BalanceLedgerBuilder(store).rebuild()
    mint_id = "solana:2uQsyo1fXXQkDtcpXnLofWy88PxcvnfH2L8FPSE62FVU"
    config = tmp_path / "prices.json"
    config.write_text(
        json.dumps(
            {
                "assets": [
                    {
                        "symbol": "JLWSOL",
                        "defillama_id": mint_id,
                        "store_keys": ["JLWSOL"],
                        "aliases": ["JLWSOL"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        ExternalPriceBackfillService,
        "_fetch_defillama_current_prices_usd",
        lambda self, client, token_ids: {mint_id: Decimal("75")},
    )
    fx_day = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
    monkeypatch.setattr(
        ExternalPriceBackfillService,
        "_fetch_frankfurter_usd_eur",
        lambda self, client: (Decimal("0.90"), fx_day),
    )
    client = TestClient(create_app(store))

    response = client.post(
        "/api/v1/prices/backfill/current-portfolio",
        json={
            "config_path": str(config),
            "assets": ["JLWSOL"],
            "max_requests": 5,
            "dry_run": False,
        },
    )

    assert response.status_code == 200
    body = response.json()["data"]
    assert body["imported_prices"] == 1
    assert body["jobs"][0]["provider_id"] == mint_id
    assert body["jobs"][0]["price_eur"] == "67.50"
    assert (
        body["jobs"][0]["source"]
        == f"defillama_token_current:usd_eur:frankfurter_latest:{fx_day}"
    )
    latest = store.latest_price_points()["JLWSOL"]
    assert latest.price_eur == Decimal("67.500000000000000000")


def test_current_portfolio_price_backfill_uses_current_frankfurter_v1_endpoint(
    tmp_path,
):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    service = ExternalPriceBackfillService(store)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.frankfurter.dev"
        assert request.url.path == "/v1/latest"
        assert request.url.params["from"] == "USD"
        assert request.url.params["to"] == "EUR"
        return httpx.Response(
            200,
            json={
                "amount": 1.0,
                "base": "USD",
                "date": "2026-07-17",
                "rates": {"EUR": 0.87451},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        rate, rate_date = service._fetch_frankfurter_usd_eur(client)

    assert rate == Decimal("0.87451")
    assert rate_date == "2026-07-17"


def test_production_price_config_binds_ambiguous_tokens_to_exact_solana_mints():
    payload = json.loads(
        (
            Path(__file__).resolve().parents[2]
            / "configs"
            / "crypto_price_sources.json"
        ).read_text(encoding="utf-8")
    )
    by_symbol = {item["symbol"]: item for item in payload["assets"]}

    assert by_symbol["CBDC"]["coingecko_id"] == "central-bank-digital-currency-memecoin"
    assert (
        by_symbol["CBDC"]["defillama_id"]
        == "solana:2KFZCkfxj1Us8YRQZa5vktSxy3GPzFZvVhWj91n8Fv2J"
    )
    assert by_symbol["CWIF"]["coingecko_id"] == "catwifhat-2"
    assert (
        by_symbol["CWIF"]["defillama_id"]
        == "solana:7atgF8KQo4wJrD5ATGX7t1V2zVvykPJbFfNeVf1icFv1"
    )
    assert "coingecko_id" not in by_symbol["JLWSOL"]
    assert (
        by_symbol["JLWSOL"]["defillama_id"]
        == "solana:2uQsyo1fXXQkDtcpXnLofWy88PxcvnfH2L8FPSE62FVU"
    )
    assert by_symbol["SHARK"]["coingecko_id"] == "sharky-fi"
    assert by_symbol["WBTC"]["coingecko_id"] == "wrapped-btc-wormhole"


def test_latest_prices_endpoint_lists_effective_prices(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    store.add_price_point(
        PricePointCreate(
            asset="USDT",
            price_eur=Decimal("0.89"),
            priced_at=datetime(2021, 4, 28, tzinfo=timezone.utc),
            source="manual-test",
        )
    )
    store.add_price_point(
        PricePointCreate(
            asset="USDT",
            price_eur=Decimal("0.90"),
            priced_at=datetime(2021, 4, 29, tzinfo=timezone.utc),
            source="manual-test",
        )
    )
    client = TestClient(create_app(store))

    response = client.get("/api/v1/prices/latest")

    assert response.status_code == 200
    prices = response.json()["data"]
    assert len(prices) == 1
    assert prices[0]["asset"] == "USDT"
    assert prices[0]["price_eur"] == "0.900000000000000000"


def test_export_readiness_endpoint_reports_status(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    client = TestClient(create_app(store))

    response = client.get("/api/v1/export/readiness")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["allow_export"] is True
    assert data["max_pdf_pages_per_file"] == 100


def test_delete_price_endpoint_removes_price_and_rebuilds(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    price = store.add_price_point(
        PricePointCreate(
            asset="USDT",
            price_eur=Decimal("0.90"),
            priced_at=datetime(2021, 4, 29, tzinfo=timezone.utc),
            source="manual-test",
        )
    )
    client = TestClient(create_app(store))

    response = client.delete(f"/api/v1/prices/{price.price_id}")

    assert response.status_code == 200
    assert response.json()["data"] == {"price_id": price.price_id, "deleted": True}
    assert store.list_price_points() == []


def test_delete_price_endpoint_warns_for_missing_price(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    client = TestClient(create_app(store))

    response = client.delete("/api/v1/prices/missing")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "warning"
    assert body["data"] == {"price_id": "missing", "deleted": False}
    assert body["warnings"][0]["code"] == "price_not_found"


def test_normalize_endpoint_reports_skipped_rows_as_warning(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    batch = CsvRawImporter(store).import_text(
        source="manual-csv",
        filename="broken.csv",
        content="time,asset,note\n2021-01-01T00:00:00Z,BTC,no amount\n",
    )
    client = TestClient(create_app(store))

    response = client.post(f"/api/v1/import/batches/{batch.batch_id}/normalize")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "warning"
    assert body["data"]["skipped_raw_objects"] == 1
    assert body["warnings"][0]["code"] == "raw_objects_skipped"


def test_import_run_endpoint_reports_full_pipeline_and_warnings(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    batch = CsvRawImporter(store).import_text(
        source="manual-csv",
        filename="mixed.csv",
        content=(
            "time,asset,amount,type,quote_asset,quote_quantity,account\n"
            "2021-01-01T00:00:00Z,USDT,10,deposit,EUR,9,test\n"
            "2021-01-02T00:00:00Z,BTC,,deposit,EUR,100,test\n"
        ),
    )
    client = TestClient(create_app(store))

    response = client.post(f"/api/v1/import/batches/{batch.batch_id}/run")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "warning"
    assert body["data"]["imported_rows"] == 2
    assert body["data"]["normalized_events"] == 1
    assert body["data"]["skipped_raw_objects"] == 1
    assert body["data"]["pipeline"]["balance_entries"] == 1
    assert body["warnings"][0]["code"] == "raw_objects_skipped"


def test_csv_preview_endpoint_warns_without_persisting(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    client = TestClient(create_app(store))

    response = client.post(
        "/api/v1/import/csv/preview",
        json={
            "source": "pionex",
            "filename": "broken.csv",
            "content": "time,asset,note\n2021-01-01T00:00:00Z,BTC,no amount\n",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "warning"
    assert body["data"]["can_import"] is False
    assert body["data"]["missing_required_groups"] == ["quantity"]
    assert body["warnings"][0]["code"] == "missing_required_columns"
    assert store.list_import_batches() == []


def test_csv_raw_import_endpoint_blocks_invalid_preview(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    client = TestClient(create_app(store))

    response = client.post(
        "/api/v1/import/csv/raw",
        json={
            "source": "pionex",
            "filename": "broken.csv",
            "content": "time,asset,note\n2021-01-01T00:00:00Z,BTC,no amount\n",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "error"
    assert body["data"] is None
    assert body["errors"][0]["code"] == "missing_required_columns"
    assert store.list_import_batches() == []


def test_csv_raw_import_endpoint_warns_for_duplicate(tmp_path):
    store = DuckDbStore(tmp_path / "steuerreport_v2.duckdb")
    client = TestClient(create_app(store))
    payload = {
        "source": "pionex",
        "filename": "pionex.csv",
        "content": "time,asset,amount,type\n2021-01-01T00:00:00Z,BTC,1,deposit\n",
    }
    first = client.post("/api/v1/import/csv/raw", json=payload)

    duplicate = client.post("/api/v1/import/csv/raw", json=payload)

    assert first.status_code == 200
    assert duplicate.status_code == 200
    body = duplicate.json()
    assert body["status"] == "warning"
    assert body["data"]["batch_id"] == first.json()["data"]["batch_id"]
    assert body["warnings"][0]["code"] == "duplicate_import"
