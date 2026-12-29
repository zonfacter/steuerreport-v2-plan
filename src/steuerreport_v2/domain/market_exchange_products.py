"""Versionierte Börsenprodukte für die Marktansicht. Keine Netzwerk- oder Steuerzuordnung."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext, ROUND_HALF_UP
import json
import re



# Schlüssel sind Produktcodes im jeweiligen Börsenkatalog, keine allgemeinen Ticker.
# IDs und Belegquellen: docs/RELEASE_0.2.0rc58.md. Neue Börsen brauchen auch einen Parser.
RULE_VERSION = "exchange-products/1"
PRODUCTS = {
    "binance": {
        "ADA": "cardano", "AVAX": "avalanche-2", "BNB": "binancecoin", "BONK": "bonk",
        "BTC": "bitcoin", "BUSD": "binance-usd", "DOGE": "dogecoin", "ETH": "ethereum",
        "ETHW": "ethereum-pow-iou", "HNT": "helium", "JUP": "jupiter-exchange-solana",
        "LINK": "chainlink", "PEPE": "pepe", "SOL": "solana", "TRUMP": "official-trump",
        "TRX": "tron", "USDC": "usd-coin", "USDT": "tether", "XLM": "stellar", "XRP": "ripple",
    },
    "binance_simple_earn_api": {"JUP": "jupiter-exchange-solana", "SOL": "solana"},
    "bitget": {
        "BTC": "bitcoin", "HNT": "helium", "JUP": "jupiter-exchange-solana",
        "SOL": "solana", "USDC": "usd-coin", "USDT": "tether", "XRP": "ripple",
    },
    "pionex": {
        "BTC": "bitcoin", "BUSD": "binance-usd", "HNT": "helium",
        "JUP": "jupiter-exchange-solana", "SOL": "solana", "USDT": "tether",
    },
}
# Auslaufende Produkte ohne sicheren aktuellen Nachfolger bleiben gesperrt.
MIGRATION_REVIEW = {("pionex", "MXC")}
_FIRST = {
    "JUP": date(2024, 1, 31), "TRUMP": date(2025, 1, 19), "PEPE": date(2023, 5, 5),
    "BONK": date(2023, 12, 15), "ETHW": date(2022, 9, 15),
}
_LEDGER = {"User ID", "Time", "Account", "Operation", "Change", "Coin", "Remark"}
_OPERATIONS = {
    "Simple Earn Flexible Subscription", "Simple Earn Flexible Interest", "Simple Earn Locked Rewards",
    "Simple Earn Flexible Redemption", "Simple Earn Locked Redemption", "Simple Earn Locked Subscription",
    "Transaction Fee", "Sell", "Fee", "Buy", "Transaction Revenue", "Transaction Sold", "Transaction Buy",
    "Transaction Spend", "Staking Rewards", "Staking Purchase", "Staking Redemption", "Small Assets Exchange BNB",
    "Deposit", "Withdraw", "Index-auto-investment - Redeem Positions", "Binance Convert", "Buy Crypto With Fiat",
    "Transaction Related", "Transfer Between Main Account/Futures and Margin Account",
    "Transfer Between Spot Account and UM Futures Account", "Transfer Between Spot Account and CM Futures Account",
    "Buy Crypto With Card", "SOL Staking - Purchase", "Airdrop Assets", "Distribution", "Asset Recovery",
    "Token Swap - Distribution", "Crypto Box", "BNSOL Staking - Extra Rewards",
}
_EARN = set("account_type amount asset position_id product_id purchase_id record_type redeem_id rewards "
            "source_ref status time time_iso type".split())
_LOSS = set("deliver_date is_complete loss_amount original_amount provider_adjustment_kind provider_evidence "
            "reward_amount reward_asset".split())
_AUTO = set("account amount asset note quote_asset quote_quantity time tx_id type".split())
_FIAT = {"Fee", "Method", "Price", "Receive Amount", "Spend Amount", "Status", "Time", "Transaction ID"}
_DEPOSIT = {"Address", "Amount", "Coin", "Network", "Status", "TXID", "Time"}
_SPOT = set("amount date(UTC+0) executed_qty fee fee_coin market_type order_type price side state symbol tax_id".split())
_CASH = {"Action", "Amount (USDT)", "Amount after freeze (Coin quantity)", "Amount after freeze (USDT)",
         "Amount before freeze (USDT)", "Amount locked (Coin quantity)", "Amount locked (USDT)",
         "Amount before freeze (Coin quantity)", "Balance after action (Coin quantity)",
         "Balance before action (Coin quantity)",
         "Balance after action (USDT)", "Balance before action (USDT)", "Coin", "Creation timestamp (+8 UTC)",
         "Fee (Coin quantity)", "Fee (USDT)", "Order no.", "Pre-lock amount (Coin quantity)",
         "Pre-lock amount (USDT)", "Quantity", "Type", "UID"}
_CONTRACT = {"Action (English)", "Balance before action", "Coin", "Fee", "Surplus/deduction (after fee)",
             "Surplus/deduction (before fee)", "Timestamp UTC+8 (Order)", "Trading Pair", "UID"}
_ARCHIVE = {"Account", "Action", "Time", "receipt_provenance_json", "source_ref", "tx_id"}
_TRADE = _ARCHIVE | {"Quantity", "Trading Pair", "Transacted amount", "fee_asset", "fee_quantity"}
_RECEIPT = {"receipt_fee_asset", "receipt_fee_posting_treatment", "receipt_fee_quantity", "receipt_fee_tax_role"}


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate_exchange_field")
        result[key] = value
    return result


def _read(raw):
    obj = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(obj, dict):
        raise ValueError("exchange_row_invalid")
    return obj


def _utc(value):
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def _stored(value):
    # Die kanonische Tabelle speichert DECIMAL(38,18).
    if value is None:
        return None
    with localcontext() as ctx:
        ctx.prec = 40
        return value.quantize(Decimal("1e-18"), rounding=ROUND_HALF_UP)


def _key(e):
    return (e.asset, _stored(e.quantity), e.quote_asset, _stored(e.quote_quantity),
            e.fee_asset, _stored(e.fee_quantity), _utc(e.event_time), e.tx_id, e.account, e.event_type, e.source_ref)


def _earn(p, e):
    kind = p["record_type"]
    locked = kind.startswith("locked_")
    if (p.keys() != (_EARN | _LOSS if kind == "locked_redemption_loss" else _EARN)
            or p["asset"] != e.asset or not p["source_ref"]
            or p["account_type"] != ("simple_earn_locked" if locked else "simple_earn_flexible")
            or not re.fullmatch(re.escape(e.asset) + (r"\*[0-9]+" if locked else r"[0-9]+"), p["product_id"].upper())
            or datetime.fromtimestamp(int(p["time"]) / 1000, timezone.utc) != e.event_time):
        return False
    states = {
        "flexible_rewards_realtime": "", "locked_rewards": "", "flexible_subscription": "SUCCESS",
        "locked_subscription": "SUCCESS", "flexible_redemption": "PAID",
        "locked_redemption": "PAID", "locked_redemption_loss": "PAID",
    }
    return kind in states and p["status"] == states[kind]


def _auto_buy(p, e):
    if p["type"] != "buy" or e.event_type != "trade" or e.quantity <= 0 or e.quote_quantity <= 0:
        return False
    a = _read(p["note"])
    return (a["transactionStatus"] == "SUCCESS" and a["targetAsset"] == e.asset == p["asset"]
            and a["sourceAsset"] == e.quote_asset == p["quote_asset"] and e.quote_asset != e.asset
            and Decimal(str(a["targetAssetAmount"])) == e.quantity
            and Decimal(str(a["sourceAssetAmount"])) == e.quote_quantity
            and datetime.fromtimestamp(int(a["transactionDateTime"]) / 1000, timezone.utc) == e.event_time
            and str(a["id"]) and e.tx_id == "binance-auto-invest-success:" + str(a["id"]))


def _binance(p, e):
    if p.keys() == _LEDGER:
        if e.event_time.date() > date(2023, 3, 24) and "HNT" in (e.asset, e.quote_asset):
            if p["Operation"] != "Asset Recovery" or e.event_type != "transfer":
                return False
        # Der Importer führt die zugehörigen Gegenzeilen und Gebühren vor dem Vergleich zusammen.
        if not (p["User ID"] and p["Account"] and p["Operation"] in _OPERATIONS and p["Change"]):
            return False
        if p["Operation"] == "Small Assets Exchange BNB":
            return e.quote_asset == "BNB" and e.asset != "BNB" and e.quantity < 0 and e.quote_quantity > 0
        return p["Coin"] == e.asset and (e.event_type != "unknown" or not e.quantity)
    if p.keys() == _FIAT:
        return (p["Status"] == "Successful" and p["Transaction ID"] == e.tx_id
                and p["Receive Amount"].endswith(e.asset) and e.quote_asset == "EUR")
    if p.keys() == _DEPOSIT:
        # Zeit, Menge, Richtung und TXID prüft zusätzlich der bestehende Einzahlungsparser.
        return (p["Coin"], p["Network"]) in {("HNT", "HNT"), ("JUP", "SOL")}
    return p.keys() == _AUTO and _auto_buy(p, e)


def _pionex(p, e):
    if p.keys() == {"amount", "coin", "date(UTC+0)", "fee", "network", "tx_type", "txid"}:
        return (p["coin"] == e.asset and p["txid"] and e.tx_id == p["txid"]
                and (p["coin"], p["network"]) in {("USDT", "TRC20"), ("SOL", "Mainnet")}
                and p["tx_type"] == ("DEPOSIT" if e.quantity > 0 else "WITHDRAW")
                and (not e.fee_quantity or (e.fee_asset in (None, e.asset) and Decimal(p["fee"]) == e.fee_quantity)))
    if p.keys() == {"amount", "coin", "date(UTC+0)", "price", "swap_value"}:
        return (p["coin"] == e.asset and e.quantity < 0 and e.quote_asset == "USDT"
                and Decimal(p["swap_value"]) == e.quote_quantity > 0)
    return False

def _bitget(p, e):
    if p.keys() in (_CASH, _CASH | {"Account", "receipt_provenance_json", "source_ref"}):
        return (p["UID"] and p["Coin"] == e.asset and p["Order no."] and e.tx_id == p["Order no."]
                and p["Type"] in {"Trading", "Fund transfer", "Deposit", "Withdrawal"}
                and p["Action"] in {"ORDER_DEALT_IN", "ORDER_DEALT_FROZEN_OUT", "STRATEGY_TRANSFER_IN",
                                    "STRATEGY_TRANSFER_OUT", "TRANSFER_OUT", "RECHARGE", "WITHDRAW",
                                    "WITHDRAW_FROZEN", "NEW_FIAT_RECHARGE_USER_IN"}
                and (not e.fee_quantity or e.fee_asset == e.asset)
                and (not e.quote_quantity or e.quote_asset == "USDT" or (
                    e.asset == "USDT" and e.quote_asset is None and e.quantity == e.quote_quantity)))
    if p.keys() == _CONTRACT:
        return (p["UID"] and p["Coin"] == e.asset == "USDT" and not e.quote_quantity
                and (not e.fee_quantity or e.fee_asset == e.asset)
                and (p["Trading Pair"] == "-" or p["Trading Pair"].endswith("USDT_UMCBL")))
    if not (_ARCHIVE <= p.keys() and p["Account"] == e.account and p["tx_id"] == e.tx_id
            and p["source_ref"] and p["tx_id"]):
        return False
    proof = _read(p["receipt_provenance_json"])
    if p.keys() == _ARCHIVE | {"Amount", "Asset", "receipt_movement_kind"}:
        return (p["receipt_movement_kind"] == "owned_product_to_owned_product"
                and p["Asset"] == e.asset and p["Action"] == ("deposit" if e.quantity > 0 else "withdrawal")
                and proof["original"] and proof["counterpart"] and proof["zip_sha256"])
    if (p.keys() not in (_TRADE, _TRADE | _RECEIPT) or not e.quote_quantity or e.asset == e.quote_asset
            or p["Trading Pair"] != f"{e.asset}/{e.quote_asset}" or not e.quantity
            or p["Action"] != ("buy" if e.quantity > 0 else "sell")
            or p["fee_asset"] != e.fee_asset or e.fee_asset not in {e.asset, e.quote_asset}):
        return False
    if p.keys() == _TRADE:
        return proof["native_api_originals"] and proof["web_originals"] and proof["zip_sha256"]
    economic = proof["economic_posting_evidence"]
    incoming, outgoing = (e.asset, e.quote_asset) if e.quantity > 0 else (e.quote_asset, e.asset)
    return (proof["source_zip_sha256"] and proof["original_rows"] and economic["received"] == incoming
            and economic["outgoing"] == outgoing and p["receipt_fee_asset"] == e.fee_asset == incoming
            and Decimal(economic["received_quantity"]) == (e.quantity if e.quantity > 0 else e.quote_quantity)
            and Decimal(economic["outgoing_quantity"]) == (-e.quote_quantity if e.quantity > 0 else e.quantity)
            and p["receipt_fee_posting_treatment"] in {
                "already_reflected_in_posted_balance", "separately_debited_in_running_balance",
            } and Decimal(p["receipt_fee_quantity"]) > 0)


_PARSERS = {"binance": _binance, "bitget": _bitget, "binance_simple_earn_api": _earn, "pionex": _pionex}


def _spot(p):
    # Pionex führt Menge, Gegenwert und Gebühr unabhängig. Stornierte Aufträge
    # nur für die tatsächlich ausgeführte, positive Teilmenge berücksichtigen.
    base, quote = p["symbol"].split("_")
    buy = p["side"] == "BUY"
    amount, units, fee = (Decimal(p[k]) for k in ("amount", "executed_qty", "fee"))
    price = Decimal(p["price"])
    if (not base or not quote or base == quote or not p["tax_id"] or p["market_type"] != "Spot"
            or not price.is_finite() or price < 0 or (not price and p["order_type"] == "LIMIT")
            or p["side"] not in ("BUY", "SELL") or p["order_type"] not in ("LIMIT", "MARKET")
            or p["state"] not in ("FILLED", "CANCELED")
            or not all(v.is_finite() for v in (amount, units, fee)) or min(units, amount) <= 0 or fee < 0
            or p["fee_coin"] != (base if buy else quote)):
        raise ValueError("pionex_execution_invalid")
    return (base, units if buy else -units, quote, amount, p["fee_coin"], fee,
            datetime.strptime(p["date(UTC+0)"], "%Y-%m-%d %H:%M:%S"),
            p["tax_id"], "pionex", "trade", p["tax_id"])


_BAD_ROW = (KeyError, ValueError, TypeError, ArithmeticError, IndexError, AttributeError, OSError, RecursionError)


def _batch(normalizer, source, rows, filename, connection):
    zone = normalizer._timezone_from_text(filename or "") if source == "binance" else None
    if source == "bitget":
        zone = timezone(timedelta(hours=8))
    bound = f"connection:{connection}" if connection and source in {"binance", "bitget"} else None
    events = []
    for rid, raw in rows:
        p = _read(raw)
        if source == "pionex" and p.keys() == _SPOT:
            yield rid, _spot(p), True
            continue
        if source == "binance" and p.keys() not in (_LEDGER, _DEPOSIT, _AUTO, _FIAT):
            continue
        e = normalizer._row_to_event(source, rid, p, default_timezone=zone, bound_account=bound)
        if e is not None:
            events.append((e, p))
    if source == "binance":
        if len({p["User ID"] for _, p in events if p.keys() == _LEDGER}) > 1:
            raise ValueError("mixed_statement")
        events = normalizer.replay_binance_statement(events)
    buys = defaultdict(list)
    offsets = defaultdict(list)
    for e, p in events:
        try:
            if source == "binance" and p.keys() == _AUTO and p["type"] == "transfer":
                offsets[e.account, e.asset].append(e)
                continue
            if not _PARSERS[source](p, e):
                continue
            if source == "binance" and p.keys() == _AUTO:
                buys[e.account, e.asset].append(e)
            if source == "bitget" and p.get("receipt_fee_posting_treatment") == "already_reflected_in_posted_balance":
                e = e.model_copy(update={"fee_quantity": Decimal(p["receipt_fee_quantity"])})
            if source == "bitget" and "receipt_fee_quantity" in p and Decimal(p["receipt_fee_quantity"]) != e.fee_quantity:
                continue
            # Eine USDT-Bewertungsspalte belegt allein kein USDT-Produkt.
            yield e.raw_object_id, _key(e), not (source == "bitget" and e.event_type == "transfer")
            if source == "binance_simple_earn_api" and e.event_type == "transfer" and e.quantity and e.source_ref:
                mirror = e.model_copy(update={"source_ref": e.source_ref + ":spot_mirror",
                                              "quantity": -e.quantity, "account": "Spot"})
                yield e.raw_object_id, _key(mirror), False
        except _BAD_ROW:
            continue
    for key, group in offsets.items():
        # Eine abgeleitete Gegenbuchung darf nur genau die belegten Käufe ausgleichen.
        if len(group) != 1 or not buys[key]:
            continue
        e = group[0]
        if (e.tx_id and e.tx_id.startswith(f"binance-auto-invest-redemption-offset:{e.asset}:")
                and e.quantity < 0 and not e.quote_quantity and not e.fee_quantity
                and all(b.event_time <= e.event_time for b in buys[key])
                and len({b.tx_id for b in buys[key]}) == len(buys[key])
                and sum((b.quantity for b in buys[key]), Decimal(0)) == -e.quantity):
            yield e.raw_object_id, _key(e), False


def replay_products(store, con, sources):
    """Pro Rohobjekt und vollständiger Ereignissignatur. Nur lesen, nie normalize_batch aufrufen."""
    if not sources:
        return {}
    from steuerreport_v2.importers.raw_normalizer import RawNormalizer

    groups = defaultdict(list)
    for source, bid, filename, conn, rid, raw in con.execute("""
        select b.source, b.batch_id, b.filename, b.connection_id, r.raw_object_id, r.payload_json
        from raw_objects r join raw_import_batches b on b.batch_id=r.batch_id
        where b.source in (select unnest(?)) order by r.row_number nulls last, r.created_at
    """, [sorted(sources)]).fetchall():
        groups[source, bid, filename, conn].append((rid, raw))
    result = {}
    normalizer = RawNormalizer(store)
    for (source, _, filename, connection), rows in groups.items():
        try:
            entries = list(_batch(normalizer, source, rows, filename, connection))
        except _BAD_ROW:
            continue
        for rid, fingerprint, primary in entries:
            result[rid, fingerprint] = primary
    return result


# Ein abweichender Vertrag mit gleichem Kürzel darf ein Börsenprodukt nie übernehmen.
# Diese Bindungen bestätigen nur eine bereits unabhängig belegte Wallet-Identität.
_MINTS = {
    "helium": ("hntyVP6YFm1Hg25TN9WGLqM12b8TQmcknKrdu1oxWux", 8),
    "jupiter-exchange-solana": ("JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN", 6),
    "usd-coin": ("EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", 6),
    "tether": ("Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB", 6),
}


def compatible_contract(product, identity):
    expected = _MINTS.get(product)
    return bool(expected and identity.network == "solana" and expected[0] == identity.contract
                and identity.decimals in (None, expected[1]))


def product_for(source, symbol, at, configured):
    expected = PRODUCTS.get(source, {}).get(symbol)
    if (source, symbol) in MIGRATION_REVIEW or not expected or configured != expected or at.date() < _FIRST.get(symbol, date.min):
        return None
    return expected
