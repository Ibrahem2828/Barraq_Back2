"""List actions must not fan out with the number of related rows."""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from apps.ai_integration.models import AIJob
from apps.projects.models import Project
from apps.quizzes.models import Choice, Question, Quiz, QuizAttempt
from apps.sources.models import StudentSource
from apps.study_plans.models import StudyPlan, StudyTask
from apps.subjects.models import EducationStage, Subject

User = get_user_model()


def rows(body):
    """List rows whether the renderer returns a bare list or a paginated envelope."""

    if isinstance(body, list):
        return body
    body = body.get('data', body)
    return body['results'] if isinstance(body, dict) and 'results' in body else body


@override_settings(ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'])
class ListQueryCountTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(email='lq@example.com', password='StrongPass123', full_name='List Query')
        self.stage = EducationStage.objects.create(name='Secondary', order=1)
        self.subject = Subject.objects.create(name='Physics', education_stage=self.stage, grade_level='12')
        self.client.force_authenticate(user=self.user)

    def count_queries(self, url_name, query=None):
        with CaptureQueriesContext(connection) as captured:
            response = self.client.get(reverse(url_name), query or {})
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.last_sql = ' '.join(query['sql'] for query in captured)
        return len(captured), response.json()

    # -- quizzes --------------------------------------------------------------
    def _quiz(self, index, questions=3, attempts=2):
        project = Project.objects.create(owner=self.user, title=f'P{index}')
        quiz = Quiz.objects.create(
            user=self.user, project=project, subject=self.subject, title=f'Quiz {index}', topic='t',
            difficulty_level='medium', quiz_type='practice', generation_type='manual', status='draft',
        )
        for order in range(1, questions + 1):
            question = Question.objects.create(
                quiz=quiz, text=f'Q{order}', question_type='mcq', difficulty_level='medium', order=order,
            )
            for choice_order in range(1, 5):
                Choice.objects.create(question=question, text=f'C{choice_order}', order=choice_order)
        for _ in range(attempts):
            QuizAttempt.objects.create(user=self.user, quiz=quiz)
        return quiz

    def test_quiz_list_query_count_is_independent_of_related_rows(self):
        self._quiz(1, questions=1, attempts=1)
        baseline, _ = self.count_queries('quiz-list')

        for index in range(2, 7):
            self._quiz(index, questions=5, attempts=3)
        grown, body = self.count_queries('quiz-list')

        self.assertEqual(len(rows(body)), 6)
        self.assertEqual(grown, baseline)
        # The list no longer loads every question, choice and attempt.
        for table in ('quizzes_question', 'quizzes_choice', 'quizzes_quizattempt'):
            self.assertNotIn(f'"{table}"', self.last_sql)

    def test_quiz_attempt_list_query_count_is_independent_of_related_rows(self):
        self._quiz(1, questions=1, attempts=1)
        baseline, _ = self.count_queries('quiz-attempt-list')

        for index in range(2, 6):
            self._quiz(index, questions=5, attempts=3)
        grown, _ = self.count_queries('quiz-attempt-list')

        self.assertEqual(grown, baseline)
        for table in ('quizzes_question', 'quizzes_choice', 'quizzes_studentanswer'):
            self.assertNotIn(f'"{table}"', self.last_sql)

    def test_quiz_list_payload_is_unchanged(self):
        quiz = self._quiz(1, questions=2, attempts=1)
        _, body = self.count_queries('quiz-list')
        results = rows(body)
        row = results[0]
        self.assertEqual(
            set(row),
            {
                'id', 'title', 'project', 'subject', 'topic', 'difficulty_level', 'quiz_type', 'generation_type',
                'status', 'questions_count', 'time_limit_minutes', 'created_at',
            },
        )
        self.assertEqual(row['id'], quiz.id)
        self.assertEqual(row['project'], str(quiz.project.public_id))

    # -- study plans ----------------------------------------------------------
    def _plan(self, index, tasks):
        today = timezone.localdate()
        plan = StudyPlan.objects.create(
            user=self.user, project=Project.objects.create(owner=self.user, title=f'SP{index}'),
            title=f'Plan {index}', subject=self.subject, start_date=today, end_date=today,
            daily_study_minutes=60, difficulty_level=StudyPlan.DifficultyLevel.MEDIUM,
            generation_type=StudyPlan.GenerationType.MANUAL,
        )
        for order in range(tasks):
            StudyTask.objects.create(
                plan=plan, title=f'T{order}', task_date=today, estimated_minutes=30,
                priority=StudyTask.Priority.MEDIUM, order=order,
                status=StudyTask.Status.COMPLETED if order % 2 == 0 else StudyTask.Status.PENDING,
            )
        return plan

    def test_study_plan_list_query_count_is_independent_of_task_count(self):
        self._plan(1, tasks=1)
        baseline, _ = self.count_queries('study-plan-list')

        for index in range(2, 6):
            self._plan(index, tasks=8)
        grown, body = self.count_queries('study-plan-list')

        results = rows(body)
        self.assertEqual(len(results), 5)
        self.assertEqual(grown, baseline)
        by_title = {row['title']: row for row in results}
        self.assertEqual(by_title['Plan 3']['total_tasks'], 8)
        self.assertEqual(by_title['Plan 3']['completed_tasks'], 4)
        # Counts come from the annotation, not from loading every task row.
        self.assertNotIn('"study_plans_studytask"."title"', self.last_sql)

    def test_study_plan_detail_still_includes_tasks(self):
        plan = self._plan(1, tasks=3)
        response = self.client.get(reverse('study-plan-detail', args=[plan.pk]))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        data = response.json()
        data = data.get('data', data)
        self.assertEqual(len(data['tasks']), 3)

    # -- projects -------------------------------------------------------------
    def _project_with(self, index, sources, jobs):
        project = Project.objects.create(owner=self.user, title=f'Counted {index}')
        for number in range(sources):
            StudentSource.objects.create(
                user=self.user, project=project, subject=self.subject, title=f'S{number}',
                source_type=StudentSource.SourceType.TEXT, file='student_sources/x.txt',
                original_filename='x.txt', file_size=1, mime_type='text/plain', extension='txt',
            )
        for number in range(jobs):
            AIJob.objects.create(
                user=self.user, project=project, character=AIJob.Character.KHOLASA,
                task_type=AIJob.TaskType.KHOLASA_GENERATE_SUMMARY, status=AIJob.Status.QUEUED,
                idempotency_key=f'counted-{index}-{number}',
            )
        return project

    def test_project_list_counts_are_exact_and_query_count_is_constant(self):
        self._project_with(1, sources=1, jobs=1)
        baseline, _ = self.count_queries('project-list')

        self._project_with(2, sources=4, jobs=3)
        self._project_with(3, sources=0, jobs=5)
        self._project_with(4, sources=6, jobs=0)
        grown, body = self.count_queries('project-list')

        results = rows(body)
        counts = {row['title']: (row['source_count'], row['ai_job_count']) for row in results}
        self.assertEqual(
            counts,
            {'Counted 1': (1, 1), 'Counted 2': (4, 3), 'Counted 3': (0, 5), 'Counted 4': (6, 0)},
        )
        self.assertEqual(grown, baseline)
