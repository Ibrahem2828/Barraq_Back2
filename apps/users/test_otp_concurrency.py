"""Concurrent OTP verification on a real database (row locks, not mocks)."""

import threading

from django.db import connections
from django.test import TransactionTestCase

from .exceptions import RegistrationConflict, RegistrationValidationError
from .models import PendingRegistration, User
from .services import start_pending_registration, verify_pending_registration


def _race(n, fn):
    barrier = threading.Barrier(n)
    results = [None] * n

    def run(i):
        try:
            barrier.wait(10)
            results[i] = ("ok", fn(i))
        except Exception as exc:  # noqa: BLE001 -- the outcome class is the assertion
            results[i] = ("err", exc)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    return results


class OtpConcurrencyTests(TransactionTestCase):
    email = "race@example.test"

    def _pending(self):
        dispatch = start_pending_registration(email=self.email, full_name="Race", password="S0me-Strong-Pass!")
        return dispatch.code

    def test_one_code_creates_exactly_one_account_under_parallel_verification(self):
        code = self._pending()
        results = _race(6, lambda i: verify_pending_registration(self.email, code))
        self.assertEqual(sum(1 for kind, _ in results if kind == "ok"), 1, results)
        for kind, value in results:
            if kind == "err":
                self.assertIsInstance(value, (RegistrationValidationError, RegistrationConflict))
        self.assertEqual(User.objects.filter(email__iexact=self.email).count(), 1)
        self.assertFalse(PendingRegistration.objects.filter(normalized_email=self.email).exists())

    def test_parallel_wrong_guesses_cannot_exceed_the_attempt_budget(self):
        code = self._pending()
        wrong = "000000" if code != "000000" else "111111"
        results = _race(12, lambda i: verify_pending_registration(self.email, wrong))
        self.assertTrue(all(kind == "err" for kind, _ in results))
        pending = PendingRegistration.objects.get(normalized_email=self.email)
        self.assertLessEqual(pending.otp_attempt_count, 5)
        # The correct code is refused once the budget is spent: guessing cannot be parallelised past it.
        with self.assertRaises(RegistrationValidationError):
            verify_pending_registration(self.email, code)
        self.assertFalse(User.objects.filter(email__iexact=self.email).exists())
