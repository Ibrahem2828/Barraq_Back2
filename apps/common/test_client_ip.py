"""Real-client-IP resolution, the throttles built on it, and the 500 handler."""

from __future__ import annotations

import json
import logging
from unittest import mock

from django.test import RequestFactory, SimpleTestCase, override_settings
from rest_framework.request import Request
from rest_framework.throttling import AnonRateThrottle

from apps.common.client_ip import get_client_ip, get_trusted_client_ip
from apps.common.exceptions import custom_exception_handler
from apps.common.logging import JsonFormatter, current_request_id
from apps.common.throttling import (
    ClientIPAnonRateThrottle,
    ClientIPScopedRateThrottle,
    ClientIPUserRateThrottle,
)

HEADER = "X-Baraq-Client-IP"


def _request(remote_addr, header_value=None, xff=None):
    extra = {"REMOTE_ADDR": remote_addr}
    if header_value is not None:
        extra["HTTP_X_BARAQ_CLIENT_IP"] = header_value
    if xff is not None:
        extra["HTTP_X_FORWARDED_FOR"] = xff
    return RequestFactory().get("/", **extra)


@override_settings(CLIENT_IP_HEADER=HEADER)
class ClientIPResolverTests(SimpleTestCase):
    def test_trusted_private_peer_uses_header(self):
        for peer in ("172.18.0.5", "10.0.0.3", "192.168.1.9", "127.0.0.1", "::1", "fd00::5"):
            with self.subTest(peer=peer):
                self.assertEqual(get_client_ip(_request(peer, "203.0.113.7")), "203.0.113.7")

    def test_ipv4_mapped_private_peer_is_trusted(self):
        self.assertEqual(get_client_ip(_request("::ffff:172.18.0.5", "203.0.113.7")), "203.0.113.7")

    def test_public_peer_header_is_ignored(self):
        self.assertEqual(get_client_ip(_request("8.8.8.8", "203.0.113.7")), "8.8.8.8")
        self.assertIsNone(get_trusted_client_ip(_request("8.8.8.8", "203.0.113.7")))

    def test_invalid_header_falls_back_to_remote_addr(self):
        for bad in ("not-an-ip", "", "1.2.3.4, 5.6.7.8", "999.1.1.1", "1.2.3.4:80"):
            with self.subTest(value=bad):
                self.assertEqual(get_client_ip(_request("172.18.0.5", bad)), "172.18.0.5")

    def test_missing_header_falls_back_to_remote_addr(self):
        self.assertEqual(get_client_ip(_request("172.18.0.5")), "172.18.0.5")

    def test_header_value_is_normalised(self):
        self.assertEqual(get_client_ip(_request("10.0.0.3", " 2001:DB8::1 ")), "2001:db8::1")

    def test_x_forwarded_for_is_never_trusted(self):
        self.assertEqual(get_client_ip(_request("172.18.0.5", None, xff="203.0.113.7")), "172.18.0.5")

    def test_malformed_remote_addr_is_not_trusted(self):
        self.assertEqual(get_client_ip(_request("garbage", "203.0.113.7")), "garbage")

    def test_none_request(self):
        self.assertIsNone(get_client_ip(None))


class ClientIPDisabledTests(SimpleTestCase):
    @override_settings(CLIENT_IP_HEADER="")
    def test_unset_setting_ignores_header(self):
        self.assertEqual(get_client_ip(_request("172.18.0.5", "203.0.113.7")), "172.18.0.5")

    def test_default_setting_is_empty(self):
        from django.conf import settings

        self.assertEqual(settings.CLIENT_IP_HEADER, "")


@override_settings(CLIENT_IP_HEADER=HEADER)
class ClientIPThrottleTests(SimpleTestCase):
    def test_throttles_key_on_trusted_header(self):
        request = Request(_request("172.18.0.5", "203.0.113.7"))
        for cls in (ClientIPAnonRateThrottle, ClientIPUserRateThrottle, ClientIPScopedRateThrottle):
            with self.subTest(cls=cls.__name__):
                self.assertEqual(cls().get_ident(request), "203.0.113.7")

    def test_distinct_clients_behind_one_hop_get_distinct_idents(self):
        throttle = ClientIPScopedRateThrottle()
        a = throttle.get_ident(Request(_request("172.18.0.5", "203.0.113.7")))
        b = throttle.get_ident(Request(_request("172.18.0.5", "203.0.113.8")))
        self.assertNotEqual(a, b)

    def test_untrusted_peer_falls_back_to_drf_default(self):
        request = Request(_request("8.8.8.8", "203.0.113.7"))
        self.assertEqual(
            ClientIPAnonRateThrottle().get_ident(request),
            AnonRateThrottle().get_ident(request),
        )
        self.assertEqual(ClientIPAnonRateThrottle().get_ident(request), "8.8.8.8")

    @override_settings(CLIENT_IP_HEADER="")
    def test_unset_setting_behaves_like_stock_drf(self):
        request = Request(_request("172.18.0.5", "203.0.113.7"))
        self.assertEqual(ClientIPScopedRateThrottle().get_ident(request), "172.18.0.5")


class UnhandledExceptionHandlerTests(SimpleTestCase):
    def _context(self, request_id="req-12345678"):
        request = RequestFactory().get("/boom/")
        request.request_id = request_id
        return {"request": Request(request), "view": None}

    def test_logs_with_traceback_and_request_id_and_keeps_envelope(self):
        try:
            raise RuntimeError("kaboom")
        except RuntimeError as exc:
            with self.assertLogs("apps.common.exceptions", level="ERROR") as captured:
                response = custom_exception_handler(exc, self._context())

        self.assertEqual(response.status_code, 500)
        self.assertEqual(set(response.data), {"success", "message", "errors", "code", "request_id"})
        self.assertEqual(response.data["code"], "server_error")
        self.assertEqual(response.data["request_id"], "req-12345678")
        self.assertNotIn("kaboom", json.dumps(response.data))

        record = captured.records[0]
        self.assertEqual(record.request_id, "req-12345678")
        self.assertEqual(record.path, "/boom/")
        self.assertIsNotNone(record.exc_info)
        self.assertIs(record.exc_info[0], RuntimeError)

    def test_reports_to_sentry_only_when_initialised(self):
        exc = RuntimeError("kaboom")
        with (
            mock.patch("sentry_sdk.is_initialized", return_value=True),
            mock.patch("sentry_sdk.capture_exception") as capture,
            self.assertLogs("apps.common.exceptions", level="ERROR"),
        ):
            custom_exception_handler(exc, self._context())
        capture.assert_called_once_with(exc)

        with (
            mock.patch("sentry_sdk.is_initialized", return_value=False),
            mock.patch("sentry_sdk.capture_exception") as capture,
            self.assertLogs("apps.common.exceptions", level="ERROR"),
        ):
            custom_exception_handler(exc, self._context())
        capture.assert_not_called()

    def test_sentry_failure_does_not_mask_the_500(self):
        with (
            mock.patch("sentry_sdk.is_initialized", return_value=True),
            mock.patch("sentry_sdk.capture_exception", side_effect=RuntimeError("sentry down")),
            self.assertLogs("apps.common.exceptions", level="ERROR"),
        ):
            response = custom_exception_handler(RuntimeError("kaboom"), self._context())
        self.assertEqual(response.status_code, 500)

    def test_handled_errors_are_not_logged_as_unhandled(self):
        from rest_framework.exceptions import NotFound

        with self.assertNoLogs("apps.common.exceptions", level="ERROR"):
            response = custom_exception_handler(NotFound(), self._context())
        self.assertEqual(response.status_code, 404)


class JsonFormatterTests(SimpleTestCase):
    def _format(self, **extra):
        record = logging.LogRecord("apps.x", logging.INFO, __file__, 1, "msg", (), None)
        for key, value in extra.items():
            setattr(record, key, value)
        return json.loads(JsonFormatter().format(record))

    def test_codebase_extra_fields_are_kept(self):
        payload = self._format(message_id="<abc@baraqapp.com>", deleted_count=3, job_id="j1")
        self.assertEqual(payload["message_id"], "<abc@baraqapp.com>")
        self.assertEqual(payload["deleted_count"], 3)
        self.assertEqual(payload["job_id"], "j1")

    def test_zero_is_not_dropped(self):
        self.assertEqual(self._format(deleted_count=0)["deleted_count"], 0)

    def test_request_id_comes_from_context_when_not_in_extra(self):
        token = current_request_id.set("ctx-request-id")
        try:
            self.assertEqual(self._format()["request_id"], "ctx-request-id")
            self.assertEqual(self._format(request_id="explicit-id")["request_id"], "explicit-id")
        finally:
            current_request_id.reset(token)
        self.assertNotIn("request_id", self._format())
