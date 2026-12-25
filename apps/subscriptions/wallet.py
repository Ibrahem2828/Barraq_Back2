"""Sham Cash. Only authenticated server workflows create entries. No mutable balance."""

import hashlib
import io
import json
import re
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Count, Sum
from django.utils import timezone
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from apps.admin_dashboard.services import log_admin_action, user_has_admin_permission
from apps.notifications.models import Notification
from apps.organizations.scope import has_global_scope

from . import token_policy
from .activation import payment_reference_key, validate_payment_reference
from .exceptions import InsufficientTokens, WalletNotConfigured
from .models import CashPayment, SettlementClaim, SubscriptionActivation, TokenEntry, TokenHold

REVIEW = "payments.review"
EXPORT = "payments.export"
CONFIGURE = "tokens.configure"


class Conflict(APIException):
    status_code = 409
    default_detail = "Review the payment history before retrying."


def config():
    return getattr(settings, "TOKEN_WALLET", {})


def sham_cash_account():
    account = config().get("sham_cash_account")
    return account if isinstance(account, str) and re.fullmatch(r"[a-f0-9]{32}", account) else ""


def catalogue():
    """The cards on sale right now, or nothing when payments are not fully set up.

    The switches and the meter are still deployment configuration. The cards
    themselves, their prices and their token counts, and the words that tell a
    student where to pay come from rows a super admin edits in the dashboard.
    A card is offered only while it is switched on and grants tokens; the wallet
    is closed unless there is somewhere to pay and something to buy.
    """
    cfg = config()
    policy = token_policy.policy()
    account = sham_cash_account()
    instructions = (policy.payment_instructions or cfg.get("instructions") or "").strip()
    link = (policy.payment_link or "").strip()
    if not (
        cfg.get("meter") == "input_plus_output_v1"
        and cfg.get("payments") is True
        and 1 <= policy.max_job_tokens <= 10**8
        and (instructions or link or account)
    ):
        return []
    result = []
    for row in token_policy.packages(offered_only=True):
        if account and row.currency != "SYP":
            continue
        amount = f"{row.amount:.2f}"
        # The quote binds a receipt to the terms it was bought on: change a
        # price or a token count and every receipt still waiting for review
        # against the old card stops being approvable, so nobody is credited
        # at a price that no longer exists. The payment text is not part of it.
        quote = hashlib.sha256(json.dumps([row.code, amount, row.currency, row.tokens]).encode()).hexdigest()
        result.append(
            {
                "code": row.code,
                "name_ar": row.name_ar,
                "name_en": row.name_en,
                "amount": amount,
                "currency": row.currency,
                "tokens": row.tokens,
                "features_ar": row.features_ar or [],
                "features_en": row.features_en or [],
                "featured": row.featured,
                "quote": quote,
            }
        )
    return result


def payment_details():
    """Payment instructions for current and older clients."""
    account = sham_cash_account()
    if account:
        return {"link": "", "instructions": f"حوّل مبلغ الباقة عبر شام كاش إلى الحساب التالي، ثم ارفع الإيصال.\n{account}"}
    policy = token_policy.policy()
    return {
        "link": policy.payment_link,
        "instructions": (policy.payment_instructions or config().get("instructions") or "").strip(),
    }


def student(user):
    if not (config().get("enabled") is True and user.is_active and user.is_verified and user.role == "student"):
        raise PermissionDenied()


def authorize(user, code=REVIEW):
    if not (
        config().get("enabled") is True
        and user.is_active
        and user.is_verified
        and user_has_admin_permission(user, code)
        and has_global_scope(user, code)
    ):
        raise PermissionDenied()


def lock(pk):
    return get_user_model().objects.select_for_update().get(pk=pk)


def notify(user, key, message):
    Notification.objects.create(
        user=user, category="subscription", idempotency_key="wallet:" + key, title="محفظة برّاق", body=message
    )


@transaction.atomic
def welcome(user):
    user = lock(user.pk)
    student(user)
    amount = token_policy.welcome_tokens()
    if amount <= 0:
        # An admin set the welcome grant to nothing. Say so rather than
        # writing a zero entry the check constraint would reject anyway.
        raise ValidationError("No welcome balance is on offer.")
    entry, new = TokenEntry.objects.get_or_create(owner=user, kind="welcome", defaults={"delta": amount})
    if new:
        notify(user, "welcome", f"أُضيف رصيد الترحيب البالغ {amount} توكن.")
    return entry


@transaction.atomic
def claim_welcome_if_available(user):
    """Credit the one-time welcome grant if the student has not claimed it yet.

    The welcome credit is every verified student's entitlement, but it used to
    be granted only when the learner pressed "claim" on the wallet screen. With
    the wallet switched on, anyone who went straight to a character started at
    a zero balance and their first AI request failed at reserve() as
    "Insufficient available tokens" -- which reached them as the generic
    "check the entered data". Called before the first spend; a no-op when the
    wallet is off, the policy offers no welcome credit, or it is already held.
    """
    if config().get("enabled") is not True:
        return None
    if token_policy.welcome_tokens() <= 0:
        return None
    if TokenEntry.objects.filter(owner=user, kind="welcome").exists():
        return None
    return welcome(user)


def balances(user):
    posted = TokenEntry.objects.filter(owner=user).aggregate(n=Sum("delta"))["n"] or 0
    reserved = TokenHold.objects.filter(owner=user, state="reserved").aggregate(n=Sum("maximum"))["n"] or 0
    return {"balance": posted, "reserved": reserved, "available": posted - reserved}


@transaction.atomic
def reserve(job):
    if config().get("enabled") is not True:
        return
    user = lock(job.user_id)
    student(user)
    # The ceiling is the admin-set policy now, not an environment variable;
    # the meter is still a deployment concern, so it stays in config().
    limit = token_policy.max_job_tokens()
    if config().get("meter") != "input_plus_output_v1" or not 1 <= limit <= 10**8:
        raise WalletNotConfigured()
    if balances(user)["available"] < limit:
        raise InsufficientTokens()
    TokenHold.objects.create(owner=user, job=job.public_id, maximum=limit)


@transaction.atomic
def settle(job, usage=None):
    # Called inside the job transition transaction, after locking the AI job.
    hold = TokenHold.objects.select_for_update().filter(pk=job.public_id, state="reserved").first()
    if not hold:
        return
    user = lock(job.user_id)
    if hold.owner_id != user.pk:
        raise Conflict()
    if usage is None:
        hold.state = "released"
    else:
        values = [usage.get(k) for k in ("input_tokens", "output_tokens")] if isinstance(usage, dict) else []
        if not values or any(type(v) is not int or v < 0 for v in values) or sum(values) > hold.maximum:
            raise ValidationError("Unconfirmed or out-of-range metering.")
        # A result the AI service served from its own cache is metered at zero
        # because nothing was spent generating it. Demanding a positive sum
        # read that as unmetered, and the ValidationError escaped complete_job:
        # every cached result failed the learner's job with
        # result_validation_failed (production, 2026-12-23 -- the same summary
        # was accepted once, then rejected three times from cache). Charge
        # nothing and release the hold. Malformed metering (missing keys, a
        # non-int, a negative) and metering over the cap still raise above.
        if total := sum(values):
            TokenEntry.objects.create(owner=user, kind="usage", hold=hold, delta=-total)
            hold.state = "settled"
        else:
            hold.state = "released"
    hold.save(update_fields=["state"])


def normalize(ref):
    if not isinstance(ref, str) or not re.fullmatch("[A-Za-z0-9 -]{1,90}", ref):
        raise ValidationError("Invalid reference.")
    ref = payment_reference_key(validate_payment_reference(ref)).upper()
    if not 4 <= len(ref) <= 64:
        raise ValidationError("Invalid reference length.")
    return ref


def receipt(file):
    from PIL import Image, ImageOps

    if not file or not 0 < file.size <= 3 * 1024**2:
        raise ValidationError("Use a JPEG or PNG up to 3 MiB.")
    raw = file.read(3 * 1024**2 + 1)
    if len(raw) != file.size:
        raise ValidationError("Invalid receipt length.")
    try:
        with Image.open(io.BytesIO(raw), formats=("JPEG", "PNG")) as image:
            if image.width * image.height > 8_000_000 or max(image.size) > 6000 or image.n_frames != 1:
                raise ValidationError("Invalid image dimensions.")
            rgb = ImageOps.exif_transpose(image).convert("RGB")
            rgb.thumbnail((1800, 1800))
            out = io.BytesIO()
            rgb.save(out, format="JPEG", quality=90)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValidationError("Unreadable receipt.") from exc
    return hashlib.sha256(raw).hexdigest(), out.getvalue()


def submit(user, data, file):
    student(user)
    ref = normalize(data.get("reference"))
    digest, preview = receipt(file)
    with transaction.atomic():
        user = lock(user.pk)
        student(user)
        old = CashPayment.objects.filter(owner=user, reference=ref).defer("preview").first()
        if old:
            if old.digest != digest or old.quote != data.get("quote"):
                raise Conflict()
            return old
        offer = next((p for p in catalogue() if p["quote"] == data.get("quote")), None)
        if not offer:
            raise ValidationError("Quote unavailable. Refresh the wallet.")
        pay = CashPayment.objects.create(
            owner=user,
            reference=ref,
            digest=digest,
            preview=preview,
            package=offer["code"],
            amount=Decimal(offer["amount"]),
            currency=offer["currency"],
            tokens=offer["tokens"],
            quote=offer["quote"],
        )
        notify(user, str(pay.pk), "استلمنا إيصال شام كاش وهو قيد المراجعة.")
        return pay


def duplicates(pay):
    others = CashPayment.objects.exclude(pk=pay.pk)
    return {
        "same_file": others.filter(digest=pay.digest).exists(),
        "same_reference": others.filter(reference=pay.reference).exists()
        or SubscriptionActivation.objects.filter(reference_key=payment_reference_key(pay.reference)).exists(),
    }


def duplicates_many(payments):
    """`duplicates()` for a page of payments in three queries, however long the page.

    Same meaning as the single-payment form: another payment shares the receipt
    file, or another payment / a subscription activation already used the
    transfer reference. Each listed payment is itself a row, so "another one
    exists" is a count above one. Decisions still use `duplicates()` under the
    row lock; this exists only so the review queue does not issue three queries
    per row.
    """

    payments = list(payments)
    if not payments:
        return {}
    keys = {p.reference: payment_reference_key(p.reference) for p in payments}
    files = dict(
        CashPayment.objects.filter(digest__in={p.digest for p in payments})
        .order_by()
        .values_list("digest")
        .annotate(n=Count("pk"))
    )
    references = dict(
        CashPayment.objects.filter(reference__in=set(keys))
        .order_by()
        .values_list("reference")
        .annotate(n=Count("pk"))
    )
    activated = set(
        SubscriptionActivation.objects.filter(reference_key__in=set(keys.values())).values_list(
            "reference_key", flat=True
        )
    )
    return {
        p.pk: {
            "same_file": files.get(p.digest, 0) > 1,
            "same_reference": references.get(p.reference, 0) > 1 or keys[p.reference] in activated,
        }
        for p in payments
    }


@transaction.atomic
def decide(actor, pk, data, request=None):
    from django.shortcuts import get_object_or_404

    authorize(actor)
    pay = get_object_or_404(CashPayment.objects.select_for_update().defer("preview"), pk=pk)
    if actor.pk == pay.owner_id:
        raise PermissionDenied()
    user = lock(pay.owner_id)
    authorize(get_user_model().objects.get(pk=actor.pk))
    action = data.get("action")
    if action not in ("approve", "reject"):
        raise ValidationError("Invalid decision.")
    approve = action == "approve"
    target = "credited" if approve else "rejected"
    reason = data.get("reason", "")
    if not isinstance(reason, str) or (not approve and not 1 <= len(reason.strip()) <= 400):
        raise ValidationError("A rejection reason is required.")
    if pay.state != "pending":
        if pay.state == target and pay.reviewer_id == actor.pk and (approve or pay.reason == reason.strip()):
            return pay
        raise Conflict()
    if approve:
        student(user)
        if not any(o["quote"] == pay.quote for o in catalogue()):
            raise Conflict("Offer disabled or changed. Reconcile manually.")
        if (
            data.get("verified") is not True
            or normalize(data.get("reference")) != pay.reference
            or data.get("amount") != str(pay.amount)
            or data.get("currency") != pay.currency
        ):
            raise ValidationError("Verify the actual transfer in Sham Cash.")
        if any(duplicates(pay).values()):
            if data.get("acknowledge") is not True:
                raise Conflict("Review duplicate warnings.")
            pay.duplicate_ack = True
    else:
        pay.reason = reason.strip()
    pay.state, pay.reviewer, pay.reviewed = target, actor, timezone.now()
    # Conditional uniqueness on the canonical transfer reference resolves competing claims.
    try:
        with transaction.atomic():
            pay.save(update_fields=["state", "reviewer", "reviewed", "reason", "duplicate_ack"])
            if approve:
                key = payment_reference_key(pay.reference)
                if SubscriptionActivation.objects.filter(reference_key=key).exists():
                    raise Conflict()
                SettlementClaim.objects.create(key=key, purpose="wallet")
                TokenEntry.objects.create(owner=user, payment=pay, kind="cash", delta=pay.tokens)
    except IntegrityError as exc:
        raise Conflict() from exc
    log_admin_action(
        actor,
        "cash." + action,
        pay,
        request=request,
        strict=True,
        metadata={"tokens": pay.tokens, "duplicate_ack": pay.duplicate_ack},
    )
    notify(
        user,
        str(pay.pk) + ":decision",
        f"تمت الموافقة وإضافة {pay.tokens} توكن." if approve else "رُفض طلب الشحن. راجع السبب في المحفظة.",
    )
    return pay
