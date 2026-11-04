"""DRF throttles that key on the real client IP behind trusted internal hops.

See :mod:`apps.common.client_ip`. When ``CLIENT_IP_HEADER`` is unset, or the
peer is not an internal hop, or the header is not a valid IP, these behave
exactly like the stock DRF classes.
"""
from __future__ import annotations

import logging
import time

from rest_framework.throttling import AnonRateThrottle, ScopedRateThrottle, UserRateThrottle

from .client_ip import get_trusted_client_ip

try:  # redis is the production cache backend; locmem-only setups may lack it
    from redis.exceptions import RedisError
except ImportError:  # pragma: no cover
    RedisError = None  # type: ignore[assignment,misc]

logger = logging.getLogger(__name__)

#: Exceptions that mean "the throttle's cache backend is unreachable".
#: ``OSError`` covers ConnectionError / TimeoutError raised by socket layers.
_CACHE_FAILURES: tuple[type[BaseException], ...] = (
    (OSError,) if RedisError is None else (RedisError, OSError)
)

#: Log the fail-open warning at most once per this many seconds per process so
#: a Redis outage does not flood the logs with one line per request.
_FAIL_OPEN_LOG_INTERVAL_SECONDS = 60
_last_fail_open_log = 0.0


def _log_fail_open(exc: BaseException) -> None:
    global _last_fail_open_log
    now = time.monotonic()
    if now - _last_fail_open_log < _FAIL_OPEN_LOG_INTERVAL_SECONDS and _last_fail_open_log:
        return
    _last_fail_open_log = now
    logger.warning(
        "throttle_cache_unavailable: allowing request (fail open): %s: %s",
        type(exc).__name__,
        exc,
    )


class _ClientIPMixin:
    def allow_request(self, request, view):
        # A cache outage must not turn every throttled endpoint (login
        # included) into a 500. Fail open: the limits are abuse protection,
        # not an authorization control.
        try:
            return super().allow_request(request, view)
        except _CACHE_FAILURES as exc:
            _log_fail_open(exc)
            return True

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
