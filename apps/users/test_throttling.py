"""Auth endpoints must use only their scoped throttle, not the global anon one."""

from __future__ import annotations

from django.conf import settings
from django.test import SimpleTestCase
from django.urls import resolve

from apps.common.throttling import ClientIPScopedRateThrottle

from .views import (
    LoginView,
    PasswordResetConfirmView,
    PasswordResetRequestView,
    RegisterView,
    ResendEmailOTPView,
    ThrottledTokenRefreshView,
    ThrottledTokenVerifyView,
    VerifyEmailOTPView,
)

EXPECTED_SCOPES = {
    RegisterView: "register",
    LoginView: "login",
    VerifyEmailOTPView: "email_otp_verify",
    ResendEmailOTPView: "email_otp_resend",
    PasswordResetRequestView: "password_reset",
    PasswordResetConfirmView: "password_reset",
    ThrottledTokenRefreshView: "token_refresh",
    ThrottledTokenVerifyView: "token_refresh",
}


class AuthViewThrottleTests(SimpleTestCase):
    def test_auth_views_use_only_the_scoped_throttle(self):
        for view_class, scope in EXPECTED_SCOPES.items():
            with self.subTest(view=view_class.__name__):
                view = view_class()
                self.assertEqual(view.throttle_classes, [ClientIPScopedRateThrottle])
                self.assertEqual(view.throttle_scope, scope)
                self.assertEqual([type(t) for t in view.get_throttles()], [ClientIPScopedRateThrottle])

    def test_every_scope_has_a_configured_rate(self):
        rates = settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]
        for scope in set(EXPECTED_SCOPES.values()):
            with self.subTest(scope=scope):
                self.assertIn(scope, rates)

    def test_token_refresh_rate_is_generous_and_independent_of_anon(self):
        rates = settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]
        self.assertEqual(rates["token_refresh"], "120/minute")
        self.assertNotEqual(rates["token_refresh"], rates["anon"])

    def test_refresh_url_is_routed_to_the_scoped_view(self):
        for path in ("/api/v1/auth/refresh/", "/api/v1/auth/verify/"):
            with self.subTest(path=path):
                view_class = resolve(path).func.view_class
                self.assertEqual(view_class.throttle_classes, [ClientIPScopedRateThrottle])
                self.assertEqual(view_class.throttle_scope, "token_refresh")

    def test_default_throttle_classes_are_the_client_ip_aware_ones(self):
        self.assertEqual(
            list(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_CLASSES"]),
            [
                "apps.common.throttling.ClientIPAnonRateThrottle",
                "apps.common.throttling.ClientIPUserRateThrottle",
                "apps.common.throttling.ClientIPScopedRateThrottle",
            ],
        )
