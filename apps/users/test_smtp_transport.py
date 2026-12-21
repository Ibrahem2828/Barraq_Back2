"""The real Django SMTP transport against a local SMTP sink (no external network).

This proves the application's message really crosses an SMTP socket with the
configured timeout and sanitized failures. It does NOT prove DNS authentication,
provider acceptance or inbox placement -- those are live-environment gates.
"""

import contextlib
import socketserver
import threading
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings

from .emailing import build_otp_email


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        def w(s):
            self.wfile.write(s.encode() + b"\r\n")
            self.wfile.flush()

        w("220 sink ESMTP")
        data = False
        buf = []
        while True:
            line = self.rfile.readline()
            if not line:
                return
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            if data:
                if text == ".":
                    data = False
                    self.server.messages.append("\n".join(buf))
                    buf = []
                    w("250 queued")
                else:
                    buf.append(text)
                continue
            cmd = text.upper()
            if cmd.startswith(("EHLO", "HELO")):
                w("250 sink")
            elif cmd.startswith(("MAIL", "RCPT", "RSET", "NOOP")):
                w("250 ok")
            elif cmd.startswith("DATA"):
                data = True
                w("354 go")
            elif cmd.startswith("QUIT"):
                w("221 bye")
                return
            else:
                w("502 unsupported")


class _Sink(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.messages = []


class SmtpTransportTests(SimpleTestCase):
    def setUp(self):
        self.sink = _Sink()
        threading.Thread(target=self.sink.serve_forever, daemon=True).start()
        self.addCleanup(self.sink.server_close)
        self.addCleanup(self.sink.shutdown)
        self.port = self.sink.server_address[1]

    def _smtp(self, **extra):
        return override_settings(
            EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend",
            EMAIL_HOST="127.0.0.1", EMAIL_PORT=self.port, EMAIL_USE_TLS=False, EMAIL_USE_SSL=False,
            EMAIL_HOST_USER="", EMAIL_HOST_PASSWORD="", EMAIL_TIMEOUT=5, **extra,
        )

    def test_otp_message_is_delivered_over_a_real_smtp_socket_exactly_once(self):
        with self._smtp():
            accepted = build_otp_email("student@example.test", "482913", 10).send(fail_silently=False)
        self.assertEqual(accepted, 1)
        self.assertEqual(len(self.sink.messages), 1)
        raw = self.sink.messages[0]
        self.assertIn("Message-ID:", raw)
        self.assertIn("Auto-Submitted: auto-generated", raw)
        self.assertIn("multipart/alternative", raw)

    def test_check_command_handshake_and_labelled_test_message(self):
        out = StringIO()
        # The production-rule config check fails on a plain local sink; the transport still ran.
        with self._smtp(), contextlib.suppress(CommandError):
            call_command("check_email_delivery", "--to", "owner@example.test", stdout=out)
        text = out.getvalue()
        self.assertIn("handshake    : PASS", text)
        self.assertIn("test message : handed to provider", text)
        self.assertEqual(len(self.sink.messages), 1)
        self.assertNotIn("482913", "".join(self.sink.messages))

    def test_unreachable_host_fails_sanitized_and_nonzero(self):
        out = StringIO()
        settings_ = override_settings(
            EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend", EMAIL_HOST="127.0.0.1",
            EMAIL_PORT=1, EMAIL_USE_TLS=False, EMAIL_USE_SSL=False, EMAIL_TIMEOUT=2,
            EMAIL_HOST_USER="u", EMAIL_HOST_PASSWORD="super-secret-value",
        )
        with settings_, self.assertRaises(CommandError):
            call_command("check_email_delivery", stdout=out)
        self.assertIn("handshake    : FAIL", out.getvalue())
        self.assertNotIn("super-secret-value", out.getvalue())
