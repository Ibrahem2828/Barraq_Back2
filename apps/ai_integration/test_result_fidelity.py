"""What the AI service sends and the backend used to throw away.

Three losses, all on the backend side of a result that was already generated
and paid for:

* a flashcard's ``source_references`` -- the indexes that say which citation
  grounds the card, and so which page it came from;
* ``limitations`` -- the model's own statement of what the summary does not
  cover;
* ``metadata.warnings`` -- what the job could not honour (a unit the learner
  named and the source does not contain, free-text instructions Khota
  ignored, flashcards the grounding check dropped).
"""

import tempfile

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.exceptions import ValidationError

from apps.projects.models import Project
from apps.subjects.models import EducationStage, Subject
from apps.summaries.models import Summary

from .models import AIJob
from .serializers import AIJobSerializer
from .services import complete_job

User = get_user_model()


def _citation(page, excerpt):
    return {
        'source_id': 'src-1',
        'page_number': page,
        'excerpt': excerpt,
        'section_title': f'صفحة {page}',
    }


class KholasaResultFidelityTests(TestCase):
    def setUp(self):
        self.media_override = override_settings(MEDIA_ROOT=tempfile.mkdtemp())
        self.media_override.enable()
        self.user = User.objects.create_user(
            email='fidelity@example.com', password='StrongPass123!', full_name='Fidelity'
        )
        stage = EducationStage.objects.create(name='Secondary', order=1)
        self.subject = Subject.objects.create(name='Physics', education_stage=stage, grade_level='12')
        self.project = Project.objects.create(owner=self.user, title='Physics Project')
        self._counter = 0

    def tearDown(self):
        cache.clear()
        self.media_override.disable()

    def _job(self):
        self._counter += 1
        return AIJob.objects.create(
            user=self.user,
            project=self.project,
            subject=self.subject,
            character=AIJob.Character.KHOLASA,
            task_type=AIJob.TaskType.KHOLASA_GENERATE_SUMMARY,
            status=AIJob.Status.QUEUED,
            idempotency_key=f'fidelity-{self._counter}',
            input_payload={},
        )

    def _result(self, **overrides):
        result = {
            'executive_summary': 'ملخص كافٍ للمادة.',
            'key_points': ['نقطة أولى'],
            'citations': [_citation(12, 'نص الصفحة الثانية عشرة'), _citation(3, 'نص الصفحة الثالثة')],
        }
        result.update(overrides)
        return result

    def test_a_flashcard_keeps_the_citation_that_grounds_it(self):
        job = self._job()
        complete_job(job, self._result(flashcards=[
            {'front': 'ما هي القوة؟', 'back': 'مؤثر يغيّر الحركة.', 'source_references': [2]},
        ]))
        summary = Summary.objects.get(ai_job=job)
        card = summary.flashcards[0]
        self.assertEqual(card['source_references'], [2])
        # The reference is 1-based into source_references, so the card can be
        # shown with the page it came from -- here صفحة 3, not صفحة 12.
        cited = summary.source_references[card['source_references'][0] - 1]
        self.assertEqual(cited['page_number'], 3)

    def test_a_reference_that_does_not_resolve_is_dropped(self):
        job = self._job()
        complete_job(job, self._result(flashcards=[{
            'front': 'سؤال',
            'back': 'جواب',
            # 0 and 3 fall outside the two citations; True must not be read as
            # reference 1; '2' is not an index; the repeat is not a second ref.
            'source_references': [0, 3, True, '2', 1, 1],
        }]))
        summary = Summary.objects.get(ai_job=job)
        self.assertEqual(summary.flashcards[0]['source_references'], [1])

    def test_a_card_with_no_usable_reference_is_still_kept(self):
        job = self._job()
        complete_job(job, self._result(flashcards=[{'front': 'سؤال', 'back': 'جواب'}]))
        summary = Summary.objects.get(ai_job=job)
        self.assertEqual(summary.flashcards[0]['source_references'], [])
        self.assertEqual(summary.flashcards[0]['front'], 'سؤال')

    def test_references_survive_when_the_result_carries_no_citations(self):
        # No citations means nothing resolves, so every reference goes.
        job = self._job()
        complete_job(job, {
            'executive_summary': 'ملخص كافٍ للمادة.',
            'key_points': ['نقطة'],
            'flashcards': [{'front': 'سؤال', 'back': 'جواب', 'source_references': [1]}],
        })
        summary = Summary.objects.get(ai_job=job)
        self.assertEqual(summary.flashcards[0]['source_references'], [])

    def test_limitations_reach_the_learner(self):
        job = self._job()
        complete_job(job, self._result(limitations=['لم يغطِّ المصدر الفصل الرابع.', '  ']))
        summary = Summary.objects.get(ai_job=job)
        self.assertEqual(summary.limitations, ['لم يغطِّ المصدر الفصل الرابع.'])

    def test_a_summary_without_limitations_stores_an_empty_list(self):
        job = self._job()
        complete_job(job, self._result())
        self.assertEqual(Summary.objects.get(ai_job=job).limitations, [])

    def test_malformed_limitations_fail_the_job_rather_than_being_guessed_at(self):
        job = self._job()
        job.credits_reserved = True
        job.save(update_fields=['credits_reserved', 'updated_at'])
        with self.assertRaises(ValidationError):
            complete_job(job, self._result(limitations=[{'text': 'كائن'}]))
        self.assertFalse(Summary.objects.filter(ai_job=job).exists())


class JobWarningsAreVisibleTests(SimpleTestCase):
    def _serialized(self, service_metadata):
        job = AIJob(
            character=AIJob.Character.KHOTA,
            task_type=AIJob.TaskType.KHOTA_GENERATE_PLAN,
            status=AIJob.Status.COMPLETED,
            service_metadata=service_metadata,
        )
        return AIJobSerializer(job).data

    def test_what_the_job_could_not_honour_is_reported(self):
        data = self._serialized({'webhook': {'warnings': [
            'requested_unit_not_found: الوحدة الثالثة',
            'learner_instructions_ignored',
        ]}})
        self.assertEqual(data['warnings'], [
            'requested_unit_not_found: الوحدة الثالثة',
            'learner_instructions_ignored',
        ])

    def test_a_job_with_nothing_to_report_reports_nothing(self):
        self.assertEqual(self._serialized({})['warnings'], [])
        self.assertEqual(self._serialized({'webhook': {}})['warnings'], [])

    def test_a_malformed_warnings_block_cannot_break_the_response(self):
        self.assertEqual(self._serialized({'webhook': {'warnings': 'نص'}})['warnings'], [])
        self.assertEqual(self._serialized({'webhook': 'نص'})['warnings'], [])
        self.assertEqual(self._serialized({'webhook': {'warnings': [1, None]}})['warnings'], ['1', 'None'])

    def test_the_list_is_bounded_because_it_comes_from_another_service(self):
        data = self._serialized({'webhook': {'warnings': ['w' * 500] * 40}})
        self.assertEqual(len(data['warnings']), 20)
        self.assertEqual(len(data['warnings'][0]), 200)
