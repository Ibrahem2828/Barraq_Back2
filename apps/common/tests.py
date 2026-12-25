from datetime import timedelta

import environ
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.http import HttpResponse
from django.middleware.security import SecurityMiddleware
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from apps.common.env_config import (
    resolve_list_setting,
    validate_allowed_hosts,
    validate_origin_url,
    validate_secret_key,
)

# The project test runner discovers each installed app through its historical
# ``tests.py`` module. Import the generated-contract surface sweep here so it
# is part of every unlabeled CI/test run as well as direct targeted runs.
from apps.common.test_api_surface import OpenAPISurfaceTests  # noqa: F401
from apps.common.test_deployment_config import (  # noqa: F401
    ProductionComposeTests,
    UploadSizeChainTests,
)
from apps.quizzes.models import Quiz
from apps.study_plans.models import StudyPlan
from apps.subjects.models import EducationStage, Subject

User = get_user_model()


def _env_from(mapping):
    env = environ.Env()
    env.ENVIRON = dict(mapping)
    return env


class ResolveListSettingTests(SimpleTestCase):
    """Guards against the CSRF_TRUSTED_ORIGINS / DJANGO_CSRF_TRUSTED_ORIGINS
    naming conflict silently dropping real production domains."""

    def test_reads_primary_key_when_only_it_is_set(self):
        env = _env_from({
            'CSRF_TRUSTED_ORIGINS': 'https://api.barraq.example,https://dashboard.barraq.example',
        })

        result = resolve_list_setting(env, 'CSRF_TRUSTED_ORIGINS', fallback_keys=('DJANGO_CSRF_TRUSTED_ORIGINS',))

        self.assertEqual(
            result,
            ['https://api.barraq.example', 'https://dashboard.barraq.example'],
        )

    def test_raises_when_only_a_legacy_fallback_key_is_set(self):
        env = _env_from({
            'DJANGO_CSRF_TRUSTED_ORIGINS': 'https://api.barraq.example,https://dashboard.barraq.example',
        })

        with self.assertRaises(ValueError):
            resolve_list_setting(env, 'CSRF_TRUSTED_ORIGINS', fallback_keys=('DJANGO_CSRF_TRUSTED_ORIGINS',))

    def test_raises_when_both_primary_and_legacy_key_are_set(self):
        env = _env_from({
            'CSRF_TRUSTED_ORIGINS': 'http://localhost:3000',
            'DJANGO_CSRF_TRUSTED_ORIGINS': 'https://api.barraq.example',
        })

        with self.assertRaises(ValueError):
            resolve_list_setting(env, 'CSRF_TRUSTED_ORIGINS', fallback_keys=('DJANGO_CSRF_TRUSTED_ORIGINS',))

    def test_falls_back_to_default_when_nothing_is_set(self):
        env = _env_from({})

        result = resolve_list_setting(
            env, 'CSRF_TRUSTED_ORIGINS',
            fallback_keys=('DJANGO_CSRF_TRUSTED_ORIGINS',),
            default=['https://cors-origin.example'],
        )

        self.assertEqual(result, ['https://cors-origin.example'])


class ProductionEnvironmentValidationTests(SimpleTestCase):
    def test_secret_key_rejects_low_entropy_value(self):
        with self.assertRaises(ValueError):
            validate_secret_key('a' * 60)

    def test_origin_requires_https_when_requested(self):
        with self.assertRaises(ValueError):
            validate_origin_url(
                'http://dashboard.example',
                setting_name='CORS_ALLOWED_ORIGINS',
                require_https=True,
            )

    def test_origin_rejects_paths_and_credentials(self):
        with self.assertRaises(ValueError):
            validate_origin_url(
                'https://user:secret@dashboard.example/app',
                setting_name='CORS_ALLOWED_ORIGINS',
                require_https=True,
            )

    def test_allowed_hosts_cannot_use_wildcard(self):
        with self.assertRaises(ValueError):
            validate_allowed_hosts(['*'], public_api_hostname='api.example')

    def test_allowed_hosts_must_cover_public_api_host(self):
        with self.assertRaises(ValueError):
            validate_allowed_hosts(['dashboard.example'], public_api_hostname='api.example')


@override_settings(ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'])
class SystemAPITestCase(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='system-user@example.com',
            password='StrongPass123',
            full_name='System User',
        )
        self.other_user = User.objects.create_user(
            email='other-system-user@example.com',
            password='StrongPass123',
            full_name='Other System User',
        )
        self.admin = User.objects.create_superuser(
            email='system-admin@example.com',
            password='StrongPass123',
            full_name='System Admin',
        )

    def authenticate(self, user=None):
        self.client.force_authenticate(user or self.user)

    def seed_data(self):
        call_command('seed_academic_data')

    def test_health_endpoint_returns_200(self):
        response = self.client.get(reverse('health-check'))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data['success'])
        self.assertEqual(response.data['data']['status'], 'ready')

    def test_meta_endpoint_returns_200(self):
        response = self.client.get(reverse('project-meta'))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data['success'])
        self.assertEqual(response.data['data']['api_version'], 'v1')
        self.assertEqual(response.data['data']['version'], '4.0.0')
        self.assertTrue(response.data['data']['features']['quizzes'])

    def test_seed_academic_data_runs_successfully(self):
        # Migrations already seed the Baccalaureate stage, the four
        # school/university stages and the health-faculty stages; on a fresh
        # database the command updates those rows in place, adding nothing.
        stages, subjects = EducationStage.objects.count(), Subject.objects.count()
        self.seed_data()

        self.assertEqual(EducationStage.objects.count(), stages)
        self.assertEqual(Subject.objects.count(), subjects)
        self.assertEqual(EducationStage.objects.get(name='الابتدائية').order, 2)

    def test_seed_academic_data_is_idempotent(self):
        stages, subjects = EducationStage.objects.count(), Subject.objects.count()
        self.seed_data()
        self.seed_data()

        self.assertEqual(EducationStage.objects.count(), stages)
        self.assertEqual(Subject.objects.count(), subjects)

    def test_subject_filters_work_after_seed(self):
        self.seed_data()
        stage = EducationStage.objects.get(name='الابتدائية')

        response = self.client.get(
            reverse('subjects'),
            {'education_stage': stage.id},
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['count'], 5)
        self.assertTrue(
            all(item['education_stage'] == stage.id for item in response.data['results'])
        )

    def test_unauthenticated_user_cannot_access_study_plans(self):
        response = self.client.get(reverse('study-plan-list'))

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertFalse(response.data['success'])

    def test_unauthenticated_user_cannot_access_quizzes(self):
        response = self.client.get(reverse('quiz-list'))

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertFalse(response.data['success'])

    def test_user_cannot_see_other_user_study_plan(self):
        self.seed_data()
        subject = Subject.objects.filter(name='الرياضيات').order_by('id').first()
        plan = StudyPlan.objects.create(
            user=self.other_user,
            title='Other User Plan',
            subject=subject,
            start_date=timezone.localdate(),
            end_date=timezone.localdate() + timedelta(days=2),
            daily_study_minutes=60,
            difficulty_level=StudyPlan.DifficultyLevel.MEDIUM,
            generation_type=StudyPlan.GenerationType.MANUAL,
            status=StudyPlan.Status.ACTIVE,
        )

        self.authenticate(self.user)
        response = self.client.get(reverse('study-plan-detail', args=[plan.id]))

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_user_cannot_see_other_user_quiz(self):
        self.seed_data()
        subject = Subject.objects.filter(name='الفيزياء').order_by('id').first()
        quiz = Quiz.objects.create(
            user=self.other_user,
            subject=subject,
            title='Other User Quiz',
            topic='Forces',
            difficulty_level='medium',
            quiz_type='practice',
            generation_type='manual',
            status='published',
            questions_count=0,
        )

        self.authenticate(self.user)
        response = self.client.get(reverse('quiz-detail', args=[quiz.id]))

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_schema_endpoint_returns_200(self):
        self.authenticate(self.admin)
        response = self.client.get(reverse('api-schema'))

        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_docs_endpoint_returns_200(self):
        self.authenticate(self.admin)
        response = self.client.get(reverse('api-docs'))

        self.assertEqual(response.status_code, status.HTTP_200_OK)


class SecureProxyForwardedProtoTests(SimpleTestCase):
    """Regression guard for the internal-service SSL-redirect bug: the web
    BFF and admin dashboard call Django directly over the private Docker
    network (bypassing the Caddy gateway, which normally sets this header
    for public traffic), so with SECURE_SSL_REDIRECT=True (the production
    default), Django's SecurityMiddleware 301-redirects any request that
    doesn't carry X-Forwarded-Proto: https to an HTTPS URL nothing
    internally serves. web/src/lib/api/backend.ts and
    Baraq_Dashboard_Professional/lib/api/{backend-http,auth/edge-session}.ts
    now set this header on every internal call; this test pins the Django
    side of that contract (SECURE_PROXY_SSL_HEADER, config/settings.py) so a
    future change can't silently break it again. Uses SecurityMiddleware
    directly (matching Django's own test suite for this middleware) rather
    than the full test client, since SECURE_SSL_REDIRECT is cached on the
    middleware instance at construction time and a mid-test
    override_settings() isn't guaranteed to reach an already-built chain.
    """

    def _run(self, **extra):
        middleware = SecurityMiddleware(lambda request: HttpResponse())
        # Deliberately NOT a health path: those are in SECURE_REDIRECT_EXEMPT
        # so container probes reach the app over loopback HTTP. This test is
        # about the X-Forwarded-Proto contract for ordinary internal calls,
        # and must use a path the redirect actually applies to.
        request = RequestFactory().get('/api/v1/student-sources/', **extra)
        return middleware(request)

    @override_settings(SECURE_SSL_REDIRECT=True)
    def test_plain_http_without_forwarded_proto_header_is_redirected(self):
        response = self._run()

        self.assertEqual(response.status_code, 301)

    @override_settings(SECURE_SSL_REDIRECT=True)
    def test_plain_http_with_forwarded_proto_https_header_is_not_redirected(self):
        response = self._run(HTTP_X_FORWARDED_PROTO='https')

        self.assertEqual(response.status_code, 200)


class ErrorEnvelopeContractTests(APITestCase):
    """The single machine-readable error contract every client branches on.

    Every error response carries a stable top-level ``code``. A domain
    exception that declares its own code (``file_size_limit_exceeded``,
    ``character_not_allowed``, ...) surfaces that code; everything else falls
    back to a status-derived one. Before this, the top-level code was
    *always* status-derived, so the real code stayed buried under ``errors``
    and clients reading the documented field saw ``permission_denied`` for
    every predictable plan failure.
    """

    def setUp(self):
        self.user = User.objects.create_user(
            email='envelope@example.com',
            password='StrongPass123',
            full_name='Envelope User',
        )

    def assertEnvelope(self, response, *, status_code, code):
        self.assertEqual(response.status_code, status_code)
        for key in ('success', 'message', 'errors', 'code'):
            self.assertIn(key, response.data, f'envelope is missing "{key}"')
        self.assertFalse(response.data['success'])
        self.assertTrue(response.data['message'])
        self.assertEqual(response.data['code'], code)

    def test_authentication_error_has_a_stable_code(self):
        response = self.client.get(reverse('student-source-list'))
        self.assertEnvelope(response, status_code=401, code='authentication_error')

    def test_validation_error_keeps_field_errors_and_its_code(self):
        self.client.force_authenticate(self.user)
        response = self.client.post(reverse('student-source-list'), {}, format='multipart')
        self.assertEnvelope(response, status_code=400, code='validation_error')
        self.assertTrue(response.data['errors'])

    def test_not_found_has_a_stable_code(self):
        self.client.force_authenticate(self.user)
        response = self.client.get(reverse('student-source-detail', args=[999999]))
        self.assertEnvelope(response, status_code=404, code='not_found')

    def test_subscription_file_limit_surfaces_its_domain_code(self):
        """The regression this contract exists for.

        A predictable, actionable failure must not reach the client as a
        generic `permission_denied` -- that is what made every client-side
        subscription-limit mapping dead code.
        """
        from apps.common.exceptions import custom_exception_handler
        from apps.subscriptions.exceptions import SubscriptionLimitExceeded

        exc = SubscriptionLimitExceeded(
            'حجم الملف أكبر من الحد المسموح (50MB).',
            code='file_size_limit_exceeded',
            limit=50,
            usage=60,
        )
        response = custom_exception_handler(exc, {'request': None})

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data['code'], 'file_size_limit_exceeded')
        self.assertNotEqual(response.data['code'], 'permission_denied')
        # The nested copy stays, so any client already reading it keeps working.
        self.assertEqual(response.data['errors']['code'], 'file_size_limit_exceeded')
        self.assertEqual(int(response.data['errors']['limit']), 50)

    def test_subscription_feature_block_surfaces_its_domain_code(self):
        from apps.common.exceptions import custom_exception_handler
        from apps.subscriptions.exceptions import SubscriptionFeatureNotAllowed

        exc = SubscriptionFeatureNotAllowed(
            'هذه الشخصية غير متاحة في خطتك الحالية.',
            code='character_not_allowed',
            character='kholasa',
        )
        response = custom_exception_handler(exc, {'request': None})

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data['code'], 'character_not_allowed')

    def test_plain_permission_denied_keeps_the_generic_code(self):
        """Backward compatibility: only an explicitly declared domain code is
        promoted. A bare PermissionDenied must not change shape."""
        from rest_framework.exceptions import PermissionDenied

        from apps.common.exceptions import custom_exception_handler

        response = custom_exception_handler(PermissionDenied(), {'request': None})

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data['code'], 'permission_denied')

    def test_rate_limit_has_its_own_code_not_request_error(self):
        from rest_framework.exceptions import Throttled

        from apps.common.exceptions import custom_exception_handler

        response = custom_exception_handler(Throttled(wait=30), {'request': None})

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.data['code'], 'rate_limited')

    def test_a_serializer_field_named_code_is_not_mistaken_for_a_domain_code(self):
        """Guard against promoting user input.

        SubscriptionPlan has a `code` field, so a validation error can legally
        contain an errors key called `code`. DRF renders field errors as
        lists, and only a bare string is promoted -- but assert it, because
        promoting attacker-influenced input into the contract would be worse
        than the bug this fixes.
        """
        from rest_framework.exceptions import ValidationError

        from apps.common.exceptions import custom_exception_handler

        response = custom_exception_handler(
            ValidationError({'code': 'this-is-a-field-error'}), {'request': None}
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['code'], 'validation_error')


class HealthProbeTests(APITestCase):
    """A health check must actually reach the application.

    The container probes hit plain HTTP on loopback, bypassing the gateway
    that sets X-Forwarded-Proto. With SECURE_SSL_REDIRECT on, Django answered
    301 -- and `curl --fail` does not treat a 301 as failure, so the probe
    reported healthy while never touching the app.
    """

    @override_settings(SECURE_SSL_REDIRECT=True, DEBUG=False)
    def test_liveness_answers_directly_over_plain_http(self):
        response = self.client.get(reverse('health-live'))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        # EnvelopeJSONRenderer wraps the payload under `data`.
        self.assertEqual(response.data['data']['status'], 'ok')

    @override_settings(SECURE_SSL_REDIRECT=True, DEBUG=False)
    def test_readiness_answers_directly_over_plain_http(self):
        response = self.client.get(reverse('health-ready'))

        self.assertIn(
            response.status_code,
            (status.HTTP_200_OK, status.HTTP_503_SERVICE_UNAVAILABLE),
        )
        self.assertNotEqual(response.status_code, status.HTTP_301_MOVED_PERMANENTLY)

    def test_the_exemption_is_limited_to_the_probe_paths(self):
        import re

        from django.conf import settings as django_settings

        patterns = [re.compile(p) for p in django_settings.SECURE_REDIRECT_EXEMPT]

        def exempt(path):
            return any(p.search(path.lstrip('/')) for p in patterns)

        for path in ('api/health/live/', 'api/v1/health/ready/', 'api/v1/health/'):
            self.assertTrue(exempt(path), path)
        for path in ('api/v1/student-sources/', 'api/v1/auth/login/', 'api/v1/admin/me/'):
            self.assertFalse(exempt(path), f'{path} must still be redirected to HTTPS')


class HealthProbeThrottleTests(APITestCase):
    """Every container probe arrives from loopback, so they all share one
    anonymous throttle bucket (60/hour). Once the probes themselves used it
    up, every check answered 429 and Docker marked a working backend
    unhealthy -- which also blocks services that depend on it being healthy.
    """

    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_probes_are_never_rate_limited(self):
        for name in ('health-live', 'health-ready', 'health-check'):
            for attempt in range(70):
                response = self.client.get(reverse(name))
                self.assertNotEqual(
                    response.status_code,
                    status.HTTP_429_TOO_MANY_REQUESTS,
                    f'{name} throttled on request {attempt + 1}',
                )


class InternalAIRedirectExemptionTests(SimpleTestCase):
    """The AI microservice calls these endpoints container-to-container over
    plain HTTP, without X-Forwarded-Proto, and its client deliberately does
    not follow redirects. A 301 here silently broke every AI job that has to
    read a source. Uses SecurityMiddleware directly, like
    SecureProxyForwardedProtoTests, because the redirect setting is cached on
    the middleware instance at construction time.
    """

    def _run(self, path):
        middleware = SecurityMiddleware(lambda request: HttpResponse())
        return middleware(RequestFactory().get(path))

    @override_settings(SECURE_SSL_REDIRECT=True)
    def test_internal_ai_paths_answer_over_plain_http(self):
        for path in (
            '/api/internal/v1/ai/sources/1/manifest/',
            '/api/internal/v1/ai/sources/1/download/',
            '/api/internal/v1/ai/collections/1/manifest/',
            '/api/internal/v1/ai/users/1/context/',
            '/api/internal/v1/ai/webhooks/jobs/',
        ):
            self.assertEqual(self._run(path).status_code, 200, path)

    @override_settings(SECURE_SSL_REDIRECT=True)
    def test_the_exemption_does_not_leak_to_public_routes(self):
        for path in ('/api/v1/ai/jobs/', '/api/internal/v1/other/', '/api/v1/student-sources/'):
            self.assertEqual(self._run(path).status_code, 301, path)


class BeatSchedulePathTests(SimpleTestCase):
    """Beat's default schedule file lands in /app, which is root-owned while
    beat runs as the non-root `baraq` user: it crash-looped in production with
    "Permission denied: 'celerybeat-schedule'", so no periodic task ran."""

    def test_backend_beat_writes_its_schedule_to_a_writable_path(self):
        from apps.common.test_deployment_config import load_compose

        command = [str(part) for part in load_compose()['services']['backend-beat']['command']]
        schedule = [part for part in command if part.startswith('--schedule=')]

        self.assertEqual(len(schedule), 1, command)
        self.assertTrue(schedule[0].split('=', 1)[1].startswith('/tmp/'), command)


class DjangoAdminPathTests(APITestCase):
    """Django's admin is mounted at DJANGO_ADMIN_URL, so production can move
    it off the guessable /admin/."""

    def _reload_urls(self):
        import importlib

        from django.urls import clear_url_caches

        import config.urls

        importlib.reload(config.urls)
        clear_url_caches()

    def test_the_admin_moves_with_the_setting(self):
        self.addCleanup(self._reload_urls)
        with self.settings(DJANGO_ADMIN_URL='hidden-panel-7f3c/', SECURE_SSL_REDIRECT=False):
            self._reload_urls()
            self.assertEqual(reverse('admin:index'), '/hidden-panel-7f3c/')
            self.assertEqual(self.client.get('/admin/').status_code, status.HTTP_404_NOT_FOUND)
            self.assertEqual(self.client.get('/hidden-panel-7f3c/').status_code, status.HTTP_302_FOUND)

    def test_default_path_is_unchanged(self):
        from django.conf import settings

        self.assertEqual(reverse('admin:index'), '/' + settings.DJANGO_ADMIN_URL)


@override_settings(CORS_ALLOWED_ORIGINS=['https://localhost'])
class NativeAppCorsTests(APITestCase):
    """The mobile app calls the API from its WebView origin with a Bearer token."""

    def test_preflight_allows_the_request_id_header(self):
        response = self.client.options(
            '/api/v1/auth/login/',
            HTTP_ORIGIN='https://localhost',
            HTTP_ACCESS_CONTROL_REQUEST_METHOD='POST',
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS='authorization, content-type, x-request-id',
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response['access-control-allow-origin'], 'https://localhost')
        allowed = {header.strip() for header in response['access-control-allow-headers'].split(',')}
        self.assertTrue({'authorization', 'content-type', 'x-request-id'} <= allowed)

    def test_response_exposes_request_id_and_retry_after(self):
        response = self.client.get('/api/health/', HTTP_ORIGIN='https://localhost')

        exposed = {header.strip() for header in response['access-control-expose-headers'].split(',')}
        self.assertEqual(exposed, {'x-request-id', 'retry-after'})

    def test_an_unlisted_origin_gets_no_cors_grant(self):
        response = self.client.get('/api/health/', HTTP_ORIGIN='https://evil.example')

        self.assertNotIn('access-control-allow-origin', response)


class ValidationMessageTests(SimpleTestCase):
    """A 400 must tell the client what is actually wrong.

    The envelope reported a flat ``Validation error`` for every rejection,
    so the web form could only say "check what you entered" while the real
    reason sat unread under ``errors``.
    """

    def _handle(self, detail):
        from rest_framework.exceptions import ValidationError

        from apps.common.exceptions import custom_exception_handler

        return custom_exception_handler(ValidationError(detail), {'request': None})

    def test_a_field_error_reaches_the_message(self):
        response = self._handle({'password': ['كلمة المرور هذه شائعة جداً.']})
        self.assertEqual(response.data['message'], 'كلمة المرور هذه شائعة جداً.')

    def test_the_field_mapping_is_still_there_for_the_form(self):
        response = self._handle({'password': ['كلمة المرور هذه شائعة جداً.']})
        self.assertEqual(response.data['errors']['password'], ['كلمة المرور هذه شائعة جداً.'])
        self.assertEqual(response.data['code'], 'validation_error')
        self.assertIs(response.data['success'], False)

    def test_an_object_level_error_wins_over_a_field_error(self):
        response = self._handle(
            {'email': ['field level'], 'non_field_errors': ['object level']}
        )
        self.assertEqual(response.data['message'], 'object level')

    def test_a_nested_serializer_error_is_found(self):
        response = self._handle({'profile': {'city': ['مدينة غير معروفة.']}})
        self.assertEqual(response.data['message'], 'مدينة غير معروفة.')

    def test_an_empty_payload_falls_back_to_the_generic_message(self):
        from apps.common.exceptions import first_validation_message

        self.assertIsNone(first_validation_message({}))
        self.assertIsNone(first_validation_message({'a': ['   ']}))

    def test_it_does_not_recurse_forever(self):
        from apps.common.exceptions import first_validation_message

        deep = {'a': {'b': {'c': {'d': {'e': {'f': ['too deep']}}}}}}
        self.assertIsNone(first_validation_message(deep))
