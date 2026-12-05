"""DRF throttles that key on the real client IP behind trusted internal hops.

See :mod:`apps.common.client_ip`. When ``CLIENT_IP_HEADER`` is unset, or the
peer is not an internal hop, or the header is not a valid IP, these behave
exactly like the stock DRF classes.
"""
from __future__ import annotations

import logging
import time

from django.conf import settings
from rest_framework.exceptions import APIException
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

#: Log a cache outage at most once per this many seconds per process so it
#: remains visible without flooding the logs during a sustained outage.
_CACHE_FAILURE_LOG_INTERVAL_SECONDS = 60
_last_cache_failure_log = 0.0


class ThrottleStoreUnavailable(APIException):
    status_code = 503
    default_detail = "Request protection is temporarily unavailable. Please retry shortly."
    default_code = "throttle_unavailable"
    domain_code = "throttle_unavailable"


def _log_cache_failure(exc: BaseException) -> None:
    global _last_cache_failure_log
    now = time.monotonic()
    if now - _last_cache_failure_log < _CACHE_FAILURE_LOG_INTERVAL_SECONDS and _last_cache_failure_log:
        return
    _last_cache_failure_log = now
    logger.warning(
        "throttle_cache_unavailable failure_type=%s",
        type(exc).__name__,
    )


class _ClientIPMixin:
    def allow_request(self, request, view):
        # A public deployment must not silently disable the configured abuse
        # controls for login, OTP, password reset, uploads, or paid AI calls.
        # Keep local development usable without Redis, but require the shared
        # cache in production (whose DEBUG flag is independently rejected).
        try:
            return super().allow_request(request, view)
        except _CACHE_FAILURES as exc:
            _log_cache_failure(exc)
            if settings.ENVIRONMENT == "production" and not settings.DEBUG:
                raise ThrottleStoreUnavailable() from exc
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
