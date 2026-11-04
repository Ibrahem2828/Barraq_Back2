"""Free-text and JSON size limits are enforced by serializers (no 500 DataError, no megabyte rows)."""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from apps.class_work.serializers import (
    AssignmentGradeSerializer,
    AssignmentSubmitSerializer,
    ClassAnnouncementWriteSerializer,
)
from apps.desk.serializers import DeskNoteWriteSerializer, ReadingPositionUpdateSerializer
from apps.knowledge.serializers import KnowledgeReplyCreateSerializer, KnowledgeThreadCreateSerializer
from apps.mistakes.serializers import MistakeEntryCreateSerializer
from apps.quizzes.serializers import QuizCreateSerializer, QuizUpdateSerializer, SubmitAnswerSerializer
from apps.sources.serializers import StudentSourceCollectionCreateUpdateSerializer, StudentSourceCreateSerializer
from apps.study_plans.serializers import StudyPlanCreateSerializer, StudyPlanUpdateSerializer
from apps.users.serializers import ChangePasswordSerializer, RegisterSerializer

User = get_user_model()


def errors_for(serializer_class, data, **kwargs):
    serializer = serializer_class(data=data, **kwargs)
    serializer.is_valid()
    return serializer.errors


class SerializerLimitTests(SimpleTestCase):
    def assertTooLong(self, serializer_class, field, limit, base=None, **kwargs):
        base = dict(base or {})
        over = errors_for(serializer_class, {**base, field: 'x' * (limit + 1)}, **kwargs)
        self.assertIn(field, over, f'{serializer_class.__name__}.{field} accepts more than {limit} chars')
        at_limit = errors_for(serializer_class, {**base, field: 'x' * limit}, **kwargs)
        self.assertNotIn(field, at_limit, f'{serializer_class.__name__}.{field} rejects exactly {limit} chars')

    def test_quiz_text_limits(self):
        self.assertTooLong(QuizCreateSerializer, 'topic', 500)
        self.assertTooLong(QuizCreateSerializer, 'description', 5000)
        self.assertTooLong(QuizUpdateSerializer, 'topic', 500)
        self.assertTooLong(QuizUpdateSerializer, 'description', 5000)
        self.assertTooLong(SubmitAnswerSerializer, 'text_answer', 10000)

    def test_study_plan_limits(self):
        self.assertTooLong(StudyPlanCreateSerializer, 'goal', 5000)
        self.assertTooLong(StudyPlanCreateSerializer, 'description', 5000)
        self.assertTooLong(StudyPlanUpdateSerializer, 'goal', 5000)

    def test_source_title_and_name_fit_their_columns(self):
        self.assertTooLong(StudentSourceCreateSerializer, 'title', 255)
        self.assertTooLong(StudentSourceCreateSerializer, 'description', 5000)
        self.assertTooLong(StudentSourceCollectionCreateUpdateSerializer, 'name', 255)

    def test_desk_limits(self):
        self.assertTooLong(DeskNoteWriteSerializer, 'body', 20000)
        self.assertIn('anchor', errors_for(DeskNoteWriteSerializer, {'anchor': {'k': 'x' * 5000}}))
        self.assertNotIn('anchor', errors_for(DeskNoteWriteSerializer, {'anchor': {'page': 3, 'offset': 120}}))
        self.assertIn('position', errors_for(ReadingPositionUpdateSerializer, {'position': {'k': 'x' * 5000}}))
        self.assertNotIn('position', errors_for(ReadingPositionUpdateSerializer, {'position': {'page': 3}}))

    def test_knowledge_mistakes_and_class_work_limits(self):
        self.assertTooLong(KnowledgeReplyCreateSerializer, 'body', 10000, base={'thread': 1})
        self.assertTooLong(KnowledgeThreadCreateSerializer, 'body', 10000)
        self.assertTooLong(MistakeEntryCreateSerializer, 'question_text', 5000)
        self.assertTooLong(MistakeEntryCreateSerializer, 'explanation', 10000)
        self.assertTooLong(ClassAnnouncementWriteSerializer, 'body', 10000)
        self.assertTooLong(AssignmentSubmitSerializer, 'text_response', 20000)
        self.assertTooLong(AssignmentGradeSerializer, 'feedback', 5000, base={'grade': '1'})

    def test_new_password_fields_are_bounded(self):
        self.assertIn('password', errors_for(RegisterSerializer, {'password': 'p' * 257}))
        self.assertIn('new_password', errors_for(ChangePasswordSerializer, {'new_password': 'p' * 257}))


@override_settings(ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'])
class ApiLimitTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(email='limits@example.com', password='StrongPass123', full_name='Limits')
        self.client.force_authenticate(user=self.user)

    def test_support_ticket_message_and_metadata_are_capped(self):
        base = {'subject': 'Help', 'category': 'other', 'priority': 'medium'}
        url = reverse('support-ticket-list')

        long_message = self.client.post(url, {**base, 'message': 'm' * 10001}, format='json')
        self.assertEqual(long_message.status_code, status.HTTP_400_BAD_REQUEST, long_message.content)
        self.assertIn('message', long_message.json()['errors'])

        huge_metadata = self.client.post(
            url, {**base, 'message': 'hi', 'metadata': {'blob': 'x' * 9000}}, format='json',
        )
        self.assertEqual(huge_metadata.status_code, status.HTTP_400_BAD_REQUEST, huge_metadata.content)
        self.assertIn('metadata', huge_metadata.json()['errors'])

        ok = self.client.post(url, {**base, 'message': 'hi', 'metadata': {'app': 'android'}}, format='json')
        self.assertEqual(ok.status_code, status.HTTP_201_CREATED, ok.content)

    def test_project_goal_and_education_context_are_capped(self):
        url = reverse('project-list')
        long_goal = self.client.post(url, {'title': 'P', 'goal': 'g' * 5001}, format='json')
        self.assertEqual(long_goal.status_code, status.HTTP_400_BAD_REQUEST, long_goal.content)

        huge_context = self.client.post(
            url, {'title': 'P', 'education_context': {'blob': 'x' * 9000}}, format='json',
        )
        self.assertEqual(huge_context.status_code, status.HTTP_400_BAD_REQUEST, huge_context.content)

        ok = self.client.post(
            url, {'title': 'P', 'goal': 'g' * 5000, 'education_context': {'grade': '12'}}, format='json',
        )
        self.assertEqual(ok.status_code, status.HTTP_201_CREATED, ok.content)

    def test_desk_note_body_is_capped(self):
        url = reverse('desk-note-list')
        too_long = self.client.post(url, {'body': 'b' * 20001}, format='json')
        self.assertEqual(too_long.status_code, status.HTTP_400_BAD_REQUEST, too_long.content)
        ok = self.client.post(url, {'body': 'b' * 20000, 'anchor': {'page': 2}}, format='json')
        self.assertEqual(ok.status_code, status.HTTP_201_CREATED, ok.content)
