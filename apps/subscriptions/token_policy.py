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

import re
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .wallet_models import TokenEntry, TokenPackage, TokenPolicy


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


#: The three cards, in the order they are drawn. Names are the product's, the
#: prices are the owner's first figures in new Syrian pounds; the token counts
#: are deliberately left at zero. A card that grants nothing is not offered, so
#: the wallet cannot sell a number nobody has chosen yet.
DEFAULT_PACKAGES = (
    ("pro", "برو", "Pro", "500.00", False),
    ("plus", "بلس", "Plus", "750.00", True),
    ("ultra", "ألترا", "Ultra", "1000.00", False),
)


def _legacy_packages():
    """``TOKEN_WALLET["packages"]`` as rows, or None unless all three are valid."""
    items = (getattr(settings, "TOKEN_WALLET", None) or {}).get("packages")
    if not (isinstance(items, list) and len(items) == 3):
        return None
    rows = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            return None
        code, amount, unit, tokens = (item.get(k) for k in ("code", "amount", "currency", "tokens"))
        if not (
            isinstance(code, str)
            and re.fullmatch("[A-Za-z0-9_-]{1,40}", code)
            and isinstance(amount, str)
            and re.fullmatch(r"(0|[1-9][0-9]{0,13})\.[0-9]{2}", amount)
            and Decimal(amount) > 0
            and isinstance(unit, str)
            and re.fullmatch("[A-Z]{3}", unit)
            and type(tokens) is int
            and 0 < tokens <= 10**10
        ):
            return None
        rows.append(
            {
                "code": code,
                "name_ar": code,
                "name_en": code,
                "amount": amount,
                "currency": unit,
                "tokens": tokens,
                "position": index,
                "active": True,
            }
        )
    return rows if len({r["code"] for r in rows}) == 3 else None


@transaction.atomic
def ensure_packages() -> None:
    """Create the three rows the first time anyone looks.

    Like ``policy()``, the rows are born from whatever the deployment already
    carried: a ``TOKEN_WALLET["packages"]`` list of exactly three valid entries
    is adopted (and switched on, since someone chose those numbers). Otherwise
    the defaults above are created switched off. After that the table is the
    only source and the environment is ignored, so an admin's edit is never
    undone by the next deploy.
    """
    if TokenPackage.objects.exists():
        return
    rows = _legacy_packages() or [
        {
            "code": code,
            "name_ar": ar,
            "name_en": en,
            "amount": amount,
            "featured": featured,
            "position": index,
            "active": False,
        }
        for index, (code, ar, en, amount, featured) in enumerate(DEFAULT_PACKAGES)
    ]
    for row in rows:
        TokenPackage.objects.get_or_create(code=row["code"], defaults=row)


def packages(*, offered_only: bool = False):
    """The three rows in card order; with ``offered_only``, just the ones on sale."""
    ensure_packages()
    rows = TokenPackage.objects.all()
    return rows.filter(active=True, tokens__gt=0) if offered_only else rows
