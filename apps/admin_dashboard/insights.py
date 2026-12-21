"""Read-only, global platform measurements. Never return job input, receipt or message content."""

import re
from datetime import date, datetime, time, timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import (
    Avg,
    BigIntegerField,
    Case,
    Count,
    Exists,
    F,
    OuterRef,
    Q,
    Subquery,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Cast, Coalesce, TruncDate
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.ai_integration.models import AIFeedback, AIJob, AIJobDispatchOutbox
from apps.desk.models import FocusSession
from apps.organizations.scope import has_global_scope
from apps.study_plans.models import StudyPlan, StudyPlanProgressLog
from apps.subscriptions import token_policy, wallet
from apps.subscriptions.constants import FREE_PLAN_CODE
from apps.subscriptions.models import CashPayment, SubscriptionActivation, TokenEntry, TokenHold
from apps.summaries.models import Summary
from apps.support.models import SupportMessage, SupportTicket

from .permissions import HasAdminPermission, IsAdminDashboardUser
from .services import log_admin_action, user_has_admin_permission

DAY = timedelta(days=1)
SIZE = 20


def allowed(actor, grant):
    return user_has_admin_permission(actor, grant) and has_global_scope(actor, grant)


def period(params):
    today = timezone.localdate()
    if "start" not in params and "end" not in params:
        first, last = today - 6 * DAY, today
    else:
        try:
            first, last = (date.fromisoformat(params.get(k, "")) for k in ("start", "end"))
        except ValueError as exc:
            raise ValidationError("Invalid dates.") from exc
        if first.isoformat() != params.get("start") or last.isoformat() != params.get("end"):
            raise ValidationError("Expected YYYY-MM-DD.")
    if not date(2000, 1, 1) <= first <= last <= today or (last - first).days >= 90:
        raise ValidationError("Use 1 to 90 calendar days through today.")

    def midnight(day):
        return timezone.make_aware(datetime.combine(day, time.min))

    return first, last, midnight(first), midnight(last + DAY)


def paging(params):
    raw = params.get("page", "1")
    if not re.fullmatch(r"[1-9][0-9]{0,4}", raw):
        raise ValidationError("Invalid page.")
    return (int(raw) - 1) * SIZE


def students():
    return get_user_model().objects.filter(role="student", is_staff=False, is_superuser=False)


def activity(start, end):
    signals = []
    for model in (AIJob, StudyPlan, StudyPlanProgressLog, FocusSession):
        signals.append(Exists(model.objects.filter(user_id=OuterRef("pk"), created_at__gte=start, created_at__lt=end)))
    return signals[0] | signals[1] | signals[2] | signals[3]


def financial(actor):
    return wallet.config().get("enabled") is True and actor.is_verified and allowed(actor, wallet.REVIEW)


def threshold():
    """What a student needs to afford one more job: the same number reserve()
    holds, so "low" here and "refused" there cannot drift apart. It is the
    TokenPolicy row now, not TOKEN_WALLET; the meter is still a deployment
    concern and stays in config()."""
    if wallet.config().get("meter") != "input_plus_output_v1":
        return None
    limit = token_policy.max_job_tokens()
    return limit if 1 <= limit <= 10**8 else None


def low_credit(qs):
    def total(rows, field):
        sums = rows.filter(owner_id=OuterRef("pk")).order_by().values("owner_id").annotate(n=Sum(field)).values("n")
        return Coalesce(Subquery(sums), 0, output_field=BigIntegerField())

    return (
        qs.filter(Exists(TokenEntry.objects.filter(owner_id=OuterRef("pk"))))
        .alias(
            available=total(TokenEntry.objects, "delta") - total(TokenHold.objects.filter(state="reserved"), "maximum")
        )
        .filter(available__lt=threshold())
    )


def cash_snapshot(cohort, start, end):
    posted = CashPayment.objects.filter(state="credited", reviewed__gte=start, reviewed__lt=end)
    rows = list(
        posted.order_by()
        .values("currency")
        .annotate(
            amount=Sum("amount"),
            payments=Count("pk"),
            matched=Count(
                "pk",
                filter=Q(tokenentry__kind="cash", tokenentry__owner_id=F("owner_id"), tokenentry__delta=F("tokens")),
            ),
        )
        .order_by("currency")
    )
    for row in rows:
        row["amount"] = format(row["amount"], ".2f") if row["matched"] == row["payments"] else None
    credited = posted.filter(tokenentry__kind="cash", tokenentry__owner_id=F("owner_id"), tokenentry__delta=F("tokens"))
    return {
        "pending_now": CashPayment.objects.filter(state="pending").count(),
        "collections": rows,
        "paying_signups": cohort.filter(Exists(credited.filter(owner_id=OuterRef("pk")))).count(),
        "low_threshold": threshold(),
        "low_now": low_credit(students()).count() if threshold() else None,
    }


def operations(jobs):
    successful = jobs.filter(status="completed")
    # Default zeroes in the legacy row cannot establish that the provider reported usage.
    usage = successful.filter(input_tokens__gt=0) | successful.filter(output_tokens__gt=0)
    recorded = usage.aggregate(
        count=Count("pk"),
        tokens=Sum(Cast("input_tokens", BigIntegerField()) + F("output_tokens"), output_field=BigIntegerField()),
    )
    costs = successful.filter(cost_usd__gt=0).aggregate(amount=Sum("cost_usd"), count=Count("pk"))
    runtime = successful.filter(submitted_at__isnull=False, completed_at__gte=F("submitted_at")).aggregate(
        mean=Avg(F("completed_at") - F("submitted_at")), count=Count("pk")
    )
    failed = jobs.filter(status="failed")
    kind = Case(
        When(error_code__icontains="timeout", then=Value("timeout")),
        When(error_code__iregex="quota|limit|throttl", then=Value("capacity")),
        When(error_code__iregex="invalid|validat|schema", then=Value("validation")),
        When(error_code__iregex="connect|unavailable|network", then=Value("connection")),
        default=Value("other"),
    )
    failures = list(
        failed.order_by().annotate(day=TruncDate("created_at")).values("day").annotate(n=Count("pk")).order_by("day")
    )
    models = list(
        jobs.order_by()
        .values("provider_account", "model_name")
        .annotate(
            n=Count("pk"),
            tokens=Sum(
                Cast("input_tokens", BigIntegerField()) + F("output_tokens"),
                filter=Q(status="completed") & (Q(input_tokens__gt=0) | Q(output_tokens__gt=0)),
                output_field=BigIntegerField(),
            ),
        )
        .order_by("-n", "provider_account", "model_name")[:21]
    )
    # Provider account identifiers may be sensitive. Use ordinal groups local to this response.
    providers = {}
    for row in models:
        account = row.pop("provider_account")
        row["provider"] = providers.setdefault(account, len(providers) + 1) if account else None
        name = row.pop("model_name")
        row["model"] = (
            name
            if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,99}", name) and not name.lower().startswith(("sk-", "api-"))
            else None
        )
    return {
        "status": dict(jobs.order_by().values_list("status").annotate(n=Count("pk"))),
        "mean_seconds": round(runtime["mean"].total_seconds(), 2) if runtime["count"] else None,
        "timed": runtime["count"],
        "tokens": recorded["tokens"],
        "metered": recorded["count"],
        "estimated_usd": format(costs["amount"], ".6f") if costs["count"] else None,
        "estimated_jobs": costs["count"],
        "actual_cost_usd": None,
        "failures": failures,
        "errors": dict(failed.order_by().annotate(category=kind).values_list("category").annotate(n=Count("pk"))),
        "models": models[:20],
        "more_models": len(models) > 20,
        "dispatch_failed_now": AIJobDispatchOutbox.objects.filter(status=AIJobDispatchOutbox.Status.FAILED).count(),
    }


@method_decorator(never_cache, name="dispatch")
class AnalyticsView(APIView):
    permission_classes = [IsAdminDashboardUser, HasAdminPermission]
    required_permission = "analytics.view"
    required_scope_types = ("global",)

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not request.user.is_verified:
            raise PermissionDenied()
        if any(len(request.query_params.getlist(k)) != 1 for k in request.query_params):
            raise ValidationError("Ambiguous query.")


DATES = [
    OpenApiParameter(k, OpenApiTypes.DATE, description="Inclusive server-local calendar date. Maximum range 90 days.")
    for k in ("start", "end")
]
PAGE = OpenApiParameter("page", int, description="One-based page, 20 rows per page.")


class Insights(AnalyticsView):
    @extend_schema(
        parameters=DATES,
        responses=OpenApiTypes.OBJECT,
        description="Global analytics. Amounts are decimal strings by currency. Unsupported metrics are null.",
    )
    def get(self, request):
        first, last, start, end = period(request.query_params)
        actor = request.user
        people = students()
        current = activity(start, end)
        previous = activity(start - (end - start), start)
        counts = people.aggregate(
            registered_now=Count("pk"),
            verified_now=Count("pk", filter=Q(is_verified=True)),
            daily=Count("pk", filter=activity(end - DAY, end)),
            weekly=Count("pk", filter=activity(end - 7 * DAY, end)),
            active=Count("pk", filter=current),
            inactive=Count("pk", filter=Q(created_at__lt=end) & ~current),
            previous=Count("pk", filter=previous),
            retained=Count("pk", filter=previous & current),
        )
        cohort = people.filter(created_at__gte=start, created_at__lt=end)
        setup = Q(is_verified=True, student_profile__is_setup_completed=True)
        funnel = cohort.aggregate(
            signups=Count("pk"),
            verified=Count("pk", filter=Q(is_verified=True)),
            setup=Count("pk", filter=setup),
            activated=Count("pk", filter=setup & current),
        )

        def scoped(model):
            return model.objects.filter(
                user_id__in=people.order_by().values("pk"), created_at__gte=start, created_at__lt=end
            )

        def feature(model):
            return scoped(model).aggregate(events=Count("pk"), users=Count("user_id", distinct=True))

        ratings = (
            scoped(AIFeedback).aggregate(count=Count("pk"), mean=Avg("rating"))
            if allowed(actor, "ai_feedback.view")
            else None
        )
        converted = None
        if allowed(actor, "subscriptions.view"):
            # Immutable prior plan code. Do not infer the student's old plan from today's price.
            conversions = SubscriptionActivation.objects.filter(
                previous_plan_code=FREE_PLAN_CODE,
                created_at__gte=start,
                created_at__lt=end,
                user_id=OuterRef("pk"),
            )
            converted = cohort.filter(Exists(conversions)).count()
        cash = cash_snapshot(cohort, start, end) if financial(actor) else None
        if cash is not None:
            log_admin_action(
                actor,
                "insights.finance",
                metadata={"start": str(first), "end": str(last)},
                request=request,
                strict=True,
            )
        return Response(
            {
                "start": first,
                "end": last,
                "timezone": timezone.get_current_timezone_name(),
                "counts": counts,
                "funnel": funnel,
                "free_to_paid": converted,
                "satisfaction": None,
                "ratings": ratings,
                "summaries": feature(Summary),
                "plans": feature(StudyPlan),
                "focus": feature(FocusSession),
                "jobs": feature(AIJob),
                "operations": operations(scoped(AIJob)),
                "cash": cash,
                "revenue": None,
            }
        )


class Students(AnalyticsView):
    additional_global_permissions = ("users.view", "students.view")

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not all(allowed(request.user, grant) for grant in self.additional_global_permissions):
            raise PermissionDenied()

    @extend_schema(
        parameters=[
            *DATES,
            PAGE,
            OpenApiParameter("student", int),
            OpenApiParameter("segment", str, enum=["all", "active", "inactive", "low"]),
        ],
        responses=OpenApiTypes.OBJECT,
        description="Audited, scoped student directory.",
    )
    def get(self, request):
        first, last, start, end = period(request.query_params)
        start_index = paging(request.query_params)
        segment = request.query_params.get("segment", "all")
        qs = students().filter(created_at__lt=end).annotate(engaged=activity(start, end))
        if segment in ("active", "inactive"):
            qs = qs.filter(engaged=segment == "active")
        elif segment == "low":
            if not financial(request.user) or not threshold():
                raise PermissionDenied()
            qs = low_credit(qs)
        elif segment != "all":
            raise ValidationError("Invalid segment.")
        if "student" in request.query_params:
            student = request.query_params["student"]
            if not re.fullmatch(r"[1-9][0-9]{0,17}", student):
                raise ValidationError("Invalid student.")
            qs = qs.filter(pk=int(student))
        rows = list(
            qs.order_by("-created_at", "-pk").values("id", "full_name", "created_at", "engaged")[
                start_index : start_index + SIZE + 1
            ]
        )
        log_admin_action(
            request.user,
            "insights.students",
            metadata={"segment": segment, "count": min(SIZE, len(rows))},
            request=request,
            strict=True,
        )
        return Response({"items": rows[:SIZE], "more": len(rows) > SIZE, "start": first, "end": last})


def events(qs, label, date_field="created_at", status=None):
    from django.db.models import CharField

    return (
        qs.order_by()
        .annotate(
            at=F(date_field),
            event_kind=Value(label),
            code=F(status) if status else Value("", output_field=CharField()),
            sort_id=Cast("pk", CharField()),
        )
        .values("at", "event_kind", "code", "sort_id")
    )


class Student360(Students):
    @extend_schema(
        parameters=[*DATES, PAGE],
        responses=OpenApiTypes.OBJECT,
        description="Audited student summary and paginated event metadata without content.",
    )
    @transaction.atomic
    def get(self, request, pk):
        if pk < 1 or pk > 2**63 - 1:
            raise ValidationError("Invalid student.")
        first, last, start, end = period(request.query_params)
        offset = paging(request.query_params)
        student = get_object_or_404(
            students().select_for_update().only("id", "created_at", "last_login", "is_verified", "full_name"), pk=pk
        )
        profile = getattr(student, "student_profile", None)

        def owned(model):
            return model.objects.filter(user=student, created_at__gte=start, created_at__lt=end)

        jobs = owned(AIJob)
        parts = [
            events(jobs, "job", status="status"),
            events(owned(Summary), "summary"),
            events(owned(StudyPlan), "plan"),
            events(owned(StudyPlanProgressLog), "progress", status="action"),
            events(owned(FocusSession), "focus", status="status"),
        ]
        support = None
        if allowed(request.user, "support.view"):
            tickets = owned(SupportTicket)
            parts.append(events(tickets, "support", status="status"))
            support = tickets.count()
            replies = SupportMessage.objects.filter(
                ticket__user=student, is_internal=False, created_at__gte=start, created_at__lt=end
            )
            parts.append(events(replies, "support_message"))
        cash = None
        if financial(request.user):
            charges = CashPayment.objects.filter(owner=student, created__gte=start, created__lt=end)
            parts.append(events(charges, "payment", "created", "state"))
            cash = {**wallet.balances(student), "payments": charges.count()}
        rows = list(
            parts[0].union(*parts[1:], all=True).order_by("-at", "event_kind", "-sort_id")[offset : offset + SIZE + 1]
        )
        log_admin_action(
            request.user,
            "insights.student",
            student,
            metadata={"finance": cash is not None, "support": support is not None},
            request=request,
            strict=True,
        )
        return Response(
            {
                "id": student.pk,
                "name": student.full_name,
                "registered": student.created_at,
                "verified": student.is_verified,
                "last_login": student.last_login,
                "login_history": None,
                "acquisition": None,
                "academic": {
                    "stage": profile.education_stage.name if profile.education_stage else None,
                    "grade": profile.grade_level,
                    "major": profile.specialization,
                    "hours": profile.daily_study_hours,
                    "setup": profile.is_setup_completed,
                }
                if profile
                else None,
                "start": first,
                "end": last,
                "timezone": timezone.get_current_timezone_name(),
                "features": {
                    "jobs": jobs.count(),
                    "summaries": owned(Summary).count(),
                    "plans": owned(StudyPlan).count(),
                    "focus": owned(FocusSession).count(),
                },
                "support": support,
                "cash": cash,
                "more": len(rows) > SIZE,
                "timeline": [{"at": r["at"], "category": r["event_kind"], "code": r["code"]} for r in rows[:SIZE]],
            }
        )
