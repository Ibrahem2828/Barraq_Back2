from __future__ import annotations

from django.db.models import Count, Prefetch, Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import permissions
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.projects.models import Project

from .matching import match_subject
from .models import CatalogResource, CatalogSubject, CatalogSummary, ProjectCatalogLink, TRACK_LABELS
from .serializers import (
    CatalogCurriculumSerializer,
    CatalogResourceReadSerializer,
    CatalogSubjectBriefSerializer,
    CatalogSubjectDetailSerializer,
    CatalogSubjectMapSerializer,
    CatalogSummaryReadSerializer,
    ProjectCatalogAttachResponseSerializer,
    ProjectCatalogAttachSerializer,
    ProjectCatalogDismissResponseSerializer,
    ProjectCatalogDismissSerializer,
    ProjectCatalogSuggestionResponseSerializer,
)
from .services import (
    attach_catalog_resources,
    catalog_available_track,
)


def _require_track(request) -> str:
    track = catalog_available_track(request.user)
    if track is None:
        # 403 (not an empty list): other categories must never learn what the
        # catalogue contains, and this user has no curriculum of their own.
        raise PermissionDenied("No university curriculum is available for this account.")
    return track


def _approved_summaries_prefetch():
    return Prefetch(
        "summaries",
        queryset=CatalogSummary.objects.filter(status=CatalogSummary.Status.APPROVED).order_by(
            "-updated_at", "-id"
        ),
        to_attr="approved_summary_list",
    )


@extend_schema(tags=["Catalog"], responses={200: CatalogCurriculumSerializer})
class CatalogCurriculumView(APIView):
    """The signed-in student's own faculty curriculum map (subjects + tree)."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        track = _require_track(request)
        subjects = (
            CatalogSubject.objects.filter(track=track, is_active=True)
            .annotate(
                resources_count=Count(
                    "resources", filter=Q(resources__is_published=True), distinct=True
                ),
                summaries_count=Count(
                    "summaries",
                    filter=Q(summaries__status=CatalogSummary.Status.APPROVED),
                    distinct=True,
                ),
            )
            .prefetch_related("prerequisites")
            .order_by("level", "order", "id")
        )
        name_ar, name_en = TRACK_LABELS.get(track, (track, track))
        return Response(
            {
                "track": track,
                "track_name_ar": name_ar,
                "track_name_en": name_en,
                "subjects": CatalogSubjectMapSerializer(subjects, many=True).data,
            }
        )


@extend_schema(tags=["Catalog"], responses={200: CatalogSubjectDetailSerializer})
class CatalogSubjectDetailView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, pk: int):
        track = _require_track(request)
        subject = get_object_or_404(
            CatalogSubject.objects.filter(track=track, is_active=True).prefetch_related(
                "prerequisites"
            ),
            pk=pk,
        )
        resources = (
            CatalogResource.objects.filter(subject=subject, is_published=True)
            .prefetch_related(_approved_summaries_prefetch())
            .order_by("order", "id")
        )
        unlocks = (
            subject.unlocks.filter(track=track, is_active=True)
            .prefetch_related("prerequisites")
            .order_by("level", "order", "id")
        )
        return Response(
            {
                "id": subject.id,
                "slug": subject.slug,
                "name_ar": subject.name_ar,
                "name_en": subject.name_en,
                "level": subject.level,
                "order": subject.order,
                "description_ar": subject.description_ar,
                "description_en": subject.description_en,
                "source_url": subject.source_url,
                "track": subject.track,
                "prerequisites": CatalogSubjectBriefSerializer(
                    subject.prerequisites.all(), many=True
                ).data,
                "unlocks": CatalogSubjectBriefSerializer(unlocks, many=True).data,
                "resources": CatalogResourceReadSerializer(resources, many=True).data,
            }
        )


@extend_schema(tags=["Catalog"], responses={200: CatalogSummaryReadSerializer})
class CatalogSummaryDetailView(APIView):
    """An approved student-generated summary, free to read for the same faculty."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, pk: int):
        track = _require_track(request)
        summary = get_object_or_404(
            CatalogSummary.objects.filter(
                status=CatalogSummary.Status.APPROVED,
                subject__track=track,
                subject__is_active=True,
            ).select_related("subject", "resource"),
            pk=pk,
        )
        return Response(CatalogSummaryReadSerializer(summary).data)


@extend_schema(
    tags=["Catalog"],
    responses={(200, "application/octet-stream"): OpenApiTypes.BINARY},
)
class CatalogResourceDownloadView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, pk: int):
        track = _require_track(request)
        resource = get_object_or_404(
            CatalogResource.objects.filter(subject__track=track, is_published=True),
            pk=pk,
        )
        if not resource.file:
            raise Http404
        response = FileResponse(
            resource.file.open("rb"),
            as_attachment=True,
            filename=resource.original_filename or f"catalog-resource-{resource.pk}",
            content_type=resource.mime_type or "application/octet-stream",
        )
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response


def _owned_project(request, public_id):
    return get_object_or_404(
        Project.objects.filter(owner=request.user, is_deleted=False),
        public_id=public_id,
    )


def _suggestion_payload(subject: CatalogSubject, score: int) -> dict:
    resources = (
        CatalogResource.objects.filter(subject=subject, is_published=True)
        .prefetch_related(_approved_summaries_prefetch())
        .order_by("order", "id")
    )
    return {
        "subject": {
            "id": subject.id,
            "slug": subject.slug,
            "name_ar": subject.name_ar,
            "name_en": subject.name_en,
            "level": subject.level,
            "description_ar": subject.description_ar,
            "description_en": subject.description_en,
        },
        "resources": CatalogResourceReadSerializer(resources, many=True).data,
        "score": score,
    }


@extend_schema(tags=["Catalog"], responses={200: ProjectCatalogSuggestionResponseSerializer})
class ProjectCatalogSuggestionView(APIView):
    """Offer the matching Damascus University subject for this project's folder name."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, public_id):
        project = _owned_project(request, public_id)
        track = catalog_available_track(request.user)
        if track is None:
            return Response({"suggestion": None})

        accepted = (
            ProjectCatalogLink.objects.filter(project=project, status=ProjectCatalogLink.Status.ACCEPTED)
            .select_related("subject")
            .first()
        )
        if accepted is not None:
            return Response(
                {
                    "suggestion": None,
                    "accepted_subject": CatalogSubjectBriefSerializer(accepted.subject).data,
                }
            )

        subjects = list(
            CatalogSubject.objects.filter(track=track, is_active=True).prefetch_related("prerequisites")
        )
        best_subject, best_score = None, 0
        titles = [project.title]
        if project.subject_id and getattr(project, "subject", None) is not None:
            titles.append(project.subject.name)
        for title in titles:
            subject, score = match_subject(title or "", subjects)
            if subject is not None and score > best_score:
                best_subject, best_score = subject, score
        if best_subject is None:
            return Response({"suggestion": None})

        if ProjectCatalogLink.objects.filter(
            project=project, subject=best_subject, status=ProjectCatalogLink.Status.DISMISSED
        ).exists():
            return Response({"suggestion": None})

        ProjectCatalogLink.objects.get_or_create(
            project=project,
            subject=best_subject,
            defaults={"status": ProjectCatalogLink.Status.SUGGESTED},
        )
        return Response({"suggestion": _suggestion_payload(best_subject, best_score)})


@extend_schema(
    tags=["Catalog"],
    request=ProjectCatalogAttachSerializer,
    responses={200: ProjectCatalogAttachResponseSerializer},
)
class ProjectCatalogAttachView(APIView):
    """Attach the chosen resources of a catalogue subject to the student's project."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, public_id):
        project = _owned_project(request, public_id)
        track = _require_track(request)
        serializer = ProjectCatalogAttachSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        subject = get_object_or_404(
            CatalogSubject, pk=serializer.validated_data["subject_id"], track=track, is_active=True
        )
        created = attach_catalog_resources(
            user=request.user,
            project=project,
            catalog_subject=subject,
            resource_ids=serializer.validated_data["resource_ids"],
        )
        return Response(
            {
                "subject_id": subject.id,
                "added": [source.id for source, was_created in created if was_created],
                "existing": [source.id for source, was_created in created if not was_created],
            },
            status=200,
        )


@extend_schema(
    tags=["Catalog"],
    request=ProjectCatalogDismissSerializer,
    responses={200: ProjectCatalogDismissResponseSerializer},
)
class ProjectCatalogDismissView(APIView):
    """Remember that the student declined the suggestion for this project."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, public_id):
        project = _owned_project(request, public_id)
        serializer = ProjectCatalogDismissSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        track = catalog_available_track(request.user)
        subject = get_object_or_404(
            CatalogSubject.objects.filter(track=track) if track else CatalogSubject.objects.none(),
            pk=serializer.validated_data["subject_id"],
        )
        link, created = ProjectCatalogLink.objects.get_or_create(
            project=project, subject=subject, defaults={"status": ProjectCatalogLink.Status.DISMISSED}
        )
        if not created and link.status == ProjectCatalogLink.Status.SUGGESTED:
            link.status = ProjectCatalogLink.Status.DISMISSED
            link.save(update_fields=["status", "updated_at"])
        return Response({"subject_id": subject.id, "status": link.status})
