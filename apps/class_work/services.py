from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import APIException, NotFound, ValidationError

from apps.organizations import scope as scope_policy
from apps.organizations.models import ClassMembership, Classroom

from .models import ClassQuiz, ClassQuizAnswer, ClassQuizAttempt, ClassQuizQuestion

VIEW_PERMISSION = 'class_work.view'
MANAGE_PERMISSION = 'class_work.manage'


# -- scope (mirrors apps.organizations.library's staff/student split) --------
def scope_rows_for_staff(user, queryset, permission, *, classroom_field='classroom'):
    organizations = scope_policy._normalize(scope_policy.accessible_organization_ids(user, permission))
    if scope_policy.is_unrestricted(organizations):
        return queryset
    classrooms = scope_policy._normalize(scope_policy.accessible_classroom_ids(user, permission))
    class_ids = [] if scope_policy.is_unrestricted(classrooms) else list(classrooms or [])
    return queryset.filter(**{f'{classroom_field}_id__in': class_ids})


def resolve_classroom_for_write(user, classroom_public_id, *, permission=MANAGE_PERMISSION):
    classroom = Classroom.objects.select_related('organization').filter(public_id=classroom_public_id).first()
    if classroom is None or classroom.status != Classroom.Status.ACTIVE:
        raise ValidationError({'classroom': 'Unknown class.'})
    try:
        scope_policy.assert_classroom_allowed(user, classroom, permission)
    except scope_policy.ScopeDenied as exc:
        raise ValidationError({'classroom': 'Unknown class.'}) from exc
    return classroom


def student_classroom_ids(user):
    return set(
        ClassMembership.objects.filter(
            user=user, status=ClassMembership.Status.ACTIVE, classroom__status=Classroom.Status.ACTIVE
        ).values_list('classroom_id', flat=True)
    )


def assert_student_in_classroom(user, classroom_id):
    if classroom_id not in student_classroom_ids(user):
        raise NotFound('Class not found.')


# -- class quiz grading -------------------------------------------------------
#: Slack added to every server-side deadline so network latency and small
#: client/server clock differences never turn an on-time answer into a rejection.
QUIZ_DEADLINE_GRACE = timedelta(seconds=30)


class ClassQuizDeadlineExceeded(APIException):
    """The quiz's time limit or due date has passed (409, stable domain code)."""

    status_code = 409
    default_detail = 'The time for this quiz has ended.'

    def __init__(self, detail=None, *, code='class_quiz_deadline_passed'):
        self.domain_code = code
        super().__init__(detail)


def attempt_deadline(attempt):
    """The latest moment this attempt may still record answers, or None.

    The earlier of the per-attempt time limit (``started_at +
    time_limit_minutes``) and the quiz's ``due_at``, plus the grace. ClassQuiz
    has no "allow late" flag (unlike ClassAssignment), so ``due_at`` is a hard
    close. There is no attempt-count field on the model either, so none is
    enforced here.
    """

    quiz = attempt.class_quiz
    limits = []
    if quiz.time_limit_minutes:
        limits.append(attempt.started_at + timedelta(minutes=quiz.time_limit_minutes))
    if quiz.due_at:
        limits.append(quiz.due_at)
    return min(limits) + QUIZ_DEADLINE_GRACE if limits else None


def _attempt_expired(attempt, now=None):
    deadline = attempt_deadline(attempt)
    return deadline is not None and (now or timezone.now()) > deadline


def quiz_max_score(class_quiz):
    return sum((question.points for question in class_quiz.questions.all()), start=0)


def start_class_quiz_attempt(student, class_quiz):
    if class_quiz.status != ClassQuiz.Status.PUBLISHED:
        raise ValidationError('Only a published quiz can be started.')
    assert_student_in_classroom(student, class_quiz.classroom_id)
    now = timezone.now()
    # select_for_update() is only legal inside a transaction on PostgreSQL
    # (ATOMIC_REQUESTS is not enabled), so the lookup + create must share one.
    with transaction.atomic():
        existing = (
            ClassQuizAttempt.objects.select_for_update(of=('self',))
            .select_related('class_quiz')
            .filter(student=student, class_quiz=class_quiz, status=ClassQuizAttempt.Status.IN_PROGRESS)
            .order_by('-started_at')
            .first()
        )
        if existing:
            if not _attempt_expired(existing, now):
                return existing
            # An abandoned attempt whose time ran out would otherwise block a
            # fresh start forever (and never be scored): close it as of its
            # deadline, with the answers it had recorded in time.
            _finalize_attempt(existing, submitted_at=attempt_deadline(existing) - QUIZ_DEADLINE_GRACE)
        if not (class_quiz.due_at and now > class_quiz.due_at):
            return ClassQuizAttempt.objects.create(
                student=student, class_quiz=class_quiz, max_score=Decimal(str(quiz_max_score(class_quiz)))
            )
    # Raised outside the atomic block so closing the expired attempt above commits.
    raise ClassQuizDeadlineExceeded('This quiz is closed: its due date has passed.', code='class_quiz_closed')


def _grade_choice_answer(question, selected_choice):
    if selected_choice is None:
        raise ValidationError({'selected_choice': 'This field is required.'})
    if selected_choice.question_id != question.id:
        raise ValidationError({'selected_choice': 'Choice does not belong to the question.'})
    is_correct = bool(selected_choice.is_correct)
    return is_correct, Decimal(question.points) if is_correct else Decimal('0')


@transaction.atomic
def submit_class_quiz_answer(attempt, question, *, selected_choice=None, text_answer=''):
    # Lock the attempt row so an answer cannot race a concurrent submit.
    attempt = ClassQuizAttempt.objects.select_for_update(of=('self',)).select_related('class_quiz').get(pk=attempt.pk)
    if attempt.status != ClassQuizAttempt.Status.IN_PROGRESS:
        raise ValidationError('Answers can only be submitted for an in-progress attempt.')
    if _attempt_expired(attempt):
        raise ClassQuizDeadlineExceeded('The time for this attempt has ended; the answer was not recorded.')
    if question.class_quiz_id != attempt.class_quiz_id:
        raise ValidationError({'question': 'Question does not belong to this attempt.'})

    if question.question_type in (ClassQuizQuestion.QuestionType.MCQ, ClassQuizQuestion.QuestionType.TRUE_FALSE):
        is_correct, points_awarded = _grade_choice_answer(question, selected_choice)
    else:
        if not (text_answer or '').strip():
            raise ValidationError({'text_answer': 'This field is required.'})
        is_correct, points_awarded = None, Decimal('0')
        selected_choice = None

    answer, _created = ClassQuizAnswer.objects.update_or_create(
        attempt=attempt,
        question=question,
        defaults={
            'selected_choice': selected_choice,
            'text_answer': text_answer or '',
            'is_correct': is_correct,
            'points_awarded': points_awarded,
        },
    )
    return answer


def _recompute_attempt_totals(attempt):
    answers = list(attempt.answers.all())
    attempt.score = sum((answer.points_awarded for answer in answers), start=Decimal('0'))
    attempt.fully_graded = all(answer.is_correct is not None for answer in answers) and len(answers) == attempt.class_quiz.questions.count()
    attempt.percentage = (
        (attempt.score / attempt.max_score * 100) if attempt.fully_graded and attempt.max_score > 0 else None
    )
    attempt.save(update_fields=['score', 'fully_graded', 'percentage', 'updated_at'])
    return attempt


def _finalize_attempt(attempt, *, submitted_at):
    attempt.status = ClassQuizAttempt.Status.SUBMITTED
    attempt.submitted_at = submitted_at
    attempt.save(update_fields=['status', 'submitted_at', 'updated_at'])
    return _recompute_attempt_totals(attempt)


def submit_class_quiz_attempt(attempt):
    now = timezone.now()
    expired = False
    with transaction.atomic():
        # Lock the row: two concurrent submits serialize, and the loser sees
        # the attempt already submitted and is refused instead of re-scoring it.
        attempt = ClassQuizAttempt.objects.select_for_update(of=('self',)).select_related('class_quiz').get(pk=attempt.pk)
        if attempt.status != ClassQuizAttempt.Status.IN_PROGRESS:
            raise ValidationError('Only an in-progress attempt can be submitted.')
        if _attempt_expired(attempt, now):
            # Past the deadline: the late submit is refused, but the attempt is
            # closed as of its deadline with the answers saved in time, so the
            # student is neither stuck in an unscorable attempt nor able to
            # keep answering.
            expired = True
            _finalize_attempt(attempt, submitted_at=attempt_deadline(attempt) - QUIZ_DEADLINE_GRACE)
        else:
            _finalize_attempt(attempt, submitted_at=now)
    if expired:
        raise ClassQuizDeadlineExceeded(
            'The time for this attempt has ended; it was closed with the answers saved before the deadline.'
        )
    return attempt


@transaction.atomic
def grade_written_answer(answer, *, points_awarded, teacher):
    question = answer.question
    if question.question_type != ClassQuizQuestion.QuestionType.WRITTEN:
        raise ValidationError('Only a written answer can be graded by hand.')
    points_awarded = max(Decimal('0'), min(Decimal(str(points_awarded)), Decimal(question.points)))
    answer.points_awarded = points_awarded
    answer.is_correct = points_awarded > 0
    answer.save(update_fields=['points_awarded', 'is_correct', 'updated_at'])
    _recompute_attempt_totals(answer.attempt)
    return answer
