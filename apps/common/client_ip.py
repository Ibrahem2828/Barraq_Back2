"""Resolve the real client IP behind trusted internal hops.

The web and dashboard BFFs call the backend directly over the private docker
network, so ``REMOTE_ADDR`` is the BFF container, not the end user. The
gateway (Caddy) stamps the real client address into a header named by the
``CLIENT_IP_HEADER`` setting (overwriting anything the client sent), and the
BFFs forward it. That header is only believed when the TCP peer itself is a
loopback/private address -- i.e. an internal hop -- so a client reaching the
backend directly from a public address cannot spoof it.

With ``CLIENT_IP_HEADER`` unset (the default) nothing here changes behaviour.
"""
from __future__ import annotations

import ipaddress

from django.conf import settings


def _meta_key(header_name: str) -> str:
    return "HTTP_" + header_name.strip().upper().replace("-", "_")


def _parse_ip(value):
    if not value or not isinstance(value, str):
        return None
    try:
        return ipaddress.ip_address(value.strip())
    except ValueError:
        return None


def _is_trusted_hop(remote_addr) -> bool:
    ip = _parse_ip(remote_addr)
    if ip is None:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_private


def get_trusted_client_ip(request) -> str | None:
    """The forwarded client IP when it may be trusted, else ``None``."""

    header_name = getattr(settings, "CLIENT_IP_HEADER", "") or ""
    if not header_name.strip() or request is None:
        return None
    meta = request.META
    if not _is_trusted_hop(meta.get("REMOTE_ADDR")):
        return None
    forwarded = _parse_ip(meta.get(_meta_key(header_name)))
    return str(forwarded) if forwarded is not None else None


def get_client_ip(request) -> str | None:
    """Best-effort client IP: trusted forwarded header, else ``REMOTE_ADDR``.

    Never reads ``X-Forwarded-For``: any client can set that.
    """

    if request is None:
        return None
    return get_trusted_client_ip(request) or request.META.get("REMOTE_ADDR")
