from datetime import datetime, time, timedelta
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import AccessToken

from apps.ai_integration.models import AIFeedback, AIJob
from apps.organizations.models import AdminRoleScope
from apps.students.models import StudentProfile
from apps.subscriptions import wallet
from apps.subscriptions.models import TokenEntry, TokenPolicy
from apps.subscriptions.test_wallet import CFG, image, proof
from apps.summaries.models import Summary
from apps.support.models import SupportTicket

from .models import AdminPermission, AdminRole, AdminUserRole, AuditLog
from .services import seed_default_rbac

URL = "/api/v1/admin/insights/"
DIRECTORY = URL + "students/"
User = get_user_model()


@override_settings(TOKEN_WALLET=CFG, TIME_ZONE="Asia/Damascus")
class InsightsTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        seed_default_rbac()
        cls.admin = User.objects.create_superuser("reviewer@example.test", None)
        cls.user = User.objects.create_user("test@example.test", full_name="نور")
        cls.other = User.objects.create_user("other@example.test", is_verified=False)

    def setUp(self):
        self.login(self.admin)
        self.detail = DIRECTORY + str(self.user.pk) + "/profile/"

    def login(self, actor):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(actor)}")

    def get(self, url=URL, **options):
        response = self.client.get(url, options)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        return response.json()["data"]

    def job(self, **kwargs):
        if kwargs.get("status") == "completed":
            kwargs.update(result_type="summary", result_id=str(uuid4()))
        return AIJob.objects.create(
            user=self.user,
            character="kholasa",
            task_type="kholasa_generate_summary",
            idempotency_key=str(uuid4()),
            **kwargs,
        )

    def test_denies_anonymous_student_unscoped_and_revoked(self):
        self.client.credentials()
        self.assertEqual(self.client.get(URL).status_code, 401)
        self.login(self.user)
        self.assertEqual(self.client.get(URL).status_code, 403)
        role = AdminRole.objects.create(code="custom_insights", name="Reports")
        role.permissions.add(
            *AdminPermission.objects.filter(code__in=["analytics.view", "students.view", "users.view"])
        )
        assignment = AdminUserRole.objects.create(role=role, user=self.user)
        self.assertEqual(self.client.get(URL).status_code, 403)
        AdminRoleScope.objects.create(admin_user_role=assignment, scope_type="global")
        self.assertIsNone(self.get()["cash"])
        self.assertIsNone(self.get()["ratings"])
        self.assertEqual(self.client.get(DIRECTORY, {"segment": "low"}).status_code, 403)
        profile = self.get(self.detail)
        self.assertIsNone(profile["cash"])
        self.assertIsNone(profile["support"])
        assignment.is_active = False
        assignment.save()
        self.assertEqual(self.client.get(self.detail).status_code, 403)

    def test_aggregate_grant_cannot_read_people_or_export(self):
        role = AdminRole.objects.create(code="only_metrics", name="Metrics")
        role.permissions.add(AdminPermission.objects.get(code="analytics.view"))
        assignment = AdminUserRole.objects.create(role=role, user=self.user)
        AdminRoleScope.objects.create(admin_user_role=assignment, scope_type="global")
        self.login(self.user)
        self.get()
        for url in (DIRECTORY, self.detail, "/api/v1/admin/payments/export/"):
            self.assertEqual(self.client.get(url).status_code, 403)

    def test_empty_coverage_and_no_default_scores(self):
        data = self.get()
        self.assertEqual(data["counts"]["registered_now"], 2)
        self.assertEqual(data["counts"]["verified_now"], 1)
        self.assertEqual(data["counts"]["active"], 0)
        self.assertIsNone(data["ratings"]["mean"])
        self.assertEqual(data["free_to_paid"], 0)
        for name in ("satisfaction", "revenue"):
            self.assertIsNone(data[name])
        for name in ("tokens", "mean_seconds", "actual_cost_usd", "estimated_usd"):
            self.assertIsNone(data["operations"][name])
        self.assertEqual(data["cash"]["low_now"], 0)
        self.assertEqual(data["cash"]["collections"], [])

    def test_local_midnight_retention_and_exclusive_end(self):
        day = timezone.localdate() - timedelta(days=2)
        midnight = timezone.make_aware(datetime.combine(day, time()))
        for dt in (midnight - timedelta(seconds=1), midnight, midnight + timedelta(days=1)):
            AIJob.objects.filter(pk=self.job(status="failed", error_code="network_timeout").pk).update(created_at=dt)
        User.objects.filter(pk=self.user.pk).update(created_at=midnight - timedelta(days=5))
        data = self.get(start=day, end=day)
        for key in ("daily", "weekly", "active", "previous", "retained"):
            self.assertEqual(data["counts"][key], 1)
        self.assertEqual(data["jobs"], {"events": 1, "users": 1})
        self.assertEqual(data["operations"]["failures"], [{"day": str(day), "n": 1}])
        self.assertEqual(data["operations"]["errors"], {"timeout": 1})

    def test_signup_funnel_adoption_duration_and_metering(self):
        now = timezone.now()
        StudentProfile.objects.update_or_create(user=self.user, defaults={"is_setup_completed": True})
        job = self.job(
            status="completed",
            input_tokens=70,
            output_tokens=11,
            submitted_at=now - timedelta(seconds=9),
            completed_at=now,
            cost_usd="0.001234",
            provider_account="sensitive-account",
            model_name="model-1",
        )
        self.job(status="completed")
        AIFeedback.objects.create(user=self.user, job=job, rating=4, comment="private")
        for _ in range(2):
            Summary.objects.create(user=self.user, title="private")
        data = self.get()
        self.assertEqual(data["funnel"], {"signups": 2, "verified": 1, "setup": 1, "activated": 1})
        self.assertEqual(data["summaries"], {"events": 2, "users": 1})
        self.assertEqual(data["ratings"]["mean"], 4)
        ops = data["operations"]
        self.assertEqual((ops["tokens"], ops["metered"], ops["mean_seconds"]), (81, 1, 9))
        self.assertEqual(ops["estimated_usd"], "0.001234")
        self.assertNotIn("sensitive-account", str(data))
        self.assertNotIn("private", str(data))

    def test_student_timeline_is_private_paged_and_audited(self):
        StudentProfile.objects.update_or_create(
            user=self.user, defaults={"grade_level": "الثاني", "study_goal": "secret"}
        )
        SupportTicket.objects.create(user=self.user, subject="secret")
        for _ in range(20):
            self.job(input_payload={"prompt": "secret"}, result_payload={"notes": "secret"})
        Summary.objects.create(user=self.other, title="secret")
        one = self.get(self.detail)
        two = self.get(self.detail, page=2)
        self.assertTrue(one["more"])
        self.assertEqual(len(one["timeline"]), 20)
        self.assertFalse(two["more"])
        self.assertEqual(two["timeline"][0]["category"], "support")
        self.assertEqual(one["features"]["summaries"], 0)
        self.assertEqual(one["academic"]["grade"], "الثاني")
        self.assertNotIn("secret", str(one) + str(two))
        self.assertNotIn("@example.test", str(one))
        self.assertEqual(AuditLog.objects.filter(action="insights.student").count(), 2)
        self.assertEqual(self.client.get(DIRECTORY + str(self.admin.pk) + "/profile/").status_code, 404)

    def test_server_filters_and_paging(self):
        self.job()
        for i in range(21):
            User.objects.create_user(f"test{i}@example.test")
        self.assertEqual(len(self.get(DIRECTORY, segment="inactive")["items"]), 20)
        self.assertEqual(len(self.get(DIRECTORY, segment="inactive", page=2)["items"]), 2)
        self.assertEqual(self.get(DIRECTORY, segment="active")["items"][0]["id"], self.user.pk)
        self.assertEqual(len(self.get(DIRECTORY, student=self.other.pk)["items"]), 1)
        for query in (
            "page=0",
            "start=2024-01-01",
            "end=x&start=y",
            "start=2099-01-01&end=2099-01-01",
            "segment=unknown",
            "page=1&page=2",
            "start=2024-01-01&end=2024-04-04",
            "student=-3",
        ):
            self.assertEqual(self.client.get(DIRECTORY + "?" + query).status_code, 400, query)

    def test_collections_match_export_and_ledger_without_exposing_receipt(self):
        quote = wallet.catalogue()[0]["quote"]
        pay = wallet.submit(self.user, {"quote": quote, "reference": "ABC123"}, image())
        self.assertEqual(self.get()["cash"]["pending_now"], 1)
        for _ in range(2):
            wallet.decide(self.admin, pay.pk, proof("ABC123"))
        data = self.get()
        self.assertEqual(
            data["cash"]["collections"], [{"currency": "TST", "payments": 1, "amount": "1.00", "matched": 1}]
        )
        self.assertEqual(data["cash"]["paying_signups"], 1)
        detail = self.get(self.detail)
        self.assertEqual(detail["cash"]["available"], 100)
        self.assertNotIn("ABC123", str(detail) + str(data))
        export = self.get("/api/v1/admin/payments/export/")["items"]
        self.assertEqual(len(export), 1)
        self.assertEqual(export[0]["amount"], "1.00")
        self.assertEqual(export[0]["tokenentry__delta"], 100)
        self.assertNotIn("preview", export[0])
        TokenEntry.objects.filter(payment=pay).update(delta=99)
        self.assertIsNone(self.get()["cash"]["collections"][0]["amount"])

    def test_low_excludes_unopened_wallet_and_accounts_for_holds(self):
        wallet.welcome(self.user)
        # The per-job ceiling is the TokenPolicy row now, not TOKEN_WALLET:
        # overriding the setting here would no longer move it, which is the
        # point -- a deploy must not undo what an admin set.
        TokenPolicy.objects.filter(pk=TokenPolicy.SINGLETON).update(max_job_tokens=30000)
        self.assertEqual(self.get()["cash"]["low_now"], 0)
        wallet.reserve(self.job())
        self.assertEqual(self.get()["cash"]["low_now"], 1)
        self.assertEqual(self.get(DIRECTORY, segment="low")["items"][0]["id"], self.user.pk)
        self.assertEqual(self.get(self.detail)["cash"]["available"], 15000)
        with override_settings(TOKEN_WALLET={}):
            self.assertIsNone(self.get()["cash"])

    def test_paid_activation_distinct_from_topups_and_replays(self):
        from apps.subscriptions.activation import activate_paid_subscription
        from apps.subscriptions.models import SubscriptionPlan

        plan = SubscriptionPlan.objects.create(code="paid-qa", name="Fixture", price=1, billing_interval="monthly")
        for ref in ("QA-1234", "QA-1234", "QA-2345"):
            activate_paid_subscription(
                self.user, plan, payment_method="mobile_wallet", payment_reference=ref, actor=self.admin
            )
        report = self.get()
        self.assertEqual(report["free_to_paid"], 1)
        self.assertEqual(report["cash"]["paying_signups"], 0)
        self.assertIsNone(report["revenue"])

    def test_permission_and_strict_audit_for_existing_entitlement_update(self):
        from apps.subscriptions.services import get_or_create_user_subscription

        subscription = get_or_create_user_subscription(self.user)
        url = f"/api/v1/admin/user-subscriptions/{subscription.pk}/"
        before = subscription.auto_renew
        body = {"auto_renew": not before}
        self.login(self.other)
        self.assertEqual(self.client.patch(url, body, format="json").status_code, 403)
        self.login(self.admin)
        with patch("apps.subscriptions.views.log_admin_action", side_effect=RuntimeError("audit")):
            self.assertEqual(self.client.patch(url, body, format="json").status_code, 500)
        subscription.refresh_from_db()
        self.assertEqual(subscription.auto_renew, before)
        self.assertEqual(self.client.patch(url, body, format="json").status_code, 200)
        audit = AuditLog.objects.get(action="subscription.updated")
        self.assertEqual(audit.metadata["before"]["auto_renew"], before)
        self.assertEqual(audit.metadata["after"]["auto_renew"], not before)
        self.assertFalse(TokenEntry.objects.exists())

    def test_strict_audit_failure_cannot_return_student(self):
        with patch("apps.admin_dashboard.insights.log_admin_action", side_effect=RuntimeError("audit")):
            response = self.client.get(self.detail)
            self.assertEqual(response.status_code, 500)
            self.assertNotIn("timeline", response.content.decode())
