import base64

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.admin_dashboard.services import log_admin_action

from . import token_policy, wallet
from .models import CashPayment, TokenEntry


def row(payment, admin=False, flags=None):
    data = {
        "id": str(payment.pk),
        "reference": payment.reference,
        "amount": str(payment.amount),
        "currency": payment.currency,
        "tokens": payment.tokens,
        "status": payment.state,
        "approved": payment.state == "credited",
        "reason": payment.reason,
        "created": payment.created,
        "reviewed": payment.reviewed,
        "package": payment.package,
    }
    if admin:
        data.update(
            wallet.duplicates(payment) if flags is None else flags,
            owner=payment.owner_id,
            reviewer=payment.reviewer_id,
            duplicate_ack=payment.duplicate_ack,
        )
    return data


def plan_tokens(user):
    """What this student's current plan grants each period, for the app to show.

    Read-only: the grant itself is made when the plan or the period changes
    (subscriptions/token_policy.py), never by looking at the wallet.
    """
    from .services import get_user_plan

    return int(getattr(get_user_plan(user), "tokens_per_period", 0) or 0)


def page(request):
    try:
        index = int(request.query_params.get("page", 1))
    except ValueError as exc:
        raise ValidationError("Invalid page.") from exc
    if not 1 <= index <= 100000:
        raise ValidationError("Invalid page.")
    return (index - 1) * 20


@method_decorator(never_cache, name="dispatch")
class Private(APIView):
    permission_classes = [IsAuthenticated]


class Wallet(Private):
    @extend_schema(parameters=[OpenApiParameter("page", int)], responses=OpenApiTypes.OBJECT)
    @transaction.atomic
    def get(self, request):
        user = wallet.lock(request.user.pk)
        wallet.student(user)
        offers = wallet.catalogue()
        start = page(request)
        ledger = list(
            TokenEntry.objects.filter(owner=user)
            .order_by("-id")
            .values("id", "kind", "created", "delta", "payment_id", "hold_id")[start : start + 21]
        )
        payments = list(
            CashPayment.objects.filter(owner=user).defer("preview").order_by("-created", "pk")[start : start + 21]
        )
        return Response(
            dict(
                **wallet.balances(user),
                packages=offers,
                sham_cash_account=wallet.sham_cash_account() if offers else "",
                instructions=wallet.payment_details()["instructions"] if offers else "",
                payment=wallet.payment_details() if offers else {"link": "", "instructions": ""},
                welcome=token_policy.welcome_tokens(),
                plan_tokens_per_period=plan_tokens(user),
                claimed=TokenEntry.objects.filter(owner=user, kind="welcome").exists(),
                entries=ledger[:20],
                payments=[row(p) for p in payments[:20]],
                more=max(len(ledger), len(payments)) > 20,
            )
        )

    @extend_schema(request=None, responses=OpenApiTypes.OBJECT, description="Claim the account welcome grant once.")
    def post(self, request):
        entry = wallet.welcome(request.user)
        return Response({"id": entry.pk, "delta": entry.delta})


class Submit(Private):
    parser_classes = [MultiPartParser]

    @extend_schema(
        request={
            "multipart/form-data": {
                "type": "object",
                "required": ["reference", "quote", "receipt"],
                "properties": {
                    "reference": {"type": "string"},
                    "quote": {"type": "string"},
                    "receipt": {"type": "string", "format": "binary"},
                },
            }
        },
        responses=OpenApiTypes.OBJECT,
    )
    def post(self, request):
        wallet.student(request.user)
        if len(request.FILES.getlist("receipt")) != 1 or len(request.FILES) != 1:
            raise ValidationError("One receipt required.")
        return Response(row(wallet.submit(request.user, request.data, request.FILES["receipt"])))


class Queue(Private):
    required_permission = wallet.REVIEW

    @extend_schema(
        parameters=[
            OpenApiParameter("page", int),
            OpenApiParameter("state", str, enum=["pending", "rejected", "credited"]),
        ],
        responses=OpenApiTypes.OBJECT,
    )
    def get(self, request):
        wallet.authorize(request.user)
        state = request.query_params.get("state", "pending")
        if state not in ("pending", "credited", "rejected"):
            raise ValidationError("Unknown state.")
        start = page(request)
        rows = list(
            CashPayment.objects.filter(state=state).defer("preview").order_by("created", "pk")[start : start + 21]
        )
        shown = rows[:20]
        flags = wallet.duplicates_many(shown)
        return Response({"items": [row(p, True, flags[p.pk]) for p in shown], "more": len(rows) > 20})


class Receipt(Private):
    required_permission = wallet.REVIEW

    @extend_schema(responses=OpenApiTypes.OBJECT, description="Audited private JPEG preview.")
    def get(self, request, pk):
        wallet.authorize(request.user)
        pay = get_object_or_404(CashPayment, pk=pk)
        log_admin_action(request.user, "cash.preview", pay, request=request, strict=True)
        return Response({"image": base64.b64encode(bytes(pay.preview)).decode("ascii")})


class Decision(Private):
    required_permission = wallet.REVIEW

    @extend_schema(
        request=OpenApiTypes.OBJECT,
        responses=OpenApiTypes.OBJECT,
        description="Confirm an independently verified transfer or reject with a reason.",
    )
    def post(self, request, pk):
        return Response(row(wallet.decide(request.user, pk, request.data, request=request), True))


class Export(Private):
    required_permission = wallet.EXPORT

    @extend_schema(responses=OpenApiTypes.OBJECT, description="Separate global payments.export grant required.")
    def get(self, request):
        wallet.authorize(request.user, wallet.EXPORT)
        # One bounded snapshot. Never silently omit excess rows.
        rows = list(
            CashPayment.objects.order_by("created", "pk").values(
                "id",
                "owner_id",
                "reference",
                "amount",
                "currency",
                "tokens",
                "state",
                "created",
                "reviewed",
                "reviewer_id",
                "duplicate_ack",
                "tokenentry__id",
                "tokenentry__delta",
            )[:5001]
        )
        if len(rows) > 5000:
            raise ValidationError("Export exceeds 5000 items. Use a reviewed reporting job.")
        for item in rows:
            item["amount"] = format(item["amount"], ".2f")
        log_admin_action(request.user, "cash.export", metadata={"rows": len(rows)}, request=request, strict=True)
        return Response({"items": rows})
