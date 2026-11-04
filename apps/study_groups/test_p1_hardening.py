"""Join throttle, owner edit validation, and free-text limits for study groups."""

from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework.throttling import SimpleRateThrottle

from .models import GroupMembership, GroupMessage, StudyGroup

User = get_user_model()


@override_settings(ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'])
class StudyGroupHardeningTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.alice = User.objects.create_user(email='sg-alice@example.com', password='StrongPass123', full_name='Alice')
        self.bob = User.objects.create_user(email='sg-bob@example.com', password='StrongPass123', full_name='Bob')
        self.group = StudyGroup.objects.create(name='G', created_by=self.alice, max_members=4)
        GroupMembership.objects.create(group=self.group, user=self.alice, role='owner')
        GroupMembership.objects.create(group=self.group, user=self.bob)
        self.client.force_authenticate(user=self.alice)

    def tearDown(self):
        cache.clear()

    # -- join throttle -------------------------------------------------------
    def test_join_is_throttled_per_client(self):
        self.client.force_authenticate(user=self.bob)
        with mock.patch.dict(SimpleRateThrottle.THROTTLE_RATES, {'group_join': '3/hour'}):
            codes = [
                self.client.post(reverse('study-group-join'), {'invite_code': 'ZZZZZZZZ'}, format='json').status_code
                for _ in range(5)
            ]
        self.assertEqual(codes[:3], [status.HTTP_400_BAD_REQUEST] * 3)
        self.assertEqual(codes[3:], [status.HTTP_429_TOO_MANY_REQUESTS] * 2)

    def test_other_group_actions_are_not_subject_to_the_join_scope(self):
        with mock.patch.dict(SimpleRateThrottle.THROTTLE_RATES, {'group_join': '1/hour'}):
            codes = [self.client.get(reverse('study-group-list')).status_code for _ in range(4)]
        self.assertEqual(codes, [status.HTTP_200_OK] * 4)

    def test_join_scope_has_a_default_rate(self):
        from django.conf import settings

        self.assertEqual(settings.REST_FRAMEWORK['DEFAULT_THROTTLE_RATES']['group_join'], '20/hour')

    # -- partial_update ------------------------------------------------------
    def _patch(self, payload, user=None):
        if user:
            self.client.force_authenticate(user=user)
        return self.client.patch(reverse('study-group-detail', args=[self.group.pk]), payload, format='json')

    def test_owner_can_rename_and_resize(self):
        response = self._patch({'name': 'Renamed', 'max_members': 10})
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.group.refresh_from_db()
        self.assertEqual((self.group.name, self.group.max_members), ('Renamed', 10))

    def test_rename_only_leaves_capacity_untouched(self):
        response = self._patch({'name': 'Only name'})
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.group.refresh_from_db()
        self.assertEqual(self.group.max_members, 4)

    def test_invalid_edits_are_rejected_not_500(self):
        for payload in (
            {'name': 'x' * 256},
            {'name': ''},
            {'max_members': 'lots'},
            {'max_members': 1},
            {'max_members': 51},
            {'max_members': 10**20},
            {'max_members': -3},
        ):
            with self.subTest(payload=list(payload.values())[0]):
                response = self._patch(payload)
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, response.content)
        self.group.refresh_from_db()
        self.assertEqual((self.group.name, self.group.max_members), ('G', 4))

    def test_capacity_cannot_drop_below_current_members(self):
        carol = User.objects.create_user(email='sg-carol@example.com', password='StrongPass123', full_name='Carol')
        GroupMembership.objects.create(group=self.group, user=carol)  # now 3 active members

        too_small = self._patch({'max_members': 2})
        self.assertEqual(too_small.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('max_members', too_small.json()['errors'])

        exactly = self._patch({'max_members': 3})
        self.assertEqual(exactly.status_code, status.HTTP_200_OK)

    def test_non_owner_still_cannot_edit(self):
        response = self._patch({'name': 'Hijack'}, user=self.bob)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.group.refresh_from_db()
        self.assertEqual(self.group.name, 'G')

    # -- free-text limits ----------------------------------------------------
    def test_message_body_and_report_reason_and_ban_reason_limits(self):
        too_long_body = self.client.post(
            reverse('group-message-list'), {'group': self.group.pk, 'body': 'x' * 4001}, format='json',
        )
        self.assertEqual(too_long_body.status_code, status.HTTP_400_BAD_REQUEST)

        ok_body = self.client.post(
            reverse('group-message-list'), {'group': self.group.pk, 'body': 'x' * 4000}, format='json',
        )
        self.assertEqual(ok_body.status_code, status.HTTP_201_CREATED, ok_body.content)
        message = GroupMessage.objects.get()

        self.client.force_authenticate(user=self.bob)
        too_long_reason = self.client.post(
            reverse('group-message-report', args=[message.pk]), {'reason': 'r' * 256}, format='json',
        )
        self.assertEqual(too_long_reason.status_code, status.HTTP_400_BAD_REQUEST)
        ok_reason = self.client.post(
            reverse('group-message-report', args=[message.pk]), {'reason': 'r' * 255}, format='json',
        )
        self.assertEqual(ok_reason.status_code, status.HTTP_204_NO_CONTENT)

        self.client.force_authenticate(user=self.alice)
        ban_url = reverse('study-group-ban', args=[self.group.pk])
        too_long_ban = self.client.post(ban_url, {'user': self.bob.pk, 'reason': 'b' * 256}, format='json')
        self.assertEqual(too_long_ban.status_code, status.HTTP_400_BAD_REQUEST)
        ok_ban = self.client.post(ban_url, {'user': self.bob.pk, 'reason': 'b' * 255}, format='json')
        self.assertEqual(ok_ban.status_code, status.HTTP_204_NO_CONTENT, ok_ban.content)

    def test_malformed_group_id_is_a_400_not_a_500(self):
        for url_name in ('group-goal-list', 'group-message-list', 'group-session-list'):
            with self.subTest(url=url_name):
                response = self.client.get(reverse(url_name), {'group': 'abc'})
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, response.content)
        response = self.client.post(reverse('group-message-list'), {'group': 'abc', 'body': 'hi'}, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, response.content)
