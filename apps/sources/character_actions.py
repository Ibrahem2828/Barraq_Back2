"""Character endpoints shared by the source and collection viewsets.

A source and a collection are used with a Baraq character in exactly the same
way: one generic ``use-with-character`` action plus a shortcut route per
character. Only the thing being used and the service that runs it differ, so
the routes and the response shaping live here once and each viewset supplies
``run_character_action``.
"""

from rest_framework.decorators import action
from rest_framework.response import Response

from apps.ai_integration.serializers import AIJobSerializer
from apps.quizzes.selectors import get_user_quiz_detail
from apps.quizzes.serializers import QuizListSerializer
from apps.study_plans.selectors import get_user_study_plan_queryset
from apps.study_plans.serializers import StudyPlanListSerializer

from .models import StudentSourceInteraction
from .serializers import StudentSourceInteractionSerializer, UseWithCharacterSerializer

_NESTED_RESULT_KEYS = frozenset({'interaction', 'study_plan', 'quiz'})


# Deliberately a comment, not a docstring: drf-spectacular publishes a viewset's
# docstring as the description of every operation that has none of its own.
#
# Adds the ``use-with-<character>`` routes to a viewset. Subclasses implement
# ``run_character_action(user, obj, character, action=None)`` and keep their own
# ``capabilities`` / ``use_with_character`` routes, because those carry
# per-resource OpenAPI documentation.
class CharacterActionsMixin:

    def run_character_action(self, user, obj, character, action=None):
        raise NotImplementedError

    def _use_with_character(self, request):
        obj = self.get_object()
        serializer = UseWithCharacterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = self.run_character_action(
            request.user,
            obj,
            serializer.validated_data['character'],
            action=serializer.validated_data.get('action'),
        )
        return Response(self._build_character_response(result))

    def _use_with_fixed_character(self, character):
        obj = self.get_object()
        result = self.run_character_action(self.request.user, obj, character)
        return Response(self._build_character_response(result))

    @action(detail=True, methods=['post'], url_path='use-with-khota')
    def use_with_khota(self, request, pk=None):
        return self._use_with_fixed_character(StudentSourceInteraction.Character.KHOTA)

    @action(detail=True, methods=['post'], url_path='use-with-fahes')
    def use_with_fahes(self, request, pk=None):
        return self._use_with_fixed_character(StudentSourceInteraction.Character.FAHES)

    @action(detail=True, methods=['post'], url_path='use-with-rasheed')
    def use_with_rasheed(self, request, pk=None):
        return self._use_with_fixed_character(StudentSourceInteraction.Character.RASHEED)

    @action(detail=True, methods=['post'], url_path='use-with-kholasa')
    def use_with_kholasa(self, request, pk=None):
        return self._use_with_fixed_character(StudentSourceInteraction.Character.KHOLASA)

    @action(detail=True, methods=['post'], url_path='use-with-sada')
    def use_with_sada(self, request, pk=None):
        return self._use_with_fixed_character(StudentSourceInteraction.Character.SADA)

    def _build_character_response(self, result):
        payload = {key: value for key, value in result.items() if key not in _NESTED_RESULT_KEYS}

        ai_job = result.get('ai_job')
        if ai_job:
            payload['ai_job'] = AIJobSerializer(ai_job).data

        interaction = result.get('interaction')
        if interaction:
            payload['interaction'] = StudentSourceInteractionSerializer(interaction).data

        study_plan = result.get('study_plan')
        if study_plan:
            plan = get_user_study_plan_queryset(self.request.user).filter(id=study_plan.id).first()
            payload['study_plan'] = StudyPlanListSerializer(plan or study_plan).data

        quiz = result.get('quiz')
        if quiz:
            quiz = get_user_quiz_detail(self.request.user, quiz.id) or quiz
            payload['quiz'] = QuizListSerializer(quiz).data

        return payload
