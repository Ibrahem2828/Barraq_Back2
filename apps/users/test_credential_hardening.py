"""Session revocation on password change/reset and pre-registration takeover."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework import status
from rest_framework.test import APIClient, APITestCase
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken

from apps.users.models import PendingRegistration

User = get_user_model()

OLD_PASSWORD = 'Old-Strong-Pass-123'
NEW_PASSWORD = 'New-Strong-Pass-456'


@override_settings(ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'])
class PasswordChangeResetSessionRevocationTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            email='sessions@example.com', password=OLD_PASSWORD, full_name='Sessions User', is_verified=True
        )

    def login(self, user=None):
        user = user or self.user
        response = APIClient().post(
            reverse('login'), {'email': user.email, 'password': OLD_PASSWORD}, format='json'
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return response.data['access'], response.data['refresh']

    def refresh_status(self, refresh):
        return APIClient().post(reverse('token-refresh'), {'refresh': refresh}, format='json').status_code

    def reset_payload(self):
        # last_login is part of the reset token hash and login just changed it.
        self.user.refresh_from_db()
        return {
            'uid': urlsafe_base64_encode(force_bytes(self.user.pk)),
            'token': default_token_generator.make_token(self.user),
            'new_password': NEW_PASSWORD,
        }

    # -- password reset ---------------------------------------------------
    def test_password_reset_confirm_revokes_every_outstanding_refresh_token(self):
        _, refresh_a = self.login()
        _, refresh_b = self.login()
        bystander = User.objects.create_user(
            email='bystander@example.com', password=OLD_PASSWORD, full_name='Bystander', is_verified=True
        )
        _, bystander_refresh = self.login(bystander)

        response = APIClient().post(reverse('password-reset-confirm'), self.reset_payload(), format='json')

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(self.refresh_status(refresh_a), status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(self.refresh_status(refresh_b), status.HTTP_401_UNAUTHORIZED)
        # Other accounts keep their sessions.
        self.assertEqual(self.refresh_status(bystander_refresh), status.HTTP_200_OK)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))

    def test_failed_password_reset_revokes_nothing(self):
        _, refresh = self.login()
        payload = self.reset_payload()
        payload['token'] = 'bad-token'

        response = APIClient().post(reverse('password-reset-confirm'), payload, format='json')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.refresh_status(refresh), status.HTTP_200_OK)

    # -- change password --------------------------------------------------
    def change_password(self, access, **extra):
        return APIClient().post(
            reverse('change-password'),
            {'current_password': OLD_PASSWORD, 'new_password': NEW_PASSWORD, **extra},
            format='json',
            HTTP_AUTHORIZATION=f'Bearer {access}',
        )

    def test_change_password_without_refresh_revokes_all_sessions(self):
        access, refresh_a = self.login()
        _, refresh_b = self.login()

        response = self.change_password(access)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(self.refresh_status(refresh_a), status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(self.refresh_status(refresh_b), status.HTTP_401_UNAUTHORIZED)

    def test_change_password_keeps_only_the_presented_refresh_token(self):
        access, refresh_a = self.login()
        _, refresh_b = self.login()

        response = self.change_password(access, refresh=refresh_a)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(self.refresh_status(refresh_b), status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(self.refresh_status(refresh_a), status.HTTP_200_OK)

    def test_change_password_ignores_a_refresh_token_of_another_user(self):
        access, refresh_a = self.login()
        other = User.objects.create_user(
            email='other@example.com', password=OLD_PASSWORD, full_name='Other', is_verified=True
        )
        _, other_refresh = self.login(other)

        response = self.change_password(access, refresh=other_refresh)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(self.refresh_status(refresh_a), status.HTTP_401_UNAUTHORIZED)
        # The other account is never touched.
        self.assertEqual(self.refresh_status(other_refresh), status.HTTP_200_OK)

    def test_change_password_with_garbage_refresh_revokes_everything(self):
        access, refresh_a = self.login()
        response = self.change_password(access, refresh='not-a-token')
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(self.refresh_status(refresh_a), status.HTTP_401_UNAUTHORIZED)

    def test_wrong_current_password_revokes_nothing(self):
        access, refresh = self.login()
        response = APIClient().post(
            reverse('change-password'),
            {'current_password': 'wrong', 'new_password': NEW_PASSWORD},
            format='json',
            HTTP_AUTHORIZATION=f'Bearer {access}',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(BlacklistedToken.objects.filter(token__user=self.user).exists())
        self.assertTrue(OutstandingToken.objects.filter(user=self.user).exists())
        self.assertEqual(self.refresh_status(refresh), status.HTTP_200_OK)


@override_settings(ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'])
class PreRegistrationTakeoverTests(APITestCase):
    """A repeated register for a pending email must not keep the first
    registrant's password: otherwise whoever pre-registers a victim's email
    chooses the password of the account the victim verifies."""

    email = 'victim@example.com'
    attacker_password = 'Attacker-Pass-123456'
    victim_password = 'Victim-Pass-7890123'

    def setUp(self):
        cache.clear()

    def register(self, password, full_name='Someone'):
        with patch('apps.users.views.send_email_otp.delay') as mocked:
            response = self.client.post(
                reverse('register'),
                {
                    'email': self.email,
                    'full_name': full_name,
                    'phone_number': '',
                    'password': password,
                    'password_confirm': password,
                },
                format='json',
            )
        code = mocked.call_args.args[1] if mocked.call_count else None
        return response, code

    def age_cooldown(self):
        PendingRegistration.objects.filter(normalized_email=self.email).update(
            last_otp_sent_at=timezone.now() - timedelta(seconds=61)
        )

    def verify(self, code):
        return self.client.post(reverse('verify-email'), {'email': self.email, 'code': code}, format='json')

    def test_victim_registration_after_attacker_wins_the_password_and_gets_a_fresh_code(self):
        self.register(self.attacker_password, 'Attacker')
        self.age_cooldown()

        response, victim_code = self.register(self.victim_password, 'Victim')

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIsNotNone(victim_code)
        pending = PendingRegistration.objects.get(normalized_email=self.email)
        self.assertEqual(pending.full_name, 'Victim')
        self.assertTrue(check_password(self.victim_password, pending.password_hash))
        self.assertFalse(check_password(self.attacker_password, pending.password_hash))
        self.assertEqual(self.verify(victim_code).status_code, status.HTTP_200_OK)
        user = User.objects.get(email=self.email)
        self.assertTrue(user.check_password(self.victim_password))
        self.assertFalse(user.check_password(self.attacker_password))

    def test_previous_code_is_dead_after_credentials_are_overwritten(self):
        _, attacker_code = self.register(self.attacker_password)
        self.age_cooldown()
        self.register(self.victim_password)

        response = self.verify(attacker_code)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(User.objects.filter(email=self.email).exists())

    def test_different_password_inside_cooldown_overwrites_and_kills_the_inflight_code(self):
        _, attacker_code = self.register(self.attacker_password)

        response, sent_code = self.register(self.victim_password)

        # Cooldown still applies: no new email, same response shape.
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(
            set(response.data), {'verification_required', 'email', 'expires_in', 'resend_after_seconds'}
        )
        self.assertIsNone(sent_code)
        self.assertGreater(response.data['resend_after_seconds'], 0)
        pending = PendingRegistration.objects.get(normalized_email=self.email)
        self.assertTrue(check_password(self.victim_password, pending.password_hash))
        self.assertEqual(self.verify(attacker_code).status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(User.objects.filter(email=self.email).exists())

        # After the cooldown the resend flow issues a code bound to the
        # newest credentials.
        self.age_cooldown()
        with patch('apps.users.views.send_email_otp.delay') as mocked:
            resent = self.client.post(reverse('resend-otp'), {'email': self.email}, format='json')
        self.assertEqual(resent.status_code, status.HTTP_200_OK)
        self.assertEqual(self.verify(mocked.call_args.args[1]).status_code, status.HTTP_200_OK)
        self.assertTrue(User.objects.get(email=self.email).check_password(self.victim_password))

    def test_same_password_retry_inside_cooldown_keeps_the_mailed_code_valid(self):
        _, code = self.register(self.victim_password)

        response, resent_code = self.register(self.victim_password)

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIsNone(resent_code)
        self.assertEqual(self.verify(code).status_code, status.HTTP_200_OK)

    @override_settings(OTP_MAX_SENDS_PER_WINDOW=1)
    def test_hourly_send_budget_still_blocks_and_does_not_overwrite(self):
        self.register(self.attacker_password, 'Attacker')
        self.age_cooldown()

        response, code = self.register(self.victim_password, 'Victim')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIsNone(code)
        pending = PendingRegistration.objects.get(normalized_email=self.email)
        self.assertEqual(pending.full_name, 'Attacker')
        self.assertTrue(check_password(self.attacker_password, pending.password_hash))
