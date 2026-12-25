import importlib
import os
from io import StringIO
from unittest.mock import patch

from django.apps import apps as global_apps
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import migrations
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from apps.ai_integration.models import AIJob
from apps.projects.models import Project
from apps.sources.models import StudentSource, StudentSourceCollection

from .models import EducationStage, Subject, UserSubject

User = get_user_model()


@override_settings(ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'])
class SubjectApiTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(email='subjects@example.com', password='StrongPass123!', full_name='Subject User')
        self.other = User.objects.create_user(email='other-subjects@example.com', password='StrongPass123!', full_name='Other')
        self.stage = EducationStage.objects.create(name='Secondary', order=1)
        self.subject = Subject.objects.create(name='Mathematics', education_stage=self.stage, grade_level='12')

    def test_public_catalog_is_available(self):
        self.assertEqual(self.client.get(reverse('education-stages')).status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get(reverse('subjects')).status_code, status.HTTP_200_OK)

    def test_user_subjects_are_isolated_and_unique(self):
        UserSubject.objects.create(user=self.other, subject=self.subject)
        self.client.force_authenticate(user=self.user)
        create = self.client.post(reverse('user-subjects'), {'subject': self.subject.id}, format='json')
        self.assertEqual(create.status_code, status.HTTP_201_CREATED)
        duplicate = self.client.post(reverse('user-subjects'), {'subject': self.subject.id}, format='json')
        self.assertEqual(duplicate.status_code, status.HTTP_400_BAD_REQUEST)
        response = self.client.get(reverse('user-subjects'))
        self.assertEqual(response.data['count'], 1)


@override_settings(ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'], AI_SERVICE_ENABLED=False)
class DemoSeedCommandTests(TestCase):
    demo_passwords = {
        'BARAQ_DEMO_ADMIN_PASSWORD': 'test-admin-password',
        'BARAQ_DEMO_PROJECT_ADMIN_PASSWORD': 'test-project-admin-password',
        'BARAQ_DEMO_STUDENT_PASSWORD': 'test-student-password',
    }

    def test_command_requires_explicit_opt_in_and_environment_credentials(self):
        with self.assertRaisesMessage(CommandError, '--allow-demo-data'):
            call_command('seed_demo_data', stdout=StringIO())

        with patch.dict(os.environ, {
            'BARAQ_DEMO_ADMIN_PASSWORD': '',
            'BARAQ_DEMO_PROJECT_ADMIN_PASSWORD': '',
            'BARAQ_DEMO_STUDENT_PASSWORD': '',
        }, clear=False), self.assertRaisesMessage(CommandError, 'Demo credentials were not supplied'):
            call_command('seed_demo_data', allow_demo_data=True, stdout=StringIO())

    def test_seeded_sources_and_ai_jobs_are_project_scoped(self):
        """A fresh demo database must exercise the current project contract."""

        output = StringIO()
        with patch.dict(os.environ, self.demo_passwords, clear=False):
            call_command('seed_demo_data', allow_demo_data=True, stdout=output)

        student = User.objects.get(email='student@baraq.app')
        project = Project.objects.get(owner=student, title='مشروع مراجعة الرياضيات')

        self.assertTrue(StudentSource.objects.filter(user=student, project=project).exists())
        self.assertTrue(StudentSourceCollection.objects.filter(user=student, project=project).exists())
        jobs = AIJob.objects.filter(user=student)
        self.assertGreater(jobs.count(), 0)
        self.assertFalse(jobs.filter(project__isnull=True).exists())
        self.assertTrue(student.check_password(self.demo_passwords['BARAQ_DEMO_STUDENT_PASSWORD']))
        self.assertNotIn(self.demo_passwords['BARAQ_DEMO_STUDENT_PASSWORD'], output.getvalue())


SEED_MIGRATION = 'apps.subjects.migrations.0006_seed_school_and_university_stages'

# Mirrors the command's ACADEMIC_STRUCTURE and the data migration; orders
# follow Baccalaureate (1) and stay well below the health stages (101+).
SCHOOL_AND_UNIVERSITY_STAGES = {
    'الابتدائية': {
        'description': 'مرحلة تأسيسية للمهارات العامة والمواد الأساسية.',
        'order': 2,
        'subjects': {'اللغة العربية', 'الرياضيات', 'العلوم', 'التربية الإسلامية', 'اللغة الإنجليزية'},
    },
    'المتوسطة': {
        'description': 'مرحلة بناء المعرفة الأساسية وتوسيع المفاهيم العامة.',
        'order': 3,
        'subjects': {'اللغة العربية', 'الرياضيات', 'العلوم', 'الدراسات الاجتماعية', 'اللغة الإنجليزية'},
    },
    'الثانوية': {
        'description': 'مرحلة تعميق التخصص والتحضير للاختبارات النهائية والجامعة.',
        'order': 4,
        'subjects': {'الرياضيات', 'الفيزياء', 'الكيمياء', 'الأحياء', 'اللغة العربية', 'اللغة الإنجليزية'},
    },
    'الجامعة': {
        'description': 'مرحلة المهارات الأكاديمية والتخصصات العامة التمهيدية.',
        'order': 5,
        'subjects': {
            'مهارات الدراسة',
            'اللغة الإنجليزية الأكاديمية',
            'البرمجة',
            'الإحصاء',
            'الفيزياء العامة',
            'الرياضيات العامة',
        },
    },
}


def _snapshot_stages():
    return {
        stage.name: (
            stage.id,
            stage.description,
            stage.order,
            stage.is_active,
            stage.faculty,
            stage.study_year,
            sorted(stage.subjects.values_list('id', 'name', 'grade_level', 'is_active')),
        )
        for stage in EducationStage.objects.all()
    }


@override_settings(ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'])
class SeededEducationStagesTests(APITestCase):
    """Every school/university stage is present on a freshly migrated DB."""

    def test_fresh_migrated_db_lists_the_remaining_stages_active_with_subjects(self):
        response = self.client.get(reverse('education-stages'))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        listed = {row['name']: row for row in response.data}

        for name, expected in SCHOOL_AND_UNIVERSITY_STAGES.items():
            with self.subTest(stage=name):
                stage = EducationStage.objects.get(name=name)
                self.assertTrue(stage.is_active)
                self.assertEqual(stage.order, expected['order'])
                self.assertEqual(stage.description, expected['description'])
                self.assertEqual(stage.faculty, '')
                self.assertIsNone(stage.study_year)
                self.assertEqual(
                    set(stage.subjects.values_list('name', flat=True)),
                    expected['subjects'],
                )
                self.assertEqual(stage.subjects.count(), len(expected['subjects']))
                self.assertFalse(stage.subjects.exclude(grade_level='').exists())
                self.assertFalse(stage.subjects.filter(is_active=False).exists())
                self.assertIn(name, listed)
                self.assertTrue(listed[name]['is_active'])
                self.assertEqual(listed[name]['order'], expected['order'])

        # Existing seeding is untouched: Baccalaureate stays first, the health
        # stages stay at 101+ with their subjects, and the catalog puts the
        # four new stages right after Baccalaureate.
        baccalaureate = EducationStage.objects.get(name='بكالوريا')
        self.assertEqual(baccalaureate.order, 1)
        self.assertTrue(baccalaureate.is_active)
        self.assertTrue(baccalaureate.subjects.exists())

        health = EducationStage.objects.exclude(faculty='')
        self.assertEqual(health.count(), 16)
        self.assertTrue(all(stage.is_active for stage in health))
        self.assertTrue(all(stage.order >= 101 for stage in health))
        self.assertTrue(all(stage.subjects.filter(is_active=True).exists() for stage in health))

        names = [row['name'] for row in response.data]
        self.assertEqual(len(names), 21)
        self.assertEqual(
            names[:5],
            ['بكالوريا', 'الابتدائية', 'المتوسطة', 'الثانوية', 'الجامعة'],
        )

    def test_running_the_seed_forward_again_is_stable(self):
        seed_module = importlib.import_module(SEED_MIGRATION)
        before = _snapshot_stages()
        subjects_before = Subject.objects.count()

        seed_module.seed(global_apps, None)
        seed_module.seed(global_apps, None)

        self.assertEqual(_snapshot_stages(), before)
        self.assertEqual(Subject.objects.count(), subjects_before)

    def test_seed_academic_data_command_is_consistent_and_does_not_duplicate(self):
        before = _snapshot_stages()
        subjects_before = Subject.objects.count()

        call_command('seed_academic_data', stdout=StringIO())
        call_command('seed_academic_data', stdout=StringIO())

        self.assertEqual(_snapshot_stages(), before)
        self.assertEqual(Subject.objects.count(), subjects_before)
        for name, expected in SCHOOL_AND_UNIVERSITY_STAGES.items():
            stage = EducationStage.objects.get(name=name)
            self.assertEqual(stage.order, expected['order'])
            self.assertEqual(stage.description, expected['description'])

    def test_existing_stage_and_subject_are_reused_not_duplicated(self):
        seed_module = importlib.import_module(SEED_MIGRATION)
        # Simulate a database where the stage already exists (for example an
        # admin edited it, or the seed command ran before the migration) with
        # one of its subjects already present.
        EducationStage.objects.filter(name='الجامعة').delete()
        existing = EducationStage.objects.create(
            name='الجامعة', description='وصف عدّلته الإدارة', order=90, is_active=False
        )
        Subject.objects.create(name='البرمجة', education_stage=existing, grade_level='')

        seed_module.seed(global_apps, None)

        self.assertEqual(EducationStage.objects.filter(name='الجامعة').count(), 1)
        stage = EducationStage.objects.get(name='الجامعة')
        # get_or_create keeps what the stage already carried...
        self.assertEqual(stage.description, 'وصف عدّلته الإدارة')
        self.assertEqual(stage.order, 90)
        # ...and adds only the missing subjects.
        self.assertEqual(stage.subjects.filter(name='البرمجة').count(), 1)
        self.assertEqual(stage.subjects.count(), 6)
        self.assertEqual(
            set(stage.subjects.values_list('name', flat=True)),
            SCHOOL_AND_UNIVERSITY_STAGES['الجامعة']['subjects'],
        )

    def test_reverse_never_deletes_seeded_rows(self):
        seed_module = importlib.import_module(SEED_MIGRATION)
        operation = seed_module.Migration.operations[0]
        before = _snapshot_stages()

        self.assertIs(operation.reverse_code, migrations.RunPython.noop)
        operation.reverse_code(global_apps, None)

        self.assertEqual(_snapshot_stages(), before)
