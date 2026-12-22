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


class TokenPolicy(models.Model):
    """The token numbers an admin sets from the dashboard. Exactly one row.

    These were a constant in code (``WELCOME = 45000``, pinned by this module's
    own check constraint) and an environment variable (``max_job_tokens``), so
    changing either meant a deploy. The database still refuses a nonsensical
    value; what it no longer does is fix *which* value is correct, because that
    is a business decision and it now lives in a row an admin edits, through a
    permissioned and audit-logged endpoint.
    """

    SINGLETON = 1

    id = models.PositiveSmallIntegerField(primary_key=True, default=SINGLETON, editable=False)
    #: One-time grant when a student claims their welcome balance.
    welcome_tokens = models.PositiveBigIntegerField(default=45000)
    #: Ceiling held per AI job before it runs. A job may not spend beyond it.
    max_job_tokens = models.PositiveIntegerField(default=60000)
    #: Where a student pays: the Sham Cash account link (rendered as a QR code
    #: and as a tappable link) and the plain-words steps shown beside it.
    payment_link = models.URLField(max_length=500, blank=True, default="")
    payment_instructions = models.TextField(max_length=600, blank=True, default="")
    updated = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, related_name="+", on_delete=models.PROTECT, null=True, blank=True
    )

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(id=1), name="token_policy_singleton"),
            # The ceiling must be able to cover a real job, and must not be so
            # large that one job can drain any balance: the same 1..10**8 band
            # the environment-variable form was validated against.
            models.CheckConstraint(
                condition=Q(max_job_tokens__gte=1, max_job_tokens__lte=10**8), name="token_policy_job_ceiling"
            ),
        ]


class TokenEntry(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    delta = models.BigIntegerField()
    kind = models.CharField(max_length=12)
    payment = models.OneToOneField(CashPayment, on_delete=models.PROTECT, null=True)
    hold = models.OneToOneField(TokenHold, on_delete=models.PROTECT, null=True)
    #: Plan grants only: "<subscription pk>:<period start>". It is what makes a
    #: periodic grant idempotent, in place of the once-per-user rule that
    #: guards the welcome grant.
    grant_key = models.CharField(max_length=160, blank=True, default="")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["owner"], condition=Q(kind="welcome"), name="welcome_once_per_user"),
            models.UniqueConstraint(
                fields=["owner", "grant_key"], condition=Q(kind="plan"), name="plan_grant_once_per_period"
            ),
            models.CheckConstraint(
                condition=(
                    # The welcome amount is no longer pinned here: it is read
                    # from TokenPolicy. What the database still guarantees is
                    # that a grant is positive, carries no payment or hold, and
                    # happens once -- the unique constraint above.
                    Q(kind="welcome", delta__gt=0, payment__isnull=True, hold__isnull=True, grant_key="")
                    | (Q(kind="plan", delta__gt=0, payment__isnull=True, hold__isnull=True) & ~Q(grant_key=""))
                    | Q(kind="cash", delta__gt=0, payment__isnull=False, hold__isnull=True, grant_key="")
                    | Q(kind="usage", delta__lt=0, hold__isnull=False, payment__isnull=True, grant_key="")
                ),
                name="token_source_valid",
            ),
        ]


class TokenPackage(models.Model):
    """One purchasable block of tokens: the three cards on the pricing screen.

    These were ``TOKEN_WALLET["packages"]``, so changing a price or a token
    count meant editing a secret and redeploying. They now live in rows a super
    admin edits from the dashboard. The rows are never created or deleted
    through the API: the product is exactly three cards, so an admin can only
    change what is on them and switch each on or off. A card that is off, or
    that still grants no tokens, is simply not offered.
    """

    code = models.SlugField(max_length=40, primary_key=True)
    name_ar = models.CharField(max_length=60)
    name_en = models.CharField(max_length=60)
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    currency = models.CharField(max_length=3, default="SYP")
    tokens = models.PositiveBigIntegerField(default=0)
    #: Short bullet lines shown on the card, in the student's language order.
    features_ar = models.JSONField(default=list, blank=True)
    features_en = models.JSONField(default=list, blank=True)
    #: The card drawn with the "most chosen" ribbon. At most one.
    featured = models.BooleanField(default=False)
    position = models.PositiveSmallIntegerField(default=0)
    active = models.BooleanField(default=False)
    updated = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, related_name="+", on_delete=models.PROTECT, null=True, blank=True
    )

    class Meta:
        ordering = ["position", "code"]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="token_package_amount_positive"),
            models.CheckConstraint(condition=Q(tokens__lte=10**10), name="token_package_tokens_ceiling"),
        ]
