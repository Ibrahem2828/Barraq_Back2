"""Stuck-job recovery and malformed-result handling.

Covers the two ways a reserved credit used to stay held forever: a job whose
result webhook never arrives (``sweep_stale_ai_jobs``) and a result payload
that crashed the materializer, which made the webhook answer 500 so the AI
service retried it for ever while the job never reached FAILED.
"""

import json
import time
from datetime import timedelta
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import OperationalError
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from apps.quizzes.models import Quiz
from apps.study_plans.models import StudyPlan
from apps.subjects.models import EducationStage, Subject
from apps.subscriptions.models import UsageLedgerEntry
from apps.subscriptions.services import reserve_character_request

from .client import AIServiceError
from .error_codes import ErrorCode
from .models import AIJob, AIWebhookEvent
from .security import make_service_signature
from .services import complete_or_fail_validation
from .tasks import sweep_stale_ai_jobs

User = get_user_model()

VALID_QUIZ = {
    'questions': [
        {
            'question': "What does Newton's first law describe?",
            'choices': ['Inertia', 'Photosynthesis'],
            'correct_answer_index': 0,
        }
    ]
}


class _JobFactoryMixin:
    def make_user_and_subject(self):
        self.user = User.objects.create_user(
            email='resilience@example.com', password='StrongPass123!', full_name='Resilience'
        )
        stage = EducationStage.objects.create(name='Secondary', order=1)
        self.subject = Subject.objects.create(name='Physics', education_stage=stage, grade_level='12')

    def make_job(
        self,
        key,
        *,
        minutes_old=60,
        status=AIJob.Status.SUBMITTED,
        task_type=AIJob.TaskType.FAHES_GENERATE_QUIZ,
        character=AIJob.Character.FAHES,
        external=True,
        parameters=None,
        input_payload=None,
    ):
        job = AIJob.objects.create(
            user=self.user,
            subject=self.subject,
            character=character,
            task_type=task_type,
            status=status,
            external_job_id=f'external-{key}' if external else '',
            idempotency_key=key,
            parameters=parameters or {},
            input_payload=input_payload or {},
            **({'result_type': 'quiz', 'result_id': '1'} if status == AIJob.Status.COMPLETED else {}),
        )
        reserve_character_request(self.user, job.character, job=job)
        job.credits_reserved = True
        job.save(update_fields=['credits_reserved', 'updated_at'])
        stamp = timezone.now() - timedelta(minutes=minutes_old)
        AIJob.objects.filter(pk=job.pk).update(created_at=stamp, submitted_at=stamp, last_synced_at=stamp)
        job.refresh_from_db()
        return job

    def refunds(self, job):
        return UsageLedgerEntry.objects.filter(job=job, operation=UsageLedgerEntry.Operation.REFUND).count()


@override_settings(AI_JOB_STALE_AFTER_MINUTES=30, AI_JOB_ABANDON_AFTER_MINUTES=240, AI_STALE_SWEEP_BATCH_SIZE=100)
class StaleJobSweepTests(_JobFactoryMixin, APITestCase):
    def setUp(self):
        cache.clear()
        self.make_user_and_subject()
        patcher = patch('apps.ai_integration.tasks.AIServiceClient')
        self.client_class = patcher.start()
        self.addCleanup(patcher.stop)
        self.remote = self.client_class.return_value

    def remote_returns(self, data):
        self.remote.get_job.return_value = Mock(data=data)

    def test_stale_job_completes_from_the_remote_status(self):
        job = self.make_job('stale-completes')
        self.remote_returns({'status': 'completed', 'output': {'result': VALID_QUIZ, 'quality_score': 0.9}})

        summary = sweep_stale_ai_jobs()

        job.refresh_from_db()
        self.assertEqual(summary, {AIJob.Status.COMPLETED: 1})
        self.assertEqual(job.status, AIJob.Status.COMPLETED)
        self.assertEqual(job.result_type, 'quiz')
        self.assertTrue(job.credits_committed)
        self.assertEqual(Quiz.objects.filter(ai_job=job).count(), 1)
        self.assertEqual(self.refunds(job), 0)
        self.remote.get_job.assert_called_once_with(job.external_job_id, user_id=self.user.id)

    def test_stale_job_the_remote_reports_failed_is_failed_with_its_code_and_refunded(self):
        job = self.make_job('stale-remote-failed')
        self.remote_returns({'status': 'failed', 'error': {'code': 'provider_timeout'}})

        sweep_stale_ai_jobs()

        job.refresh_from_db()
        self.assertEqual(job.status, AIJob.Status.FAILED)
        self.assertEqual(job.error_code, ErrorCode.PROVIDER_TIMEOUT)
        self.assertEqual(self.refunds(job), 1)

    def test_stale_job_unknown_to_a_healthy_ai_service_is_failed_and_refunded_exactly_once(self):
        job = self.make_job('stale-unknown')
        self.remote.get_job.side_effect = AIServiceError('nope', code='invalid_contract', status_code=404)

        first = sweep_stale_ai_jobs()
        job.refresh_from_db()
        self.assertEqual(first, {'abandoned': 1})
        self.assertEqual(job.status, AIJob.Status.FAILED)
        self.assertEqual(job.error_code, ErrorCode.JOB_ABANDONED)
        self.assertFalse(job.credits_reserved)
        self.assertEqual(self.refunds(job), 1)

        # Double run: the job is terminal now, so nothing is selected or refunded again.
        second = sweep_stale_ai_jobs()
        job.refresh_from_db()
        self.assertEqual(second, {})
        self.assertEqual(self.remote.get_job.call_count, 1)
        self.assertEqual(self.refunds(job), 1)
        self.assertEqual(job.status, AIJob.Status.FAILED)

    def test_a_404_is_not_believed_when_the_service_fails_its_health_check(self):
        job = self.make_job('stale-404-unhealthy')
        self.remote.get_job.side_effect = AIServiceError('nope', code='invalid_contract', status_code=404)
        self.remote.health.side_effect = AIServiceError('down', code='ai_service_unavailable', retryable=True)

        summary = sweep_stale_ai_jobs()

        job.refresh_from_db()
        self.assertEqual(summary, {'unreachable': 1})
        self.assertEqual(job.status, AIJob.Status.SUBMITTED)
        self.assertEqual(self.refunds(job), 0)

    def test_unreachable_service_only_abandons_the_job_after_the_abandon_age(self):
        young = self.make_job('stale-unreachable-young', minutes_old=60)
        old = self.make_job('stale-unreachable-old', minutes_old=241)
        self.remote.get_job.side_effect = AIServiceError(
            'down', code='ai_service_unavailable', status_code=503, retryable=True
        )

        summary = sweep_stale_ai_jobs()

        young.refresh_from_db()
        old.refresh_from_db()
        self.assertEqual(summary, {'unreachable': 1, 'abandoned': 1})
        self.assertEqual(young.status, AIJob.Status.SUBMITTED)
        self.assertEqual(self.refunds(young), 0)
        self.assertEqual(old.status, AIJob.Status.FAILED)
        self.assertEqual(old.error_code, ErrorCode.JOB_ABANDONED)
        self.assertEqual(self.refunds(old), 1)

    def test_fresh_and_terminal_jobs_are_never_touched(self):
        fresh = self.make_job('fresh', minutes_old=5)
        processing_fresh = self.make_job('fresh-processing', minutes_old=10, status=AIJob.Status.PROCESSING)
        completed = self.make_job('old-completed', minutes_old=500, status=AIJob.Status.COMPLETED)
        failed = self.make_job('old-failed', minutes_old=500, status=AIJob.Status.FAILED)
        canceled = self.make_job('old-canceled', minutes_old=500, status=AIJob.Status.CANCELED)
        queued = self.make_job('old-queued', minutes_old=500, status=AIJob.Status.QUEUED)
        self.remote_returns({'status': 'failed'})

        summary = sweep_stale_ai_jobs()

        self.assertEqual(summary, {})
        self.remote.get_job.assert_not_called()
        for job, expected in (
            (fresh, AIJob.Status.SUBMITTED),
            (processing_fresh, AIJob.Status.PROCESSING),
            (completed, AIJob.Status.COMPLETED),
            (failed, AIJob.Status.FAILED),
            (canceled, AIJob.Status.CANCELED),
            (queued, AIJob.Status.QUEUED),
        ):
            job.refresh_from_db()
            self.assertEqual(job.status, expected)
            self.assertEqual(self.refunds(job), 0)

    def test_a_job_the_remote_still_runs_is_left_alone_and_not_polled_again_straight_away(self):
        job = self.make_job('stale-running', minutes_old=300, status=AIJob.Status.PROCESSING)
        self.remote_returns({'status': 'generating'})

        first = sweep_stale_ai_jobs()
        second = sweep_stale_ai_jobs()

        job.refresh_from_db()
        self.assertEqual(first, {'still_running': 1})
        self.assertEqual(second, {})
        self.assertEqual(job.status, AIJob.Status.PROCESSING)
        self.assertEqual(self.remote.get_job.call_count, 1)
        self.assertEqual(self.refunds(job), 0)

    def test_a_job_with_no_external_id_is_abandoned_only_when_old_enough(self):
        young = self.make_job('no-ext-young', minutes_old=60, external=False)
        old = self.make_job('no-ext-old', minutes_old=300, external=False)

        sweep_stale_ai_jobs()

        young.refresh_from_db()
        old.refresh_from_db()
        self.assertEqual(young.status, AIJob.Status.SUBMITTED)
        self.assertEqual(old.status, AIJob.Status.FAILED)
        self.assertEqual(old.error_code, ErrorCode.JOB_ABANDONED)
        self.assertEqual(self.refunds(old), 1)
        self.remote.get_job.assert_not_called()

    def test_a_crash_on_one_job_does_not_stop_the_others(self):
        broken = self.make_job('stale-broken', minutes_old=90)
        healthy = self.make_job('stale-healthy', minutes_old=60)

        def get_job(external_job_id, *, user_id):
            if external_job_id == broken.external_job_id:
                raise RuntimeError('boom')
            return Mock(data={'status': 'failed'})

        self.remote.get_job.side_effect = get_job

        with self.assertLogs('apps.ai_integration.tasks', level='ERROR'):
            summary = sweep_stale_ai_jobs()

        broken.refresh_from_db()
        healthy.refresh_from_db()
        self.assertEqual(summary, {'error': 1, AIJob.Status.FAILED: 1})
        self.assertEqual(broken.status, AIJob.Status.SUBMITTED)
        self.assertEqual(healthy.status, AIJob.Status.FAILED)


class SchedulingTests(SimpleTestCase):
    def test_beat_runs_the_stale_sweep_and_the_daily_token_flush(self):
        from django.conf import settings

        schedule = settings.CELERY_BEAT_SCHEDULE
        tasks = {entry['task']: entry['schedule'] for entry in schedule.values()}
        self.assertIn('ai_integration.sweep_stale_jobs', tasks)
        self.assertEqual(tasks['users.flush_expired_tokens'], 86400)

    def test_default_abandon_age_exceeds_the_longest_legitimate_audio_job(self):
        from django.conf import settings

        # Baraq_AI hard-kills an audio task at 10800s (180 minutes).
        self.assertGreater(settings.AI_JOB_ABANDON_AFTER_MINUTES, 180)
        self.assertLess(settings.AI_JOB_STALE_AFTER_MINUTES, settings.AI_JOB_ABANDON_AFTER_MINUTES)

    def test_flush_task_runs_the_simplejwt_management_command(self):
        from apps.users.tasks import flush_expired_tokens

        with patch('django.core.management.call_command') as call_command:
            flush_expired_tokens()
        call_command.assert_called_once_with('flushexpiredtokens')


@override_settings(
    ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'],
    AI_SERVICE_ENABLED=True,
    BARAQ_SERVICE_ID='baraq-django',
    BARAQ_HMAC_CURRENT_KEY_ID='django-current',
    BARAQ_HMAC_KEYS_JSON='{"django-current":"test-hmac-secret"}',
    BARAQ_HMAC_ALLOWED_SERVICES=['baraq-ai-service'],
    BARAQ_HMAC_MAX_CLOCK_SKEW_SECONDS=300,
    BARAQ_HMAC_NONCE_TTL_SECONDS=600,
)
class MalformedResultWebhookTests(_JobFactoryMixin, APITestCase):
    def setUp(self):
        cache.clear()
        self.make_user_and_subject()
        self.nonce = 0

    def post_webhook(self, payload):
        self.nonce += 1
        body = json.dumps(payload, separators=(',', ':'), sort_keys=True).encode('utf-8')
        target = reverse('ai-webhook-jobs')
        headers = make_service_signature(
            method='POST',
            target=target,
            body=body,
            timestamp=int(time.time()),
            nonce=f'malformed-nonce-{self.nonce:04d}-abcdef',
            service='baraq-ai-service',
            key_id='django-current',
        )
        extra = {f"HTTP_{name.upper().replace('-', '_')}": value for name, value in headers.items()}
        return self.client.post(target, data=body, content_type='application/json', **extra)

    def completed(self, job, result, **extra):
        return {
            'event_id': f'evt-{job.idempotency_key}',
            'job_id': job.external_job_id,
            'status': 'completed',
            'result': result,
            **extra,
        }

    def assert_failed_cleanly(self, job, response):
        self.assertEqual(response.status_code, status.HTTP_200_OK, getattr(response, 'data', None))
        job.refresh_from_db()
        self.assertEqual(job.status, AIJob.Status.FAILED)
        self.assertEqual(job.error_code, ErrorCode.RESULT_VALIDATION_FAILED)
        self.assertEqual(self.refunds(job), 1)
        self.assertFalse(job.credits_reserved)
        self.assertTrue(AIWebhookEvent.objects.get(event_id=f'evt-{job.idempotency_key}').processed)

    def test_non_numeric_time_limit_fails_the_job_instead_of_a_500(self):
        job = self.make_job('bad-time-limit', parameters={'time_limit_minutes': 'soon'})
        self.assert_failed_cleanly(job, self.post_webhook(self.completed(job, VALID_QUIZ)))
        self.assertFalse(Quiz.objects.filter(ai_job=job).exists())

    def test_non_numeric_question_points_fail_the_job(self):
        job = self.make_job('bad-points')
        result = {'questions': [{**VALID_QUIZ['questions'][0], 'points': 'many'}]}
        self.assert_failed_cleanly(job, self.post_webhook(self.completed(job, result)))
        self.assertFalse(Quiz.objects.filter(ai_job=job).exists())

    def test_choices_that_are_not_a_list_fail_the_job(self):
        job = self.make_job('bad-choices')
        result = {'questions': [{**VALID_QUIZ['questions'][0], 'choices': 7}]}
        self.assert_failed_cleanly(job, self.post_webhook(self.completed(job, result)))

    def test_a_result_that_is_not_an_object_fails_the_job(self):
        job = self.make_job('list-result')
        self.assert_failed_cleanly(job, self.post_webhook(self.completed(job, ['not', 'an', 'object'])))

    def khota_job(self, key):
        return self.make_job(
            key,
            task_type=AIJob.TaskType.KHOTA_GENERATE_PLAN,
            character=AIJob.Character.KHOTA,
        )

    def test_malformed_khota_plans_fail_the_job(self):
        malformed = {
            'bad-date': {'plan_days': [{'date': 'tomorrow', 'tasks': [{'topic': 'a', 'estimated_minutes': 30}]}]},
            'missing-date': {'plan_days': [{'tasks': [{'topic': 'a', 'estimated_minutes': 30}]}]},
            'bad-minutes': {'plan_days': [{'date': '2026-11-10', 'tasks': [{'topic': 'a', 'estimated_minutes': 'x'}]}]},
            'days-not-a-list': {'plan_days': 'monday'},
            'day-not-an-object': {'plan_days': ['2026-11-10']},
            'task-not-an-object': {'plan_days': [{'date': '2026-11-10', 'tasks': ['read']}]},
            'tasks-not-a-list': {'plan_days': [{'date': '2026-11-10', 'tasks': 5}]},
        }
        for name, result in malformed.items():
            with self.subTest(name):
                job = self.khota_job(f'khota-{name}')
                self.assert_failed_cleanly(job, self.post_webhook(self.completed(job, result)))
        self.assertEqual(StudyPlan.objects.count(), 0)

    def test_a_valid_khota_plan_still_materializes(self):
        job = self.khota_job('khota-valid')
        result = {'plan_days': [{'date': '2026-11-10', 'tasks': [{'topic': 'Forces', 'estimated_minutes': 30}]}]}
        response = self.post_webhook(self.completed(job, result))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        job.refresh_from_db()
        self.assertEqual(job.status, AIJob.Status.COMPLETED)
        self.assertEqual(self.refunds(job), 0)

    def test_malformed_metadata_does_not_fail_or_crash_a_valid_result(self):
        job = self.make_job('bad-metadata')
        payload = self.completed(
            job,
            VALID_QUIZ,
            metadata={'usage': {'input_tokens': 'lots', 'output_tokens': None}, 'provider': 'x', 'quality': [1]},
        )
        response = self.post_webhook(payload)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        job.refresh_from_db()
        self.assertEqual(job.status, AIJob.Status.COMPLETED)
        self.assertEqual(job.input_tokens, 0)

        scalar = self.make_job('scalar-metadata')
        response = self.post_webhook(self.completed(scalar, VALID_QUIZ, metadata='oops'))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        scalar.refresh_from_db()
        self.assertEqual(scalar.status, AIJob.Status.COMPLETED)

    def test_any_unexpected_materializer_exception_fails_and_refunds_the_job(self):
        job = self.make_job('unexpected-error')
        with (
            patch('apps.ai_integration.services.materialize_job', side_effect=RuntimeError('boom')),
            self.assertLogs('apps.ai_integration.services', level='ERROR') as logs,
        ):
            response = self.post_webhook(self.completed(job, VALID_QUIZ))
        self.assert_failed_cleanly(job, response)
        self.assertTrue(any('Unexpected error materializing' in line for line in logs.output))

    def test_a_replay_after_the_failure_is_a_stable_duplicate(self):
        job = self.make_job('replay-after-failure', parameters={'time_limit_minutes': 'soon'})
        payload = self.completed(job, VALID_QUIZ)
        self.assert_failed_cleanly(job, self.post_webhook(payload))
        replay = self.post_webhook(payload)
        self.assertEqual(replay.status_code, status.HTTP_200_OK)
        self.assertTrue(replay.data.get('duplicate'))
        self.assertEqual(self.refunds(job), 1)

    def test_a_non_object_json_body_is_a_400_not_a_500(self):
        self.nonce += 1
        body = b'[1,2,3]'
        target = reverse('ai-webhook-jobs')
        headers = make_service_signature(
            method='POST', target=target, body=body, timestamp=int(time.time()),
            nonce='non-object-body-nonce-0001', service='baraq-ai-service', key_id='django-current',
        )
        extra = {f"HTTP_{name.upper().replace('-', '_')}": value for name, value in headers.items()}
        response = self.client.post(target, data=body, content_type='application/json', **extra)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)


class TransientErrorsStayRetryableTests(_JobFactoryMixin, APITestCase):
    def setUp(self):
        self.make_user_and_subject()

    def test_a_database_connectivity_error_is_re_raised_so_the_delivery_is_retried(self):
        job = self.make_job('db-blip')
        complete = Mock(side_effect=OperationalError('server closed the connection'))
        fail = Mock()

        with self.assertRaises(OperationalError):
            complete_or_fail_validation(job, VALID_QUIZ, {}, complete=complete, fail=fail)

        fail.assert_not_called()
        job.refresh_from_db()
        self.assertEqual(job.status, AIJob.Status.SUBMITTED)
        self.assertEqual(self.refunds(job), 0)
