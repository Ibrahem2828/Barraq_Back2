"""Sham Cash. Only authenticated server workflows create entries. No mutable balance."""

import hashlib
import io
import json
import re
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from apps.admin_dashboard.services import log_admin_action, user_has_admin_permission
from apps.notifications.models import Notification
from apps.organizations.scope import has_global_scope

from .activation import payment_reference_key, validate_payment_reference
from .models import CashPayment, SettlementClaim, SubscriptionActivation, TokenEntry, TokenHold

WELCOME = 45000
REVIEW = "payments.review"
EXPORT = "payments.export"


class Conflict(APIException):
    status_code = 409
    default_detail = "Review the payment history before retrying."


def config():
    return getattr(settings, "TOKEN_WALLET", {})


def catalogue():
    cfg = config()
    items = cfg.get("packages")
    instructions = cfg.get("instructions")
    if not (
        cfg.get("meter") == "input_plus_output_v1"
        and type(cfg.get("max_job_tokens")) is int
        and 1 <= cfg["max_job_tokens"] <= 10**8
        and cfg.get("payments") is True
        and isinstance(instructions, str)
        and instructions.strip()
        and isinstance(items, list)
        and len(items) == 3
    ):
        return []
    result = {}
    for item in items:
        if not isinstance(item, dict):
            return []
        code, amount, unit, tokens = (item.get(k) for k in ("code", "amount", "currency", "tokens"))
        if not (
            isinstance(code, str)
            and re.fullmatch("[A-Za-z0-9_-]{1,40}", code)
            and code not in result
            and isinstance(amount, str)
            and re.fullmatch(r"(0|[1-9][0-9]{0,13})\.[0-9]{2}", amount)
            and Decimal(amount) > 0
            and isinstance(unit, str)
            and re.fullmatch("[A-Z]{3}", unit)
            and type(tokens) is int
            and 0 < tokens <= 10**10
        ):
            return []
        quote = hashlib.sha256(json.dumps([code, amount, unit, tokens, instructions]).encode()).hexdigest()
        result[code] = {"code": code, "amount": amount, "currency": unit, "tokens": tokens, "quote": quote}
    return list(result.values())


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
    entry, new = TokenEntry.objects.get_or_create(owner=user, kind="welcome", defaults={"delta": WELCOME})
    if new:
        notify(user, "welcome", f"أُضيف رصيد الترحيب البالغ {WELCOME} توكن.")
    return entry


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
    limit = config().get("max_job_tokens")
    if config().get("meter") != "input_plus_output_v1" or type(limit) is not int or not 1 <= limit <= 10**8:
        raise ValidationError("Wallet metering is not configured.")
    if balances(user)["available"] < limit:
        raise ValidationError("Insufficient available tokens.")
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
        if not values or any(type(v) is not int or v < 0 for v in values) or not 0 < sum(values) <= hold.maximum:
            raise ValidationError("Unconfirmed or out-of-range metering.")
        TokenEntry.objects.create(owner=user, kind="usage", hold=hold, delta=-sum(values))
        hold.state = "settled"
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
