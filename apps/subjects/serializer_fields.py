from rest_framework import serializers

from .models import Subject


def active_subject_field(**kwargs):
    """Link to an active subject of an active education stage.

    Required unless the caller passes ``required=False`` (and ``allow_null=True``).
    """
    return serializers.PrimaryKeyRelatedField(
        queryset=Subject.objects.filter(is_active=True, education_stage__is_active=True),
        **kwargs,
    )
