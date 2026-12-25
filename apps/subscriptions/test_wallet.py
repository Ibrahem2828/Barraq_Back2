import io
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections, transaction
from django.test import TransactionTestCase, override_settings
from PIL import Image
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from apps.admin_dashboard.models import AdminPermission, AuditLog
from apps.notifications.models import Notification

from . import wallet
from .models import CashPayment, TokenEntry, TokenHold, TokenPackage
from .reconcile import discrepancies

CFG = {
    "enabled": True,
    "payments": True,
    "meter": "input_plus_output_v1",
    "max_job_tokens": 80,
    "instructions": "Synthetic QA only",
    "packages": [{"code": "qa" + str(i), "currency": "TST", "amount": f"{i}.00", "tokens": i * 100} for i in [1, 2, 3]],
}
BASE = "/api/v1/subscriptions/wallet/"
ADMIN = "/api/v1/admin/payments/"


def image(color="red"):
    out = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(out, format="PNG")
    return SimpleUploadedFile("receipt.png", out.getvalue(), content_type="image/png")


def proof(ref):
    return {
        "verified": True,
        "action": "approve",
        "amount": "1.00",
        "currency": "TST",
        "reference": ref,
        "acknowledge": True,
    }


@override_settings(TOKEN_WALLET=CFG)
class WalletTests(TransactionTestCase):
    def setUp(self):
        for code in (wallet.REVIEW, wallet.EXPORT):
            AdminPermission.objects.get_or_create(code=code, defaults={"name": code, "category": "test"})
        users = get_user_model().objects
        self.one, self.two = [users.create_user(f"{i}@example.test") for i in range(2)]
        self.staff = users.create_superuser("staff@example.test", None)
        self.offer = wallet.catalogue()[0]["quote"]

    def client_for(self, actor):
        client = APIClient()
        client.force_authenticate(actor)
        return client

    def send(self, user, ref="ABC123", color="red"):
        return wallet.submit(user, {"reference": ref, "quote": self.offer}, image(color))

    def race(self, funcs):
        barrier = Barrier(len(funcs))

        def task(fn):
            try:
                barrier.wait(timeout=8)
                return fn()
            except wallet.Conflict:
                return None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(funcs)) as pool:
            return list(pool.map(task, funcs))

    def test_welcome_concurrent_and_balance(self):
        self.race([lambda: wallet.welcome(self.one)] * 4)
        self.assertEqual(self.client_for(self.one).post(BASE).status_code, 200)
        self.assertEqual(wallet.balances(self.one)["available"], 45000)
        self.assertEqual(TokenEntry.objects.count(), 1)
        self.assertEqual(Notification.objects.filter(idempotency_key="wallet:welcome").count(), 1)

    def test_claim_welcome_if_available_credits_once_and_is_a_no_op_after(self):
        entry = wallet.claim_welcome_if_available(self.one)
        self.assertEqual(entry.delta, 45000)
        self.assertIsNone(wallet.claim_welcome_if_available(self.one))
        self.assertEqual(TokenEntry.objects.filter(owner=self.one, kind="welcome").count(), 1)

    @override_settings(TOKEN_WALLET={**CFG, "enabled": False})
    def test_claim_welcome_if_available_writes_nothing_while_wallet_off(self):
        self.assertIsNone(wallet.claim_welcome_if_available(self.one))
        self.assertFalse(TokenEntry.objects.exists())

    def test_claim_welcome_if_available_honours_a_zero_welcome_policy(self):
        from .models import TokenPolicy

        TokenPolicy.objects.update_or_create(pk=1, defaults={"welcome_tokens": 0, "max_job_tokens": 80})
        self.assertIsNone(wallet.claim_welcome_if_available(self.one))
        self.assertFalse(TokenEntry.objects.exists())

    def test_an_insufficient_balance_carries_its_domain_code(self):
        with self.assertRaises(wallet.InsufficientTokens) as caught:
            wallet.reserve(SimpleNamespace(user_id=self.one.pk, public_id=uuid4()))
        self.assertEqual(caught.exception.domain_code, "insufficient_tokens")

    def test_concurrent_same_decision_and_lost_response(self):
        pay = self.send(self.one)

        def fn():
            return wallet.decide(self.staff, pay.pk, proof(pay.reference))

        self.race([fn] * 4)
        self.assertEqual(fn().state, "credited")
        self.assertEqual(wallet.balances(self.one)["balance"], 100)
        self.assertEqual(TokenEntry.objects.filter(payment=pay).count(), 1)
        self.assertEqual(AuditLog.objects.filter(action="cash.approve").count(), 1)

    def test_two_accounts_one_transfer(self):
        a, b = self.send(self.one, "ab-c 123"), self.send(self.two, "ABC123", "blue")
        results = self.race(
            [
                lambda: wallet.decide(self.staff, a.pk, proof("ABC123")),
                lambda: wallet.decide(self.staff, b.pk, proof("ABC123")),
            ]
        )
        self.assertEqual(results.count(None), 1)
        self.assertEqual(CashPayment.objects.filter(state="credited").count(), 1)
        self.assertEqual(TokenEntry.objects.count(), 1)

    def test_submission_race_and_mutated_retry(self):
        self.race([lambda: self.send(self.one)] * 3)
        self.assertEqual(CashPayment.objects.count(), 1)
        with self.assertRaises(wallet.Conflict):
            self.send(self.one, color="blue")
        self.assertFalse(TokenEntry.objects.exists())

    def test_duplicate_digest_requires_independent_proof(self):
        pay = self.send(self.one)
        self.send(self.two, "XYZ987")
        self.assertTrue(wallet.duplicates(pay)["same_file"])
        with self.assertRaises(wallet.Conflict):
            wallet.decide(self.staff, pay.pk, dict(proof("ABC123"), acknowledge=False))
        for bad in [{"verified": False}, {"amount": "2.00"}, {"currency": "USD"}, {"reference": "FAKE"}]:
            with self.assertRaises(ValidationError):
                wallet.decide(self.staff, pay.pk, {**proof("ABC123"), **bad})
        self.assertFalse(TokenEntry.objects.exists())

    def test_rejection_final(self):
        pay = self.send(self.one)
        url = ADMIN + str(pay.pk) + "/decision/"
        client = self.client_for(self.staff)
        self.assertEqual(client.post(url, {"action": "reject", "reason": "  "}, format="json").status_code, 400)
        for _ in range(2):
            self.assertEqual(
                client.post(url, {"action": "reject", "reason": "Unmatched"}, format="json").status_code, 200
            )
        self.assertEqual(client.post(url, proof("ABC123"), format="json").status_code, 409)
        self.assertEqual(CashPayment.objects.get().state, "rejected")
        self.assertEqual(TokenEntry.objects.count(), 0)

    def test_api_security_preview_queue_and_export(self):
        client = self.client_for(self.one)
        self.assertEqual(
            client.post(
                BASE + "receipts/",
                {"receipt": SimpleUploadedFile("test.png", b"bad"), "quote": self.offer, "reference": "ABC123"},
                format="multipart",
            ).status_code,
            400,
        )
        self.assertEqual(
            client.post(
                BASE + "receipts/",
                {"receipt": image(), "quote": self.offer, "reference": "ABC123", "tokens": 9999},
                format="multipart",
            ).status_code,
            200,
        )
        pk = str(CashPayment.objects.get().pk)
        detail = ADMIN + pk + "/"
        self.assertEqual(APIClient().get(BASE).status_code, 401)
        self.assertEqual(client.post(detail + "decision/", proof("ABC123"), format="json").status_code, 403)
        self.assertNotIn(pk, self.client_for(self.two).get(BASE).content.decode())
        admin = self.client_for(self.staff)
        for path in [ADMIN, detail + "receipt/", ADMIN + "export/"]:
            self.assertEqual(client.get(path).status_code, 403)
            response = admin.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(admin.post(detail + "decision/", proof("ABC123"), format="json").status_code, 200)
        self.assertEqual(wallet.balances(self.one)["balance"], 100)
        self.assertIn("tokenentry__delta", admin.get(ADMIN + "export/").content.decode())
        self.assertNotIn("preview", client.get(BASE).content.decode())

    def test_sham_cash_destination_is_exposed_for_syp_packages_only(self):
        client = self.client_for(self.one)
        account = "a" * 32
        cfg = {**CFG, "sham_cash_account": account}
        with override_settings(TOKEN_WALLET=cfg):
            # The seeded TST packages cannot be paid through the Sham Cash QR.
            self.assertEqual(wallet.catalogue(), [])
            TokenPackage.objects.update(currency="SYP")
            response = client.get(BASE)
            self.assertEqual(response.status_code, 200)
            data = response.data
            self.assertEqual(data["sham_cash_account"], account)
            self.assertEqual(data["payment"]["link"], "")
            self.assertIn(account, data["payment"]["instructions"])
            offer = data["packages"][0]
            # A quote binds only the package terms it was bought on, not the
            # display account, so changing the account never invalidates cards.
            with override_settings(TOKEN_WALLET=CFG):
                self.assertEqual(wallet.catalogue()[0]["quote"], offer["quote"])
            submitted = client.post(
                BASE + "receipts/",
                {"receipt": image(), "quote": offer["quote"], "reference": "ABC123"},
                format="multipart",
            )
            self.assertEqual(submitted.status_code, 200)
            self.assertEqual(submitted.data["status"], "pending")
            self.assertEqual(wallet.balances(self.one)["balance"], 0)

    def test_malformed_sham_cash_account_is_ignored(self):
        with override_settings(TOKEN_WALLET={**CFG, "sham_cash_account": "test-account"}):
            self.assertEqual(wallet.sham_cash_account(), "")
            self.assertEqual(len(wallet.catalogue()), 3)
            self.assertEqual(self.client_for(self.one).get(BASE).data["sham_cash_account"], "")

    def test_no_audit_no_credit(self):
        pay = self.send(self.one)
        with (
            patch.object(wallet, "log_admin_action", side_effect=RuntimeError("interrupted")),
            self.assertRaises(RuntimeError),
        ):
            wallet.decide(self.staff, pay.pk, proof("ABC123"))
        self.assertEqual(CashPayment.objects.get().state, "pending")
        self.assertFalse(TokenEntry.objects.exists())

    def test_reconciliation_and_consume_once(self):
        job = SimpleNamespace(user_id=self.one.pk, public_id=uuid4())
        pay = self.send(self.one)
        wallet.decide(self.staff, pay.pk, proof("ABC123"))
        with transaction.atomic():
            wallet.reserve(job)
        self.assertEqual(wallet.balances(self.one)["available"], 20)
        with self.assertRaises(ValidationError), transaction.atomic():
            wallet.reserve(SimpleNamespace(user_id=self.one.pk, public_id=uuid4()))
        with self.assertRaises(ValidationError), transaction.atomic():
            wallet.settle(job, {"input_tokens": 81, "output_tokens": 0})
        with transaction.atomic():
            for _ in range(2):
                wallet.settle(job, {"input_tokens": 11, "output_tokens": 9})
        job.public_id = uuid4()
        with transaction.atomic():
            wallet.reserve(job)
            wallet.settle(job)
        wallet.welcome(self.one)
        self.assertEqual(sorted(TokenEntry.objects.values_list("delta", flat=True)), [-20, 100, 45000])
        self.assertEqual(wallet.balances(self.one), {"balance": 45080, "reserved": 0, "available": 45080})
        self.assertEqual(TokenHold.objects.filter(state="released").count(), 1)

    def test_a_cache_hit_reports_zero_tokens_and_must_not_fail_the_job(self):
        """A result the AI service served from its own cache costs nothing, so
        it meters zero. `0 < sum(values)` rejected that as unconfirmed, the
        ValidationError escaped `complete_job`, and every cached result failed
        the learner's job with `result_validation_failed` (production,
        2026-12-23: three identical summaries rejected after the first was
        accepted). Nothing was spent, so the hold is simply released."""

        job = SimpleNamespace(user_id=self.one.pk, public_id=uuid4())
        pay = self.send(self.one)
        wallet.decide(self.staff, pay.pk, proof("ABC123"))
        with transaction.atomic():
            wallet.reserve(job)
        with transaction.atomic():
            wallet.settle(job, {"input_tokens": 0, "output_tokens": 0})
        self.assertEqual(TokenHold.objects.get(pk=job.public_id).state, "released")
        self.assertFalse(TokenEntry.objects.filter(kind="usage").exists())
        self.assertEqual(wallet.balances(self.one)["reserved"], 0)

    def test_global_permission_bound_to_grant_and_no_self_review(self):
        from apps.admin_dashboard.models import AdminRole, AdminUserRole
        from apps.organizations.models import AdminRoleScope

        pay = self.send(self.one)
        role = AdminRole.objects.create(code="reviewer_qa", name="Reviewer QA")
        role.permissions.add(AdminPermission.objects.get(code=wallet.REVIEW))
        assignment = AdminUserRole.objects.create(user=self.two, role=role)
        client = self.client_for(self.two)
        url = ADMIN + str(pay.pk) + "/decision/"
        self.assertEqual(client.post(url, proof(pay.reference), format="json").status_code, 403)
        AdminRoleScope.objects.create(admin_user_role=assignment, scope_type="global")
        self.assertEqual(client.get(ADMIN).status_code, 200)
        self.assertEqual(client.get(ADMIN + "export/").status_code, 403)
        own = self.send(self.two, "REF444", "blue")
        self.assertEqual(
            client.post(ADMIN + str(own.pk) + "/decision/", proof(own.reference), format="json").status_code, 403
        )
        self.assertEqual(client.post(url, proof(pay.reference), format="json").status_code, 200)
        assignment.is_active = False
        assignment.save()
        self.assertEqual(client.get(ADMIN).status_code, 403)

    def test_approval_and_rejection_cannot_both_win(self):
        pay = self.send(self.one)
        result = self.race(
            [
                lambda: wallet.decide(self.staff, pay.pk, proof(pay.reference)),
                lambda: wallet.decide(self.staff, pay.pk, {"action": "reject", "reason": "not matched"}),
            ]
        )
        self.assertEqual(result.count(None), 1)
        pay.refresh_from_db()
        self.assertIn(pay.state, ["rejected", "credited"])
        self.assertEqual(wallet.balances(self.one)["balance"], 100 if pay.state == "credited" else 0)

    def test_concurrent_holds_do_not_overspend(self):
        from rest_framework.exceptions import ValidationError

        pay = self.send(self.one)
        wallet.decide(self.staff, pay.pk, proof(pay.reference))

        def reserve():
            try:
                wallet.reserve(SimpleNamespace(user_id=self.one.pk, public_id=uuid4()))
                return True
            except ValidationError:
                return False

        self.assertEqual(self.race([reserve] * 3).count(True), 1)
        self.assertEqual(wallet.balances(self.one)["available"], 20)

    def test_real_materializer_metering_and_failure_refund(self):
        from apps.ai_integration.models import AIJob
        from apps.ai_integration.services import complete_job, complete_or_fail_validation
        from apps.projects.models import Project
        from apps.subjects.models import EducationStage, Subject
        from apps.summaries.models import Summary

        wallet.welcome(self.one)
        stage = EducationStage.objects.create(name="QA", order=1)
        subject = Subject.objects.create(name="QA", education_stage=stage, grade_level="12")
        project = Project.objects.create(owner=self.one, title="QA")

        def new_job():
            job = AIJob.objects.create(
                user=self.one,
                project=project,
                subject=subject,
                character="kholasa",
                task_type=AIJob.TaskType.KHOLASA_GENERATE_SUMMARY,
                status="queued",
                idempotency_key=str(uuid4()),
            )
            wallet.reserve(job)
            return job

        job = new_job()
        result = {"executive_summary": "ملخص كاف للمادة", "key_points": ["نقطة"]}
        for _ in range(2):
            complete_job(job, result, {"usage": {"input_tokens": 7, "output_tokens": 6}})
        self.assertEqual(Summary.objects.filter(ai_job=job).count(), 1)
        self.assertEqual(TokenEntry.objects.get(hold_id=job.public_id).delta, -13)
        for payload, meta in [({}, {}), (result, {}), (result, {"usage": {"input_tokens": 81, "output_tokens": 3}})]:
            rejected = new_job()
            complete_or_fail_validation(rejected, payload, metadata=meta)
            self.assertFalse(Summary.objects.filter(ai_job=rejected).exists())
            self.assertEqual(TokenHold.objects.get(pk=rejected.public_id).state, "released")
        self.assertEqual(wallet.balances(self.one)["available"], 44987)
        self.assertEqual(discrepancies(), {})

    def test_reconciler_detects_corrupt_fixture_without_repair(self):
        pay = self.send(self.one)
        wallet.decide(self.staff, pay.pk, proof(pay.reference))
        self.assertEqual(discrepancies(), {})
        TokenEntry.objects.filter(payment=pay).update(delta=101)
        self.assertEqual(discrepancies(), {"credit_mismatch": 1})
        self.assertEqual(TokenEntry.objects.get(payment=pay).delta, 101)

    def test_cross_channel_reference_replay_and_race(self):
        from .activation import activate_paid_subscription
        from .exceptions import SubscriptionError
        from .models import SettlementClaim, SubscriptionActivation, SubscriptionPlan

        plan = SubscriptionPlan.objects.create(code="test-paid", name="Test", billing_interval="monthly", price=1)

        def activate(ref):
            try:
                return activate_paid_subscription(
                    self.two, plan, payment_method="mobile_wallet", payment_reference=ref, actor=self.staff
                )
            except SubscriptionError as exc:
                self.assertEqual(exc.status_code, 409)
                return None

        first = self.send(self.one, "ABC123")
        wallet.decide(self.staff, first.pk, proof("ABC123"))
        self.assertIsNone(activate("aBc/123"))
        self.assertIsNotNone(activate("LEG-002"))
        second = self.send(self.one, "LEG002")
        self.assertTrue(wallet.duplicates(second)["same_reference"])
        with self.assertRaises(wallet.Conflict):
            wallet.decide(self.staff, second.pk, proof("LEG002"))
        third = self.send(self.one, "WAL321")
        results = self.race([lambda: activate("wal 321"), lambda: wallet.decide(self.staff, third.pk, proof("WAL321"))])
        self.assertEqual(results.count(None), 1)
        self.assertEqual(
            SubscriptionActivation.objects.count() + CashPayment.objects.filter(state="credited").count(), 3
        )
        self.assertEqual(SettlementClaim.objects.count(), 3)

    def test_review_queue_duplicate_flags_match_single_form_in_constant_queries(self):
        from .activation import activate_paid_subscription
        from .models import SubscriptionPlan

        plan = SubscriptionPlan.objects.create(code="queue-paid", name="Queue", billing_interval="monthly", price=1)
        activate_paid_subscription(
            self.two, plan, payment_method="mobile_wallet", payment_reference="LEG-777", actor=self.staff
        )
        batch = [
            self.send(self.one, "AAA111", "red"),
            self.send(self.two, "AAA111", "blue"),  # same transfer reference, different file
            self.send(self.one, "BBB222", "red"),  # same file as the first
            self.send(self.two, "CCC333", "green"),  # nothing in common
            self.send(self.one, "LEG777", "yellow"),  # reference already used by a subscription activation
        ]
        flags = wallet.duplicates_many(batch)
        for pay in batch:
            self.assertEqual(flags[pay.pk], wallet.duplicates(pay), pay.reference)
        self.assertEqual(
            [flags[pay.pk] for pay in batch],
            [
                {"same_file": True, "same_reference": True},
                {"same_file": False, "same_reference": True},
                {"same_file": True, "same_reference": False},
                {"same_file": False, "same_reference": False},
                {"same_file": False, "same_reference": True},
            ],
        )
        # The queue used to cost three queries per row. It is three per page.
        with self.assertNumQueries(3):
            wallet.duplicates_many(batch)
        with self.assertNumQueries(3):
            wallet.duplicates_many(batch[:1])
        self.assertEqual(wallet.duplicates_many([]), {})
        # The endpoint reports exactly what the single-payment form reports.
        items = self.client_for(self.staff).get(ADMIN).json()["data"]["items"]
        self.assertEqual(len(items), len(batch))
        by_id = {str(pay.pk): pay for pay in batch}
        for item in items:
            expected = wallet.duplicates(by_id[item["id"]])
            self.assertEqual((item["same_file"], item["same_reference"]), (expected["same_file"], expected["same_reference"]))

    def test_reject_card_like_references(self):
        from .exceptions import SubscriptionError

        with self.assertRaises(SubscriptionError):
            self.send(self.one, "4111111111111111")

    def test_signed_access_token_expiry_and_grant_revocation(self):
        from datetime import timedelta

        from rest_framework_simplejwt.tokens import AccessToken

        from apps.admin_dashboard.models import AdminRole, AdminUserRole
        from apps.organizations.models import AdminRoleScope

        pay = self.send(self.one)
        role = AdminRole.objects.create(code="reviewer_jwt_qa", name="JWT Review QA")
        role.permissions.add(AdminPermission.objects.get(code=wallet.REVIEW))
        assignment = AdminUserRole.objects.create(user=self.two, role=role)
        AdminRoleScope.objects.create(admin_user_role=assignment, scope_type="global")
        client = APIClient()
        detail = ADMIN + str(pay.pk) + "/"
        expired = AccessToken.for_user(self.two)
        expired.set_exp(lifetime=timedelta(minutes=-5))
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {expired}")
        self.assertEqual(client.get(ADMIN).status_code, 401)
        token = AccessToken.for_user(self.two)
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(client.get(detail + "receipt/").status_code, 200)
        assignment.is_active = False
        assignment.save()
        self.assertEqual(client.get(detail + "receipt/").status_code, 403)
        self.assertEqual(client.post(detail + "decision/", proof(pay.reference), format="json").status_code, 403)
        pay.refresh_from_db()
        self.assertEqual(pay.state, "pending")
        self.assertFalse(TokenEntry.objects.exists())

    def test_config_disabled_and_wrong_quote(self):
        with override_settings(TOKEN_WALLET={}):
            self.assertEqual(self.client_for(self.one).post(BASE).status_code, 403)
        # Payments switched off: the cards are rows now, so a closed wallet is
        # what an incomplete setup looks like.
        with override_settings(TOKEN_WALLET={**CFG, "payments": False}):
            self.assertEqual(wallet.catalogue(), [])
        with self.assertRaises(ValidationError):
            wallet.submit(self.one, {"reference": "ABC123", "quote": "untrusted"}, image())
