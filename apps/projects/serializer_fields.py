from rest_framework import serializers

from .models import Project


def active_project_field():
    """Optional link to one of the caller's active projects, by its ``public_id``.

    The write side takes the public id (never the internal numeric pk), which is
    why the read-side project payloads expose the same identifier.
    """
    return serializers.SlugRelatedField(
        slug_field='public_id',
        queryset=Project.objects.filter(is_deleted=False, status=Project.Status.ACTIVE),
        required=False,
        allow_null=True,
    )
