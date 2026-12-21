"""Where the token numbers come from, and how a plan's credit is granted.

Two numbers used to be unchangeable without a deploy: the welcome grant
(a constant in ``wallet.py``, pinned by a database check constraint) and the
per-job ceiling (an environment variable). Both now live in a single
``TokenPolicy`` row that an admin edits from the dashboard. A third number,
the credit a subscription grants each period, lives on the plan itself and is
edited through the subscription-plan endpoint that already exists.

Nothing here grants anything while the wallet is switched off: ``reserve()``
and ``settle()`` in ``wallet.py`` are inert then, so a balance granted in that
state would be a number nobody spends.
"""

from __future__ import annotations

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .wallet_models import TokenEntry, TokenPolicy


def policy() -> TokenPolicy:
    """The single policy row, seeded from the environment on first use.

    ``TOKEN_WALLET["max_job_tokens"]`` was where this number lived, so the row
    is born holding whatever the deployment already set. After that the
    environment is ignored and the row is the only source: otherwise an admin's
    change would be silently undone by the next deploy.

    Read on every reserve and every claim, deliberately uncached, because a
    number an admin just changed must take effect on the next request.
    """
    seed = (getattr(settings, "TOKEN_WALLET", None) or {}).get("max_job_tokens")
    defaults = {"max_job_tokens": seed} if type(seed) is int and 1 <= seed <= 10**8 else {}
    return TokenPolicy.objects.get_or_create(pk=TokenPolicy.SINGLETON, defaults=defaults)[0]


def welcome_tokens() -> int:
    return int(policy().welcome_tokens)


def max_job_tokens() -> int:
    return int(policy().max_job_tokens)


def grant_key(subscription) -> str:
    """One key per subscription per calendar month.

    Deliberately the month, not the period start: ``change_user_plan`` resets
    ``current_period_start`` to now on every plan change, so keying on that
    date would pay out again for each change on a new day -- upgrade, downgrade,
    upgrade would mint tokens. A month is the coarsest honest unit here, and
    the cost of it is that an upgrade mid-month grants nothing further until
    the next one; an admin can credit the difference by hand.

    A subscription with no period start has never begun a period, and gets no
    key and so no grant.
    """
    start = getattr(subscription, "current_period_start", None)
    return f"{subscription.pk}:{timezone.localtime(start):%Y-%m}" if start else ""


@transaction.atomic
def grant_plan_tokens(subscription) -> TokenEntry | None:
    """Credit this period's plan tokens to the subscriber, at most once.

    Returns the entry it created, or None when there is nothing to grant: the
    wallet is off, the plan grants no tokens, the period has no start, or this
    period was already granted.
    """
    from . import wallet

    if wallet.config().get("enabled") is not True:
        return None
    plan = getattr(subscription, "plan", None)
    amount = int(getattr(plan, "tokens_per_period", 0) or 0)
    key = grant_key(subscription)
    if plan is None or amount <= 0 or not key:
        return None
    entry, created = TokenEntry.objects.get_or_create(
        owner_id=subscription.user_id,
        kind="plan",
        grant_key=key,
        defaults={"delta": amount},
    )
    if created:
        wallet.notify(
            subscription.user,
            # Per period, or the second period's notice would collide with the
            # first on Notification's (user, idempotency_key) constraint.
            f"plan:{key}",
            f"أُضيف رصيد خطة {plan.name} البالغ {amount} توكن لهذه الفترة.",
        )
        return entry
    return None
