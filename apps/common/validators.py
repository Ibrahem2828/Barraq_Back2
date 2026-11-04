"""Reusable serializer validators."""
from __future__ import annotations

import json

from django.utils.deconstruct import deconstructible
from rest_framework import serializers


@deconstructible
class MaxJSONSize:
    """Reject a JSON value whose compact serialisation exceeds ``max_bytes``.

    Free-form JSON columns (``metadata``, ``anchor`` ...) have no database
    limit, so without a cap one request can store megabytes.
    """

    def __init__(self, max_bytes: int):
        self.max_bytes = max_bytes

    def __call__(self, value):
        try:
            size = len(json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
        except (TypeError, ValueError):
            raise serializers.ValidationError("Value is not valid JSON.") from None
        if size > self.max_bytes:
            raise serializers.ValidationError(f"Ensure this value is at most {self.max_bytes} bytes of JSON.")

    def __eq__(self, other):
        return isinstance(other, MaxJSONSize) and other.max_bytes == self.max_bytes
