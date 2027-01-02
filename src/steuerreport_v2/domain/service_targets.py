"""Network targets accepted from the web UI. No caller-supplied RPC origins."""
from __future__ import annotations

import ipaddress
import os
import re
import socket
from urllib.parse import urlsplit


class ServiceTargetError(Exception):
    """The target must not be used, even for an unauthenticated probe."""


HELIUS_ORIGINS = frozenset({"https://mainnet.helius-rpc.com", "https://devnet.helius-rpc.com"})
_RPC_ORIGINS = HELIUS_ORIGINS | {
    "https://api.mainnet-beta.solana.com",
    "https://api.mainnet.solana.com",
    "https://api.devnet.solana.com",
    "https://api.testnet.solana.com",
}
_RPC_FORMS = {
    origin + port + slash: origin
    for origin in _RPC_ORIGINS
    for port in ("", ":443")
    for slash in ("", "/")
}


def rpc_origin(value: str) -> str:
    """Return a constant destination, never the input URL or its authority."""
    origin = _RPC_FORMS.get(value.lower()) if value.isascii() else None
    if origin is None:
        raise ServiceTargetError("rpc_target_not_allowed")
    return origin


def _public_address(value: str) -> bool:
    address = ipaddress.ip_address(value)
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address.is_global and not (
        address.is_multicast or address.is_reserved or address.is_unspecified
    )


def installation_url(key: str, value: str) -> str:
    """Private services require operator configuration outside the writable profile."""
    if key == "solana_rpc_url":
        return rpc_origin(value)
    # Do not resolve arbitrary client input. Only the operator can extend the host list.
    approved = {
        host.strip().lower()
        for host in os.environ.get("STEUERREPORT_PUBLIC_SERVICE_HOSTS", "").split(",")
        if host.strip()
    }
    try:
        if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::443)?(?:/[A-Za-z0-9._~/-]*)?", value):
            raise ServiceTargetError("service_target_not_allowed")
        target = urlsplit(value)
        host = target.hostname
        if not host or host not in approved or "." not in host or host.endswith("."):
            raise ServiceTargetError("service_target_not_allowed")
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        if not addresses or not all(_public_address(item[4][0]) for item in addresses):
            raise ServiceTargetError("service_target_not_allowed")
    except (OSError, ValueError, UnicodeError):
        raise ServiceTargetError("service_target_not_allowed") from None
    return "https://" + host + target.path
