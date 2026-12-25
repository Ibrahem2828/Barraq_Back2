from __future__ import annotations

from rest_framework import serializers
from drf_spectacular.utils import extend_schema_field

from .models import CatalogResource, CatalogSubject, CatalogSummary


class CatalogSubjectBriefSerializer(serializers.ModelSerializer):
    prerequisite_ids = serializers.SerializerMethodField()

    class Meta:
        model = CatalogSubject
        fields = ("id", "slug", "name_ar", "name_en", "level", "order", "prerequisite_ids")

    def get_prerequisite_ids(self, obj: CatalogSubject) -> list[int]:
        return sorted(item.id for item in obj.prerequisites.all())


class CatalogSubjectMapSerializer(CatalogSubjectBriefSerializer):
    aliases = serializers.ListField(child=serializers.CharField(), read_only=True)
    resources_count = serializers.IntegerField(read_only=True, default=0)
    summaries_count = serializers.IntegerField(read_only=True, default=0)

    class Meta(CatalogSubjectBriefSerializer.Meta):
        fields = CatalogSubjectBriefSerializer.Meta.fields + (
            "aliases",
            "description_ar",
            "description_en",
            "resources_count",
            "summaries_count",
        )


class CatalogSummaryBriefSerializer(serializers.ModelSerializer):
    class Meta:
        model = CatalogSummary
        fields = ("id", "title", "short_summary", "language", "updated_at")


class CatalogResourceReadSerializer(serializers.ModelSerializer):
    is_hosted = serializers.BooleanField(read_only=True)
    approved_summaries = serializers.SerializerMethodField()
    approved_summary_count = serializers.SerializerMethodField()

    class Meta:
        model = CatalogResource
        fields = (
            "id",
            "kind",
            "title_ar",
            "title_en",
            "description_ar",
            "description_en",
            "is_hosted",
            "source_url",
            "edition",
            "order",
            "approved_summaries",
            "approved_summary_count",
        )

    def _summaries(self, obj: CatalogResource):
        prefetched = getattr(obj, "approved_summary_list", None)
        if prefetched is not None:
            return prefetched
        return obj.summaries.filter(status=CatalogSummary.Status.APPROVED).order_by("-updated_at")

    @extend_schema_field(CatalogSummaryBriefSerializer(many=True))
    def get_approved_summaries(self, obj: CatalogResource):
        return CatalogSummaryBriefSerializer(self._summaries(obj), many=True).data

    def get_approved_summary_count(self, obj: CatalogResource) -> int:
        return len(self._summaries(obj))


class CatalogSummaryReadSerializer(serializers.ModelSerializer):
    subject = CatalogSubjectBriefSerializer(read_only=True)
    resource_title = serializers.SerializerMethodField()
    resource_source_url = serializers.SerializerMethodField()

    class Meta:
        model = CatalogSummary
        fields = (
            "id",
            "subject",
            "resource",
            "resource_title",
            "resource_source_url",
            "language",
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

    def get_resource_title(self, obj: CatalogSummary) -> str:
        resource = obj.resource
        if resource is None:
            return ""
        return resource.title_ar or resource.title_en

    def get_resource_source_url(self, obj: CatalogSummary) -> str:
        resource = obj.resource
        return resource.source_url if resource is not None else ""


class ProjectCatalogAttachSerializer(serializers.Serializer):
    subject_id = serializers.IntegerField()
    resource_ids = serializers.ListField(child=serializers.IntegerField(), allow_empty=False, max_length=50)


class ProjectCatalogDismissSerializer(serializers.Serializer):
    subject_id = serializers.IntegerField()


class CatalogCurriculumSerializer(serializers.Serializer):
    track = serializers.CharField()
    track_name_ar = serializers.CharField()
    track_name_en = serializers.CharField()
    subjects = CatalogSubjectMapSerializer(many=True)


class CatalogSubjectDetailSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    slug = serializers.CharField()
    name_ar = serializers.CharField()
    name_en = serializers.CharField()
    level = serializers.IntegerField(allow_null=True)
    order = serializers.IntegerField()
    description_ar = serializers.CharField()
    description_en = serializers.CharField()
    source_url = serializers.CharField()
    track = serializers.CharField()
    prerequisites = CatalogSubjectBriefSerializer(many=True)
    unlocks = CatalogSubjectBriefSerializer(many=True)
    resources = CatalogResourceReadSerializer(many=True)


class ProjectCatalogSubjectSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    slug = serializers.CharField()
    name_ar = serializers.CharField()
    name_en = serializers.CharField()
    level = serializers.IntegerField(allow_null=True)
    description_ar = serializers.CharField()
    description_en = serializers.CharField()


class ProjectCatalogSuggestionSerializer(serializers.Serializer):
    subject = ProjectCatalogSubjectSerializer()
    resources = CatalogResourceReadSerializer(many=True)
    score = serializers.IntegerField()


class ProjectCatalogSuggestionResponseSerializer(serializers.Serializer):
    suggestion = ProjectCatalogSuggestionSerializer(allow_null=True)
    accepted_subject = CatalogSubjectBriefSerializer(allow_null=True, required=False)


class ProjectCatalogAttachResponseSerializer(serializers.Serializer):
    subject_id = serializers.IntegerField()
    added = serializers.ListField(child=serializers.IntegerField())
    existing = serializers.ListField(child=serializers.IntegerField())


class ProjectCatalogDismissResponseSerializer(serializers.Serializer):
    subject_id = serializers.IntegerField()
    status = serializers.CharField()
