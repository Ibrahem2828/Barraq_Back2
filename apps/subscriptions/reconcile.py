"""Read-only diagnostic for a consistent isolated snapshot. Never repairs entries."""

from collections import Counter

from django.db.models import Sum

from apps.ai_integration.models import AIJob

from .activation import payment_reference_key
from .models import CashPayment, SettlementClaim, SubscriptionActivation, TokenEntry, TokenHold


def discrepancies():
    issues = Counter()
    posted = dict(TokenEntry.objects.values_list("owner_id").annotate(total=Sum("delta")))
    for pay in CashPayment.objects.select_related("tokenentry").defer("preview").iterator():
        entry = getattr(pay, "tokenentry", None)
        if pay.state != "credited":
            if entry:
                issues["unapproved_credit"] += 1
            continue
        if not entry or entry.owner_id != pay.owner_id or entry.delta != pay.tokens or entry.kind != "cash":
            issues["credit_mismatch"] += 1
        key = payment_reference_key(pay.reference)
        if not SettlementClaim.objects.filter(pk=key, purpose="wallet").exists():
            issues["missing_claim"] += 1
        if SubscriptionActivation.objects.filter(reference_key=key).exists():
            issues["reference_reuse"] += 1
    for hold in TokenHold.objects.select_related("tokenentry").iterator():
        entry = getattr(hold, "tokenentry", None)
        job = (
            AIJob.objects.filter(public_id=hold.job).only("user_id", "status", "input_tokens", "output_tokens").first()
        )
        if not job or job.user_id != hold.owner_id:
            issues["missing_job_or_owner"] += 1
            continue
        if hold.state == "settled":
            if (
                not entry
                or entry.owner_id != hold.owner_id
                or job.status != AIJob.Status.COMPLETED
                or entry.delta != -(job.input_tokens + job.output_tokens)
                or -entry.delta > hold.maximum
            ):
                issues["usage_mismatch"] += 1
        elif entry:
            issues["unsettled_debit"] += 1
        if hold.state == "reserved":
            posted[hold.owner_id] = posted.get(hold.owner_id, 0) - hold.maximum
            if job.status in {AIJob.Status.COMPLETED, AIJob.Status.CANCELED, AIJob.Status.FAILED}:
                issues["stranded_hold"] += 1
        if hold.state == "released" and job.status not in {AIJob.Status.FAILED, AIJob.Status.CANCELED}:
            issues["unexpected_release"] += 1
    for amount in posted.values():
        if amount < 0:
            issues["negative_available"] += 1
    return dict(issues)
