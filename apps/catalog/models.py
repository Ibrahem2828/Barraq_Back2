from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.common.models import BaseModel


class CatalogTrack(models.TextChoices):
    """The student categories a curriculum exists for.

    Only the three medical faculties are launched for now; the school and
    "other" categories are intentionally absent, so they get no catalogue
    rows at all (the APIs answer 403 instead of leaking other tracks).
    """

    MEDICINE = "medicine", "Medicine"
    PHARMACY = "pharmacy", "Pharmacy"
    DENTISTRY = "dentistry", "Dentistry"


TRACK_LABELS = {
    CatalogTrack.MEDICINE: ("طب بشري", "Medicine"),
    CatalogTrack.PHARMACY: ("صيدلة", "Pharmacy"),
    CatalogTrack.DENTISTRY: ("طب أسنان", "Dentistry"),
}


def catalog_resource_upload_to(instance, filename):
    extension = Path(filename).suffix.lower()
    return f"catalog/resources/{instance.subject_id}/{uuid4().hex}{extension}"


class CatalogSubject(BaseModel):
    """One subject of a Damascus University faculty curriculum.

    ``level`` is the study year the official plan places the subject in. It
    orders the curriculum map only -- a student never picks a year and can
    open any subject of their faculty. ``prerequisites`` is the promotion
    tree (a subject -> the subjects it builds on).
    """

    track = models.CharField(max_length=20, choices=CatalogTrack.choices, db_index=True)
    name_ar = models.CharField(max_length=160)
    name_en = models.CharField(max_length=160, blank=True)
    slug = models.SlugField(max_length=120, unique=True)
    aliases = models.JSONField(default=list, blank=True)
    level = models.PositiveSmallIntegerField(null=True, blank=True, db_index=True)
    order = models.PositiveSmallIntegerField(default=0)
    description_ar = models.TextField(blank=True)
    description_en = models.TextField(blank=True)
    source_url = models.URLField(max_length=500, blank=True)
    # The existing subjects.Subject this catalogue entry maps to. The AI
    # flows (Khota plans, Fahes quizzes) still take a Subject, so attaching a
    # catalogue subject keeps them working without changing their contract.
    subject = models.ForeignKey(
        "subjects.Subject",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="catalog_subjects",
    )
    prerequisites = models.ManyToManyField(
        "self",
        symmetrical=False,
        blank=True,
        related_name="unlocks",
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("track", "level", "order", "id")
        constraints = [
            models.UniqueConstraint(fields=("track", "name_ar"), name="unique_catalog_subject_name_per_track"),
        ]
        indexes = [
            models.Index(fields=("track", "is_active", "level", "order"), name="catalog_subject_map_idx"),
        ]

    def __str__(self):
        return f"{self.name_ar} ({self.track})"


class CatalogResource(BaseModel):
    """A curated resource linked to a catalogue subject.

    Two shapes share one table:
    - hosted: a file stored once by the platform (``file`` set) and attachable
      to any student's project by reference (no copy per student).
    - link-only: an official reference we point to (``file`` empty), e.g. a
      Damascus University repository item. The student can read the link, see
      approved summaries, or upload their own copy to interact with the AI.
    """

    class Kind(models.TextChoices):
        BOOK = "book", "Book"
        LECTURE = "lecture", "Lecture"
        NOTES = "notes", "Notes"
        LINK = "link", "Official link"
        OTHER = "other", "Other"

    subject = models.ForeignKey(CatalogSubject, on_delete=models.CASCADE, related_name="resources")
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.OTHER)
    title_ar = models.CharField(max_length=255)
    title_en = models.CharField(max_length=255, blank=True)
    description_ar = models.TextField(blank=True)
    description_en = models.TextField(blank=True)
    file = models.FileField(upload_to=catalog_resource_upload_to, blank=True, default="")
    original_filename = models.CharField(max_length=255, blank=True)
    file_size = models.PositiveBigIntegerField(default=0)
    mime_type = models.CharField(max_length=120, blank=True)
    extension = models.CharField(max_length=20, blank=True)
    sha256 = models.CharField(max_length=64, blank=True)
    source_url = models.URLField(max_length=500, blank=True)
    edition = models.CharField(max_length=120, blank=True)
    is_published = models.BooleanField(default=True)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ("subject", "order", "id")
        indexes = [
            models.Index(fields=("subject", "is_published", "order"), name="catalog_resource_subject_idx"),
        ]

    @property
    def is_hosted(self) -> bool:
        return bool(self.file)

    def __str__(self):
        return self.title_ar or self.title_en


class CatalogSummary(BaseModel):
    """A student-generated summary of a catalogue resource, awaiting review.

    Flow (owner's rule): we never generate summaries ourselves. A student
    generates one on a catalogue resource; the materialized result is stored
    here as ``pending``. A reviewer (Django admin) validates it and flips it
    to ``approved``. Only approved summaries are visible to other students
    of the same faculty, and reading them is free (no AI job, no tokens).
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending review"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    subject = models.ForeignKey(CatalogSubject, on_delete=models.CASCADE, related_name="summaries")
    resource = models.ForeignKey(
        CatalogResource,
        on_delete=models.CASCADE,
        related_name="summaries",
        null=True,
        blank=True,
    )
    language = models.CharField(max_length=5, default="ar")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True)
    title = models.CharField(max_length=255)
    short_summary = models.TextField(blank=True)
    detailed_summary = models.TextField(blank=True)
    key_points = models.JSONField(default=list, blank=True)
    important_terms = models.JSONField(default=list, blank=True)
    covered_topics = models.JSONField(default=list, blank=True)
    review_questions = models.JSONField(default=list, blank=True)
    limitations = models.JSONField(default=list, blank=True)
    flashcards = models.JSONField(default=list, blank=True)
    source_references = models.JSONField(default=list, blank=True)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="catalog_summary_submissions",
    )
    ai_job = models.ForeignKey(
        "ai_integration.AIJob",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="catalog_summary_candidates",
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="catalog_summary_reviews",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True)

    class Meta:
        ordering = ("-created_at", "-id")
        constraints = [
            models.UniqueConstraint(
                fields=("resource", "language"),
                condition=Q(status="approved"),
                name="one_approved_catalog_summary_per_resource_language",
            ),
        ]
        indexes = [
            models.Index(fields=("subject", "status"), name="catalog_sum_subj_status_idx"),
            models.Index(fields=("resource", "status"), name="catalog_sum_res_status_idx"),
        ]

    def __str__(self):
        return f"[{self.status}] {self.title}"


class ProjectCatalogLink(BaseModel):
    """The state of the "add this catalogue subject to the project?" offer.

    One project keeps at most one accepted catalogue subject (the project is
    the student's folder for that subject). ``dismissed`` remembers a refusal
    so the suggestion is not shown again for the same project.
    """

    class Status(models.TextChoices):
        SUGGESTED = "suggested", "Suggested"
        ACCEPTED = "accepted", "Accepted"
        DISMISSED = "dismissed", "Dismissed"

    project = models.ForeignKey("projects.Project", on_delete=models.CASCADE, related_name="catalog_links")
    subject = models.ForeignKey(CatalogSubject, on_delete=models.CASCADE, related_name="project_links")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SUGGESTED)

    class Meta:
        ordering = ("-updated_at", "-id")
        constraints = [
            models.UniqueConstraint(fields=("project", "subject"), name="unique_project_catalog_subject"),
            models.UniqueConstraint(
                fields=("project",),
                condition=Q(status="accepted"),
                name="one_accepted_catalog_subject_per_project",
            ),
        ]

    def __str__(self):
        return f"{self.project_id} -> {self.subject_id} ({self.status})"
