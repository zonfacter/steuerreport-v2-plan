from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import timedelta, timezone, tzinfo
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


_FIXED_OFFSET = re.compile(r"^UTC([+-])(\d{2}):(\d{2})$")
_PAIR = re.compile(r"^[A-Z0-9]{2,20}(?:_[A-Z0-9]{2,20})?$")
BITGET_ACCOUNT_SCOPE_VERSION = "1"
BITGET_PRODUCT_SCOPES = frozenset({"spot", "usdt_futures", "isolated_margin", "cross_margin"})


def bitget_market_symbol(pair: str) -> str:
    """Compare the exchange's native compact symbol independent of display delimiters."""
    return re.sub(r"[/_\-]", "", pair.strip().upper())


def timezone_from_name(value: str) -> tzinfo:
    name = value.strip()
    if name == "UTC":
        return timezone.utc
    match = _FIXED_OFFSET.fullmatch(name)
    if match:
        hours, minutes = int(match.group(2)), int(match.group(3))
        if hours > 14 or minutes > 59 or (hours == 14 and minutes != 0):
            raise ValueError("import_timezone_invalid")
        offset = timedelta(hours=hours, minutes=minutes)
        if match.group(1) == "-":
            offset = -offset
        return timezone(offset, name)
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError("import_timezone_invalid") from None


def bitget_import_context(
    *,
    export_timezone: str | None,
    product_scope: str | None,
    margin_pair: str | None,
    allow_legacy_defaults: bool = False,
) -> dict[str, str]:
    context: dict[str, str] = {"context_version": "1"}
    if export_timezone is None or not export_timezone.strip():
        if not allow_legacy_defaults:
            raise ValueError("bitget_export_timezone_required")
        context.update({
            "export_timezone": "UTC+08:00",
            "timezone_basis": "legacy_default_unverified",
        })
    else:
        name = export_timezone.strip()
        timezone_from_name(name)
        context.update({"export_timezone": name, "timezone_basis": "operator_selected"})

    if product_scope not in BITGET_PRODUCT_SCOPES:
        if not allow_legacy_defaults:
            raise ValueError("bitget_product_scope_required")
        context["product_scope"] = "unspecified_legacy"
    else:
        context["product_scope"] = product_scope

    if context["product_scope"] == "isolated_margin":
        normalized_pair = (margin_pair or "").strip().upper().replace("/", "_").replace("-", "_")
        if not normalized_pair or not _PAIR.fullmatch(normalized_pair):
            raise ValueError("bitget_margin_pair_required")
        context["margin_pair"] = normalized_pair
    elif margin_pair:
        raise ValueError("bitget_margin_pair_not_applicable")
    return context


def bind_bitget_account_context(
    connection_id: str | UUID | None, context: Mapping[str, str],
) -> dict[str, str]:
    """Version new, explicitly scoped batches without reassigning stored batches."""
    bound = dict(context)
    if not connection_id or bound.get("product_scope") not in BITGET_PRODUCT_SCOPES:
        return bound
    if not bound.get("export_timezone") or bound.get("timezone_basis") == "legacy_default_unverified":
        return bound
    if bound["product_scope"] == "isolated_margin":
        pair = bound.get("margin_pair", "").strip().upper().replace("/", "_").replace("-", "_")
        if not _PAIR.fullmatch(pair):
            raise ValueError("bitget_margin_pair_required")
        bound["margin_pair"] = pair
    bound["account_scope_version"] = BITGET_ACCOUNT_SCOPE_VERSION
    return bound


def bitget_scoped_account(
    connection_id: str | UUID | None, context: Mapping[str, str],
) -> str | None:
    scope = context.get("product_scope")
    if (
        not connection_id or scope not in BITGET_PRODUCT_SCOPES
        or context.get("account_scope_version") != BITGET_ACCOUNT_SCOPE_VERSION
    ):
        return None
    account = f"connection:{connection_id}:bitget:{scope}"
    if scope == "isolated_margin":
        pair = context.get("margin_pair", "")
        if not _PAIR.fullmatch(pair):
            return None
        return f"{account}:{bitget_market_symbol(pair)}"
    return account
