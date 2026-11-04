from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import connection
from django.db.models import QuerySet
from django.db.transaction import TransactionManagementError
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APITestCase

from apps.admin_dashboard.services import assign_roles_to_user, seed_default_rbac
from apps.organizations.models import ClassMembership, Classroom, Organization, OrganizationMembership

from .models import (
    AssignmentSubmission,
    ClassAnnouncement,
    ClassAssignment,
    ClassQuiz,
    ClassQuizAnswer,
    ClassQuizAttempt,
    ClassQuizChoice,
    ClassQuizQuestion,
)
from .services import start_class_quiz_attempt

User = get_user_model()


@override_settings(ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'])
class ClassWorkTests(APITestCase):
    """صفي: announcements, assignments and teacher quizzes, class-scoped."""

    def setUp(self):
        _, self.roles = seed_default_rbac()
        self.super_admin = User.objects.create_superuser(
            email='cw-super@example.com', password='StrongPass123', full_name='Super'
        )
        assign_roles_to_user(self.super_admin, [self.roles['super_admin']], self.super_admin, scopes=[{'scope_type': 'global'}])
        self.org_a = Organization.objects.create(name='School A', created_by=self.super_admin)
        self.org_b = Organization.objects.create(name='School B', created_by=self.super_admin)
        self.class_a1 = Classroom.objects.create(organization=self.org_a, name='10-A')
        self.class_a2 = Classroom.objects.create(organization=self.org_a, name='10-B')
        self.class_b1 = Classroom.objects.create(organization=self.org_b, name='11-A')

        self.teacher_a1 = self._admin('teacher-a1@example.com', 'class_supervisor', {'scope_type': 'class', 'classroom': self.class_a1})
        self.manager_b = self._admin('manager-b@example.com', 'organization_manager', {'scope_type': 'organization', 'organization': self.org_b})

        self.alice = self._student('alice@example.com', self.org_a, self.class_a1)
        self.bob = self._student('bob@example.com', self.org_a, self.class_a2)
        self.carol = self._student('carol@example.com', self.org_b, self.class_b1)

    def _admin(self, email, role, scope):
        user = User.objects.create_user(email=email, password='StrongPass123', full_name=email, role=User.Roles.ADMIN)
        assign_roles_to_user(user, [self.roles[role]], self.super_admin, scopes=[scope])
        return user

    def _student(self, email, organization, classroom):
        user = User.objects.create_user(email=email, password='StrongPass123', full_name=email.split('@')[0])
        OrganizationMembership.objects.create(organization=organization, user=user, member_type='student', status='active')
        ClassMembership.objects.create(classroom=classroom, user=user, status='active')
        return user

    @staticmethod
    def rows(response):
        data = response.data
        return data['results'] if isinstance(data, dict) and 'results' in data else data

    # -- announcements + calendar (scoping is shared machinery) ------------------
    def test_teacher_posts_an_announcement_students_in_the_class_see(self):
        self.client.force_authenticate(user=self.teacher_a1)
        response = self.client.post(
            reverse('admin-class-announcement-list'),
            {'classroom': str(self.class_a1.public_id), 'title': 'Midterm moved', 'body': 'To Thursday.', 'pinned': True},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)

        self.client.force_authenticate(user=self.alice)
        mine = self.client.get(reverse('class-announcement-list'))
        self.assertEqual(len(self.rows(mine)), 1)

        self.client.force_authenticate(user=self.bob)
        other_class = self.client.get(reverse('class-announcement-list'))
        self.assertEqual(len(self.rows(other_class)), 0)

    def test_teacher_cannot_post_to_a_class_outside_its_scope(self):
        self.client.force_authenticate(user=self.teacher_a1)
        response = self.client.post(
            reverse('admin-class-announcement-list'),
            {'classroom': str(self.class_a2.public_id), 'title': 'x', 'body': 'y'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(ClassAnnouncement.objects.exists())

    def test_role_without_class_work_permission_is_denied(self):
        finance = self._admin('finance@example.com', 'finance', {'scope_type': 'global'})
        self.client.force_authenticate(user=finance)
        response = self.client.get(reverse('admin-class-announcement-list'))
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    # -- assignments ----------------------------------------------------------------
    def test_assignment_lifecycle_submit_and_grade(self):
        self.client.force_authenticate(user=self.teacher_a1)
        created = self.client.post(
            reverse('admin-class-assignment-list'),
            {'classroom': str(self.class_a1.public_id), 'title': 'Essay', 'max_points': 20, 'status': 'published'},
            format='json',
        )
        self.assertEqual(created.status_code, status.HTTP_201_CREATED, created.data)
        assignment_id = created.data['id']

        self.client.force_authenticate(user=self.alice)
        submitted = self.client.post(
            reverse('class-assignment-submit', args=[assignment_id]), {'text_response': 'My essay.'}, format='json'
        )
        self.assertEqual(submitted.status_code, status.HTTP_201_CREATED, submitted.data)
        self.assertEqual(submitted.data['status'], 'submitted')

        self.client.force_authenticate(user=self.teacher_a1)
        listed = self.client.get(reverse('admin-class-assignment-submissions', args=[assignment_id]))
        self.assertEqual(len(listed.data), 1)
        submission_id = AssignmentSubmission.objects.get(assignment_id=assignment_id, student=self.alice).pk

        graded = self.client.patch(
            reverse('admin-assignment-submission-grade', args=[submission_id]), {'grade': '18', 'feedback': 'Good.'}, format='json'
        )
        self.assertEqual(graded.status_code, status.HTTP_200_OK, graded.data)
        self.assertEqual(str(graded.data['grade']), '18.00')
        self.assertEqual(graded.data['status'], 'graded')

    def test_cannot_submit_to_an_assignment_outside_my_classes(self):
        self.client.force_authenticate(user=self.teacher_a1)
        created = self.client.post(
            reverse('admin-class-assignment-list'),
            {'classroom': str(self.class_a1.public_id), 'title': 'Essay', 'status': 'published'},
            format='json',
        )
        self.client.force_authenticate(user=self.carol)
        response = self.client.post(reverse('class-assignment-submit', args=[created.data['id']]), {'text_response': 'x'}, format='json')
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_grade_cannot_exceed_max_points(self):
        assignment = ClassAssignment.objects.create(classroom=self.class_a1, title='A', max_points=10, status='published')
        submission = AssignmentSubmission.objects.create(
            assignment=assignment, student=self.alice, text_response='x', submitted_at=timezone.now()
        )
        self.client.force_authenticate(user=self.teacher_a1)
        response = self.client.patch(reverse('admin-assignment-submission-grade', args=[submission.pk]), {'grade': '99'}, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_teacher_cannot_grade_a_submission_outside_scope(self):
        assignment = ClassAssignment.objects.create(classroom=self.class_b1, title='A', max_points=10, status='published')
        submission = AssignmentSubmission.objects.create(
            assignment=assignment, student=self.carol, text_response='x', submitted_at=timezone.now()
        )
        self.client.force_authenticate(user=self.teacher_a1)
        response = self.client.patch(reverse('admin-assignment-submission-grade', args=[submission.pk]), {'grade': '5'}, format='json')
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # -- class quizzes: authoring + taking ---------------------------------------
    def _published_quiz_with_mcq_and_written(self):
        quiz = ClassQuiz.objects.create(classroom=self.class_a1, title='Unit 2', status=ClassQuiz.Status.DRAFT)
        mcq = ClassQuizQuestion.objects.create(class_quiz=quiz, question_type='mcq', text='F=?', points=2, order=1)
        ClassQuizChoice.objects.create(question=mcq, text='ma', is_correct=True, order=1)
        ClassQuizChoice.objects.create(question=mcq, text='mv', is_correct=False, order=2)
        written = ClassQuizQuestion.objects.create(class_quiz=quiz, question_type='written', text='Explain inertia.', points=3, order=2)
        quiz.status = ClassQuiz.Status.PUBLISHED
        quiz.save(update_fields=['status'])
        return quiz, mcq, written

    def test_teacher_authors_a_quiz_with_nested_choices(self):
        self.client.force_authenticate(user=self.teacher_a1)
        quiz = self.client.post(
            reverse('admin-class-quiz-list'), {'classroom': str(self.class_a1.public_id), 'title': 'Unit 2', 'status': 'draft'}, format='json'
        )
        self.assertEqual(quiz.status_code, status.HTTP_201_CREATED, quiz.data)

        question = self.client.post(
            reverse('admin-class-quiz-question-list'),
            {
                'class_quiz': quiz.data['id'], 'question_type': 'mcq', 'text': 'F=?', 'points': 2, 'order': 1,
                'choices': [{'text': 'ma', 'is_correct': True, 'order': 1}, {'text': 'mv', 'is_correct': False, 'order': 2}],
            },
            format='json',
        )
        self.assertEqual(question.status_code, status.HTTP_201_CREATED, question.data)
        self.assertEqual(len(question.data['choices']), 2)

    def test_exactly_one_correct_choice_is_required(self):
        self.client.force_authenticate(user=self.teacher_a1)
        quiz = ClassQuiz.objects.create(classroom=self.class_a1, title='Q', status='draft')
        response = self.client.post(
            reverse('admin-class-quiz-question-list'),
            {
                'class_quiz': quiz.pk, 'question_type': 'mcq', 'text': 'x', 'order': 1,
                'choices': [{'text': 'a', 'is_correct': True}, {'text': 'b', 'is_correct': True}],
            },
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_teacher_cannot_author_questions_outside_scope(self):
        self.client.force_authenticate(user=self.teacher_a1)
        other_quiz = ClassQuiz.objects.create(classroom=self.class_a2, title='Q', status='draft')
        response = self.client.post(
            reverse('admin-class-quiz-question-list'),
            {'class_quiz': other_quiz.pk, 'question_type': 'written', 'text': 'x', 'order': 1},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_student_only_sees_published_quizzes_of_own_classes(self):
        quiz, _mcq, _written = self._published_quiz_with_mcq_and_written()
        ClassQuiz.objects.create(classroom=self.class_a1, title='Draft', status=ClassQuiz.Status.DRAFT)

        self.client.force_authenticate(user=self.alice)
        listed = self.client.get(reverse('class-quiz-list'))
        self.assertEqual([row['id'] for row in self.rows(listed)], [quiz.pk])

        self.client.force_authenticate(user=self.bob)
        other = self.client.get(reverse('class-quiz-list'))
        self.assertEqual(len(self.rows(other)), 0)

    def test_full_take_flow_mcq_auto_graded_written_pending_then_teacher_grades(self):
        quiz, mcq, written = self._published_quiz_with_mcq_and_written()
        self.client.force_authenticate(user=self.alice)

        started = self.client.post(reverse('class-quiz-start', args=[quiz.pk]), {}, format='json')
        self.assertEqual(started.status_code, status.HTTP_201_CREATED)
        attempt_id = started.data['id']
        correct_choice = mcq.choices.get(is_correct=True)

        self.client.post(
            reverse('class-quiz-attempt-answer', args=[attempt_id]),
            {'question': mcq.pk, 'selected_choice': correct_choice.pk}, format='json',
        )
        self.client.post(
            reverse('class-quiz-attempt-answer', args=[attempt_id]),
            {'question': written.pk, 'text_answer': 'Objects resist changes in motion.'}, format='json',
        )
        submitted = self.client.post(reverse('class-quiz-attempt-submit', args=[attempt_id]), {}, format='json')

        self.assertEqual(submitted.data['score'], '2.00')  # only the mcq graded so far
        self.assertFalse(submitted.data['fully_graded'])
        self.assertIsNone(submitted.data['percentage'])

        self.client.force_authenticate(user=self.teacher_a1)
        written_answer = written.student_answers.get(attempt_id=attempt_id)
        graded = self.client.patch(
            reverse('admin-class-quiz-answer-grade', args=[written_answer.pk]), {'points_awarded': 3}, format='json'
        )
        self.assertEqual(graded.status_code, status.HTTP_200_OK, graded.data)

        attempt = ClassQuizAttempt.objects.get(pk=attempt_id)
        self.assertTrue(attempt.fully_graded)
        self.assertEqual(attempt.score, 5)
        self.assertEqual(attempt.percentage, 100)

    def test_cannot_answer_or_start_a_quiz_outside_my_classes(self):
        quiz, _mcq, _written = self._published_quiz_with_mcq_and_written()
        self.client.force_authenticate(user=self.carol)
        response = self.client.post(reverse('class-quiz-start', args=[quiz.pk]), {}, format='json')
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_a_submitted_attempt_cannot_be_answered_again(self):
        quiz, mcq, _written = self._published_quiz_with_mcq_and_written()
        self.client.force_authenticate(user=self.alice)
        started = self.client.post(reverse('class-quiz-start', args=[quiz.pk]), {}, format='json')
        self.client.post(reverse('class-quiz-attempt-submit', args=[started.data['id']]), {}, format='json')

        response = self.client.post(
            reverse('class-quiz-attempt-answer', args=[started.data['id']]),
            {'question': mcq.pk, 'selected_choice': mcq.choices.first().pk}, format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)


class StartClassQuizAttemptTransactionTests(TransactionTestCase):
    """select_for_update() raises TransactionManagementError on PostgreSQL when
    it runs outside a transaction (ATOMIC_REQUESTS is off). SQLite treats it as
    a no-op and TestCase wraps every test in a transaction, so both hide the
    bug; TransactionTestCase + an in-flight assertion does not."""

    def setUp(self):
        owner = User.objects.create_user(email='cw-tx-owner@example.com', password='StrongPass123', full_name='Owner')
        organization = Organization.objects.create(name='Tx School', created_by=owner)
        self.classroom = Classroom.objects.create(organization=organization, name='Tx-A')
        self.student = User.objects.create_user(email='cw-tx-student@example.com', password='StrongPass123', full_name='S')
        OrganizationMembership.objects.create(
            organization=organization, user=self.student, member_type='student', status='active'
        )
        ClassMembership.objects.create(classroom=self.classroom, user=self.student, status='active')
        self.quiz = ClassQuiz.objects.create(classroom=self.classroom, title='Tx quiz', status=ClassQuiz.Status.PUBLISHED)
        ClassQuizQuestion.objects.create(class_quiz=self.quiz, question_type='written', text='Why?', points=3, order=1)

    def test_attempt_lookup_runs_inside_a_transaction(self):
        real = QuerySet.select_for_update
        seen = []

        def guarded(queryset, *args, **kwargs):
            seen.append(connection.in_atomic_block)
            if not connection.in_atomic_block:
                raise TransactionManagementError('select_for_update cannot be used outside of a transaction.')
            return real(queryset, *args, **kwargs)

        self.assertFalse(connection.in_atomic_block)
        with mock.patch.object(QuerySet, 'select_for_update', autospec=True, side_effect=guarded):
            first = start_class_quiz_attempt(self.student, self.quiz)
            second = start_class_quiz_attempt(self.student, self.quiz)

        self.assertEqual(seen, [True, True])
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(ClassQuizAttempt.objects.filter(student=self.student, class_quiz=self.quiz).count(), 1)
        self.assertEqual(first.status, ClassQuizAttempt.Status.IN_PROGRESS)

    def test_start_endpoint_returns_existing_in_progress_attempt(self):
        client = APIClient()
        client.force_authenticate(user=self.student)
        first = client.post(reverse('class-quiz-start', args=[self.quiz.pk]), {}, format='json')
        second = client.post(reverse('class-quiz-start', args=[self.quiz.pk]), {}, format='json')
        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertEqual(second.status_code, status.HTTP_201_CREATED)
        self.assertEqual(first.data['id'], second.data['id'])


@override_settings(ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'])
class ClassQuizDeadlineAndAnswerLeakTests(TransactionTestCase):
    """Server-side enforcement of time_limit_minutes / due_at, no answer key
    before submit, and locked (atomic) submit."""

    def setUp(self):
        owner = User.objects.create_user(email='cw-dl-owner@example.com', password='StrongPass123', full_name='Owner')
        organization = Organization.objects.create(name='Deadline School', created_by=owner)
        self.classroom = Classroom.objects.create(organization=organization, name='D-A')
        self.student = User.objects.create_user(email='cw-dl-student@example.com', password='StrongPass123', full_name='S')
        OrganizationMembership.objects.create(
            organization=organization, user=self.student, member_type='student', status='active'
        )
        ClassMembership.objects.create(classroom=self.classroom, user=self.student, status='active')
        self.quiz = ClassQuiz.objects.create(
            classroom=self.classroom, title='Timed', status=ClassQuiz.Status.PUBLISHED, time_limit_minutes=10
        )
        self.mcq = ClassQuizQuestion.objects.create(
            class_quiz=self.quiz, question_type='mcq', text='2+2?', points=2, order=1, explanation='Because four.'
        )
        self.right = ClassQuizChoice.objects.create(question=self.mcq, text='4', is_correct=True, order=1)
        ClassQuizChoice.objects.create(question=self.mcq, text='5', is_correct=False, order=2)
        self.client = APIClient()
        self.client.force_authenticate(user=self.student)

    def _start(self):
        response = self.client.post(reverse('class-quiz-start', args=[self.quiz.pk]), {}, format='json')
        return response

    def _answer(self, attempt_id):
        return self.client.post(
            reverse('class-quiz-attempt-answer', args=[attempt_id]),
            {'question': self.mcq.pk, 'selected_choice': self.right.pk}, format='json',
        )

    def _age(self, attempt_id, **delta):
        ClassQuizAttempt.objects.filter(pk=attempt_id).update(started_at=timezone.now() - timedelta(**delta))

    def test_answer_response_does_not_leak_correctness_until_submit(self):
        attempt_id = self._start().data['id']

        saved = self._answer(attempt_id)

        self.assertEqual(saved.status_code, status.HTTP_200_OK)
        for leaked in ('is_correct', 'explanation', 'points_awarded'):
            self.assertNotIn(leaked, saved.data)
        self.assertEqual(saved.data['selected_choice'], self.right.pk)

        self.client.post(reverse('class-quiz-attempt-submit', args=[attempt_id]), {}, format='json')
        result = self.client.get(reverse('class-quiz-attempt-result', args=[attempt_id]))
        self.assertEqual(result.status_code, status.HTTP_200_OK)
        self.assertTrue(result.data[0]['is_correct'])
        self.assertEqual(result.data[0]['explanation'], 'Because four.')

    def test_answer_within_the_time_limit_and_grace_is_accepted(self):
        attempt_id = self._start().data['id']
        self._age(attempt_id, minutes=10, seconds=10)  # past the limit, inside the 30s grace
        self.assertEqual(self._answer(attempt_id).status_code, status.HTTP_200_OK)

    def test_answer_after_the_time_limit_is_rejected_and_not_saved(self):
        attempt_id = self._start().data['id']
        self._age(attempt_id, minutes=11)

        response = self._answer(attempt_id)

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(response.data['code'], 'class_quiz_deadline_passed')
        self.assertFalse(ClassQuizAnswer.objects.filter(attempt_id=attempt_id).exists())

    def test_submit_after_the_time_limit_is_rejected_but_closes_with_saved_answers(self):
        attempt_id = self._start().data['id']
        self._answer(attempt_id)
        self._age(attempt_id, minutes=11)

        response = self.client.post(reverse('class-quiz-attempt-submit', args=[attempt_id]), {}, format='json')

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        attempt = ClassQuizAttempt.objects.get(pk=attempt_id)
        self.assertEqual(attempt.status, ClassQuizAttempt.Status.SUBMITTED)
        self.assertEqual(attempt.score, 2)  # the on-time answer still counts
        self.assertLess(attempt.submitted_at, timezone.now() - timedelta(seconds=30))
        # ...and a further answer is refused because the attempt is closed.
        self.assertEqual(self._answer(attempt_id).status_code, status.HTTP_400_BAD_REQUEST)

    def test_start_after_due_at_is_rejected(self):
        ClassQuiz.objects.filter(pk=self.quiz.pk).update(due_at=timezone.now() - timedelta(minutes=5))

        response = self._start()

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(response.data['code'], 'class_quiz_closed')
        self.assertFalse(ClassQuizAttempt.objects.exists())

    def test_start_before_due_at_is_allowed_and_due_at_caps_answers(self):
        ClassQuiz.objects.filter(pk=self.quiz.pk).update(due_at=timezone.now() + timedelta(hours=1))
        attempt_id = self._start().data['id']
        self.assertEqual(self._answer(attempt_id).status_code, status.HTTP_200_OK)

        # The hour passes (past due_at + grace) while the 10-minute limit would not have.
        ClassQuiz.objects.filter(pk=self.quiz.pk).update(due_at=timezone.now() - timedelta(minutes=2))
        self.assertEqual(self._answer(attempt_id).status_code, status.HTTP_409_CONFLICT)

    def test_an_expired_in_progress_attempt_is_closed_so_a_new_one_can_start(self):
        first_id = self._start().data['id']
        self._answer(first_id)
        self._age(first_id, minutes=30)

        second = self._start()

        self.assertEqual(second.status_code, status.HTTP_201_CREATED)
        self.assertNotEqual(second.data['id'], first_id)
        first = ClassQuizAttempt.objects.get(pk=first_id)
        self.assertEqual(first.status, ClassQuizAttempt.Status.SUBMITTED)
        self.assertEqual(first.score, 2)

    def test_quiz_without_limits_is_unaffected(self):
        ClassQuiz.objects.filter(pk=self.quiz.pk).update(time_limit_minutes=None)
        attempt_id = self._start().data['id']
        self._age(attempt_id, days=3)
        self.assertEqual(self._answer(attempt_id).status_code, status.HTTP_200_OK)
        submit = self.client.post(reverse('class-quiz-attempt-submit', args=[attempt_id]), {}, format='json')
        self.assertEqual(submit.status_code, status.HTTP_200_OK)

    def test_submit_and_answer_lock_the_attempt_inside_a_transaction_and_double_submit_is_refused(self):
        attempt_id = self._start().data['id']
        real = QuerySet.select_for_update
        seen = []

        def guarded(queryset, *args, **kwargs):
            seen.append(connection.in_atomic_block)
            if not connection.in_atomic_block:
                raise TransactionManagementError('select_for_update cannot be used outside of a transaction.')
            return real(queryset, *args, **kwargs)

        with mock.patch.object(QuerySet, 'select_for_update', autospec=True, side_effect=guarded):
            answered = self._answer(attempt_id)
            first = self.client.post(reverse('class-quiz-attempt-submit', args=[attempt_id]), {}, format='json')
            second = self.client.post(reverse('class-quiz-attempt-submit', args=[attempt_id]), {}, format='json')

        self.assertEqual(answered.status_code, status.HTTP_200_OK)
        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(second.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertGreaterEqual(len(seen), 3)  # answer + both submits (update_or_create locks too)
        self.assertTrue(all(seen))
        self.assertEqual(ClassQuizAttempt.objects.get(pk=attempt_id).score, 2)
