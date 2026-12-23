from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from apps.subjects.models import EducationStage

User = get_user_model()


@override_settings(ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'])
class StudentProfileTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(email='profile@example.com', password='StrongPass123!', full_name='Profile User')
        self.stage = EducationStage.objects.create(name='University', order=1)
        self.client.force_authenticate(user=self.user)

    def test_setup_and_read_own_profile(self):
        response = self.client.post(
            reverse('student-setup-profile'),
            {
                'education_stage': self.stage.id,
                'grade_level': 'Year 2',
                'specialization': 'Medicine',
                'study_goal': 'Pass exams',
                'daily_study_hours': 3,
            },
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(response.data['is_setup_completed'])
        detail = self.client.get(reverse('student-profile'))
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        self.assertEqual(detail.data['education_stage'], self.stage.id)


@override_settings(ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'])
class HealthFacultyTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(email='med@example.com', password='StrongPass123!', full_name='Med User')
        self.other = User.objects.create_user(email='other@example.com', password='StrongPass123!', full_name='Other')
        self.client.force_authenticate(user=self.user)

    def test_health_stages_are_seeded_per_faculty_and_year(self):
        stages = EducationStage.objects.exclude(faculty='')
        self.assertEqual(stages.filter(faculty='medicine').count(), 6)
        self.assertEqual(stages.filter(faculty='pharmacy').count(), 5)
        self.assertEqual(stages.filter(faculty='dentistry').count(), 5)
        for stage in stages:
            self.assertTrue(stage.subjects.filter(is_active=True).exists(), stage.name)

    def test_profile_exposes_faculty_and_year_from_stage(self):
        stage = EducationStage.objects.get(faculty='pharmacy', study_year=3)
        response = self.client.post(
            reverse('student-setup-profile'),
            {'education_stage': stage.id, 'grade_level': '3'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data['faculty'], 'pharmacy')
        self.assertEqual(response.data['study_year'], 3)

    def test_school_profile_has_blank_faculty(self):
        stage = EducationStage.objects.create(name='School X', order=1)
        self.client.post(reverse('student-setup-profile'), {'education_stage': stage.id, 'grade_level': '9'}, format='json')
        response = self.client.get(reverse('student-profile'))
        self.assertEqual(response.data['faculty'], '')
        self.assertIsNone(response.data['study_year'])

    def test_profile_without_stage_still_serialises(self):
        response = self.client.get(reverse('student-profile'))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['faculty'], '')

    def test_exams_are_private_and_validated(self):
        response = self.client.post(reverse('student-exams'), {'title': ' Anatomy final ', 'exam_date': '2027-01-20'}, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data['title'], 'Anatomy final')
        exam_id = response.data['id']
        self.client.force_authenticate(user=self.other)
        self.assertEqual(self.client.get(reverse('student-exams')).data['count'], 0)
        self.assertEqual(self.client.delete(reverse('student-exam-detail', args=[exam_id])).status_code, 404)
        self.client.force_authenticate(user=self.user)
        self.assertEqual(self.client.delete(reverse('student-exam-detail', args=[exam_id])).status_code, 204)

    def test_exam_rejects_blank_title_bad_date_and_foreign_subject(self):
        bad = self.client.post(reverse('student-exams'), {'title': '  ', 'exam_date': '2027-01-20'}, format='json')
        self.assertEqual(bad.status_code, 400)
        bad = self.client.post(reverse('student-exams'), {'title': 'x', 'exam_date': 'soon'}, format='json')
        self.assertEqual(bad.status_code, 400)
        subject = EducationStage.objects.get(faculty='medicine', study_year=1).subjects.first()
        bad = self.client.post(reverse('student-exams'), {'title': 'x', 'exam_date': '2027-01-20', 'subject': subject.id}, format='json')
        self.assertEqual(bad.status_code, 400)

    def test_exam_with_subject_of_own_stage(self):
        stage = EducationStage.objects.get(faculty='medicine', study_year=1)
        self.client.post(reverse('student-setup-profile'), {'education_stage': stage.id, 'grade_level': '1'}, format='json')
        subject = stage.subjects.first()
        ok = self.client.post(reverse('student-exams'), {'title': 'x', 'exam_date': '2027-01-20', 'subject': subject.id}, format='json')
        self.assertEqual(ok.status_code, 201)
        self.assertEqual(ok.data['subject_name'], subject.name)

    def test_health_reference_filters_by_faculty_and_carries_disclaimer(self):
        everything = self.client.get(reverse('student-health-reference')).data
        dental = self.client.get(reverse('student-health-reference'), {'faculty': 'dentistry'}).data
        self.assertTrue(everything['disclaimer']['ar'] and everything['disclaimer']['en'])
        self.assertTrue(any(t['term'] == 'Enamel' for t in dental['terms']))
        self.assertFalse(any(t['term'] == 'Enamel' for t in self.client.get(reverse('student-health-reference'), {'faculty': 'pharmacy'}).data['terms']))
        self.assertLess(len(dental['drug_classes']), len(everything['drug_classes']))
        self.assertEqual(self.client.get(reverse('student-health-reference'), {'faculty': 'x'}).status_code, 400)

    def test_health_reference_requires_login(self):
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.get(reverse('student-health-reference')).status_code, 401)
