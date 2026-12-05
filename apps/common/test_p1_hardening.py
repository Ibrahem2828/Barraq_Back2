"""P1 hardening: query-parameter validation, throttle resilience, read-only health."""

from __future__ import annotations

import os
import tempfile
import uuid
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.storage import FileSystemStorage
from django.http import QueryDict
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from redis.exceptions import ConnectionError as RedisConnectionError
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.test import APITestCase
from rest_framework.throttling import SimpleRateThrottle

from apps.common import health, throttling
from apps.common.params import parse_date_param, parse_int_param, parse_uuid_param
from apps.common.validators import MaxJSONSize

User = get_user_model()


class ParamHelperTests(SimpleTestCase):
    def test_absent_and_blank_values_are_none(self):
        params = QueryDict('blank=&spaces=%20%20')
        for parser in (parse_int_param, parse_uuid_param, parse_date_param):
            for name in ('missing', 'blank', 'spaces'):
                with self.subTest(parser=parser.__name__, name=name):
                    self.assertIsNone(parser(params, name))

    def test_int(self):
        self.assertEqual(parse_int_param({'n': '42'}, 'n'), 42)
        for bad in ('abc', '1.5', '1e3', '99999999999999999999999'):
            with self.subTest(bad=bad), self.assertRaises(ValidationError) as ctx:
                parse_int_param({'n': bad}, 'n')
            self.assertIn('n', ctx.exception.detail)
        with self.assertRaises(ValidationError):
            parse_int_param({'n': '0'}, 'n', minimum=1)
        with self.assertRaises(ValidationError):
            parse_int_param({'n': '11'}, 'n', maximum=10)

    def test_uuid(self):
        value = uuid.uuid4()
        self.assertEqual(parse_uuid_param({'u': str(value)}, 'u'), value)
        with self.assertRaises(ValidationError):
            parse_uuid_param({'u': 'not-a-uuid'}, 'u')

    def test_date(self):
        self.assertEqual(str(parse_date_param({'d': '2026-02-03'}, 'd')), '2026-02-03')
        for bad in ('garbage', '2026-13-45', '2026/02/03'):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                parse_date_param({'d': bad}, 'd')

    def test_json_size_validator(self):
        MaxJSONSize(20)({'a': 1})
        with self.assertRaises(Exception) as ctx:
            MaxJSONSize(20)({'a': 'x' * 100})
        self.assertIn('at most 20 bytes', str(ctx.exception))


@override_settings(ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'])
class InvalidQueryParameterTests(APITestCase):
    """A malformed filter is a 400 with the standard envelope, never a 500."""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            email='params@example.com', password='StrongPass123', full_name='Params User',
        )
        self.client.force_authenticate(user=self.user)

    def assert_bad_request(self, url_name, query, field):
        response = self.client.get(reverse(url_name), query)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, (url_name, query, response.content))
        body = response.json()
        self.assertFalse(body['success'])
        self.assertIn(field, body['errors'])

    def test_invalid_values_are_rejected_across_endpoints(self):
        cases = [
            ('student-source-list', {'project': 'not-a-uuid'}, 'project'),
            ('student-source-list', {'subject': 'abc'}, 'subject'),
            ('student-source-list', {'collection': 'abc'}, 'collection'),
            ('quiz-list', {'subject': 'abc'}, 'subject'),
            ('quiz-list', {'project': 'x'}, 'project'),
            ('quiz-attempt-list', {'quiz': 'abc'}, 'quiz'),
            ('question-bank-list', {'subject': 'abc'}, 'subject'),
            ('summary-list', {'source': 'abc'}, 'source'),
            ('summary-list', {'project': 'abc'}, 'project'),
            ('transcription-list', {'source': 'abc'}, 'source'),
            ('recommendation-list', {'subject': 'abc'}, 'subject'),
            ('session-task-list', {'task_date': 'garbage'}, 'task_date'),
            ('session-task-list', {'task_date': '2026-13-45'}, 'task_date'),
            ('desk-note-list', {'source': 'abc'}, 'source'),
            ('mistake-entry-list', {'subject': 'abc'}, 'subject'),
            ('study-plan-list', {'start_date': 'garbage'}, 'start_date'),
            ('study-plan-list', {'end_date': '2026-02-31'}, 'end_date'),
            ('study-plan-list', {'subject': 'abc'}, 'subject'),
            ('knowledge-thread-list', {'classroom': 'abc'}, 'classroom'),
            ('knowledge-reply-list', {'thread': 'abc'}, 'thread'),
        ]
        for url_name, query, field in cases:
            with self.subTest(url=url_name, query=query):
                self.assert_bad_request(url_name, query, field)

    def test_week_with_impossible_date_is_a_400(self):
        response = self.client.get(reverse('study-plan-week'), {'start_date': '2026-13-45'})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_valid_values_keep_working(self):
        for url_name, query in [
            ('student-source-list', {'project': str(uuid.uuid4()), 'subject': '1', 'collection': '2'}),
            ('quiz-list', {'subject': '1', 'project': str(uuid.uuid4())}),
            ('summary-list', {'source': '1', 'collection': '1', 'project': str(uuid.uuid4())}),
            ('session-task-list', {'task_date': '2026-02-03'}),
            ('study-plan-list', {'start_date': '2026-02-03', 'end_date': '2026-03-03'}),
            ('mistake-entry-list', {'subject': '1'}),
            ('student-source-list', {}),
        ]:
            with self.subTest(url=url_name, query=query):
                response = self.client.get(reverse(url_name), query)
                self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)


@override_settings(
    ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'],
    ENVIRONMENT='production',
    DEBUG=False,
)
class ThrottleCacheFailureTests(APITestCase):
    def setUp(self):
        cache.clear()
        throttling._last_cache_failure_log = 0.0
        self.user = User.objects.create_user(
            email='throttle@example.com', password='StrongPass123', full_name='Throttle',
        )

    def _broken_cache(self):
        broken = mock.Mock()
        broken.get.side_effect = RedisConnectionError('redis is down')
        broken.set.side_effect = RedisConnectionError('redis is down')
        return mock.patch.object(SimpleRateThrottle, 'cache', broken)

    def test_production_login_fails_closed_when_the_throttle_cache_is_down(self):
        with self._broken_cache(), self.assertLogs('apps.common.throttling', level='WARNING') as logs:
            response = self.client.post(
                reverse('login'), {'email': self.user.email, 'password': 'StrongPass123'}, format='json',
            )

        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE, response.content)
        self.assertEqual(response.data['code'], 'throttle_unavailable')
        self.assertTrue(any('throttle_cache_unavailable' in line for line in logs.output))

    def test_production_authenticated_endpoint_fails_closed_too(self):
        self.client.force_authenticate(user=self.user)
        with self._broken_cache():
            response = self.client.get(reverse('student-source-list'))

        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(response.data['code'], 'throttle_unavailable')

    def test_cache_failure_warning_is_rate_limited(self):
        with self._broken_cache(), self.assertLogs('apps.common.throttling', level='WARNING') as logs:
            for _ in range(5):
                self.client.post(reverse('login'), {'email': 'a@example.com', 'password': 'x'}, format='json')

        self.assertEqual(len([line for line in logs.output if 'throttle_cache_unavailable' in line]), 1)

    def test_cache_error_details_are_not_logged(self):
        private_detail = 'redis://mailer-user:secret@example.invalid:6379'
        broken = mock.Mock()
        broken.get.side_effect = RedisConnectionError(private_detail)
        broken.set.side_effect = RedisConnectionError(private_detail)

        with (
            mock.patch.object(SimpleRateThrottle, 'cache', broken),
            self.assertLogs('apps.common.throttling', level='WARNING') as logs,
        ):
            response = self.client.post(
                reverse('login'), {'email': self.user.email, 'password': 'StrongPass123'}, format='json',
            )

        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertNotIn('secret', ' '.join(logs.output))

    def test_development_can_still_run_without_redis(self):
        with override_settings(ENVIRONMENT='development', DEBUG=True), self._broken_cache():
            response = self.client.post(
                reverse('login'), {'email': self.user.email, 'password': 'StrongPass123'}, format='json',
            )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)

    def test_a_working_cache_still_throttles(self):
        with mock.patch.dict(SimpleRateThrottle.THROTTLE_RATES, {'login': '2/minute'}):
            codes = [
                self.client.post(
                    reverse('login'), {'email': self.user.email, 'password': 'wrong-password'}, format='json',
                ).status_code
                for _ in range(3)
            ]
        cache.clear()
        self.assertEqual(codes[-1], status.HTTP_429_TOO_MANY_REQUESTS)

    def test_non_cache_errors_are_not_swallowed(self):
        broken = mock.Mock()
        broken.get.side_effect = RuntimeError('a bug, not an outage')
        with mock.patch.object(SimpleRateThrottle, 'cache', broken), self.assertRaises(RuntimeError):
            throttle = throttling.ClientIPScopedRateThrottle()
            request = mock.Mock(user=None, META={'REMOTE_ADDR': '127.0.0.1'}, headers={})
            view = mock.Mock(throttle_scope='login')
            throttle.allow_request(request, view)


@override_settings(ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'])
class HealthReadinessTests(APITestCase):
    def setUp(self):
        cache.clear()

    def test_storage_probe_does_not_write(self):
        with tempfile.TemporaryDirectory() as media:
            storage = FileSystemStorage(location=media)
            storage.save = mock.Mock(side_effect=AssertionError('probe must not write'))
            storage.delete = mock.Mock(side_effect=AssertionError('probe must not delete'))
            with mock.patch('apps.common.health.default_storage', storage):
                self.assertEqual(health.storage_status(), 'ok')
            self.assertEqual(os.listdir(media), [])

    def test_storage_probe_reports_an_unusable_location_as_error(self):
        with tempfile.TemporaryDirectory() as media:
            storage = FileSystemStorage(location=media)
            with mock.patch('apps.common.health.default_storage', storage), mock.patch(
                'apps.common.health.os.access', return_value=False,
            ):
                self.assertEqual(health.storage_status(), 'error')

    def test_storage_probe_tolerates_a_not_yet_created_directory(self):
        with tempfile.TemporaryDirectory() as media:
            storage = FileSystemStorage(location=os.path.join(media, 'not', 'created', 'yet'))
            with mock.patch('apps.common.health.default_storage', storage):
                self.assertEqual(health.storage_status(), 'ok')
            self.assertEqual(os.listdir(media), [])

    def test_readiness_keeps_its_shape(self):
        response = self.client.get(reverse('health-ready'))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        data = response.json()['data']
        self.assertEqual(set(data), {'status', 'service', 'version', 'checks'})
        self.assertEqual(set(data['checks']), {'database', 'cache', 'storage'})

    def test_readiness_is_never_rate_limited(self):
        for name in ('health-ready', 'health-check', 'health-live'):
            for _ in range(150):
                self.assertEqual(self.client.get(reverse(name)).status_code, status.HTTP_200_OK, name)

    @override_settings(HEALTH_READINESS_CACHE_SECONDS=5)
    def test_readiness_result_is_cached_briefly(self):
        health.reset_readiness_cache()
        try:
            with mock.patch('apps.common.health.database_status', return_value='ok') as db:
                for _ in range(10):
                    self.assertEqual(self.client.get(reverse('health-ready')).status_code, status.HTTP_200_OK)
            self.assertEqual(db.call_count, 1)
        finally:
            health.reset_readiness_cache()

    @override_settings(HEALTH_READINESS_CACHE_SECONDS=0)
    def test_cache_can_be_disabled(self):
        with mock.patch('apps.common.health.database_status', return_value='ok') as db:
            for _ in range(3):
                self.client.get(reverse('health-ready'))
        self.assertEqual(db.call_count, 3)
