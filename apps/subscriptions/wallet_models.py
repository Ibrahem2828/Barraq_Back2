import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q


class SettlementClaim(models.Model):
    """Single uniqueness boundary across legacy subscriptions and wallet credits."""

    key = models.CharField(max_length=120, primary_key=True)
    purpose = models.CharField(max_length=12)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(purpose__in=["subscription", "wallet"]), name="settlement_purpose"),
        ]


class CashPayment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    reference = models.CharField(max_length=64, db_index=True)
    package = models.CharField(max_length=40)
    quote = models.CharField(max_length=64)
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    currency = models.CharField(max_length=3)
    tokens = models.PositiveBigIntegerField()
    digest = models.CharField(max_length=64, db_index=True)
    preview = models.BinaryField()
    state = models.CharField(max_length=10, default="pending", db_index=True)
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, related_name="+", on_delete=models.PROTECT, null=True)
    reason = models.CharField(max_length=400, blank=True)
    duplicate_ack = models.BooleanField(default=False)
    created = models.DateTimeField(auto_now_add=True)
    reviewed = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["owner", "reference"], name="cash_submission_once"),
            models.UniqueConstraint(fields=["reference"], condition=Q(state="credited"), name="cash_transfer_once"),
            models.CheckConstraint(condition=Q(amount__gt=0, tokens__gt=0), name="cash_positive"),
            models.CheckConstraint(
                condition=(
                    Q(state="pending", reviewer__isnull=True, reviewed__isnull=True, reason="")
                    | (
                        Q(reviewer__isnull=False, reviewed__isnull=False)
                        & ~Q(owner=models.F("reviewer"))
                        & (Q(state="credited", reason="") | (Q(state="rejected") & ~Q(reason="")))
                    )
                ),
                name="cash_decision_valid",
            ),
        ]


class TokenHold(models.Model):
    job = models.UUIDField(primary_key=True)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    maximum = models.PositiveBigIntegerField()
    state = models.CharField(max_length=10, default="reserved")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(maximum__gt=0, state__in=["reserved", "settled", "released"]), name="token_hold_valid"
            ),
        ]


class TokenEntry(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    delta = models.BigIntegerField()
    kind = models.CharField(max_length=12)
    payment = models.OneToOneField(CashPayment, on_delete=models.PROTECT, null=True)
    hold = models.OneToOneField(TokenHold, on_delete=models.PROTECT, null=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["owner"], condition=Q(kind="welcome"), name="welcome_once_per_user"),
            models.CheckConstraint(
                condition=(
                    Q(kind="welcome", delta=45000, payment__isnull=True, hold__isnull=True)
                    | Q(kind="cash", delta__gt=0, payment__isnull=False, hold__isnull=True)
                    | Q(kind="usage", delta__lt=0, hold__isnull=False, payment__isnull=True)
                ),
                name="token_source_valid",
            ),
        ]
