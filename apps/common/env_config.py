"""Pure, unit-testable helpers for resolving environment-driven settings.

Extracted out of ``config/settings.py`` so a renamed or duplicated env var
(e.g. a stray ``DJANGO_CSRF_TRUSTED_ORIGINS`` next to the real
``CSRF_TRUSTED_ORIGINS``) fails a fast, explicit test instead of silently
falling back to a wrong default in production.
"""
from __future__ import annotations

import ipaddress
import math
import re
from collections import Counter
from email.utils import parseaddr
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import validate_email

_HOST_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$", re.IGNORECASE)


def resolve_list_setting(env, primary_key, *, fallback_keys=(), default=None):
    """Read a comma-separated list setting from ``primary_key``.

    If ``primary_key`` is unset or empty, raise on any of ``fallback_keys``
    being set instead of silently ignoring them -- a same-purpose variable
    under the wrong name is a configuration bug, not a fallback source.
    """
    value = env.list(primary_key, default=[])
    if value:
        stray = [key for key in fallback_keys if env.str(key, default="")]
        if stray:
            raise ValueError(
                f"{primary_key} is set, but so is {stray[0]!r}, which is not read by "
                "this application. Merge its values into "
                f"{primary_key} and remove {stray[0]!r} to avoid silent misconfiguration."
            )
        return value

    for key in fallback_keys:
        if env.str(key, default=""):
            raise ValueError(
                f"{key!r} is set but is not a recognized setting name. "
                f"Rename it to {primary_key!r}."
            )

    return list(default or [])


def validate_secret_key(value, *, minimum_length=50):
    """Reject production Django secrets that are clearly weak or placeholders."""

    if not isinstance(value, str) or not value.strip():
        raise ValueError("SECRET_KEY is missing from the production environment.")
    value = value.strip()
    if len(value) < minimum_length:
        raise ValueError(f"SECRET_KEY must be at least {minimum_length} characters long.")
    if value.startswith("django-insecure"):
        raise ValueError("SECRET_KEY must not use Django's insecure development prefix.")
    unique_ratio = len(set(value)) / len(value)
    if unique_ratio < 0.5:
        raise ValueError("SECRET_KEY has insufficient character variety.")
    counts = Counter(value)
    entropy = -sum((count / len(value)) * math.log2(count / len(value)) for count in counts.values())
    if entropy < 4.0:
        raise ValueError("SECRET_KEY has insufficient entropy.")


def validate_origin_url(value, *, setting_name, require_https):
    """Validate a browser or public API origin without echoing its value."""

    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{setting_name} must not be empty.")
    parsed = urlsplit(value)
    allowed_schemes = {"https"} if require_https else {"http", "https"}
    if parsed.scheme not in allowed_schemes or not parsed.hostname:
        scheme_requirement = "an HTTPS" if require_https else "an HTTP or HTTPS"
        raise ValueError(f"{setting_name} must be {scheme_requirement} origin with a hostname.")
    if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/"):
        raise ValueError(f"{setting_name} must be an origin only, without credentials, path, query, or fragment.")
    return parsed.hostname.lower()


def validate_origin_list(values, *, setting_name, require_https):
    """Validate every configured CORS or CSRF origin."""

    for value in values:
        validate_origin_url(value, setting_name=setting_name, require_https=require_https)


def validate_allowed_hosts(values, *, public_api_hostname=None):
    """Reject unsafe host configuration and require the public API hostname."""

    normalized = [str(value).strip().lower().rstrip(".") for value in values if str(value).strip()]
    if not normalized:
        raise ValueError("ALLOWED_HOSTS must be configured in production.")
    if "*" in normalized:
        raise ValueError("ALLOWED_HOSTS must not contain '*' in production.")
    if public_api_hostname:
        host = public_api_hostname.lower().rstrip(".")
        is_covered = host in normalized or any(
            candidate.startswith(".") and host.endswith(candidate) for candidate in normalized
        )
        if not is_covered:
            raise ValueError("ALLOWED_HOSTS must include the PUBLIC_API_BASE_URL hostname.")


def validate_shared_cache_backend(backend_path, *, setting_name="CACHES['default']"):
    """Reject a per-process cache in production.

    DRF's throttling stores its counters in the default cache. With a local
    memory cache each Gunicorn worker keeps its own counters, so every rate
    limit is silently multiplied by the worker count -- 2 to 8 here. The login,
    OTP-verify and password-reset limits are the ones that matter, and they are
    exactly the ones an attacker benefits from loosening.

    The fallback is chosen by whether REDIS_URL happens to start with "redis",
    so an empty or malformed value degrades the cache without raising. That
    fails open and silently, which is the combination worth refusing to start
    over.
    """
    if "locmem" in str(backend_path).lower():
        raise ValueError(
            f"{setting_name} resolved to a local-memory cache, which is per-process. "
            "Rate limiting would be enforced per Gunicorn worker instead of platform "
            "wide. Set REDIS_URL to a redis:// or rediss:// URL."
        )


def validate_transactional_email_config(
    *,
    backend,
    host,
    port,
    username,
    password,
    use_tls,
    use_ssl,
    from_email,
    message_id_domain,
    password_reset_url,
):
    """Reject production email settings that would silently strand auth mail.

    Provider-side deliverability (SPF/DKIM/DMARC and inbox placement) remains
    an external release gate. This validates only the application's required
    transport and sender configuration, without exposing credential values.
    """
    if backend != "django.core.mail.backends.smtp.EmailBackend":
        raise ValueError("EMAIL_BACKEND must use the configured production SMTP transport.")
    if not _is_valid_network_host(host):
        raise ValueError("EMAIL_HOST must be configured with a valid SMTP hostname.")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("EMAIL_PORT must be between 1 and 65535.")
    if (
        not isinstance(username, str)
        or not username.strip()
        or not isinstance(password, str)
        or not password
    ):
        raise ValueError("SMTP credentials must be configured in the production secret store.")
    if bool(use_tls) == bool(use_ssl):
        raise ValueError("Exactly one of EMAIL_USE_TLS or EMAIL_USE_SSL must be enabled.")

    _, sender = parseaddr(str(from_email or ""))
    try:
        validate_email(sender)
    except ValidationError as exc:
        raise ValueError("DEFAULT_FROM_EMAIL must contain a valid sender address.") from exc

    sender_domain = sender.rsplit("@", 1)[-1].rstrip(".").casefold()
    configured_domain = str(message_id_domain or "").rstrip(".").casefold()
    try:
        validate_email(f"message-id-check@{configured_domain}")
    except ValidationError as exc:
        raise ValueError("EMAIL_MESSAGE_ID_DOMAIN must be a valid sending domain.") from exc
    if sender_domain != configured_domain:
        raise ValueError("DEFAULT_FROM_EMAIL and EMAIL_MESSAGE_ID_DOMAIN must use the same domain.")

    try:
        reset_url = urlsplit(str(password_reset_url or ""))
        _ = reset_url.port  # Accessing it also rejects malformed port values.
    except ValueError as exc:
        raise ValueError("FRONTEND_PASSWORD_RESET_URL must be a valid HTTPS URL.") from exc
    if (
        reset_url.scheme != "https"
        or not reset_url.hostname
        or not _is_valid_network_host(reset_url.hostname)
        or reset_url.username
        or reset_url.password
        or reset_url.query
        or reset_url.fragment
    ):
        raise ValueError(
            "FRONTEND_PASSWORD_RESET_URL must be an HTTPS URL without credentials, query, or fragment."
        )


def _is_valid_network_host(value):
    if not isinstance(value, str) or not value.strip() or any(ch.isspace() for ch in value):
        return False
    host = value.strip().rstrip(".")
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    try:
        ascii_host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return False
    return (
        len(ascii_host) <= 253
        and all(_HOST_LABEL.fullmatch(label) for label in ascii_host.split("."))
    )
