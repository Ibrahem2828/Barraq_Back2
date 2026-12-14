"""An empty or malformed AI result must fail the job, never be saved and charged.

Audit BE-1 (2026-12-14): materialize_kholasa and materialize_rasheed accepted
``{}`` and created a blank Summary / StudentRecommendation, so the job
completed and the learner's credit was committed for nothing.
"""

import tempfile

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings
from rest_framework.exceptions import ValidationError
from rest_framework.test import APITestCase

from apps.analytics.models import StudentRecommendation
from apps.projects.models import Project
from apps.subjects.models import EducationStage, Subject
from apps.summaries.models import Summary

from .error_codes import ErrorCode
from .models import AIJob
from .services import complete_job, complete_or_fail_validation

User = get_user_model()

RASHEED_INPUT = {
    'metrics': [{
        'name': 'average_quiz_percentage', 'value': 70, 'unit': 'percent',
        'period': 'all_time', 'authoritative': True,
    }],
    'topic_performance': [{'topic': 'القوة', 'score': 50, 'answered_questions': 10}],
}

KHOLASA_BAD_RESULTS = [
    {},
    {'title': 'عنوان فقط'},
    {'executive_summary': '   ', 'key_points': ['نقطة']},
    {'executive_summary': 'ملخص كافٍ للمادة.', 'key_points': []},
    {'executive_summary': 'ملخص كافٍ للمادة.', 'key_points': 'ليست قائمة'},
    {'executive_summary': 'ملخص كافٍ للمادة.', 'key_points': ['نقطة'], 'important_terms': [1, 2]},
    {'executive_summary': {'text': 'كائن'}, 'key_points': ['نقطة']},
]

RASHEED_BAD_RESULTS = [
    {},
    {'performance_summary': 'أداء جيد في الحركة.'},
    {'performance_summary': 'أداء جيد في الحركة.', 'recommendations': []},
    {'performance_summary': 'أداء جيد في الحركة.', 'recommendations': ['نص وليس كائناً']},
    {'performance_summary': 'أداء جيد في الحركة.', 'recommendations': [{'title': ' ', 'action': ''}]},
    {'recommendations': [{'title': 'راجع القوة', 'action': 'حل عشر مسائل.'}]},
    {
        'performance_summary': 'أداء جيد في الحركة.',
        'recommendations': [{'title': 'راجع القوة', 'action': 'حل عشر مسائل.'}],
        'strengths': 'الحركة',
    },
]


class EmptyResultIsNotChargedTests(APITestCase):
    def setUp(self):
        self.media_override = override_settings(MEDIA_ROOT=tempfile.mkdtemp())
        self.media_override.enable()
        self.user = User.objects.create_user(
            email='empty-result@example.com', password='StrongPass123!', full_name='Empty Result'
        )
        stage = EducationStage.objects.create(name='Secondary', order=1)
        self.subject = Subject.objects.create(name='Physics', education_stage=stage, grade_level='12')
        self.project = Project.objects.create(owner=self.user, title='Physics Project')
        self._counter = 0

    def tearDown(self):
        cache.clear()
        self.media_override.disable()

    def _job(self, task_type, *, input_payload=None):
        self._counter += 1
        return AIJob.objects.create(
            user=self.user,
            project=self.project,
            subject=self.subject,
            character={
                AIJob.TaskType.KHOLASA_GENERATE_SUMMARY: AIJob.Character.KHOLASA,
                AIJob.TaskType.RASHEED_RECOMMENDATIONS: AIJob.Character.RASHEED,
            }[task_type],
            task_type=task_type,
            status=AIJob.Status.QUEUED,
            idempotency_key=f'empty-result-{task_type}-{self._counter}',
            input_payload=input_payload or {},
        )

    def _assert_rejected(self, task_type, result, model, *, input_payload=None):
        job = self._job(task_type, input_payload=input_payload)
        job.credits_reserved = True
        job.save(update_fields=['credits_reserved', 'updated_at'])

        complete_or_fail_validation(job, result)

        job.refresh_from_db()
        self.assertEqual(job.status, AIJob.Status.FAILED, result)
        self.assertEqual(job.error_code, ErrorCode.RESULT_VALIDATION_FAILED, result)
        self.assertFalse(job.credits_committed, result)
        self.assertFalse(job.credits_reserved, result)
        self.assertFalse(model.objects.filter(ai_job=job).exists(), result)

    def test_empty_or_malformed_kholasa_result_fails_and_refunds(self):
        for result in KHOLASA_BAD_RESULTS:
            with self.subTest(result=result):
                self._assert_rejected(AIJob.TaskType.KHOLASA_GENERATE_SUMMARY, result, Summary)

    def test_empty_or_malformed_rasheed_result_fails_and_refunds(self):
        for result in RASHEED_BAD_RESULTS:
            with self.subTest(result=result):
                self._assert_rejected(
                    AIJob.TaskType.RASHEED_RECOMMENDATIONS,
                    result,
                    StudentRecommendation,
                    input_payload=RASHEED_INPUT,
                )

    def test_minimal_valid_results_still_materialize(self):
        kholasa = self._job(AIJob.TaskType.KHOLASA_GENERATE_SUMMARY)
        complete_job(kholasa, {'executive_summary': 'ملخص كافٍ للمادة.', 'key_points': ['نقطة', '  ']})
        summary = Summary.objects.get(ai_job=kholasa)
        self.assertEqual(summary.key_points, ['نقطة'])
        self.assertEqual(summary.detailed_summary, '')

        rasheed = self._job(AIJob.TaskType.RASHEED_RECOMMENDATIONS, input_payload=RASHEED_INPUT)
        complete_job(rasheed, {
            'performance_summary': 'سجّلت 50٪ في القوة.',
            'recommendations': [{'action': 'حل عشر مسائل في القوة اليوم.'}],
        })
        self.assertTrue(StudentRecommendation.objects.filter(ai_job=rasheed).exists())

    def test_direct_materialization_raises_validation_error(self):
        job = self._job(AIJob.TaskType.KHOLASA_GENERATE_SUMMARY)
        with self.assertRaises(ValidationError):
            complete_job(job, {})
