"""The token numbers an admin sets, and the credit a plan grants each period.

Before this, the welcome grant was a constant pinned by a database check
constraint and the per-job ceiling was an environment variable, so neither
could move without a deploy; and a subscription granted no tokens at all --
plans counted requests, the wallet counted tokens, and the two never met.
"""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db.utils import IntegrityError
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from apps.admin_dashboard.models import AdminPermission, AuditLog

from . import token_policy, wallet
from .constants import TOKENS_PER_AI_REQUEST_SEED
from .models import SubscriptionPlan, TokenEntry, TokenPolicy
from .services import change_user_plan, ensure_default_plans, get_or_create_user_subscription

CFG = {
    "enabled": True,
    "payments": True,
    "meter": "input_plus_output_v1",
    "max_job_tokens": 80,
    "instructions": "Synthetic QA only",
    "packages": [{"code": f"qa{i}", "currency": "TST", "amount": f"{i}.00", "tokens": i * 100} for i in (1, 2, 3)],
}
POLICY_URL = "/api/v1/admin/token-policy/"


def student(email):
    user = get_user_model().objects.create_user(email)
    user.is_verified = True
    user.save(update_fields=["is_verified"])
    return user


@override_settings(TOKEN_WALLET=CFG)
class PolicyRowTests(TestCase):
    def test_the_ceiling_is_seeded_from_the_environment_that_used_to_hold_it(self):
        self.assertEqual(token_policy.max_job_tokens(), 80)

    def test_after_seeding_the_row_wins_and_the_environment_is_ignored(self):
        token_policy.policy()
        TokenPolicy.objects.filter(pk=1).update(max_job_tokens=5000)
        # A deploy that still carries the old TOKEN_WALLET value must not quietly
        # undo what an admin set.
        self.assertEqual(token_policy.max_job_tokens(), 5000)

    def test_there_can_only_ever_be_one_policy_row(self):
        token_policy.policy()
        with self.assertRaises(IntegrityError):
            TokenPolicy.objects.create(pk=2)

    def test_the_welcome_default_is_what_the_old_constant_was(self):
        self.assertEqual(token_policy.welcome_tokens(), 45000)


@override_settings(TOKEN_WALLET=CFG)
class WelcomeGrantFollowsThePolicyTests(TestCase):
    def setUp(self):
        self.user = student("welcome@example.test")

    def test_the_claim_credits_the_amount_an_admin_set(self):
        TokenPolicy.objects.update_or_create(pk=1, defaults={"welcome_tokens": 7000, "max_job_tokens": 80})
        entry = wallet.welcome(self.user)
        self.assertEqual(entry.delta, 7000)

    def test_raising_the_grant_does_not_top_up_a_student_who_already_claimed(self):
        TokenPolicy.objects.update_or_create(pk=1, defaults={"welcome_tokens": 7000, "max_job_tokens": 80})
        wallet.welcome(self.user)
        TokenPolicy.objects.filter(pk=1).update(welcome_tokens=90000)
        wallet.welcome(self.user)
        self.assertEqual(wallet.balances(self.user)["balance"], 7000)
        self.assertEqual(TokenEntry.objects.filter(owner=self.user, kind="welcome").count(), 1)

    def test_a_grant_set_to_nothing_is_refused_rather_than_written_as_zero(self):
        TokenPolicy.objects.update_or_create(pk=1, defaults={"welcome_tokens": 0, "max_job_tokens": 80})
        with self.assertRaises(ValidationError):
            wallet.welcome(self.user)
        self.assertFalse(TokenEntry.objects.filter(owner=self.user).exists())


@override_settings(TOKEN_WALLET=CFG)
class PlanCreditTests(TestCase):
    def setUp(self):
        self.user = student("plan@example.test")
        self.plan = SubscriptionPlan.objects.create(
            code="qa-paid", name="QA Paid", price=1, tokens_per_period=12000
        )

    def test_moving_onto_a_plan_credits_its_tokens(self):
        change_user_plan(self.user, self.plan)
        self.assertEqual(wallet.balances(self.user)["balance"], 12000)

    def test_switching_plans_within_a_month_cannot_be_farmed_for_tokens(self):
        # change_user_plan resets current_period_start to now, so a key tied to
        # that date would pay out again on each new day. Upgrade, downgrade,
        # upgrade must still be one grant for the month.
        other = SubscriptionPlan.objects.create(code="qa-other", name="QA Other", tokens_per_period=50000)
        change_user_plan(self.user, self.plan)
        change_user_plan(self.user, other)
        change_user_plan(self.user, self.plan)
        self.assertEqual(wallet.balances(self.user)["balance"], 12000)
        self.assertEqual(TokenEntry.objects.filter(owner=self.user, kind="plan").count(), 1)

    def test_the_next_month_is_credited_again(self):
        subscription = get_or_create_user_subscription(self.user)
        subscription.plan = self.plan
        subscription.current_period_start = timezone.now() - timedelta(days=62)
        subscription.save(update_fields=["plan", "current_period_start"])
        token_policy.grant_plan_tokens(subscription)
        subscription.current_period_start = timezone.now()
        subscription.save(update_fields=["current_period_start"])
        token_policy.grant_plan_tokens(subscription)
        self.assertEqual(wallet.balances(self.user)["balance"], 24000)

    def test_a_plan_that_grants_nothing_writes_nothing(self):
        free = SubscriptionPlan.objects.create(code="qa-free", name="QA Free", tokens_per_period=0)
        change_user_plan(self.user, free)
        self.assertFalse(TokenEntry.objects.filter(owner=self.user).exists())

    @override_settings(TOKEN_WALLET={**CFG, "enabled": False})
    def test_nothing_is_granted_while_the_wallet_is_switched_off(self):
        # A balance nobody can spend is worse than no balance: reserve() and
        # settle() are inert when the wallet is off.
        change_user_plan(self.user, self.plan)
        self.assertFalse(TokenEntry.objects.filter(owner=self.user).exists())


@override_settings(TOKEN_WALLET=CFG)
class LedgerStillRefusesNonsenseTests(TestCase):
    def setUp(self):
        self.user = student("ledger@example.test")

    def test_a_plan_entry_without_its_period_key_is_rejected(self):
        with self.assertRaises(IntegrityError):
            TokenEntry.objects.create(owner=self.user, kind="plan", delta=100, grant_key="")

    def test_a_grant_of_zero_or_less_is_rejected(self):
        with self.assertRaises(IntegrityError):
            TokenEntry.objects.create(owner=self.user, kind="welcome", delta=0)

    def test_the_same_period_cannot_be_credited_twice(self):
        TokenEntry.objects.create(owner=self.user, kind="plan", delta=100, grant_key="7:2026-12-01")
        with self.assertRaises(IntegrityError):
            TokenEntry.objects.create(owner=self.user, kind="plan", delta=100, grant_key="7:2026-12-01")


@override_settings(TOKEN_WALLET=CFG)
class SeededPlansTests(TestCase):
    def test_a_seeded_plan_prices_its_own_request_cap_in_tokens(self):
        plans = ensure_default_plans()
        free = plans["free"]
        self.assertEqual(
            free.tokens_per_period,
            free.limits["max_ai_requests_per_month"] * TOKENS_PER_AI_REQUEST_SEED,
        )

    def test_re_running_bootstrap_does_not_undo_what_an_admin_set(self):
        ensure_default_plans()
        SubscriptionPlan.objects.filter(code="free").update(tokens_per_period=1)
        ensure_default_plans()
        self.assertEqual(SubscriptionPlan.objects.get(code="free").tokens_per_period, 1)


@override_settings(TOKEN_WALLET=CFG)
class AdminTokenPolicyEndpointTests(TestCase):
    def setUp(self):
        AdminPermission.objects.get_or_create(
            code=wallet.CONFIGURE, defaults={"name": wallet.CONFIGURE, "category": "Payments"}
        )
        self.staff = get_user_model().objects.create_superuser("policy-admin@example.test", None)
        self.staff.is_verified = True
        self.staff.save(update_fields=["is_verified"])
        self.client = APIClient()
        self.client.force_authenticate(self.staff)

    def test_an_authorized_admin_reads_and_changes_the_numbers(self):
        self.assertEqual(self.client.get(POLICY_URL).data["max_job_tokens"], 80)
        response = self.client.patch(POLICY_URL, {"welcome_tokens": 1234, "max_job_tokens": 9999}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(token_policy.welcome_tokens(), 1234)
        self.assertEqual(token_policy.max_job_tokens(), 9999)

    def test_the_change_is_recorded_with_what_it_was_before(self):
        self.client.patch(POLICY_URL, {"welcome_tokens": 1234}, format="json")
        entry = AuditLog.objects.filter(action="token_policy.update").get()
        self.assertEqual(entry.metadata["before"]["welcome_tokens"], 45000)
        self.assertEqual(entry.metadata["after"]["welcome_tokens"], 1234)
        self.assertEqual(entry.actor_id, self.staff.pk)

    def test_a_ceiling_the_database_would_refuse_comes_back_as_a_400(self):
        for value in (0, 10**9):
            with self.subTest(value=value):
                response = self.client.patch(POLICY_URL, {"max_job_tokens": value}, format="json")
                self.assertEqual(response.status_code, 400)
        self.assertEqual(token_policy.max_job_tokens(), 80)

    def test_an_admin_without_the_permission_is_refused(self):
        other = student("plain-admin@example.test")
        other.is_staff = True
        other.save(update_fields=["is_staff"])
        client = APIClient()
        client.force_authenticate(other)
        self.assertIn(client.get(POLICY_URL).status_code, (401, 403))
        self.assertIn(
            client.patch(POLICY_URL, {"welcome_tokens": 1}, format="json").status_code, (401, 403)
        )
        self.assertEqual(token_policy.welcome_tokens(), 45000)

    def test_the_numbers_can_be_set_before_the_wallet_is_switched_on(self):
        with override_settings(TOKEN_WALLET={**CFG, "enabled": False}):
            response = self.client.patch(POLICY_URL, {"welcome_tokens": 500}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(token_policy.welcome_tokens(), 500)
