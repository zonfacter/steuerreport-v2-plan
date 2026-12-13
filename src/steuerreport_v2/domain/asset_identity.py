"""Originale Tokenidentitaet vor Preisplanung und Freigabe pruefen, nie raten."""
from __future__ import annotations

import ast
from dataclasses import dataclass
from contextlib import nullcontext
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext
import json
import re
from typing import get_args

from steuerreport_v2.contracts.connections import Provider
from steuerreport_v2.db.duckdb_store import DuckDbStore


_MINT = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")
_EVM = re.compile(r"0x[0-9a-fA-F]{40}")
_ALIASES = {"eth": "ethereum", "eip155:1": "ethereum", "sol": "solana"}
_EXCHANGE_SOURCES = tuple(sorted(set(get_args(Provider)) | {"mexc", "binance_simple_earn_api"}))
EXCHANGE_EVIDENCE_MISSING = "price_mapping_exchange_evidence_missing"


def network_name(value: str) -> str:
    normalized = value.strip().lower()
    return _ALIASES.get(normalized, normalized)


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
    mint = payload.get(prefix + "mint")
    contract_address = payload.get(prefix + "contract_address")
    token_address = payload.get(prefix + "token_address")
    address = mint or contract_address or token_address
    if address is None:
        return None
    if not isinstance(address, str) or not address.strip():
        raise ValueError("asset_contract_invalid")
    reported_networks = [value for field in ("network", "chain")
                         if (value := payload.get(prefix + field)) is not None and value != ""]
    if not reported_networks and (mint is not None or "solana" in source.lower()):
        reported_networks = ["solana"]
    if not reported_networks or any(not isinstance(value, str) or not value.strip() for value in reported_networks):
        raise ValueError("asset_network_missing")
    networks = {network_name(value) for value in reported_networks}
    if len(networks) != 1:
        raise ValueError("asset_identity_conflict")
    network, = networks
    contracts = {
        _normalize_contract(value, network)
        for value in (mint, contract_address, token_address)
        if value is not None and value != ""
    }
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


class AssetIdentityIndex:
    def __init__(self, store: DuckDbStore, *, connection=None, asset: str | None = None) -> None:
        self.identities: dict[str, TokenIdentity] = {}
        self.problems: dict[str, str] = {}
        self.verified_legacy_solscan_assets: set[str] = set()
        self._unidentified_exchange_assets: set[str] = set()
        candidates: dict[str, list[TokenIdentity]] = {}
        with (nullcontext(connection) if connection is not None else store.connect()) as con:
            params = [list(_EXCHANGE_SOURCES)]
            asset_filter = ""
            if asset:
                asset_filter = " and (upper(e.asset)=? or upper(e.quote_asset)=? or upper(e.fee_asset)=?)"
                params.extend([asset.upper()] * 3)
            query = """select e.asset,e.quantity,e.quote_asset,e.quote_quantity,
                e.fee_asset,e.fee_quantity,e.source,r.payload_json,e.event_time,e.tx_id,e.account,b.source
                from canonical_events e left join raw_objects r on r.raw_object_id=e.raw_object_id
                left join raw_import_batches b on b.batch_id=r.batch_id
                where (r.raw_object_id is not null or lower(e.source) in (select unnest(?)))"""
            rows = con.execute(query + asset_filter + " order by e.event_id", params).fetchall()
        for asset, quantity, quote, quote_quantity, fee, fee_quantity, source, raw, event_time, tx_id, account, batch_source in rows:
            is_exchange = source.lower() in _EXCHANGE_SOURCES
            try:
                payload = json.loads(raw) if raw is not None else None
            except (ValueError, TypeError):
                payload = None
            if not isinstance(payload, dict):
                if not is_exchange:
                    continue
                payload = {}
            for role, symbol, amount in (("asset", asset, quantity), ("quote_asset", quote, quote_quantity),
                                         ("fee_asset", fee, fee_quantity)):
                if not symbol or not amount or symbol.upper() == "EUR":
                    continue
                symbol = symbol.upper()
                try:
                    identity = identity_from_payload(payload, role=role, source=source, quantity=amount)
                    if is_exchange and (identity is None or batch_source != source):
                        self._unidentified_exchange_assets.add(symbol)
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
        for symbol, identities in candidates.items():
            if self.problems.get(symbol) == "asset_identity_conflict":
                continue
            if len({row.key for row in identities}) > 1:
                self.problems[symbol] = "asset_identity_conflict"
            elif len({row.decimals for row in identities if row.decimals is not None}) > 1:
                self.problems[symbol] = "asset_decimals_conflict"
            else:
                self.identities[symbol] = max(identities, key=lambda row: row.decimals is not None)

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
        for symbol in self.unproven_exchange_mappings(mappings):
            problems.setdefault(symbol, EXCHANGE_EVIDENCE_MISSING)
        return problems

    def unproven_exchange_mappings(self, mappings: dict) -> set[str]:
        unproven = set()
        for symbol in self._unidentified_exchange_assets:
            mapping = mappings.get(symbol, {})
            if mapping.get("origin") == "bundled":
                continue
            provider_id = mapping.get("defillama_id") or ""
            has_contract_mapping = bool(provider_id and not provider_id.startswith("coingecko:"))
            if (symbol in self.identities or has_contract_mapping
                    or any(mapping.get(field) for field in ("network", "contract_address", "solana_mint"))):
                unproven.add(symbol)
        return unproven

    def _coingecko_mapping_conflicts(self, mappings: dict) -> dict[str, set[str]]:
        identities_by_id: dict[str, dict[str, tuple[str, str]]] = {}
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

    def apply_to_plan(self, rows: list[dict], mappings: dict, *, provider: str) -> None:
        problems = self._identity_mapping_problems(mappings)
        conflicting_coingecko_ids = self._coingecko_mapping_conflicts(mappings)
        for row in rows:
            symbol = row["asset"].upper()
            reason = problems.get(symbol)
            identity = self.identities.get(symbol)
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
