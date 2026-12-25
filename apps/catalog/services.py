"""Catalogue business rules: category isolation, attaching, and moderation."""

from __future__ import annotations

from rest_framework.exceptions import ValidationError

from .models import (
    CatalogResource,
    CatalogSubject,
    CatalogSummary,
    CatalogTrack,
    ProjectCatalogLink,
)

TRACK_VALUES = frozenset(CatalogTrack.values)

_SOURCE_TYPE_BY_EXTENSION = {
    "pdf": "pdf",
    "txt": "text",
    "md": "text",
    "csv": "text",
    "doc": "document",
    "docx": "document",
    "ppt": "presentation",
    "pptx": "presentation",
    "mp3": "audio",
    "m4a": "audio",
    "wav": "audio",
}


def catalog_track_for_user(user) -> str:
    """The student's category as far as the catalogue is concerned.

    ``student_category`` is the explicit choice made on the simplified
    onboarding screen. Older profiles that predate it fall back to the
    faculty of their education stage (health faculties) or "school".
    """
    from apps.students.models import StudentProfile

    profile = (
        StudentProfile.objects.filter(user=user).select_related("education_stage").first()
    )
    if profile is None:
        return ""
    category = (profile.student_category or "").strip()
    if category:
        return category
    stage = profile.education_stage
    if stage is not None and stage.faculty in TRACK_VALUES:
        return stage.faculty
    if stage is not None:
        return "school"
    return ""


def catalog_available_track(user) -> str | None:
    """The track whose catalogue this user may see, or None (isolated)."""
    track = catalog_track_for_user(user)
    return track if track in TRACK_VALUES else None


def source_type_for_extension(extension: str) -> str:
    return _SOURCE_TYPE_BY_EXTENSION.get((extension or "").lower().lstrip("."), "other")


def attach_catalog_resources(*, user, project, catalog_subject: CatalogSubject, resource_ids: list[int]):
    """Attach the chosen hosted resources of a catalogue subject to a project.

    Creates one ``StudentSource`` per resource that *references* the shared
    catalogue file (no copy, no storage quota use for the student). The
    project keeps one accepted catalogue subject; attaching is idempotent.
    """
    from apps.sources.models import StudentSource

    if catalog_subject.track not in TRACK_VALUES or not catalog_subject.is_active:
        raise ValidationError({"subject_id": "This subject is not available."})

    wanted_ids = list(dict.fromkeys(resource_ids or []))
    if not wanted_ids:
        raise ValidationError({"resource_ids": "Choose at least one resource to add."})

    resources = list(
        CatalogResource.objects.filter(
            subject=catalog_subject, is_published=True, id__in=wanted_ids
        )
    )
    found_ids = {resource.id for resource in resources}
    if found_ids != set(wanted_ids):
        raise ValidationError({"resource_ids": "One or more resources are not available."})
    link_only = [resource for resource in resources if not resource.is_hosted]
    if link_only:
        raise ValidationError(
            {
                "resource_ids": (
                    "Some selected resources are official links only; upload your own copy "
                    "of them to use them with the AI."
                )
            }
        )
    resources.sort(key=lambda resource: wanted_ids.index(resource.id))

    accepted_elsewhere = (
        ProjectCatalogLink.objects.filter(project=project, status=ProjectCatalogLink.Status.ACCEPTED)
        .exclude(subject=catalog_subject)
        .first()
    )
    if accepted_elsewhere is not None:
        raise ValidationError(
            {"subject_id": "This project already follows another Damascus University subject."}
        )

    ProjectCatalogLink.objects.update_or_create(
        project=project,
        subject=catalog_subject,
        defaults={"status": ProjectCatalogLink.Status.ACCEPTED},
    )

    created_sources = []
    for resource in resources:
        metadata = {"catalog_resource": resource.id}
        if resource.sha256:
            metadata["sha256"] = resource.sha256
        source, created = StudentSource.objects.get_or_create(
            user=user,
            project=project,
            catalog_resource=resource,
            defaults={
                "subject": catalog_subject.subject or project.subject,
                "title": resource.title_ar or resource.title_en or catalog_subject.name_ar,
                "description": resource.description_ar or resource.description_en or "",
                "source_type": source_type_for_extension(resource.extension or resource.original_filename),
                "status": StudentSource.Status.UPLOADED,
                "file": "",
                "original_filename": resource.original_filename or "",
                "file_size": resource.file_size,
                "mime_type": resource.mime_type,
                "extension": resource.extension,
                "metadata": metadata,
            },
        )
        created_sources.append((source, created))

    if project.subject_id is None and catalog_subject.subject_id is not None:
        project.subject = catalog_subject.subject
        project.save(update_fields=["subject", "updated_at"])

    return created_sources


def record_catalog_summary_candidate(job, summary):
    """Queue a student's summary of a catalogue source for moderation.

    Called right after the Kholasa materializer saves ``summary``. Only
    catalogue-backed sources (a hosted catalogue resource or a student's own
    copy uploaded against one) qualify, so private uploads are never shared.
    """
    source = job.source if job.source_id else None
    resource = getattr(source, "catalog_resource", None) if source is not None else None
    if resource is None or summary is None:
        return None
    language = str((job.input_payload or {}).get("language") or "ar")[:5]
    if CatalogSummary.objects.filter(
        resource=resource, language=language, status=CatalogSummary.Status.APPROVED
    ).exists():
        return None
    if CatalogSummary.objects.filter(
        resource=resource,
        language=language,
        status=CatalogSummary.Status.PENDING,
        submitted_by=job.user,
    ).exists():
        return None
    return CatalogSummary.objects.create(
        subject=resource.subject,
        resource=resource,
        language=language,
        status=CatalogSummary.Status.PENDING,
        title=summary.title,
        short_summary=summary.short_summary,
        detailed_summary=summary.detailed_summary,
        key_points=summary.key_points,
        important_terms=summary.important_terms,
        covered_topics=summary.covered_topics,
        review_questions=summary.review_questions,
        limitations=summary.limitations,
        flashcards=summary.flashcards,
        source_references=summary.source_references,
        submitted_by=job.user,
        ai_job=job,
    )


def approve_catalog_summary(summary: CatalogSummary, reviewer, note: str = ""):
    from django.utils import timezone

    if summary.status == CatalogSummary.Status.APPROVED:
        return summary
    conflict = (
        CatalogSummary.objects.filter(
            resource_id=summary.resource_id,
            language=summary.language,
            status=CatalogSummary.Status.APPROVED,
        )
        .exclude(pk=summary.pk)
        .exists()
    )
    if conflict:
        raise ValidationError(
            "Another summary for this resource and language is already approved."
        )
    summary.status = CatalogSummary.Status.APPROVED
    summary.reviewed_by = reviewer
    summary.reviewed_at = timezone.now()
    if note:
        summary.review_note = note
    summary.save(update_fields=["status", "reviewed_by", "reviewed_at", "review_note", "updated_at"])
    return summary


def reject_catalog_summary(summary: CatalogSummary, reviewer, note: str = ""):
    from django.utils import timezone

    summary.status = CatalogSummary.Status.REJECTED
    summary.reviewed_by = reviewer
    summary.reviewed_at = timezone.now()
    if note:
        summary.review_note = note
    summary.save(update_fields=["status", "reviewed_by", "reviewed_at", "review_note", "updated_at"])
    return summary
