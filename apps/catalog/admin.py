import hashlib
import mimetypes
from pathlib import Path

from django.contrib import admin, messages
from rest_framework.exceptions import ValidationError

from .models import CatalogResource, CatalogSubject, CatalogSummary, ProjectCatalogLink
from .services import approve_catalog_summary, reject_catalog_summary


@admin.register(CatalogSubject)
class CatalogSubjectAdmin(admin.ModelAdmin):
    list_display = ("id", "track", "name_ar", "name_en", "level", "order", "is_active")
    list_filter = ("track", "level", "is_active")
    search_fields = ("name_ar", "name_en", "slug")
    filter_horizontal = ("prerequisites",)
    ordering = ("track", "level", "order")


@admin.register(CatalogResource)
class CatalogResourceAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "subject",
        "kind",
        "title_ar",
        "is_hosted",
        "is_published",
        "edition",
        "order",
    )
    list_filter = ("subject__track", "kind", "is_published")
    search_fields = ("title_ar", "title_en", "source_url", "subject__name_ar")
    raw_id_fields = ("subject",)

    @admin.display(boolean=True, description="Hosted file")
    def is_hosted(self, obj):
        return bool(obj.file)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if not obj.file:
            return
        changed = []
        name = Path(obj.file.name).name
        if not obj.original_filename:
            obj.original_filename = name[:255]
            changed.append("original_filename")
        if not obj.extension:
            obj.extension = Path(name).suffix.lower().lstrip(".")[:20]
            changed.append("extension")
        if not obj.mime_type:
            obj.mime_type = (mimetypes.guess_type(name)[0] or "application/octet-stream")[:120]
            changed.append("mime_type")
        if not obj.file_size:
            obj.file_size = obj.file.size
            changed.append("file_size")
        if not obj.sha256:
            digest = hashlib.sha256()
            with obj.file.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            obj.sha256 = digest.hexdigest()
            changed.append("sha256")
        if changed:
            obj.save(update_fields=[*changed, "updated_at"])


@admin.register(CatalogSummary)
class CatalogSummaryAdmin(admin.ModelAdmin):
    """Review queue for student-generated summaries of curated resources."""

    list_display = (
        "id",
        "status",
        "title",
        "subject",
        "resource",
        "language",
        "submitted_by",
        "created_at",
        "reviewed_by",
    )
    list_filter = ("status", "language", "subject__track")
    search_fields = ("title", "short_summary", "submitted_by__email")
    readonly_fields = (
        "subject",
        "resource",
        "language",
        "submitted_by",
        "ai_job",
        "reviewed_by",
        "reviewed_at",
        "title",
        "short_summary",
        "detailed_summary",
        "key_points",
        "important_terms",
        "covered_topics",
        "review_questions",
        "limitations",
        "flashcards",
        "source_references",
        "created_at",
        "updated_at",
    )
    actions = ("approve_selected", "reject_selected")

    def has_add_permission(self, request):
        return False

    @admin.action(description="Approve selected summaries and publish them to students")
    def approve_selected(self, request, queryset):
        approved, skipped = 0, 0
        for summary in queryset:
            try:
                approve_catalog_summary(summary, request.user, note="Approved from the review queue.")
                approved += 1
            except ValidationError as exc:
                skipped += 1
                self.message_user(
                    request,
                    f"#{summary.id}: {' '.join(str(detail) for detail in exc.detail)}",
                    level=messages.WARNING,
                )
        self.message_user(request, f"Approved {approved}, skipped {skipped}.", level=messages.SUCCESS)

    @admin.action(description="Reject selected summaries")
    def reject_selected(self, request, queryset):
        rejected = 0
        for summary in queryset.exclude(status=CatalogSummary.Status.REJECTED):
            reject_catalog_summary(summary, request.user)
            rejected += 1
        self.message_user(request, f"Rejected {rejected}.", level=messages.SUCCESS)


@admin.register(ProjectCatalogLink)
class ProjectCatalogLinkAdmin(admin.ModelAdmin):
    list_display = ("id", "project", "subject", "status", "updated_at")
    list_filter = ("status", "subject__track")
    raw_id_fields = ("project", "subject")
