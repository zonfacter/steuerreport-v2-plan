"""Schreibfreie Originalpruefung fuer eine gebundene V1-Kurszeile."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import unquote

from steuerreport_v2.contracts.prices import (
    V1FxCacheAssetOriginalMatch,
    V1FxCacheEvidencePreview,
    V1FxCacheEvidencePreviewRequest,
    V1FxCacheFxOriginalMatch,
    V1FxCacheImportRow,
    V1FxCachePreviewBinding,
)
from steuerreport_v2.domain.asset_identity import NATIVE_PRICE_IDENTITIES, native_role_evidence
from steuerreport_v2.domain.historical_fx import select_fx_reference
from steuerreport_v2.domain.v1_fx_cache_importer import V1FxCacheEvidenceError, V1FxCacheImporter


V1_NATIVE_PRICE_IDENTITIES = NATIVE_PRICE_IDENTITIES


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_original_json_key")
        result[key] = value
    return result


def read_original(encoded: str, evidence_kind: str) -> tuple[bytes, object, str]:
    try:
        content = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise V1FxCacheEvidenceError(f"v1_fx_cache_{evidence_kind}_original_invalid") from None
    return parse_original_bytes(content, evidence_kind)


def parse_original_bytes(content: bytes, evidence_kind: str) -> tuple[bytes, object, str]:
    def reject_constant(_):
        raise ValueError("invalid_original_number")

    try:
        if not content or len(content) > 2 * 1024 * 1024:
            raise ValueError("invalid_original_size")
        document = json.loads(content.decode("utf-8"), parse_float=Decimal, parse_constant=reject_constant,
                              object_pairs_hook=_unique_json_object)
    except (InvalidOperation, ValueError, RecursionError):
        raise V1FxCacheEvidenceError(f"v1_fx_cache_{evidence_kind}_original_invalid") from None
    return content, document, hashlib.sha256(content).hexdigest()


def _positive_number(value: object) -> Decimal:
    if type(value) not in {int, Decimal}:
        raise ValueError("invalid_original_number")
    number = Decimal(value)
    if not number.is_finite() or number <= 0:
        raise ValueError("invalid_original_number")
    return number


def _yahoo_day_close(document, provider_id: str, price_date: date) -> Decimal:
    try:
        chart = document["chart"]
        if chart["error"] is not None:
            raise ValueError("invalid_chart")
        observation, = chart["result"]
        meta = observation["meta"]
        if not isinstance(meta, dict) or meta.get("instrumentType", "CRYPTOCURRENCY") != "CRYPTOCURRENCY":
            raise ValueError("invalid_chart_instrument")
        offset = meta.get("gmtoffset", 0)
        if (type(offset) is not int or offset != 0
                or meta["symbol"] != provider_id or meta["currency"] != "USD"
                or meta["dataGranularity"] != "1d"
                or meta["exchangeTimezoneName"] not in {"UTC", "Etc/UTC", "GMT"}):
            raise ValueError("invalid_chart_identity_or_period")
        quote, = observation["indicators"]["quote"]
        if not isinstance(observation["timestamp"], list) or not isinstance(quote["close"], list):
            raise ValueError("invalid_chart_series")
        positions = zip(observation["timestamp"], quote["close"], strict=True)
        matches = []
        for timestamp, close in positions:
            if type(timestamp) is not int:
                raise ValueError("invalid_chart_timestamp")
            if datetime.fromtimestamp(timestamp, UTC).date() == price_date:
                matches.append(_positive_number(close))
        (value,) = matches
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        raise V1FxCacheEvidenceError("v1_fx_cache_asset_original_unmatched") from None
    return value


def _frankfurter_reference(document, price_date: date, cache_source: str):
    try:
        if document["base"] != "USD" or _positive_number(document["amount"]) != 1:
            raise ValueError("invalid_fx_base")
        rates = document["rates"]
        if "date" in document:
            if cache_source != "frankfurter" or {"start_date", "end_date"} & document.keys():
                raise ValueError("invalid_single_day_fx_source_or_period")
            observed_day = document["date"]
            if date.fromisoformat(observed_day).isoformat() != observed_day:
                raise ValueError("invalid_single_day_fx_date")
            rates = {observed_day: rates}
        elif "start_date" in document or "end_date" in document:
            start, end = document["start_date"], document["end_date"]
            if (date.fromisoformat(start).isoformat() != start or date.fromisoformat(end).isoformat() != end
                    or start > end or any(not start <= day <= end for day in rates)):
                raise ValueError("invalid_fx_period")
        if any(date.fromisoformat(day).isoformat() != day for day in rates):
            raise ValueError("invalid_fx_date")
        observations = [
            {"date": day, "base": "USD", "quote": "EUR", "rate": _positive_number(quotes["EUR"]),
             "source": cache_source}
            for day, quotes in rates.items()
        ]
    except (KeyError, TypeError, ValueError, AttributeError):
        raise V1FxCacheEvidenceError("v1_fx_cache_fx_original_unmatched") from None
    reference = select_fx_reference(observations, price_date)
    if reference is None:
        raise V1FxCacheEvidenceError("v1_fx_cache_fx_original_unmatched")
    return reference


def preview_original_evidence(store, request: V1FxCacheEvidencePreviewRequest) -> V1FxCacheEvidencePreview:
    asset_original = read_original(request.asset_original_base64, "asset")
    fx_original = read_original(request.fx_original_base64, "fx")
    return match_original_evidence(store, request, asset_original, fx_original)


def match_original_evidence(store, request, asset_original, fx_original) -> V1FxCacheEvidencePreview:
    row = V1FxCacheImporter(store).bound_candidate(request.db_path, request.binding, request.asset, request.price_date)
    return match_candidate_originals(row, request.binding, asset_original, fx_original)


def match_candidate_originals(
    row: V1FxCacheImportRow, binding: V1FxCachePreviewBinding, asset_original, fx_original,
) -> V1FxCacheEvidencePreview:
    if row.price_date >= datetime.now(UTC).date():
        raise V1FxCacheEvidenceError("v1_fx_cache_asset_original_period_incomplete")
    asset_provider, _, provider_id = row.asset_source.partition(":")
    fx_cache_source, marker, fx_label = row.fx_source.rpartition(":fxref:")
    if (asset_provider != "yahoo_finance_history" or not marker
            or fx_cache_source not in {"frankfurter", "frankfurter_timeseries"}):
        raise V1FxCacheEvidenceError("v1_fx_cache_evidence_provider_unsupported")
    cache_fx = json.loads(unquote(fx_label))
    if (cache_fx["base"], cache_fx["quote"]) != ("USD", "EUR"):
        raise V1FxCacheEvidenceError("v1_fx_cache_evidence_fx_pair_unsupported")

    _, original_asset, asset_sha = asset_original
    price_usd = _yahoo_day_close(original_asset, provider_id, row.price_date)
    if price_usd != row.price_usd:
        raise V1FxCacheEvidenceError("v1_fx_cache_asset_original_value_changed")

    _, original_fx, fx_sha = fx_original
    reference = _frankfurter_reference(original_fx, row.price_date, fx_cache_source)
    if reference.rate_eur_per_usd != row.usd_eur or reference.reference_date.isoformat() != row.source_rate_date:
        raise V1FxCacheEvidenceError("v1_fx_cache_fx_original_value_changed")

    return V1FxCacheEvidencePreview(
        binding=binding, asset=row.asset, price_eur=row.price_eur,
        asset_original=V1FxCacheAssetOriginalMatch(
            provider_id=provider_id, price_date=row.price_date, price_usd=price_usd, original_sha256=asset_sha,
        ),
        fx_original=V1FxCacheFxOriginalMatch(
            reference_date=reference.reference_date, usd_eur=reference.rate_eur_per_usd, original_sha256=fx_sha,
        ),
    )


def _native_role_evidence(raw: str | None, prefix: str, asset: str, network: str) -> bool:
    try:
        payload = json.loads(raw, object_pairs_hook=_unique_json_object)
    except (TypeError, ValueError, RecursionError):
        return False
    return isinstance(payload, dict) and native_role_evidence(payload, prefix, asset, network)


def has_native_v1_evidence(store, asset: str, network: str, price_date: date) -> bool:
    # Alle Rollen am UTC-Tag brauchen ein Original, das die native Einheit belegt.
    with store.connect() as con:
        observed = con.execute("""
            select case when b.source = e.source then r.payload_json end, token.prefix
            from canonical_events e
            left join raw_objects r on r.raw_object_id = e.raw_object_id
            left join raw_import_batches b on b.batch_id = r.batch_id
            cross join lateral (values
                (e.asset, e.quantity, ''),
                (e.quote_asset, e.quote_quantity, 'quote_'),
                (e.fee_asset, e.fee_quantity, 'fee_')
            ) token(asset, quantity, prefix)
            where cast(e.event_time as date) = ? and upper(token.asset) = ? and token.quantity <> 0
        """, [price_date, asset]).fetchall()
    return bool(observed) and all(_native_role_evidence(raw, prefix, asset, network) for raw, prefix in observed)
