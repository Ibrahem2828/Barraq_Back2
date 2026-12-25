from datetime import timedelta
from unittest.mock import Mock, patch

import requests
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from .models import PendingRegistration, User
from .msgplus import SEND_URL
from .tasks import send_registration_sms


@override_settings(
    REGISTRATION_OTP_CHANNEL="sms",
    MSGPLUS_API_KEY="test-provider-key",
    MSGPLUS_SENDER_NAME="Msgplus",
    MSGPLUS_SENDER_ID=0,
    MSGPLUS_TEMPLATE_ID=1,
)
class SmsRegistrationTests(APITestCase):
    email = "student@example.test"
    password = "A-Strong-Pass-123"

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def register(self, number="٠٩٩١٢٣٤٥٦٧", email=None):
        return self.client.post(reverse("register"), {
            "email": email or self.email,
            "full_name": "Student",
            "password": self.password,
            "password_confirm": self.password,
            "phone_number": number,
        })

    def resend(self):
        return self.client.post(reverse("resend-otp"), {"email": self.email})

    def verify(self, code):
        return self.client.post(reverse("verify-email"), {"email": self.email, "code": code})

    @staticmethod
    def accepted():
        return Mock(
            status_code=202,
            json=lambda: {"success": True, "requests": [
                {"channel": "sms", "success": True, "sms_log_id": 812},
            ]},
        )

    @patch("apps.users.views.send_password_reset_email.delay")
    @patch("apps.users.views.send_email_otp.delay")
    @patch("apps.users.views.send_welcome_email.delay")
    @patch("apps.users.msgplus.requests.post")
    @patch("apps.users.services._new_code", side_effect=["001234", "005678"])
    @override_settings(MSGPLUS_TEMPLATE_ID=3, MSGPLUS_SENDER_ID=234)
    def test_registration_resend_verification_and_password_reset(self, issue, provider, welcome, email_otp, reset_email):
        provider.return_value = self.accepted()
        with patch("apps.users.views.send_registration_sms.apply_async",
                   side_effect=lambda *, args, argsrepr: send_registration_sms.run(*args)) as enqueue:
            registered = self.register()
            self.assertEqual(registered.status_code, 201, registered.data)
            self.assertEqual(registered.data["verification_channel"], "sms")
            self.assertEqual(registered.data["phone_last_digits"], "4567")
            self.assertFalse(User.objects.filter(email=self.email).exists())
            self.assertEqual(self.resend().data["code"], "otp_resend_cooldown")

            PendingRegistration.objects.update(last_otp_sent_at=timezone.now() - timedelta(minutes=2))
            self.assertEqual(self.resend().status_code, 200)
            self.assertEqual(enqueue.call_count, 2)
            self.assertNotIn("005678", enqueue.call_args.kwargs["argsrepr"])

        first, second = provider.call_args_list
        self.assertEqual(first.args, (SEND_URL,))
        self.assertEqual(first.kwargs["headers"]["Authorization"], "Bearer test-provider-key")
        self.assertLessEqual(abs(int(first.kwargs["headers"]["X-Timestamp"]) - int(timezone.now().timestamp())), 30)
        self.assertFalse(first.kwargs["allow_redirects"])
        self.assertEqual(first.kwargs["json"], {
            "channel": "sms", "numbers": ["963991234567"], "template_id": 3,
            "vars": {"P1": "Student", "P2": "برّاق", "P3": "001234"}, "sender_id": 234,
            "idempotency_key": first.kwargs["json"]["idempotency_key"],
        })
        self.assertNotEqual(first.kwargs["json"]["idempotency_key"], second.kwargs["json"]["idempotency_key"])
        self.assertEqual(self.verify("001234").data["code"], "otp_invalid")
        self.assertEqual(self.verify("005678").status_code, 200)
        self.assertEqual(User.objects.get(email=self.email).phone_number, "+963991234567")
        self.assertNotEqual(self.verify("005678").status_code, 200)
        self.assertEqual(self.client.post(reverse("password-reset"), {"email": self.email}).status_code, 200)
        reset_email.assert_called_once()
        self.assertEqual(reset_email.call_args.args[0], self.email)
        email_otp.assert_not_called()

    @patch("apps.users.views.send_registration_sms.apply_async")
    @patch("apps.users.msgplus.requests.post")
    def test_retry_uses_same_idempotency_key_and_stale_task_is_skipped(self, provider, enqueue):
        self.assertEqual(self.register().status_code, 201)
        args = enqueue.call_args.kwargs["args"]
        provider.side_effect = [
            requests.Timeout(),
            Mock(status_code=429, headers={"Retry-After": "17"}),
            self.accepted(),
        ]
        with patch.object(send_registration_sms, "retry", side_effect=RuntimeError("retry")) as retry:
            with self.assertRaises(RuntimeError):
                send_registration_sms.run(*args)
            with self.assertRaises(RuntimeError):
                send_registration_sms.run(*args)
        self.assertEqual([call.kwargs["countdown"] for call in retry.call_args_list], [5, 17])
        send_registration_sms.run(*args)
        self.assertEqual(len({call.kwargs["json"]["idempotency_key"] for call in provider.call_args_list}), 1)
        PendingRegistration.objects.update(otp_expires_at=timezone.now() - timedelta(seconds=1))
        send_registration_sms.run(*args)
        self.assertEqual(provider.call_count, 3)

    @override_settings(OTP_MAX_SENDS_PER_WINDOW=2)
    @patch("apps.users.views.send_registration_sms.apply_async")
    def test_requires_syrian_mobile_and_limits_sends_across_emails(self, enqueue):
        for number in ("", "+447700900123"):
            rejected = self.register(number)
            self.assertEqual((rejected.status_code, rejected.data["code"]), (400, "otp_phone_required"))
        self.assertEqual(self.register("00963991234567").status_code, 201)
        self.assertEqual(self.register("+963 991 234 567", "other@example.test").status_code, 201)
        rejected = self.register("0991234567", "third@example.test")
        self.assertEqual((rejected.status_code, rejected.data["code"]), (400, "otp_resend_limit_exceeded"))
        self.assertEqual(enqueue.call_count, 2)
        self.assertEqual(PendingRegistration.objects.count(), 2)

    @patch("apps.users.views.send_welcome_email.delay")
    @patch("apps.users.views.send_email_otp.delay")
    def test_old_email_code_can_finish_after_switch_without_resending_email(self, email_otp, welcome):
        with override_settings(REGISTRATION_OTP_CHANNEL="email"):
            response = self.register("")
        self.assertEqual(response.status_code, 201)
        self.assertNotIn("verification_channel", response.data)
        code = email_otp.call_args.args[1]
        self.assertEqual(self.resend().data["code"], "otp_restart_required")
        self.assertEqual(self.verify(code).status_code, 200)
        email_otp.assert_called_once()
