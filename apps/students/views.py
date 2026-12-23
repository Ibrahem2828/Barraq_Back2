from collections.abc import Sequence

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, permissions, status
from rest_framework.permissions import BasePermission
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.projects.stage_projects import ensure_stage_projects

from apps.common.pagination import StandardResultsSetPagination

from .health_reference import reference
from .models import StudentExam, StudentProfile
from .serializers import StudentExamSerializer, StudentProfileSerializer, StudentProfileSetupSerializer


class StudentProfileObjectMixin:
    permission_classes: Sequence[type[BasePermission]] = [permissions.IsAuthenticated]

    def get_object(self):
        profile, _ = StudentProfile.objects.get_or_create(user=self.request.user)
        return profile


@extend_schema(tags=['Students'])
class StudentProfileSetupView(generics.CreateAPIView):
    serializer_class = StudentProfileSetupSerializer
    permission_classes = [permissions.IsAuthenticated]

    def create(self, request, *args, **kwargs):
        profile, created = StudentProfile.objects.get_or_create(user=request.user)
        serializer = self.get_serializer(profile, data=request.data)
        serializer.is_valid(raise_exception=True)
        profile = serializer.save(is_setup_completed=True)
        # One ready project per subject of the chosen stage (e.g. بكالوريا).
        ensure_stage_projects(request.user)
        response_serializer = StudentProfileSerializer(profile)
        status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
        return Response(response_serializer.data, status=status_code)


@extend_schema(tags=['Students'])
class StudentProfileDetailView(StudentProfileObjectMixin, generics.RetrieveUpdateAPIView):  # type: ignore[misc]
    serializer_class = StudentProfileSerializer
    http_method_names = ['get', 'patch', 'head', 'options']

    def perform_update(self, serializer):
        serializer.save()
        # Changing the stage gives the new stage's projects; existing ones stay.
        ensure_stage_projects(self.request.user)


MAX_EXAMS_PER_STUDENT = 50


def _is_students_subject(user, subject) -> bool:
    if subject.user_subjects.filter(user=user).exists():
        return True
    profile = StudentProfile.objects.filter(user=user).first()
    return bool(profile and profile.education_stage_id == subject.education_stage_id)


@extend_schema(tags=['Students'])
class StudentExamListCreateView(generics.ListCreateAPIView):
    serializer_class = StudentExamSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = StandardResultsSetPagination

    def get_queryset(self):
        return StudentExam.objects.filter(user=self.request.user).select_related('subject')

    def perform_create(self, serializer):
        if StudentExam.objects.filter(user=self.request.user).count() >= MAX_EXAMS_PER_STUDENT:
            raise ValidationError({'detail': 'Too many exams.'})
        subject = serializer.validated_data.get('subject')
        if subject is not None and not _is_students_subject(self.request.user, subject):
            raise ValidationError({'subject': 'Subject is not one of yours.'})
        serializer.save(user=self.request.user)


@extend_schema(tags=['Students'])
class StudentExamDestroyView(generics.DestroyAPIView):
    serializer_class = StudentExamSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return StudentExam.objects.filter(user=self.request.user)


@extend_schema(
    tags=['Students'],
    parameters=[OpenApiParameter(name='faculty', type=str, enum=['medicine', 'pharmacy', 'dentistry'])],
    responses={200: OpenApiTypes.OBJECT},
)
class HealthReferenceView(APIView):
    """Glossary and drug-class tables for health-faculty students (study aid, not clinical)."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        faculty = request.query_params.get('faculty') or None
        if faculty not in (None, 'medicine', 'pharmacy', 'dentistry'):
            raise ValidationError({'faculty': 'Unknown faculty.'})
        return Response(reference(faculty))
