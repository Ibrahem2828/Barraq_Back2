"""Registration -> OTP email -> verification -> profile -> welcome credit -> login.

Runs the real Celery task eagerly and reads the code from the delivered message
(Django's in-memory outbox stands in for the inbox). This is an isolated
journey test, not live delivery evidence.
"""

import re
from datetime import timedelta
from unittest.mock import patch

from django.core import mail
from django.core.cache import cache
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.subjects.models import EducationStage
from apps.subscriptions.test_wallet import CFG
from apps.subscriptions.wallet_models import TokenEntry
from apps.users.models import PendingRegistration, User

PASSWORD = "A-Strong-Pass-123"
PROFILE = {"grade_level": "السنة الأولى", "daily_study_hours": 2}
BASE = "/api/v1/subscriptions/wallet/"


@override_settings(
    ALLOWED_HOSTS=["testserver"], TOKEN_WALLET=CFG,
    FRONTEND_PASSWORD_RESET_URL="https://web.example.test/ar/reset-password",
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)
class OtpJourneyTests(TransactionTestCase):
    email = "journey@example.test"

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        # Run the real task bodies inline (no broker or result backend).
        for target in ("apps.users.views.send_email_otp", "apps.users.views.send_password_reset_email"):
            patcher = patch(target + ".delay", side_effect=lambda *a, _t=target: self._apply(_t, *a))
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def _apply(target, *args):
        from apps.users import tasks
        task = getattr(tasks, target.rsplit(".", 1)[1])
        try:
            return task.run(*args)  # the real task body; a failed send raises here, as it would in the worker
        except Exception:  # noqa: BLE001 -- the worker would retry/fail; the API request already returned
            return None

    def register(self, **extra):
        return self.client.post(
            reverse("register"),
            {"email": self.email, "full_name": "Journey", "password": PASSWORD, "password_confirm": PASSWORD, **extra},
            format="json",
        )

    def inbox_code(self):
        self.assertTrue(mail.outbox, "no message was delivered")
        found = re.search(r"\b(\d{6})\b", mail.outbox[-1].body)
        self.assertIsNotNone(found)
        return found.group(1)

    def verify(self, code):
        return self.client.post(reverse("verify-email"), {"email": self.email, "code": code}, format="json")

    def test_full_journey_grants_the_welcome_credit_exactly_once(self):
        self.assertEqual(self.register().status_code, 201)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.email])
        self.assertFalse(User.objects.filter(email=self.email).exists(), "no account before verification")
        code = self.inbox_code()

        verified = self.verify(code)
        self.assertEqual(verified.status_code, 200)
        user = User.objects.get(email=self.email)
        self.assertTrue(user.is_verified)

        authed = APIClient()
        authed.credentials(HTTP_AUTHORIZATION=f"Bearer {verified.data['access']}")
        stage = EducationStage.objects.create(name="University", order=1)
        self.assertIn(authed.post(reverse("student-setup-profile"), {**PROFILE, "education_stage": stage.id}, format="json").status_code, (200, 201))
        self.assertEqual(authed.post(BASE).status_code, 200)
        self.assertEqual(authed.post(BASE).status_code, 200)  # idempotent claim, not a second grant
        self.assertEqual(TokenEntry.objects.filter(owner=user, kind="welcome").count(), 1)

        login = self.client.post(reverse("login"), {"email": self.email.upper(), "password": PASSWORD}, format="json")
        self.assertEqual(login.status_code, 200)

    def test_wrong_code_then_expiry_then_reuse_never_activate_or_credit(self):
        self.register()
        code = self.inbox_code()
        wrong = "000000" if code != "000000" else "111111"
        self.assertEqual(self.verify(wrong).status_code, 400)
        self.assertEqual(self.verify(wrong).data["code"], "otp_invalid")

        PendingRegistration.objects.filter(normalized_email=self.email).update(
            otp_expires_at=timezone.now() - timedelta(seconds=1)
        )
        expired = self.verify(code)
        self.assertEqual((expired.status_code, expired.data["code"]), (400, "otp_expired"))
        self.assertFalse(User.objects.filter(email=self.email).exists())
        self.assertFalse(TokenEntry.objects.exists())

    def test_used_code_cannot_be_replayed_and_resend_is_rate_limited(self):
        self.register()
        code = self.inbox_code()
        self.assertEqual(self.verify(code).status_code, 200)
        self.assertEqual(self.verify(code).status_code, 400)  # single use

        self.client.post(reverse("register"), {
            "email": "other@example.test", "full_name": "O", "password": PASSWORD, "password_confirm": PASSWORD,
        }, format="json")
        first = self.client.post(reverse("resend-otp"), {"email": "other@example.test"}, format="json")
        again = self.client.post(reverse("resend-otp"), {"email": "other@example.test"}, format="json")
        self.assertEqual(first.status_code, 400)  # inside the 60 s cooldown of the registration mail
        self.assertEqual(again.status_code, 400)
        self.assertEqual(len([m for m in mail.outbox if m.to == ["other@example.test"]]), 1)

    def test_unknown_and_verified_addresses_get_the_same_resend_answer(self):
        self.register()
        self.verify(self.inbox_code())
        known = self.client.post(reverse("resend-otp"), {"email": self.email}, format="json")
        unknown = self.client.post(reverse("resend-otp"), {"email": "nobody@example.test"}, format="json")
        self.assertEqual((known.status_code, known.data), (unknown.status_code, unknown.data))
        self.assertEqual(len(mail.outbox), 1, "no extra mail for a verified or unknown address")

    def test_provider_failure_is_safe_and_the_student_can_resend(self):
        with patch("django.core.mail.EmailMultiAlternatives.send", side_effect=OSError("smtp down")):
            self.assertEqual(self.register().status_code, 201)  # the API never leaks the send failure
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(User.objects.filter(email=self.email).exists())
        PendingRegistration.objects.filter(normalized_email=self.email).update(
            last_otp_sent_at=timezone.now() - timedelta(seconds=120)
        )
        self.assertEqual(self.client.post(reverse("resend-otp"), {"email": self.email}, format="json").status_code, 200)
        self.assertEqual(self.verify(self.inbox_code()).status_code, 200)

    def test_password_reset_answers_identically_and_mails_only_real_accounts(self):
        User.objects.create_user(self.email, PASSWORD)
        real = self.client.post(reverse("password-reset"), {"email": self.email}, format="json")
        fake = self.client.post(reverse("password-reset"), {"email": "ghost@example.test"}, format="json")
        self.assertEqual((real.status_code, real.data), (fake.status_code, fake.data))
        self.assertEqual([m.to for m in mail.outbox], [[self.email]])
