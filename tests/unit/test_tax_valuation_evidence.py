from datetime import datetime
from decimal import Decimal

from fastapi.testclient import TestClient
import pytest

from steuerreport_v2.api.app import create_app
from steuerreport_v2.contracts.events import CanonicalEventCreate
from steuerreport_v2.contracts.prices import PricePointCreate
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.fifo_methods import WALLET_DEPOT_FIFO_SCOPE
from steuerreport_v2.domain.tax import TaxService
from steuerreport_v2.domain.tax_valuation import read_tax_valuation


def trade(store, day, asset, quantity, quote_asset, quote_quantity, fee=None):
    return store.add_canonical_events([CanonicalEventCreate(
        source="binance", account="Synthetic Spot", event_type="trade",
        event_time=datetime(2024, 1, day, 12), asset=asset,
        quantity=Decimal(quantity), quote_asset=quote_asset, quote_quantity=Decimal(quote_quantity),
        fee_asset=fee[0] if fee else None, fee_quantity=Decimal(fee[1]) if fee else None,
    )])[0]


def price(store, day, hour, asset, value, source):
    return store.add_price_point(PricePointCreate(
        asset=asset, price_eur=Decimal(value), priced_at=datetime(2024, 1, day, hour), source=source,
    ))


@pytest.mark.parametrize("wallet", [False, True], ids=["global", "wallet"])
def test_rebuild_records_only_applied_trade_prices_and_fee_roles(tmp_path, monkeypatch, wallet):
    store = DuckDbStore(tmp_path / "synthetic-valuation.duckdb")
    trade(store, 1, "BNB", "1", "EUR", "8")
    buy = trade(store, 2, "BTC", "4", "EUR", "80", fee=("EUR", "1.20"))
    sale = trade(store, 3, "BTC", "-1", "EUR", "45", fee=("BNB", "0.1"))
    # For this received stable value the engine uses USDC, although BTC has a quote too.
    swap = trade(store, 4, "USDC", "30", "BTC", "1", fee=("USDC", "1"))
    point = price(store, 3, 9, "BNB", "14.20", "synthetic:fee")
    selected = price(store, 4, 9, "USDC", "0.91", "synthetic:selected")
    rejected = price(store, 4, 13, "USDC", "500", "synthetic:after-event")
    alternative = price(store, 4, 9, "BTC", "99", "synthetic:alternative")
    assert read_tax_valuation(store, buy.event_id).status == "not_recorded"
    if wallet:
        monkeypatch.setattr("steuerreport_v2.domain.tax.active_fifo_scope", lambda _store: WALLET_DEPOT_FIFO_SCOPE)
    tax = TaxService(store)
    run = tax.rebuild_fifo()
    client = TestClient(create_app(store))

    def evidence(event):
        response = client.get(f"/api/v1/activity/events/{event.event_id}/tax-valuation-evidence")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        result = response.json()["data"]
        assert result["run_id"] == tax.latest_summary().run_id
        assert result["status"] == "recorded"
        return {item["role"]: item for item in result["entries"]}

    bought = evidence(buy)
    assert bought["trade_buy"]["method"] == "booked_eur"
    assert Decimal(bought["trade_buy"]["transaction_unit_price_eur"]) == 20
    assert Decimal(bought["fee"]["amount_eur"]) == Decimal("1.20")
    assert bought["fee"]["allocation"] == "acquisition_cost"
    assert next(lot for lot in run.lots if lot.source_event_id == buy.event_id).cost_basis_eur_total == Decimal("81.20")

    sold = evidence(sale)
    assert Decimal(sold["trade_sell"]["amount_eur"]) == 45
    assert sold["fee"]["price_id"] == point.price_id
    assert Decimal(sold["fee"]["amount_eur"]) == Decimal("1.42")
    assert next(line for line in run.tax_lines if line.source_event_id == sale.event_id and line.asset == "BTC").disposal_proceeds_eur == Decimal("43.58")

    swapped = evidence(swap)
    assert swapped["swap"]["asset"] == "USDC"
    assert swapped["swap"]["price_id"] == selected.price_id
    assert swapped["swap"]["price_id"] not in {alternative.price_id, rejected.price_id}
    assert Decimal(swapped["swap"]["amount_eur"]) == Decimal("27.30")
    assert swapped["fee"]["method"] == "quantity_only"
    assert swapped["fee"]["amount_eur"] is None
    old = read_tax_valuation(store, swap.event_id)
    orphaned = run.tax_lines[0].model_copy(update={"lot_id": "orphan"})
    with pytest.raises(ValueError, match="Tabellentausch"):
        tax._replace_tax_tables(
            run.lots, [orphaned, *run.tax_lines[1:]], run.unmatched,
            fifo_method=tax.latest_summary().fifo_method,
        )
    assert read_tax_valuation(store, swap.event_id) == old
    price(store, 4, 11, "USDC", "1.20", "synthetic:later-import")
    TaxService(store).preview_global_fifo()
    assert read_tax_valuation(store, swap.event_id) == old


def test_missing_quote_does_not_show_future_price_or_provisional_zero_as_evidence(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic-missing-valuation.duckdb")
    buy = trade(store, 2, "BTC", "2", "USD", "50")
    price(store, 2, 13, "USD", "0.9", "synthetic:after-event")
    TaxService(store).rebuild_fifo()
    [entry] = read_tax_valuation(store, buy.event_id).entries
    assert entry.method == "missing_price"
    assert entry.amount_eur is None
    assert entry.price_id is None
    assert entry.transaction_unit_price_eur is None


def test_swap_sale_and_fee_in_received_asset_use_same_price(tmp_path):
    store = DuckDbStore(tmp_path / "synthetic-swap-valuation.duckdb")
    trade(store, 1, "BTC", "2", "EUR", "60")
    swap = trade(store, 2, "BTC", "-1", "USDC", "50", fee=("USDC", "1"))
    selected = price(store, 2, 9, "USDC", "0.80", "synthetic:received-asset")
    price(store, 2, 9, "BTC", "200", "synthetic:given-asset")
    run = TaxService(store).rebuild_fifo()
    principal, fee = read_tax_valuation(store, swap.event_id).entries
    assert principal.role == "swap" and fee.role == "fee"
    assert principal.price_id == fee.price_id == selected.price_id
    assert principal.amount_eur == 40 and fee.amount_eur == Decimal("0.80")
    assert fee.allocation == "net_quote_deduction"
    [sale] = run.tax_lines
    assert sale.disposal_proceeds_eur == Decimal("39.20")
