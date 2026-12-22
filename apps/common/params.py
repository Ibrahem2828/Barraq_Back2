"""Validation helpers for raw query-string parameters.

Query parameters used to be dropped straight into ORM filters, so a malformed
value (``?project=abc`` for a UUID column, ``?start_date=garbage``) raised a
``ValueError``/``ValidationError`` inside the queryset and surfaced as a 500.
These helpers turn that into a normal DRF ``ValidationError`` (HTTP 400 with the
standard error envelope, keyed by the parameter name).

Every helper returns ``None`` for an absent or empty parameter so callers can
keep their existing ``if value:`` shape.
"""
from __future__ import annotations

import datetime
import uuid

from rest_framework.exceptions import ValidationError

#: Default ids are ``BigAutoField``; anything outside the bigint range is a
#: client error, not a database DataError.
_INT_MAX = 2**63 - 1
_INT_MIN = -(2**63)


def _raw(params, name):
    value = params.get(name)
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def parse_int_param(params, name, *, minimum=None, maximum=None):
    value = _raw(params, name)
    if value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValidationError({name: ["A valid integer is required."]}) from None
    low = _INT_MIN if minimum is None else minimum
    high = _INT_MAX if maximum is None else maximum
    if number < low or number > high:
        raise ValidationError({name: [f"Ensure this value is between {low} and {high}."]})
    return number


def parse_uuid_param(params, name):
    value = _raw(params, name)
    if value is None:
        return None
    try:
        return uuid.UUID(value)
    except (TypeError, ValueError, AttributeError):
        raise ValidationError({name: ["A valid UUID is required."]}) from None


def parse_date_param(params, name):
    value = _raw(params, name)
    if value is None:
        return None
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        raise ValidationError({name: ["Date has wrong format. Use YYYY-MM-DD."]}) from None


def filter_by_subject_project_and_fields(queryset, params, exact_fields=()):
    """Apply the list filters that quizzes and study plans share.

    ``subject`` (integer id) and ``project`` (the project's public id) are
    understood by every study resource; ``exact_fields`` names the plain
    text query params that map one-to-one onto a model field of the same
    name. A param that is missing, empty or malformed is ignored.
    """
    subject = parse_int_param(params, 'subject')
    if subject:
        queryset = queryset.filter(subject_id=subject)

    project = parse_uuid_param(params, 'project')
    if project:
        queryset = queryset.filter(project__public_id=project)

    for field in exact_fields:
        value = params.get(field)
        if value:
            queryset = queryset.filter(**{field: value})

    return queryset
