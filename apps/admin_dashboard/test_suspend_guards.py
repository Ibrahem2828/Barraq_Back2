"""Suspending an account carries the same guards as deleting an admin."""

from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from .models import AdminPermission, AdminRole
from .services import assign_roles_to_user, seed_default_rbac

User = get_user_model()
GLOBAL_SCOPES = [{'scope_type': 'global'}]


@override_settings(ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'])
class SuspendGuardTests(APITestCase):
    def setUp(self):
        cache.clear()
        _, self.roles = seed_default_rbac()
        self.super_admin = User.objects.create_superuser(
            email='guard-super@example.com', password='StrongPass123', full_name='Super Admin',
        )
        assign_roles_to_user(self.super_admin, [self.roles['super_admin']], self.super_admin, scopes=GLOBAL_SCOPES)
        self.other_super = User.objects.create_superuser(
            email='guard-super2@example.com', password='StrongPass123', full_name='Second Super',
        )
        assign_roles_to_user(self.other_super, [self.roles['super_admin']], self.super_admin, scopes=GLOBAL_SCOPES)
        self.student = User.objects.create_user(
            email='guard-student@example.com', password='StrongPass123', full_name='Student',
        )
        # An operator who may suspend users but is not a super admin.
        suspender_role = AdminRole.objects.create(name='Suspender', code='suspender', is_active=True)
        suspender_role.permissions.add(AdminPermission.objects.get(code='users.suspend'))
        suspender_role.permissions.add(AdminPermission.objects.get(code='users.view'))
        self.suspender = User.objects.create_user(
            email='guard-suspender@example.com', password='StrongPass123', full_name='Suspender',
            role=User.Roles.ADMIN, is_staff=True,
        )
        assign_roles_to_user(self.suspender, [suspender_role], self.super_admin, scopes=GLOBAL_SCOPES)

    def _suspend(self, actor, target):
        self.client.force_authenticate(user=actor)
        return self.client.post(reverse('admin-managed-user-suspend', args=[target.pk]))

    def test_cannot_suspend_yourself(self):
        response = self._suspend(self.super_admin, self.super_admin)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.super_admin.refresh_from_db()
        self.assertTrue(self.super_admin.is_active)

    def test_non_super_admin_cannot_suspend_a_super_admin(self):
        response = self._suspend(self.suspender, self.super_admin)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.super_admin.refresh_from_db()
        self.assertTrue(self.super_admin.is_active)

    def test_super_admin_can_suspend_another_super_admin_when_one_remains(self):
        response = self._suspend(self.super_admin, self.other_super)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.other_super.refresh_from_db()
        self.assertFalse(self.other_super.is_active)

    def test_last_active_super_admin_is_protected(self):
        # Defence in depth: if the "other super admins" count says none remain
        # the suspension is refused even though the actor looks privileged.
        with mock.patch('apps.admin_dashboard.views.count_super_admins', return_value=0):
            response = self._suspend(self.super_admin, self.other_super)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.other_super.refresh_from_db()
        self.assertTrue(self.other_super.is_active)

    def test_ordinary_user_suspend_and_activate_still_work(self):
        response = self._suspend(self.super_admin, self.student)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.student.refresh_from_db()
        self.assertFalse(self.student.is_active)

        self.client.force_authenticate(user=self.super_admin)
        response = self.client.post(reverse('admin-managed-user-activate', args=[self.student.pk]))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.student.refresh_from_db()
        self.assertTrue(self.student.is_active)
