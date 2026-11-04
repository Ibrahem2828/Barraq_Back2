from __future__ import annotations

import json
import logging
from contextvars import ContextVar
from datetime import UTC, datetime

#: Set by RequestIDMiddleware for the duration of a request so every log
#: record emitted while serving it carries the same ``request_id``.
current_request_id: ContextVar[str | None] = ContextVar("current_request_id", default=None)

#: ``extra=`` keys the formatter emits. Anything else passed via ``extra`` is
#: silently dropped, so add a key here when a new one is used.
EXTRA_FIELDS = (
    "request_id",
    "user_id",
    "path",
    "method",
    "status_code",
    "message_id",
    "deleted_count",
    "job_id",
)


class JsonFormatter(logging.Formatter):
    def format(self, record):
        payload = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key in EXTRA_FIELDS:
            value = getattr(record, key, None)
            if value is None and key == "request_id":
                value = current_request_id.get()
            if value is not None:
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)
