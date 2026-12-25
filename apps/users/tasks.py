import hashlib
import logging

from celery import shared_task
from django.conf import settings
from django.contrib.auth.hashers import check_password
from django.utils import timezone

from .emailing import (
    build_otp_email,
    build_password_reset_email,
    build_security_notice_email,
    build_welcome_email,
)
from .models import PendingRegistration
from .msgplus import MsgPlusDeliveryError, send_registration_code
from .services import cleanup_expired_pending_registrations

logger = logging.getLogger(__name__)


def _dispatch(message, *, kind):
    """Hand one message to the SMTP backend.

    ``send`` returns the number of messages the backend accepted. Zero means it
    took nothing, which is a delivery failure that previously looked exactly
    like success -- the task returned 0 and Celery marked it done, so a student
    waited for a code that was never sent. Raising makes the caller retry.

    Nothing identifying is logged: no code, no recipient address, no SMTP
    credentials. The Message-ID is logged so one send can be traced in the
    provider's own logs.
    """

    accepted = message.send(fail_silently=False)
    if not accepted:
        raise OSError(f'The mail backend accepted no {kind} message.')
    logger.info('%s_email_handed_to_smtp', kind, extra={'message_id': message.extra_headers.get('Message-ID', '')})
    return accepted


@shared_task(bind=True, max_retries=3, retry_backoff=True, retry_jitter=True, name="users.send_password_reset_email")
def send_password_reset_email(self, email: str, reset_url: str):
    try:
        return _dispatch(build_password_reset_email(email, reset_url), kind="password_reset")
    except Exception as exc:  # noqa: BLE001 -- any send failure should retry, not crash the worker
        raise self.retry(exc=exc) from exc


@shared_task(bind=True, max_retries=3, retry_backoff=True, retry_jitter=True, name="users.send_email_otp")
def send_email_otp(self, email: str, code: str):
    if settings.REGISTRATION_OTP_CHANNEL != "email":
        return None
    try:
        return _dispatch(build_otp_email(email, code, settings.OTP_TTL_MINUTES), kind="otp")
    except Exception as exc:  # noqa: BLE001 -- any send failure should retry, not crash the worker
        raise self.retry(exc=exc) from exc


@shared_task(bind=True, max_retries=3, ignore_result=True, name="users.send_registration_sms")
def send_registration_sms(self, pending_id: int, issued_at: str, code: str):
    if settings.REGISTRATION_OTP_CHANNEL != "sms":
        return
    now = timezone.now()
    pending = PendingRegistration.objects.filter(
        pk=pending_id, otp_channel="sms", last_otp_sent_at=issued_at, otp_expires_at__gt=now,
    ).first()
    if pending is None or not check_password(code, pending.otp_hash):
        return
    # Stable across worker retries of this exact issued code, and distinct for
    # every newly issued code without depending on DB float rounding.
    digest = hashlib.sha256(f"{pending_id}:{issued_at}".encode()).hexdigest()[:24]
    key = f"baraq-reg-{pending_id}-{digest}"
    try:
        log_id = send_registration_code(pending.phone_number, code, key, student_name=pending.full_name)
    except MsgPlusDeliveryError as exc:
        delay = max(5 * 2 ** self.request.retries, exc.retry_after or 0)
        if exc.retryable and timezone.now().timestamp() + delay < pending.otp_expires_at.timestamp():
            raise self.retry(exc=exc, countdown=delay) from None
        logger.warning("registration_sms_failed", extra={"delivery_reason": str(exc)})
        return
    logger.info("registration_sms_queued", extra={"msgplus_log_id": log_id})


@shared_task(bind=True, max_retries=3, retry_backoff=True, retry_jitter=True, name="users.send_welcome_email")
def send_welcome_email(self, email: str, full_name: str = ""):
    """Courtesy mail after activation. Never on the critical queue.

    A welcome message that fails must never look like, or delay, a failure of
    the code the student is waiting for, so this runs on the default queue and
    the caller does not wait on it.
    """

    try:
        return _dispatch(build_welcome_email(email, full_name), kind="welcome")
    except Exception as exc:  # noqa: BLE001 -- any send failure should retry, not crash the worker
        raise self.retry(exc=exc) from exc


@shared_task(bind=True, max_retries=3, retry_backoff=True, retry_jitter=True, name="users.send_security_notice")
def send_security_notice(self, email: str, event: str):
    """Tell the account owner that their password changed, so a theft is visible."""

    try:
        return _dispatch(build_security_notice_email(email, event), kind="security_notice")
    except Exception as exc:  # noqa: BLE001 -- any send failure should retry, not crash the worker
        raise self.retry(exc=exc) from exc


@shared_task(name="users.cleanup_expired_pending_registrations")
def cleanup_expired_pending_registrations_task():
    """Remove only stale temporary registration data on the normal queue."""

    deleted = cleanup_expired_pending_registrations()
    logger.info('expired_pending_registrations_cleaned', extra={'deleted_count': deleted})
    return deleted


@shared_task(name="users.flush_expired_tokens")
def flush_expired_tokens():
    """Prune expired SimpleJWT outstanding/blacklisted tokens (daily, Beat).

    Wraps the ``flushexpiredtokens`` management command so the blacklist tables
    do not grow without bound. Expired tokens are rejected on expiry alone, so
    deleting them never un-revokes a session.
    """

    from django.core.management import call_command

    call_command("flushexpiredtokens")
    logger.info("expired_jwt_tokens_flushed")
