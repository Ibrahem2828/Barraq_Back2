"""Operator check for the transactional-mail path. Never prints secrets.

    python manage.py check_email_delivery            # config + SMTP handshake
    python manage.py check_email_delivery --to a@b   # also send one test message

The handshake opens a real connection with the configured settings (TLS mode,
timeout, credentials) and closes it without sending anything. ``--to`` sends one
clearly labelled test message to an address the operator controls; it is never
sent implicitly. Only the exception class and SMTP status code are reported on
failure, because provider error text can echo credentials or addresses.
DNS authentication is checked separately: scripts/check_email_domain.py.
"""

from __future__ import annotations

import contextlib
import smtplib
import socket
import ssl
from email.utils import parseaddr

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.core.management.base import BaseCommand, CommandError

from apps.common.env_config import validate_transactional_email_config
from apps.users.emailing import _headers, _sender


def _failure(exc: Exception) -> str:
    """A sanitized one-line reason: class and numeric SMTP code only."""

    code = getattr(exc, "smtp_code", None)
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return f"SMTPAuthenticationError (code {code}): credentials rejected"
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return f"timeout after {settings.EMAIL_TIMEOUT}s: host unreachable or filtered"
    if isinstance(exc, ssl.SSLError):
        return "SSLError: TLS negotiation failed (check EMAIL_PORT with EMAIL_USE_TLS/EMAIL_USE_SSL)"
    if isinstance(exc, socket.gaierror):
        return "gaierror: EMAIL_HOST did not resolve"
    suffix = f" (code {code})" if code else ""
    return f"{type(exc).__name__}{suffix}"


class Command(BaseCommand):
    help = "Validate transactional-mail settings and the SMTP handshake without printing secrets."

    def add_arguments(self, parser):
        parser.add_argument("--to", help="Send one labelled test message to this address you control.")

    def handle(self, *args, **options):
        out = self.stdout.write
        _, sender = parseaddr(settings.DEFAULT_FROM_EMAIL)
        out(f"backend      : {settings.EMAIL_BACKEND}")
        out(f"host:port    : {settings.EMAIL_HOST or '(unset)'}:{settings.EMAIL_PORT}")
        out(f"tls / ssl    : {settings.EMAIL_USE_TLS} / {settings.EMAIL_USE_SSL}")
        out(f"timeout      : {settings.EMAIL_TIMEOUT}s")
        out(f"credentials  : user {'set' if settings.EMAIL_HOST_USER else 'MISSING'}, "
            f"password {'set' if settings.EMAIL_HOST_PASSWORD else 'MISSING'}")
        out(f"sender domain: {sender.rsplit('@', 1)[-1] if '@' in sender else '(invalid)'}  "
            f"message-id domain: {settings.EMAIL_MESSAGE_ID_DOMAIN}")

        problems = []
        try:
            validate_transactional_email_config(
                backend=settings.EMAIL_BACKEND,
                host=settings.EMAIL_HOST,
                port=settings.EMAIL_PORT,
                username=settings.EMAIL_HOST_USER,
                password=settings.EMAIL_HOST_PASSWORD,
                use_tls=settings.EMAIL_USE_TLS,
                use_ssl=settings.EMAIL_USE_SSL,
                from_email=settings.DEFAULT_FROM_EMAIL,
                message_id_domain=settings.EMAIL_MESSAGE_ID_DOMAIN,
                password_reset_url=settings.FRONTEND_PASSWORD_RESET_URL,
            )
            out("config       : PASS (production rules)")
        except ValueError as exc:
            problems.append(f"config: {exc}")
            out(f"config       : FAIL - {exc}")

        connection = get_connection(fail_silently=False)
        try:
            connection.open()
            out("handshake    : PASS (connected, TLS and login as configured)")
        except Exception as exc:  # noqa: BLE001 -- report class only, never provider text
            problems.append("handshake")
            out(f"handshake    : FAIL - {_failure(exc)}")
        else:
            if options.get("to"):
                message = EmailMultiAlternatives(
                    subject="Baraq mail delivery check",
                    body="This is a Baraq delivery test. It contains no code. You can ignore it.",
                    from_email=_sender(),
                    to=[options["to"]],
                    headers=_headers(),
                    connection=connection,
                )
                try:
                    accepted = message.send(fail_silently=False)
                    out(f"test message : {'handed to provider' if accepted else 'REJECTED (0 accepted)'}"
                        f" (Message-ID {message.extra_headers.get('Message-ID', '')})")
                    if not accepted:
                        problems.append("send")
                except Exception as exc:  # noqa: BLE001
                    problems.append("send")
                    out(f"test message : FAIL - {_failure(exc)}")
        finally:
            with contextlib.suppress(Exception):
                connection.close()

        if problems:
            raise CommandError(f"{len(problems)} problem(s): " + "; ".join(problems))
        out("verdict      : OK (this proves transport only; run scripts/check_email_domain.py for SPF/DKIM/DMARC)")
