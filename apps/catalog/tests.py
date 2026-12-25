import hashlib
import tempfile
import time

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from rest_framework.exceptions import ValidationError
from rest_framework.test import APITestCase

from apps.ai_integration.materializers import materialize_job
from apps.ai_integration.models import AIJob
from apps.ai_integration.security import make_service_signature
from apps.ai_integration.services import content_sha256
from apps.catalog.models import CatalogResource, CatalogSubject, CatalogSummary, ProjectCatalogLink
from apps.catalog.services import approve_catalog_summary, reject_catalog_summary
from apps.projects.models import Project
from apps.sources.models import StudentSource
from apps.students.models import StudentProfile
from apps.summaries.models import Summary
from apps.subjects.models import EducationStage

User = get_user_model()

PDF_BYTES = b"%PDF-1.4\n% catalog resource test bytes\n"


@override_settings(
    ALLOWED_HOSTS=["testserver", "localhost", "127.0.0.1"],
    BARAQ_SERVICE_ID="baraq-django",
    BARAQ_HMAC_CURRENT_KEY_ID="django-current",
    BARAQ_HMAC_KEYS_JSON='{"django-current":"test-hmac-secret"}',
    BARAQ_HMAC_ALLOWED_SERVICES=["baraq-ai-service"],
    BARAQ_HMAC_MAX_CLOCK_SKEW_SECONDS=300,
    BARAQ_HMAC_NONCE_TTL_SECONDS=600,
)
class CatalogApiTests(APITestCase):
    def setUp(self):
        self.media_override = override_settings(MEDIA_ROOT=tempfile.mkdtemp())
        self.media_override.enable()
        self.addCleanup(self.media_override.disable)
        self.user = User.objects.create_user(
            email="med@example.com", password="StrongPass123!", full_name="Med Student"
        )
        self.other_user = User.objects.create_user(
            email="other@example.com", password="StrongPass123!", full_name="Other Student"
        )
        self.client.force_authenticate(user=self.user)

    def _setup(self, user, category, **extra):
        self.client.force_authenticate(user=user)
        response = self.client.post(
            reverse("student-setup-profile"),
            {"student_category": category, **extra},
            format="json",
        )
        return response

    def _medicine_subject(self):
        return CatalogSubject.objects.filter(track="medicine", is_active=True).prefetch_related(
            "prerequisites"
        ).first()

    def _hosted_resource(self, subject):
        digest = hashlib.sha256(PDF_BYTES).hexdigest()
        return CatalogResource.objects.create(
            subject=subject,
            kind=CatalogResource.Kind.BOOK,
            title_ar="كتاب المراجع",
            file=SimpleUploadedFile("book.pdf", PDF_BYTES, content_type="application/pdf"),
            original_filename="book.pdf",
            file_size=len(PDF_BYTES),
            mime_type="application/pdf",
            extension="pdf",
            sha256=digest,
            is_published=True,
            order=1,
        )

    def _internal_headers(self, method, target, nonce="catalog-test-nonce"):
        headers = make_service_signature(
            method=method,
            target=target,
            body=b"",
            timestamp=int(time.time()),
            nonce=nonce,
            service="baraq-ai-service",
            key_id="django-current",
        )
        return {f"HTTP_{name.upper().replace('-', '_')}": value for name, value in headers.items()}

    # -- onboarding ---------------------------------------------------------

    def test_university_onboarding_never_asks_for_study_year(self):
        response = self._setup(self.user, "medicine", study_goal="become a doctor")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["student_category"], "medicine")
        self.assertEqual(response.data["faculty"], "medicine")
        self.assertIsNone(response.data["education_stage"])
        self.assertIsNone(response.data["study_year"])
        self.assertTrue(response.data["is_setup_completed"])

        profile = StudentProfile.objects.get(user=self.user)
        self.assertIsNone(profile.education_stage_id)
        self.assertEqual(profile.student_category, "medicine")

    def test_other_category_is_stored_without_stage_or_grade(self):
        response = self._setup(self.user, "other", grade_level="whatever")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["student_category"], "other")
        self.assertEqual(response.data["faculty"], "")
        self.assertEqual(response.data["grade_level"], "")
        self.assertIsNone(response.data["education_stage"])
        self.assertEqual(self.client.get(reverse("catalog-curriculum")).status_code, 403)

    def test_school_baccalaureate_requires_branch_and_maps_stage(self):
        bad = self._setup(self.user, "school", grade_level="baccalaureate")
        self.assertEqual(bad.status_code, 400)
        self.assertIn("school_branch", bad.data)

        ok = self._setup(
            self.user, "school", grade_level="baccalaureate", school_branch="scientific"
        )
        # Setup re-runs on the profile the failed attempt created, so 200.
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.data["student_category"], "school")
        self.assertEqual(ok.data["school_branch"], "scientific")
        self.assertEqual(ok.data["education_stage_name"], "بكالوريا")
        # School students have no university catalogue yet.
        self.assertEqual(self.client.get(reverse("catalog-curriculum")).status_code, 403)

        grade_11 = self._setup(self.user, "school", grade_level="11")
        self.assertEqual(grade_11.status_code, 200)
        self.assertEqual(grade_11.data["education_stage_name"], "الثانوية")
        self.assertEqual(grade_11.data["school_branch"], "")

    def test_legacy_payload_with_stage_still_works(self):
        stage = EducationStage.objects.get(faculty="pharmacy", study_year=2)
        response = self.client.post(
            reverse("student-setup-profile"),
            {"education_stage": stage.id, "grade_level": "2"},
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["student_category"], "pharmacy")
        self.assertEqual(response.data["faculty"], "pharmacy")

    # -- curriculum isolation ------------------------------------------------

    def test_curriculum_map_is_scoped_to_the_students_faculty(self):
        self._setup(self.user, "medicine")
        response = self.client.get(reverse("catalog-curriculum"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["track"], "medicine")
        subjects = response.data["subjects"]
        self.assertEqual(
            len(subjects), CatalogSubject.objects.filter(track="medicine", is_active=True).count()
        )
        self.assertTrue(any(item["prerequisite_ids"] for item in subjects))
        self.assertTrue(all("slug" in item and "level" in item for item in subjects))

        self._setup(self.other_user, "pharmacy")
        self.client.force_authenticate(user=self.other_user)
        pharmacy = self.client.get(reverse("catalog-curriculum"))
        self.assertEqual(pharmacy.data["track"], "pharmacy")
        self.assertEqual(
            len(pharmacy.data["subjects"]),
            CatalogSubject.objects.filter(track="pharmacy", is_active=True).count(),
        )
        self.assertNotEqual(
            {item["id"] for item in subjects}, {item["id"] for item in pharmacy.data["subjects"]}
        )

    def test_other_tracks_profiles_are_isolated_everywhere(self):
        medicine_subject = CatalogSubject.objects.filter(track="medicine").first()
        pharmacy_subject = CatalogSubject.objects.filter(track="pharmacy").first()
        resource = self._hosted_resource(medicine_subject)

        self._setup(self.user, "medicine")
        self.assertEqual(
            self.client.get(reverse("catalog-subject-detail", args=[medicine_subject.id])).status_code,
            200,
        )
        # A medicine student cannot open a pharmacy subject or a pharmacy resource.
        self.assertEqual(
            self.client.get(reverse("catalog-subject-detail", args=[pharmacy_subject.id])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("catalog-resource-download", args=[resource.id])).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(
                reverse("catalog-subject-detail", args=[medicine_subject.id])
            ).data["resources"][0]["is_hosted"] in (True, False),
            True,
        )

        self._setup(self.other_user, "dentistry")
        self.client.force_authenticate(user=self.other_user)
        self.assertEqual(
            self.client.get(reverse("catalog-subject-detail", args=[medicine_subject.id])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("catalog-resource-download", args=[resource.id])).status_code,
            404,
        )

        self._setup(self.other_user, "other")
        self.client.force_authenticate(user=self.other_user)
        self.assertEqual(self.client.get(reverse("catalog-curriculum")).status_code, 403)
        self.assertEqual(
            self.client.get(reverse("catalog-subject-detail", args=[medicine_subject.id])).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(reverse("catalog-resource-download", args=[resource.id])).status_code,
            403,
        )

    # -- project suggestion + attach + AI hooks ------------------------------

    def test_project_name_suggestion_attach_and_shared_file_hooks(self):
        self._setup(self.user, "medicine")
        subject = CatalogSubject.objects.get(track="medicine", name_ar="الفيزيولوجيا")
        hosted = self._hosted_resource(subject)
        link_only = subject.resources.filter(file="").first()
        self.assertIsNotNone(link_only)

        project = Project.objects.create(owner=self.user, title="الفيزيولوجيا")
        suggestion = self.client.get(
            reverse("project-catalog-suggestion", kwargs={"public_id": project.public_id})
        )
        self.assertEqual(suggestion.status_code, 200)
        self.assertEqual(suggestion.data["suggestion"]["subject"]["id"], subject.id)
        resources = suggestion.data["suggestion"]["resources"]
        self.assertEqual(
            {item["id"]: item["is_hosted"] for item in resources}[hosted.id], True
        )
        self.assertIn(link_only.id, {item["id"] for item in resources})
        self.assertTrue(
            ProjectCatalogLink.objects.filter(
                project=project, subject=subject, status=ProjectCatalogLink.Status.SUGGESTED
            ).exists()
        )

        # Link-only resources cannot be attached: the student uploads their own copy instead.
        bad = self.client.post(
            reverse("project-catalog-attach", kwargs={"public_id": project.public_id}),
            {"subject_id": subject.id, "resource_ids": [hosted.id, link_only.id]},
            format="json",
        )
        self.assertEqual(bad.status_code, 400)

        attached = self.client.post(
            reverse("project-catalog-attach", kwargs={"public_id": project.public_id}),
            {"subject_id": subject.id, "resource_ids": [hosted.id]},
            format="json",
        )
        self.assertEqual(attached.status_code, 200)
        self.assertEqual(len(attached.data["added"]), 1)
        source = StudentSource.objects.get(pk=attached.data["added"][0])
        self.assertFalse(bool(source.file))
        self.assertEqual(source.catalog_resource_id, hosted.id)
        self.assertEqual(source.title, hosted.title_ar)
        self.assertEqual(source.project_id, project.id)

        # Attaching again is idempotent (no duplicate source, no copy).
        again = self.client.post(
            reverse("project-catalog-attach", kwargs={"public_id": project.public_id}),
            {"subject_id": subject.id, "resource_ids": [hosted.id]},
            format="json",
        )
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.data["added"], [])
        self.assertEqual(again.data["existing"], [source.id])
        self.assertEqual(StudentSource.objects.filter(catalog_resource=hosted).count(), 1)

        # Detail serializer exposes the shared catalogue download URL.
        detail = self.client.get(reverse("student-source-detail", args=[source.id]))
        self.assertEqual(detail.status_code, 200)
        self.assertIn(
            reverse("catalog-resource-download", args=[hosted.id]), detail.data["file_url"]
        )
        self.assertEqual(detail.data["catalog_resource"], hosted.id)
        self.assertEqual(
            self.client.get(reverse("student-source-download", args=[source.id])).status_code,
            200,
        )

        # After accepting, the suggestion endpoint reports the accepted subject.
        after = self.client.get(
            reverse("project-catalog-suggestion", kwargs={"public_id": project.public_id})
        )
        self.assertIsNone(after.data["suggestion"])
        self.assertEqual(after.data["accepted_subject"]["id"], subject.id)

        # Checksums, manifest and download all transparently read the catalogue file.
        digest = hashlib.sha256(PDF_BYTES).hexdigest()
        self.assertEqual(content_sha256(source), digest)
        manifest_url = reverse("ai-source-manifest", args=[source.id])
        download_url = reverse("ai-source-download", args=[source.id])
        manifest_query = f"{manifest_url}?user_id={self.user.id}"
        manifest = self.client.get(
            manifest_query,
            **self._internal_headers("GET", manifest_query),
        )
        self.assertEqual(manifest.status_code, 200)
        self.assertEqual(manifest.data["content_sha256"], digest)
        self.assertEqual(manifest.data["size_bytes"], len(PDF_BYTES))
        self.assertTrue(manifest.data["metadata"]["has_file"])
        download_query = f"{download_url}?user_id={self.user.id}"
        download = self.client.get(
            download_query,
            **self._internal_headers("GET", download_query, nonce="catalog-dl-nonce"),
        )
        self.assertEqual(download.status_code, 200)
        self.assertEqual(b"".join(download.streaming_content), PDF_BYTES)

    def test_uploading_own_copy_can_tag_a_link_only_catalog_resource(self):
        self._setup(self.user, "medicine")
        subject = CatalogSubject.objects.get(track="medicine", name_ar="الفيزيولوجيا")
        link_only = subject.resources.filter(file="").first()
        project = Project.objects.create(owner=self.user, title="الفيزيولوجيا")
        upload = SimpleUploadedFile("my-physio.pdf", PDF_BYTES, content_type="application/pdf")
        response = self.client.post(
            reverse("student-source-list"),
            {
                "title": "نسختي من الفيزيولوجيا",
                "project": str(project.public_id),
                "catalog_resource": str(link_only.id),
                "file": upload,
            },
            format="multipart",
        )
        self.assertEqual(response.status_code, 201)
        source = StudentSource.objects.get(pk=response.data["id"])
        self.assertEqual(source.catalog_resource_id, link_only.id)
        self.assertTrue(bool(source.file))
        self.assertEqual(source.subject_id, subject.subject_id)

        # Another faculty cannot tag their upload with this faculty's resource.
        self._setup(self.other_user, "pharmacy")
        self.client.force_authenticate(user=self.other_user)
        other_project = Project.objects.create(owner=self.other_user, title="صيدلة")
        other_upload = SimpleUploadedFile("pharm.pdf", PDF_BYTES, content_type="application/pdf")
        bad = self.client.post(
            reverse("student-source-list"),
            {
                "title": "محاولة",
                "project": str(other_project.public_id),
                "catalog_resource": str(link_only.id),
                "file": other_upload,
            },
            format="multipart",
        )
        self.assertEqual(bad.status_code, 400)

    def test_declining_the_suggestion_hides_it_for_that_project(self):
        self._setup(self.user, "medicine")
        subject = CatalogSubject.objects.get(track="medicine", name_ar="الفيزيولوجيا")
        project = Project.objects.create(owner=self.user, title="الفيزيولوجيا")
        url = reverse("project-catalog-suggestion", kwargs={"public_id": project.public_id})
        first = self.client.get(url)
        self.assertIsNotNone(first.data["suggestion"])

        dismissed = self.client.post(
            reverse("project-catalog-dismiss", kwargs={"public_id": project.public_id}),
            {"subject_id": subject.id},
            format="json",
        )
        self.assertEqual(dismissed.status_code, 200)
        self.assertEqual(dismissed.data["status"], "dismissed")
        self.assertIsNone(self.client.get(url).data["suggestion"])

        # Another project can still be offered the subject.
        second_project = Project.objects.create(owner=self.user, title="فسيولوجيا")
        second = self.client.get(
            reverse("project-catalog-suggestion", kwargs={"public_id": second_project.public_id})
        )
        self.assertEqual(second.data["suggestion"]["subject"]["id"], subject.id)

    def test_other_category_never_gets_a_suggestion(self):
        self._setup(self.user, "other")
        project = Project.objects.create(owner=self.user, title="الفيزيولوجيا")
        response = self.client.get(
            reverse("project-catalog-suggestion", kwargs={"public_id": project.public_id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data["suggestion"])
        attach = self.client.post(
            reverse("project-catalog-attach", kwargs={"public_id": project.public_id}),
            {"subject_id": CatalogSubject.objects.first().id, "resource_ids": [1]},
            format="json",
        )
        self.assertEqual(attach.status_code, 403)

    # -- student-generated summaries -----------------------------------------

    def test_student_summary_becomes_pending_candidate_and_admin_approves_it(self):
        self._setup(self.user, "medicine")
        subject = CatalogSubject.objects.get(track="medicine", name_ar="الفيزيولوجيا")
        hosted = self._hosted_resource(subject)
        project = Project.objects.create(owner=self.user, title="الفيزيولوجيا")
        attached = self.client.post(
            reverse("project-catalog-attach", kwargs={"public_id": project.public_id}),
            {"subject_id": subject.id, "resource_ids": [hosted.id]},
            format="json",
        )
        source = StudentSource.objects.get(pk=attached.data["added"][0])
        job = AIJob.objects.create(
            user=self.user,
            project=project,
            source=source,
            subject=subject.subject,
            character=AIJob.Character.KHOLASA,
            task_type=AIJob.TaskType.KHOLASA_GENERATE_SUMMARY,
            status=AIJob.Status.PROCESSING,
            idempotency_key="catalog-summary-job",
            input_payload={"language": "ar"},
        )
        materialize_job(
            job,
            {
                "short_summary": "ملخص قصير للفيزيولوجيا.",
                "key_points": ["النقطة الأولى", "النقطة الثانية"],
                "detailed_summary": "شرح مفصل.",
                "important_terms": ["التناضح"],
                "covered_topics": ["الخلية"],
                "review_questions": ["ما هو التناضح؟"],
                "source_references": ["صفحة 1"],
            },
        )
        self.assertEqual(Summary.objects.filter(ai_job=job).count(), 1)
        candidate = CatalogSummary.objects.get(ai_job=job)
        self.assertEqual(candidate.status, CatalogSummary.Status.PENDING)
        self.assertEqual(candidate.resource_id, hosted.id)
        self.assertEqual(candidate.subject_id, subject.id)
        self.assertEqual(candidate.submitted_by_id, self.user.id)
        self.assertEqual(candidate.short_summary, "ملخص قصير للفيزيولوجيا.")
        self.assertEqual(candidate.detailed_summary, "شرح مفصل.")

        detail_url = reverse("catalog-subject-detail", args=[subject.id])
        summary_url = reverse("catalog-summary-detail", args=[candidate.id])
        # Pending submissions are not shown to anyone through the catalogue API.
        self.assertEqual(self.client.get(summary_url).status_code, 404)
        resource_row = next(
            item
            for item in self.client.get(detail_url).data["resources"]
            if item["id"] == hosted.id
        )
        self.assertEqual(resource_row["approved_summary_count"], 0)

        self.client.force_authenticate(user=self.other_user)
        self._setup(self.other_user, "medicine")
        self.assertEqual(self.client.get(summary_url).status_code, 404)

        admin_user = User.objects.create_superuser(
            email="admin@example.com", password="StrongPass123!", full_name="Admin"
        )
        approve_catalog_summary(candidate, admin_user, note="looks good")
        candidate.refresh_from_db()
        self.assertEqual(candidate.status, CatalogSummary.Status.APPROVED)
        self.assertEqual(candidate.reviewed_by_id, admin_user.id)

        # Another medicine student reads the approved summary for free (no AI job).
        self.client.force_authenticate(user=self.other_user)
        summary_response = self.client.get(summary_url)
        self.assertEqual(summary_response.status_code, 200)
        self.assertEqual(summary_response.data["title"], candidate.title)
        self.assertEqual(summary_response.data["resource"], hosted.id)
        resource_row = next(
            item
            for item in self.client.get(detail_url).data["resources"]
            if item["id"] == hosted.id
        )
        self.assertEqual(resource_row["approved_summary_count"], 1)
        self.assertEqual(resource_row["approved_summaries"][0]["id"], candidate.id)
        self.assertEqual(AIJob.objects.filter(user=self.other_user).count(), 0)

        # Other faculties cannot read it.
        third_user = User.objects.create_user(
            email="pharm@example.com", password="StrongPass123!", full_name="Pharm"
        )
        self._setup(third_user, "pharmacy")
        self.assertEqual(self.client.get(summary_url).status_code, 404)

        # A second submission for the same resource/language cannot be approved over it.
        second = CatalogSummary.objects.create(
            subject=subject,
            resource=hosted,
            language="ar",
            status=CatalogSummary.Status.PENDING,
            title="ملخص آخر",
            submitted_by=self.user,
        )
        with self.assertRaises(ValidationError):
            approve_catalog_summary(second, admin_user)
        reject_catalog_summary(second, admin_user, note="duplicate")
        second.refresh_from_db()
        self.assertEqual(second.status, CatalogSummary.Status.REJECTED)
        self.assertEqual(second.review_note, "duplicate")
