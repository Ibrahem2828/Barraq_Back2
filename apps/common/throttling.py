"""DRF throttles that key on the real client IP behind trusted internal hops.

See :mod:`apps.common.client_ip`. When ``CLIENT_IP_HEADER`` is unset, or the
peer is not an internal hop, or the header is not a valid IP, these behave
exactly like the stock DRF classes.
"""
from __future__ import annotations

from rest_framework.throttling import AnonRateThrottle, ScopedRateThrottle, UserRateThrottle

from .client_ip import get_trusted_client_ip


class _ClientIPMixin:
    def get_ident(self, request):
        trusted = get_trusted_client_ip(request)
        if trusted:
            return trusted
        return super().get_ident(request)


class ClientIPAnonRateThrottle(_ClientIPMixin, AnonRateThrottle):
    pass


class ClientIPUserRateThrottle(_ClientIPMixin, UserRateThrottle):
    pass


class ClientIPScopedRateThrottle(_ClientIPMixin, ScopedRateThrottle):
    pass
