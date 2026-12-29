"""Originale Tokenidentitaet vor Preisplanung und Freigabe pruefen, nie raten."""
from __future__ import annotations

import ast
from collections import Counter
from dataclasses import dataclass
from contextlib import nullcontext
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext
import json
import re
from typing import get_args

from steuerreport_v2.contracts.connections import Provider
from steuerreport_v2.db.duckdb_store import DuckDbStore
from steuerreport_v2.domain.market_exchange_products import (
    MIGRATION_REVIEW, PRODUCTS, compatible_contract, product_for, replay_products,
)


_MINT = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")
_EVM = re.compile(r"0x[0-9a-fA-F]{40}")
_ALIASES = {
    "eth": "ethereum", "eip155:1": "ethereum", "sol": "solana", "btc": "bitcoin",
    "doge": "dogecoin", "bch": "bitcoin-cash", "bitcoin cash": "bitcoin-cash",
}
# Nur diese Netzwerk-/Anbieterpaare haben einen eigenen nativen Originalpfad.
NATIVE_PRICE_IDENTITIES = {
    "BTC": ("bitcoin", "bitcoin", "BTC-USD"),
    "ETH": ("ethereum", "ethereum", "ETH-USD"),
    "SOL": ("solana", "solana", "SOL-USD"),
    "BCH": ("bitcoin-cash", "bitcoin-cash", "BCH-USD"),
    "DOGE": ("dogecoin", "dogecoin", "DOGE-USD"),
}
_MINT_FIELDS = ("mint", "mint_address", "mintAddress")
_CONTRACT_FIELDS = (*_MINT_FIELDS, "contract_address", "contractAddress", "token_address", "tokenAddress")
_ETH_MAINNET_IDS = {"1", "0x1", "eip155:1"}
_EXCHANGE_SOURCES = tuple(sorted(set(get_args(Provider)) | {"mexc", "binance_simple_earn_api"}))
EXCHANGE_EVIDENCE_MISSING = "price_mapping_exchange_evidence_missing"


def network_name(value: str) -> str:
    normalized = value.strip().lower()
    return _ALIASES.get(normalized, normalized)


def _field_values(payload: dict, prefix: str, fields: tuple[str, ...]) -> list:
    return [value for field in fields if (value := payload.get(prefix + field)) not in (None, "")]


def native_role_evidence(payload: dict, prefix: str, asset: str, network: str) -> bool:
    """Ein Netz ist nur für die konkret belegte Haupt-, Gegen- oder Gebührenrolle gültig."""
    networks = _field_values(payload, prefix, ("network", "chain"))
    if not networks or any(not isinstance(value, str) or network_name(value) != network for value in networks):
        return False
    if _field_values(payload, prefix, (*_CONTRACT_FIELDS, "asset_address", "assetAddress")):
        return False
    for field, expected in (("is_wrapped", False), ("isWrapped", False), ("is_native", True), ("isNative", True)):
        claim = payload.get(prefix + field)
        if claim is not None and claim is not expected:
            return False
    for standard in _field_values(payload, prefix, ("token_standard", "tokenStandard")):
        if not isinstance(standard, str) or standard.strip().lower() != "native":
            return False
    for value in _field_values(payload, prefix, ("chain_id", "chainId")):
        if (network != "ethereum" or type(value) not in (int, str)
                or str(value).strip().lower() not in _ETH_MAINNET_IDS):
            return False
    return all(isinstance(value, str) and value.strip().upper() == asset
               for value in _field_values(payload, prefix, ("asset", "symbol", "currency")))


def _defillama_coingecko_id(provider_id: str | None) -> str | None:
    if provider_id and provider_id.startswith("coingecko:"):
        return provider_id.removeprefix("coingecko:")
    return None


def coingecko_lookup_id(provider: str, provider_id: str | None) -> str | None:
    return provider_id if provider == "coingecko" else _defillama_coingecko_id(provider_id)


def _normalize_contract(value: object, network: str) -> str:
    if not isinstance(value, str):
        raise ValueError("asset_contract_invalid")
    contract = value.strip()
    if network == "solana":
        if _MINT.fullmatch(contract) is None:
            raise ValueError("asset_contract_invalid")
    elif contract.startswith("0x"):
        if _EVM.fullmatch(contract) is None:
            raise ValueError("asset_contract_invalid")
        contract = contract.lower()
    elif re.fullmatch(r"[A-Za-z0-9_.:/-]{1,150}", contract) is None:
        raise ValueError("asset_contract_invalid")
    return contract


@dataclass(frozen=True)
class TokenIdentity:
    network: str
    contract: str
    decimals: int | None = None

    @property
    def key(self) -> tuple[str, str]:
        return self.network, self.contract

    @property
    def provider_id(self) -> str:
        return self.network + ":" + self.contract


def identity_from_payload(payload: dict, *, role: str, source: str,
                          quantity: Decimal) -> TokenIdentity | None:
    prefix = "" if role == "asset" else "quote_" if role == "quote_asset" else "fee_"
    addresses = _field_values(payload, prefix, _CONTRACT_FIELDS)
    if not addresses:
        return None
    if any(value is not False for value in _field_values(payload, prefix, ("is_native", "isNative"))):
        raise ValueError("asset_identity_conflict")
    reported_networks = [value for field in ("network", "chain")
                         if (value := payload.get(prefix + field)) is not None and value != ""]
    if not reported_networks and (_field_values(payload, prefix, _MINT_FIELDS) or "solana" in source.lower()):
        reported_networks = ["solana"]
    if not reported_networks or any(not isinstance(value, str) or not value.strip() for value in reported_networks):
        raise ValueError("asset_network_missing")
    networks = {network_name(value) for value in reported_networks}
    if len(networks) != 1:
        raise ValueError("asset_identity_conflict")
    network, = networks
    chain_ids = _field_values(payload, prefix, ("chain_id", "chainId"))
    if network == "ethereum" and any(
        type(value) not in (int, str) or str(value).strip().lower() not in _ETH_MAINNET_IDS for value in chain_ids
    ):
        raise ValueError("asset_identity_conflict")
    contracts = {_normalize_contract(value, network) for value in addresses}
    if len(contracts) > 1:
        raise ValueError("asset_identity_conflict")
    decimals = payload.get(prefix + "decimals")
    if decimals is not None:
        if isinstance(decimals, bool) or not isinstance(decimals, (int, str)):
            raise ValueError("asset_decimals_invalid")
        if isinstance(decimals, str) and not decimals.isdecimal():
            raise ValueError("asset_decimals_invalid")
        decimals = int(decimals)
        if not 0 <= decimals <= 255:
            raise ValueError("asset_decimals_invalid")
    raw_amount = payload.get(prefix + "amount_raw")
    if raw_amount is not None:
        if decimals is None:
            raise ValueError("asset_decimals_missing_for_raw_amount")
        try:
            amount = Decimal(str(raw_amount))
            if not amount.is_finite() or amount != amount.to_integral_value():
                raise ValueError("asset_raw_amount_invalid")
            with localcontext() as context:
                context.prec = 80
                if abs(amount.scaleb(-decimals)) != abs(quantity):
                    raise ValueError("asset_quantity_decimals_mismatch")
        except InvalidOperation as exc:
            raise ValueError("asset_raw_amount_invalid") from exc
    return TokenIdentity(network, contracts.pop(), decimals)


def _legacy_solscan_identity(payload: dict, *, asset: str, quantity: Decimal, event_time: datetime,
                             tx_id: str | None, account: str | None) -> TokenIdentity:
    """Verify the original Solscan balance change carried by a legacy RPC import."""
    invalid = "solscan_asset_identity_evidence_mismatch"
    original = payload.get("raw_row")
    if isinstance(original, str) and len(original) <= 32 * 1024:
        try:
            original = ast.literal_eval(original)
        except (ValueError, SyntaxError, RecursionError, OverflowError):
            raise ValueError(invalid) from None
    if not isinstance(original, dict):
        raise ValueError(invalid)
    if (payload.get("asset") != asset or not isinstance(tx_id, str)
            or payload.get("tx_id") != tx_id or original.get("trans_id") != tx_id
            or not isinstance(account, str) or payload.get("wallet_address") != account
            or original.get("address") != account or payload.get("asset_address") != original.get("token_address")):
        raise ValueError(invalid)
    fields = ("token_decimals", "amount", "pre_balance", "post_balance", "block_time")
    if any(type(original.get(field)) is not int for field in fields):
        raise ValueError(invalid)
    decimals, amount, before, after, block_time = (original[field] for field in fields)
    utc = event_time.replace(tzinfo=timezone.utc) if event_time.tzinfo is None else event_time.astimezone(timezone.utc)
    delta = after - before
    if (not 0 <= decimals <= 255 or min(before, after) < 0 or delta == 0
            or abs(amount) != abs(delta) or block_time != int(utc.timestamp())
            or original.get("change_type") != ("inc" if delta > 0 else "dec")
            or payload.get("side") != ("in" if delta > 0 else "out")):
        raise ValueError(invalid)
    try:
        raw_time = datetime.fromisoformat(payload["timestamp_utc"])
        if raw_time.tzinfo is None or raw_time != utc:
            raise ValueError(invalid)
        with localcontext() as context:
            context.prec = 80
            if Decimal(delta).scaleb(-decimals) != quantity or Decimal(str(payload["quantity"])) != quantity:
                raise ValueError(invalid)
    except (InvalidOperation, KeyError, TypeError):
        raise ValueError(invalid) from None
    return TokenIdentity("solana", _normalize_contract(original.get("token_address"), "solana"), decimals)


_BINANCE_DEPOSIT_COLUMNS = {"Address", "Amount", "Coin", "Network", "Status", "TXID", "Time"}


def _binance_deposit_evidence(payload: dict, symbol: str, quantity: Decimal, event_time: datetime,
                              tx_id: str | None, event_type: str, filename: str | None) -> dict:
    """Nur die Hauptrolle einer abgeschlossenen Einzahlung im bekannten CSV-Format."""
    from steuerreport_v2.domain.solana_receipts import decode_base58
    from steuerreport_v2.importers.raw_normalizer import RawNormalizer

    invalid = "asset_identity_conflict"
    if (event_type != "transfer" or quantity <= 0 or not tx_id
            or any(not isinstance(value, str) or not value.strip() for value in payload.values())
            or payload["Status"].strip().lower() != "completed" or payload["TXID"].strip() != tx_id
            or payload["Coin"].strip().upper() != symbol):
        raise ValueError(invalid)
    try:
        amount = Decimal(payload["Amount"].strip())
        zone = RawNormalizer._timezone_from_text(filename or "") or timezone.utc
        timestamp = RawNormalizer._parse_datetime(payload["Time"], default_timezone=zone)
        if symbol == "SOL" and len(decode_base58(tx_id)) != 64:
            raise ValueError(invalid)
        if symbol in {"BTC", "DOGE", "BCH"} and not re.fullmatch(r"[a-fA-F0-9]{64}", tx_id):
            raise ValueError(invalid)
        if symbol == "ETH" and not re.fullmatch(r"0x[a-fA-F0-9]{64}", tx_id):
            raise ValueError(invalid)
    except (InvalidOperation, ValueError, OverflowError) as exc:
        raise ValueError(invalid) from exc
    if event_time.tzinfo is None:
        event_time = event_time.replace(tzinfo=timezone.utc)
    if not amount.is_finite() or amount != quantity or timestamp != event_time:
        raise ValueError(invalid)
    network = network_name(payload["Network"])
    native = NATIVE_PRICE_IDENTITIES.get(symbol)
    if native and network != native[0]:
        raise ValueError(invalid)
    # Das Netz allein belegt weder eine SPL-Mint noch eine Migration zwischen Netzen.
    return {"asset": symbol, "network": network}


_MARKET_COLUMNS = {
    "Coin": "coin", "Asset": "asset", "Symbol": "symbol", "Currency": "currency",
    "Network": "network", "Chain": "chain", "Chain ID": "chain_id",
    "Contract Address": "contract_address", "Token Address": "token_address",
    "Mint": "mint", "Mint Address": "mint_address", "Asset Address": "asset_address",
    "Decimals": "decimals", "Amount Raw": "amount_raw", "Is Native": "is_native",
    "Is Wrapped": "is_wrapped", "Token Standard": "token_standard",
}


def _market_exchange_evidence(payload: dict, prefix: str, symbol: str) -> dict:
    """Nur für Marktbeobachtungen. Keine Rollen aus Paaren oder Wallet-Adressen ableiten."""
    title = {"": "", "quote_": "Quote ", "fee_": "Fee "}[prefix]
    fields = {prefix + field: payload[title + column] for column, field in _MARKET_COLUMNS.items()
              if payload.get(title + column) not in (None, "")}
    if not fields:
        # Im Pionex-Rohformat heißt das Asset „coin“. Ein Widerspruch zum
        # kanonischen Asset darf dort ebenfalls keinen nativen Kurs zulassen.
        coin = payload.get(prefix + "coin")
        if (coin not in (None, "") and _field_values(payload, prefix, ("network", "chain", *_CONTRACT_FIELDS))
                and (not isinstance(coin, str) or coin.strip().upper() != symbol)):
            raise ValueError("asset_identity_conflict")
        return payload
    for key, value in fields.items():
        if key in (prefix + "is_native", prefix + "is_wrapped") and isinstance(value, str):
            value = {"true": True, "false": False}.get(value.strip().lower())
            if value is None:
                raise ValueError("asset_identity_conflict")
            fields[key] = value
        if key in payload and (type(payload[key]) is not type(value) or payload[key] != value):
            raise ValueError("asset_identity_conflict")
    evidence = {**payload, **fields}
    names = _field_values(evidence, prefix, ("coin", "asset", "symbol", "currency"))
    if any(not isinstance(name, str) or name.strip().upper() != symbol for name in names):
        raise ValueError("asset_identity_conflict")
    if len(fields) == len(_field_values(fields, prefix, ("coin", "asset", "symbol", "currency"))):
        return payload
    # Neue Spalten nur gemeinsam mit der expliziten Rolle und dem zugehörigen Netz akzeptieren.
    if not names or not _field_values(evidence, prefix, ("network", "chain")):
        raise ValueError("asset_identity_conflict")
    if not _field_values(evidence, prefix, _CONTRACT_FIELDS) and evidence.get(prefix + "is_native") is not True:
        raise ValueError("asset_identity_conflict")
    return evidence


class AssetIdentityIndex:
    def __init__(self, store: DuckDbStore, *, connection=None, asset: str | None = None,
                 market_exchange_columns: bool = False, market_catalog: dict[str, str] | None = None) -> None:
        self.identities: dict[str, TokenIdentity] = {}
        self.problems: dict[str, str] = {}
        self.verified_legacy_solscan_assets: set[str] = set()
        self._unidentified_exchange_assets: set[str] = set()
        self.exchange_gaps: dict[str, Counter[tuple[str, str, str]]] = {}
        self.native_assets: set[str] = set()
        self.market_products: dict[str, str] = {}
        self.market_sources: dict[str, set[str]] = {}
        confirmed = set()
        secondary = Counter()
        catalog = market_catalog if market_exchange_columns and market_catalog else {}
        candidates: dict[str, list[TokenIdentity]] = {}
        with (nullcontext(connection) if connection is not None else store.connect()) as con:
            params = [list(_EXCHANGE_SOURCES)]
            asset_filter = ""
            if asset:
                asset_filter = " and (upper(e.asset)=? or upper(e.quote_asset)=? or upper(e.fee_asset)=?)"
                params.extend([asset.upper()] * 3)
            query = """select e.asset,e.quantity,e.quote_asset,e.quote_quantity,
                e.fee_asset,e.fee_quantity,e.source,r.payload_json,e.event_time,e.tx_id,e.account,b.source,e.event_type,
                case when e.source='binance' then b.filename end, e.raw_object_id, e.source_ref
                from canonical_events e left join raw_objects r on r.raw_object_id=e.raw_object_id
                left join raw_import_batches b on b.batch_id=r.batch_id
                where (r.raw_object_id is not null or lower(e.source) in (select unnest(?)))"""
            rows = con.execute(query + asset_filter + " order by e.event_id", params).fetchall()
            candidates_by_source = {source: catalog.keys() & products.keys() for source, products in PRODUCTS.items()}
            sources = {row[6] for row in rows if catalog and row[6] in candidates_by_source
                       and candidates_by_source[row[6]].intersection((row[0], row[2], row[4]))}
            replay = replay_products(store, con, sources)
        for (asset, quantity, quote, quote_quantity, fee, fee_quantity, source, raw, event_time, tx_id,
             account, batch_source, event_type, filename, raw_id, source_ref) in rows:
            match = replay.get((raw_id, (asset, quantity, quote, quote_quantity, fee, fee_quantity,
                                         event_time, tx_id, account, event_type, source_ref))) if replay else None
            is_exchange = source.lower() in _EXCHANGE_SOURCES
            try:
                payload = json.loads(raw) if raw is not None else None
            except (ValueError, TypeError):
                payload = None
            original_missing = not isinstance(payload, dict)
            if original_missing:
                if not is_exchange:
                    continue
                payload = {}
            for role, symbol, amount in (("asset", asset, quantity), ("quote_asset", quote, quote_quantity),
                                         ("fee_asset", fee, fee_quantity)):
                if not symbol or not amount or symbol.upper() == "EUR":
                    continue
                symbol = symbol.upper()
                try:
                    prefix = "" if role == "asset" else "quote_" if role == "quote_asset" else "fee_"
                    evidence = payload
                    if market_exchange_columns and is_exchange and source == batch_source:
                        if source == "binance" and role == "asset" and _BINANCE_DEPOSIT_COLUMNS <= payload.keys():
                            if quote_quantity or fee_quantity or payload.keys() != _BINANCE_DEPOSIT_COLUMNS:
                                raise ValueError("asset_identity_conflict")
                            evidence = _binance_deposit_evidence(
                                payload, symbol, amount, event_time, tx_id, event_type, filename,
                            )
                        else:
                            evidence = _market_exchange_evidence(payload, prefix, symbol)
                    identity = identity_from_payload(evidence, role=role, source=source, quantity=amount)
                    native = NATIVE_PRICE_IDENTITIES.get(symbol)
                    if (native and identity is None and source == batch_source
                            and native_role_evidence(evidence, prefix, symbol, native[0])):
                        self.native_assets.add(symbol)
                    elif (is_exchange and identity is None and match is not None and batch_source == source
                          and (product := product_for(source, symbol, event_time, catalog.get(symbol)))):
                        self.market_products[symbol] = product
                        self.market_sources.setdefault(symbol, set()).add(source)
                        if match or (source == "bitget" and role == "asset"):
                            confirmed.add((source, symbol))
                        else:
                            secondary[source, symbol, role] += 1
                    elif is_exchange and (identity is None or batch_source != source):
                        self._unidentified_exchange_assets.add(symbol)
                        if market_exchange_columns:
                            problem = ("original_missing" if original_missing else
                                       "source_mismatch" if batch_source != source else "identity_missing")
                            if problem == "identity_missing" and (source, symbol) in MIGRATION_REVIEW:
                                problem = "migration_unverified"
                            counts = self.exchange_gaps.setdefault(symbol, Counter())
                            counts[source.lower(), role, problem] += 1
                    elif (native and identity is None and _field_values(payload, prefix, (
                        "network", "chain", "chain_id", "chainId", "is_wrapped", "isWrapped", "is_native",
                        "isNative", "token_standard", "tokenStandard",
                    ))):
                        # Ein widersprüchlicher Originalbeleg bleibt auch bei einem anderen Jahresfilter relevant.
                        raise ValueError("asset_identity_conflict")
                    elif identity is not None and source != batch_source:
                        raise ValueError("asset_identity_conflict")
                    if (role == "asset" and source == batch_source == "solana_rpc"
                            and payload.get("source") == "solscan_balance_change"
                            and payload.get("event_type") == "token_transfer" and payload.get("asset_address") is not None):
                        legacy = _legacy_solscan_identity(payload, asset=symbol, quantity=amount,
                                                          event_time=event_time, tx_id=tx_id, account=account)
                        if identity is not None and (
                            identity.key != legacy.key or identity.decimals is not None and identity.decimals != legacy.decimals
                        ):
                            raise ValueError("asset_identity_conflict")
                        identity = legacy
                        self.verified_legacy_solscan_assets.add(symbol)
                    if identity:
                        candidates.setdefault(symbol, []).append(identity)
                except ValueError as exc:
                    if self.problems.get(symbol) != "asset_identity_conflict":
                        self.problems[symbol] = str(exc)
        for (source, symbol, role), count in secondary.items():
            if (source, symbol) not in confirmed:
                self._unidentified_exchange_assets.add(symbol)
                self.exchange_gaps.setdefault(symbol, Counter())[source, role, "identity_missing"] += count
        for symbol in self._unidentified_exchange_assets:
            self.market_products.pop(symbol, None)
        for symbol, identities in candidates.items():
            if self.problems.get(symbol) == "asset_identity_conflict":
                continue
            if symbol in self.native_assets or len({row.key for row in identities}) > 1:
                self.problems[symbol] = "asset_identity_conflict"
            elif len({row.decimals for row in identities if row.decimals is not None}) > 1:
                self.problems[symbol] = "asset_decimals_conflict"
            else:
                self.identities[symbol] = max(identities, key=lambda row: row.decimals is not None)

        for symbol, product in self.market_products.items():
            if symbol in self.identities and not compatible_contract(product, self.identities[symbol]):
                self.problems[symbol] = "asset_identity_conflict"

    def _identity_mapping_problems(self, mappings: dict) -> dict[str, str]:
        problems = dict(self.problems)
        for symbol, identity in self.identities.items():
            mapping = mappings.get(symbol, {})
            configured = mapping.get("defillama_id")
            network = mapping.get("network")
            contract = mapping.get("contract_address") or mapping.get("solana_mint")
            if contract and identity.network != "solana" and contract.startswith("0x"):
                contract = contract.lower()
            if ((configured and configured != identity.provider_id and not configured.startswith("coingecko:"))
                    or (network and network_name(network) != identity.network)
                    or (contract and contract != identity.contract)
                    or (mapping.get("decimals") is not None and identity.decimals is not None
                        and mapping["decimals"] != identity.decimals)):
                problems[symbol] = "price_mapping_identity_mismatch"
        for symbol in self.native_assets:
            mapping = mappings.get(symbol, {})
            network, native_id, _ = NATIVE_PRICE_IDENTITIES[symbol]
            # Der historische SOL-Proxy der mitgelieferten Konfiguration ist kein Identitätsbeleg.
            if symbol == "SOL" and mapping.get("origin") == "bundled":
                continue
            if ((mapping.get("network") and network_name(mapping["network"]) != network)
                    or mapping.get("contract_address") or mapping.get("solana_mint")
                    or mapping.get("coingecko_id") not in {None, native_id}
                    or mapping.get("defillama_id") not in {None, "coingecko:" + native_id}):
                problems.setdefault(symbol, "price_mapping_identity_mismatch")
        for symbol in self.unproven_exchange_mappings(mappings):
            problems.setdefault(symbol, EXCHANGE_EVIDENCE_MISSING)
        return problems

    def unproven_exchange_mappings(self, mappings: dict) -> set[str]:
        unproven = set()
        for symbol in self._unidentified_exchange_assets:
            mapping = mappings.get(symbol, {})
            if mapping.get("origin") == "bundled":
                continue
            if symbol in self.identities or any(mapping.get(field) for field in (
                "coingecko_id", "defillama_id", "network", "contract_address", "solana_mint",
            )):
                unproven.add(symbol)
        return unproven

    def _coingecko_mapping_conflicts(self, mappings: dict) -> dict[str, set[str]]:
        identities_by_id: dict[str, dict[str, tuple[str, str]]] = {}
        for symbol in self.native_assets:
            network, provider_id, _ = NATIVE_PRICE_IDENTITIES[symbol]
            identities_by_id.setdefault(provider_id, {})[symbol] = (network, "")
        for symbol, identity in self.identities.items():
            relevant = [mappings.get(symbol, {})]
            if identity.network == "solana":
                # Der Bestandspreisplan kann ein Original-Mint-Mapping neben dem Symbol benutzen.
                for key in (identity.contract.upper(), identity.provider_id.upper()):
                    entry = mappings.get(key, {})
                    if entry.get("solana_mint") == identity.contract or entry.get("defillama_id") == identity.provider_id:
                        relevant.append(entry)
            for mapping in relevant:
                for provider_id in (mapping.get("coingecko_id"), _defillama_coingecko_id(mapping.get("defillama_id"))):
                    if provider_id:
                        identities_by_id.setdefault(provider_id, {})[symbol] = identity.key
        return {provider_id: set(assets) for provider_id, assets in identities_by_id.items()
                if len(set(assets.values())) > 1}

    def has_conflicting_coingecko_ids(self, mappings: dict, provider_ids: set[str]) -> bool:
        return not provider_ids.isdisjoint(self._coingecko_mapping_conflicts(mappings))

    def problems_for_mappings(self, mappings: dict) -> dict[str, str]:
        problems = self._identity_mapping_problems(mappings)
        for assets in self._coingecko_mapping_conflicts(mappings).values():
            for symbol in assets:
                problems.setdefault(symbol, "price_mapping_provider_id_conflict")
        return problems

    def quote_identity_problems(self, mappings: dict) -> dict[str, str]:
        """Zusätzliche Ausschlüsse zur Quellenwahl, unabhängig von früheren Abgabeständen."""
        problems = self._identity_mapping_problems(mappings)
        for symbol, mapping in mappings.items():
            origin = mapping.get("origin")
            if symbol in self._unidentified_exchange_assets:
                if origin == "bundled":
                    problems.setdefault(symbol, EXCHANGE_EVIDENCE_MISSING)
            elif origin == "operator" and symbol not in self.identities and symbol not in self.native_assets:
                problems.setdefault(symbol, "price_mapping_identity_unbound")
        return problems

    def apply_to_plan(self, rows: list[dict], mappings: dict, *, provider: str) -> None:
        problems = self.quote_identity_problems(mappings)
        conflicting_coingecko_ids = self._coingecko_mapping_conflicts(mappings)
        for row in rows:
            symbol = row["asset"].upper()
            reason = problems.get(symbol)
            identity = self.identities.get(symbol)
            if not reason and symbol in self.native_assets:
                network, provider_id, _ = NATIVE_PRICE_IDENTITIES[symbol]
                row.update(identity_basis="original_native_network", native_network=network, mint=None,
                           provider_id=provider_id if provider == "coingecko" else "coingecko:" + provider_id)
            if identity:
                row["asset_identity"] = {"network": identity.network, "contract_address": identity.contract,
                                         "decimals": identity.decimals, "basis": "original_raw_object"}
                mapping = mappings.get(symbol, {})
                if (not reason and provider == "coingecko" and identity.network != "solana"
                        and not (mapping.get("network") and mapping.get("contract_address"))):
                    reason = "price_mapping_identity_unbound"
                if (not reason and provider == "defillama"
                        and (identity.network != "solana" or not row.get("provider_id"))):
                    row["provider_id"] = identity.provider_id
                    if row.get("reason") == "asset_not_configured":
                        row.update(status="planned", reason=None)
            coingecko_id = coingecko_lookup_id(provider, row.get("provider_id"))
            if not reason and coingecko_id in conflicting_coingecko_ids:
                reason = "price_mapping_provider_id_conflict"
            if reason:
                existing_reason = row.get("reason") if row.get("status") == "blocked" else None
                row.pop("covered_price_id", None)
                row.update(status="blocked", reason=existing_reason if existing_reason and existing_reason != "asset_not_configured" else reason,
                           price_eur=None, priced_at=None, source=None)
