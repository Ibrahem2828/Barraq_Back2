from __future__ import annotations

import os
import threading
import time
import uuid

from django.conf import settings
from django.core.cache import cache
from django.core.files.storage import FileSystemStorage, default_storage
from django.db import DatabaseError, connection


def database_status():
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        return "ok"
    except DatabaseError:
        return "error"


def cache_status():
    try:
        key = f"baraq:health:{uuid.uuid4().hex}"
        cache.set(key, "ok", 10)
        healthy = cache.get(key) == "ok"
        cache.delete(key)
        return "ok" if healthy else "error"
    except Exception:  # noqa: BLE001 -- a readiness probe must report "error", not crash on any backend fault
        return "error"


def storage_status():
    """Read-only storage probe.

    This used to save and delete a file on every call, so an unauthenticated
    probe loop generated storage writes. Now: for a filesystem backend check the
    media directory is present and read/write/traverse-able; for any other
    backend (S3, ...) list the root, which proves credentials and connectivity.
    """

    try:
        location = getattr(default_storage, "location", None)
        if isinstance(default_storage, FileSystemStorage) and location:
            path = os.fspath(location)
            # A not-yet-created media dir is fine as long as it can be created.
            while path and not os.path.isdir(path):
                parent = os.path.dirname(path)
                if parent == path:
                    return "error"
                path = parent
            healthy = os.access(path, os.R_OK | os.W_OK | os.X_OK)
        else:
            default_storage.listdir("")
            healthy = True
        return "ok" if healthy else "error"
    except Exception:  # noqa: BLE001 -- a readiness probe must report "error", not crash on any backend fault
        return "error"


_readiness_lock = threading.Lock()
_readiness_cached: tuple[float, dict, bool] | None = None


def reset_readiness_cache():
    global _readiness_cached
    with _readiness_lock:
        _readiness_cached = None


def readiness_payload():
    """Run the readiness checks, reusing the result for a few seconds.

    The probe is unauthenticated and touches the database, cache and storage;
    it deliberately is *not* rate limited (every container probe arrives from
    loopback, so a throttle would make a healthy backend answer 429), so a short
    in-process cache bounds the cost of a probe loop instead.
    ``HEALTH_READINESS_CACHE_SECONDS`` (default 5, 0 disables).
    """

    global _readiness_cached
    ttl = float(getattr(settings, "HEALTH_READINESS_CACHE_SECONDS", 0) or 0)
    now = time.monotonic()
    if ttl > 0:
        with _readiness_lock:
            cached = _readiness_cached
        if cached is not None and now - cached[0] < ttl:
            return dict(cached[1]), cached[2]
    checks = {
        "database": database_status(),
        "cache": cache_status(),
        "storage": storage_status(),
    }
    ready = all(value == "ok" for value in checks.values())
    if ttl > 0:
        with _readiness_lock:
            _readiness_cached = (now, dict(checks), ready)
    return checks, ready
