"""Learner data handed to the AI describes the job's project only.

Audit BE-4 (2026-12-14): Rasheed's metrics, topic performance and recent
actions, Khota's weak topics and the internal learner context all
aggregated every quiz attempt of the user, so advice for one course was
driven by scores from another.
"""

import time
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from apps.analytics.models import StudentRecommendation
from apps.projects.models import Project
from apps.quizzes.models import AttemptStatusChoices, Quiz, QuizAttempt
from apps.subjects.models import EducationStage, Subject

from .models import AIJob
from .security import make_service_signature
from .services import build_khota_job_input, build_rasheed_job_input

User = get_user_model()


@override_settings(
    BARAQ_HMAC_CURRENT_KEY_ID='django-current',
    BARAQ_HMAC_KEYS_JSON='{"django-current":"test-hmac-secret"}',
    BARAQ_HMAC_ALLOWED_SERVICES=['baraq-ai-service'],
    BARAQ_HMAC_MAX_CLOCK_SKEW_SECONDS=300,
    BARAQ_HMAC_NONCE_TTL_SECONDS=600,
)
class LearnerDataProjectScopeTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='scope@example.com', password='StrongPass123!', full_name='Scope'
        )
        self.stranger = User.objects.create_user(
            email='scope-stranger@example.com', password='StrongPass123!', full_name='Stranger'
        )
        stage = EducationStage.objects.create(name='Secondary', order=1)
        self.subject = Subject.objects.create(name='Physics', education_stage=stage, grade_level='12')
        self.physics = Project.objects.create(owner=self.user, title='Physics')
        self.history = Project.objects.create(owner=self.user, title='History')
        self.foreign = Project.objects.create(owner=self.stranger, title='Not yours')
        self._attempt(self.physics, 'الحركة', '90')
        self._attempt(self.history, 'الثورة الفرنسية', '30')

    def tearDown(self):
        cache.clear()

    def _attempt(self, project, topic, percentage):
        quiz = Quiz.objects.create(
            user=self.user, project=project, subject=self.subject, title=topic, topic=topic
        )
        QuizAttempt.objects.create(
            user=self.user,
            quiz=quiz,
            status=AttemptStatusChoices.SUBMITTED,
            percentage=Decimal(percentage),
        )

    def test_rasheed_input_uses_only_the_job_project(self):
        built = build_rasheed_job_input(user=self.user, project=self.physics)
        metrics = {item['name']: item['value'] for item in built['metrics']}
        self.assertEqual(metrics['quiz_attempts'], 1.0)
        self.assertEqual(metrics['average_quiz_percentage'], 90.0)
        self.assertEqual([item['topic'] for item in built['topic_performance']], ['الحركة'])
        self.assertEqual([item['quiz_title'] for item in built['recent_actions']], ['الحركة'])

    def test_rasheed_input_without_project_keeps_all_projects(self):
        built = build_rasheed_job_input(user=self.user)
        metrics = {item['name']: item['value'] for item in built['metrics']}
        self.assertEqual(metrics['quiz_attempts'], 2.0)

    def test_khota_weak_topics_come_from_the_job_project(self):
        job = AIJob.objects.create(
            user=self.user,
            project=self.history,
            subject=self.subject,
            character=AIJob.Character.RASHEED,
            task_type=AIJob.TaskType.RASHEED_RECOMMENDATIONS,
            status=AIJob.Status.QUEUED,
            idempotency_key='scope-rasheed',
        )
        # A weakness is kept only when it matches a topic the learner was
        # actually tested on -- in this project, not in any project.
        StudentRecommendation.objects.create(
            user=self.user, project=self.history, ai_job=job, title='h', summary='s',
            weaknesses=['الثورة الفرنسية', 'الحركة'],
        )
        built = build_khota_job_input(
            subject=self.subject,
            user=self.user,
            project=self.history,
            input_payload={'start_date': '2026-09-01', 'end_date': '2026-09-03'},
        )
        self.assertEqual(built['weak_topics'], ['الثورة الفرنسية'])

    def _context(self, query, nonce):
        target = f'/api/internal/v1/ai/users/{self.user.id}/context/{query}'
        headers = make_service_signature(
            method='GET',
            target=target,
            body=b'',
            timestamp=int(time.time()),
            nonce=nonce,
            service='baraq-ai-service',
            key_id='django-current',
        )
        return self.client.get(
            f"{reverse('ai-user-context', args=[self.user.id])}{query}",
            **{f"HTTP_{name.upper().replace('-', '_')}": value for name, value in headers.items()},
        )

    def test_internal_context_is_project_scoped_when_asked(self):
        scoped = self._context(f'?project_id={self.physics.id}', 'nonce-scope-0001')
        self.assertEqual(scoped.status_code, status.HTTP_200_OK)
        data = scoped.data.get('data', scoped.data)
        self.assertEqual(data['authoritative_metrics']['quiz_attempts'], 1)
        self.assertEqual(data['authoritative_metrics']['average_quiz_percentage'], 90.0)
        self.assertEqual(data['project_id'], str(self.physics.id))

        unscoped = self._context('', 'nonce-scope-0002')
        data = unscoped.data.get('data', unscoped.data)
        self.assertEqual(data['authoritative_metrics']['quiz_attempts'], 2)

    def test_internal_context_rejects_a_project_of_another_user(self):
        response = self._context(f'?project_id={self.foreign.id}', 'nonce-scope-0003')
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_internal_context_rejects_a_malformed_project_id(self):
        response = self._context('?project_id=abc', 'nonce-scope-0004')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
