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
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.admin_dashboard.permissions import HasAdminPermission, IsAdminDashboardUser
from apps.admin_dashboard.services import log_admin_action, user_has_admin_permission
from apps.organizations.scope import has_global_scope

from . import token_policy, wallet
from .wallet_models import TokenPackage, TokenPolicy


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
        fields = (
            "welcome_tokens",
            "max_job_tokens",
            "payment_link",
            "payment_instructions",
            "updated",
            "updated_by_email",
        )
        read_only_fields = ("updated", "updated_by_email")

    def validate_welcome_tokens(self, value: int) -> int:
        # 0 is allowed and means "no welcome grant on offer"; wallet.welcome()
        # then refuses the claim rather than writing a zero entry.
        if value > 10**15:
            raise serializers.ValidationError("welcome_tokens must be at most 10^15.")
        return value

    def validate_payment_link(self, value: str) -> str:
        # The link becomes a QR code and a tappable link on the student's
        # screen, so only a web address may go in: a scheme such as
        # ``javascript:`` or ``intent:`` would run on tap.
        if value and not value.lower().startswith(("https://", "http://")):
            raise serializers.ValidationError("payment_link must be an http(s) address.")
        return value.strip()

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
        description="Set the welcome grant, the per-job token ceiling and where students pay.",
    )
    @transaction.atomic
    def patch(self, request):
        authorize(request.user)
        policy = TokenPolicy.objects.select_for_update().get_or_create(pk=TokenPolicy.SINGLETON)[0]
        fields = ("welcome_tokens", "max_job_tokens", "payment_link", "payment_instructions")
        before = {name: getattr(policy, name) for name in fields}
        serializer = TokenPolicySerializer(policy, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        policy = serializer.save(updated_by=request.user)
        after = {name: getattr(policy, name) for name in fields}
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


class TokenPackageSerializer(serializers.ModelSerializer):
    updated_by_email = serializers.EmailField(source="updated_by.email", read_only=True, default=None)
    features_ar = serializers.ListField(child=serializers.CharField(max_length=120), max_length=8, required=False)
    features_en = serializers.ListField(child=serializers.CharField(max_length=120), max_length=8, required=False)

    class Meta:
        model = TokenPackage
        fields = (
            "code",
            "name_ar",
            "name_en",
            "amount",
            "currency",
            "tokens",
            "features_ar",
            "features_en",
            "featured",
            "position",
            "active",
            "updated",
            "updated_by_email",
        )
        # The code is the card's identity (receipts and quotes name it), and
        # there are exactly three cards, so neither is editable here.
        read_only_fields = ("code", "updated", "updated_by_email")

    def validate_amount(self, value):
        if value <= 0 or value >= 10**14:
            raise serializers.ValidationError("amount must be positive.")
        return value

    def validate_currency(self, value: str) -> str:
        if len(value) != 3 or not value.isalpha() or value != value.upper():
            raise serializers.ValidationError("currency must be three capital letters.")
        return value

    def validate_tokens(self, value: int) -> int:
        if value > 10**10:
            raise serializers.ValidationError("tokens must be at most 10^10.")
        return value

    def validate(self, attrs):
        # A card that is on must sell something: switching on a card that
        # grants no tokens would be refused by the catalogue anyway, and a
        # dashboard that accepts it would only look as if it had worked.
        active = attrs.get("active", self.instance.active if self.instance else False)
        tokens = attrs.get("tokens", self.instance.tokens if self.instance else 0)
        if active and tokens <= 0:
            raise serializers.ValidationError({"tokens": "Set the token count before switching the card on."})
        return attrs


PACKAGE_FIELDS = tuple(TokenPackageSerializer.Meta.fields[:-2])


class AdminTokenPackagesView(APIView):
    permission_classes = [IsAdminDashboardUser, HasAdminPermission]
    required_permission = wallet.CONFIGURE

    @extend_schema(responses=TokenPackageSerializer(many=True), description="The three token cards, on or off.")
    def get(self, request):
        authorize(request.user)
        return Response(TokenPackageSerializer(token_policy.packages(), many=True).data)


class AdminTokenPackageView(APIView):
    permission_classes = [IsAdminDashboardUser, HasAdminPermission]
    required_permission = wallet.CONFIGURE

    @extend_schema(
        request=TokenPackageSerializer,
        responses=TokenPackageSerializer,
        description="Edit one token card: its words, price, token count and whether it is on sale.",
    )
    @transaction.atomic
    def patch(self, request, code):
        authorize(request.user)
        token_policy.ensure_packages()
        package = get_object_or_404(TokenPackage.objects.select_for_update(), code=code)
        before = {name: str(getattr(package, name)) for name in PACKAGE_FIELDS}
        serializer = TokenPackageSerializer(package, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        package = serializer.save(updated_by=request.user)
        if package.featured:
            # One ribbon only: moving it to this card takes it off the others.
            TokenPackage.objects.exclude(pk=package.pk).filter(featured=True).update(featured=False)
        after = {name: str(getattr(package, name)) for name in PACKAGE_FIELDS}
        log_admin_action(
            request.user,
            "token_package.update",
            target=package,
            metadata={"code": package.code, "before": before, "after": after},
            request=request,
            strict=True,
        )
        return Response(TokenPackageSerializer(package).data)
