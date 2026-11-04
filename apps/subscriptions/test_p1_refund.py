"""A refund needs a recorded reservation for the same operation key."""

from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.ai_integration.models import AIJob

from .models import SubscriptionUsage, UsageLedgerEntry
from .services import ensure_default_plans, refund_character_request, reserve_character_request

User = get_user_model()


class RefundNeedsReservationTests(TestCase):
    def setUp(self):
        ensure_default_plans()
        self.user = User.objects.create_user(email='refund-p1@example.com', password='StrongPass123', full_name='Refund')

    def _job(self, key):
        return AIJob.objects.create(
            user=self.user,
            character=AIJob.Character.FAHES,
            task_type=AIJob.TaskType.FAHES_GENERATE_QUIZ,
            status=AIJob.Status.QUEUED,
            idempotency_key=key,
        )

    def test_refund_without_a_matching_reservation_is_a_logged_no_op(self):
        reserved = self._job('reserved-job')
        never_reserved = self._job('never-reserved-job')
        reserve_character_request(self.user, reserved.character, job=reserved)

        with self.assertLogs('apps.subscriptions.services', level='WARNING') as logs:
            refund_character_request(self.user, never_reserved.character, job=never_reserved)

        usage = SubscriptionUsage.objects.get(user=self.user)
        self.assertEqual(usage.ai_requests_used, 1)
        self.assertEqual(usage.fahes_requests, 1)
        self.assertFalse(
            UsageLedgerEntry.objects.filter(
                operation=UsageLedgerEntry.Operation.REFUND, idempotency_key='never-reserved-job',
            ).exists()
        )
        self.assertTrue(any('usage_refund_without_reservation' in line for line in logs.output))

    def test_refund_of_a_real_reservation_still_works_once(self):
        job = self._job('real-job')
        reserve_character_request(self.user, job.character, job=job)

        refund_character_request(self.user, job.character, job=job)
        refund_character_request(self.user, job.character, job=job)

        usage = SubscriptionUsage.objects.get(user=self.user)
        self.assertEqual(usage.ai_requests_used, 0)
        self.assertEqual(
            UsageLedgerEntry.objects.filter(
                operation=UsageLedgerEntry.Operation.REFUND, idempotency_key='real-job',
            ).count(),
            1,
        )

    def test_another_users_reservation_does_not_authorise_a_refund(self):
        other = User.objects.create_user(email='refund-other@example.com', password='StrongPass123', full_name='Other')
        job = self._job('shared-key')
        reserve_character_request(other, job.character, idempotency_key='shared-key')

        refund_character_request(self.user, job.character, idempotency_key='shared-key')

        self.assertFalse(UsageLedgerEntry.objects.filter(user=self.user, operation=UsageLedgerEntry.Operation.REFUND).exists())
