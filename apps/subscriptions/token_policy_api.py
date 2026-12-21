"""The dashboard endpoint for the two global token numbers.

The per-plan credit is edited through the subscription-plan endpoint that
already exists (``PATCH /api/v1/admin/subscription-plans/{id}/``, permission
``subscription_plans.update``). What has no home there is the pair that is not
a property of any one plan: the welcome grant and the per-job ceiling. They
get their own endpoint, behind their own permission, because changing either
hands out or withholds balance for every student at once.
"""

from __future__ import annotations

from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.admin_dashboard.permissions import HasAdminPermission, IsAdminDashboardUser
from apps.admin_dashboard.services import log_admin_action, user_has_admin_permission
from apps.organizations.scope import has_global_scope

from . import token_policy, wallet
from .wallet_models import TokenPolicy


def authorize(user):
    """The same bar as the payment queue, minus the wallet's on/off switch.

    ``wallet.authorize`` refuses while the wallet is disabled. That is right
    for reviewing a payment and wrong here: the numbers have to be set
    *before* the wallet is switched on for a cohort.
    """
    if not (
        user.is_active
        and user.is_verified
        and user_has_admin_permission(user, wallet.CONFIGURE)
        and has_global_scope(user, wallet.CONFIGURE)
    ):
        raise PermissionDenied()


class TokenPolicySerializer(serializers.ModelSerializer):
    updated_by_email = serializers.EmailField(source="updated_by.email", read_only=True, default=None)

    class Meta:
        model = TokenPolicy
        fields = ("welcome_tokens", "max_job_tokens", "updated", "updated_by_email")
        read_only_fields = ("updated", "updated_by_email")

    def validate_welcome_tokens(self, value: int) -> int:
        # 0 is allowed and means "no welcome grant on offer"; wallet.welcome()
        # then refuses the claim rather than writing a zero entry.
        if value > 10**15:
            raise serializers.ValidationError("welcome_tokens must be at most 10^15.")
        return value

    def validate_max_job_tokens(self, value: int) -> int:
        # The same band the database check constraint enforces, reported here
        # as a 400 instead of surfacing as an IntegrityError.
        if not 1 <= value <= 10**8:
            raise serializers.ValidationError("max_job_tokens must be between 1 and 10^8.")
        return value


class AdminTokenPolicyView(APIView):
    permission_classes = [IsAdminDashboardUser, HasAdminPermission]
    required_permission = wallet.CONFIGURE

    @extend_schema(responses=TokenPolicySerializer, description="Read the global token policy.")
    def get(self, request):
        authorize(request.user)
        return Response(TokenPolicySerializer(token_policy.policy()).data)

    @extend_schema(
        request=TokenPolicySerializer,
        responses=TokenPolicySerializer,
        description="Set the welcome grant and the per-job token ceiling.",
    )
    @transaction.atomic
    def patch(self, request):
        authorize(request.user)
        policy = TokenPolicy.objects.select_for_update().get_or_create(pk=TokenPolicy.SINGLETON)[0]
        before = {"welcome_tokens": policy.welcome_tokens, "max_job_tokens": policy.max_job_tokens}
        serializer = TokenPolicySerializer(policy, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        policy = serializer.save(updated_by=request.user)
        after = {"welcome_tokens": policy.welcome_tokens, "max_job_tokens": policy.max_job_tokens}
        # Who moved the numbers, and from what to what. A balance question
        # later is unanswerable without this.
        log_admin_action(
            request.user,
            "token_policy.update",
            target=policy,
            metadata={"before": before, "after": after},
            request=request,
            strict=True,
        )
        return Response(TokenPolicySerializer(policy).data)
