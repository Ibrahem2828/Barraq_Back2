"""A broker outage must not make password-reset an account-existence oracle."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

User = get_user_model()


@override_settings(ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'])
class PasswordResetBrokerFailureTests(APITestCase):
    def setUp(self):
        cache.clear()
        User.objects.create_user(email='broker@example.com', password='StrongPass123!', full_name='Broker')

    def tearDown(self):
        cache.clear()

    @patch('apps.users.views.send_password_reset_email.delay', side_effect=ConnectionError('broker down'))
    def test_enqueue_failure_returns_the_generic_response(self, _delay):
        with self.assertLogs('apps.users.views', level='ERROR') as logs:
            existing = self.client.post(reverse('password-reset'), {'email': 'broker@example.com'}, format='json')
        missing = self.client.post(reverse('password-reset'), {'email': 'nobody@example.com'}, format='json')

        self.assertEqual(existing.status_code, status.HTTP_200_OK)
        self.assertEqual(missing.status_code, status.HTTP_200_OK)
        self.assertEqual(existing.json()['data'], missing.json()['data'])
        self.assertEqual(existing.json()['message'], missing.json()['message'])
        self.assertTrue(any('password_reset_enqueue_failed' in line for line in logs.output))
