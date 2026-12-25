"""MsgPlus v2 transport for single-recipient Syrian registration codes."""

import re
import time
import unicodedata
from email.utils import parsedate_to_datetime

import requests
from django.conf import settings

SEND_URL = "https://sms.msgplus.tech/api/v2/send"


def normalize_syrian_mobile(value: str) -> str | None:
    digits = "".join(str(unicodedata.decimal(ch)) if ch.isdecimal() else ch for ch in value)
    compact = re.sub(r"[\s()\-]", "", digits)
    match = re.fullmatch(r"(?:0|\+963|00963|963)(9[0-9]{8})", compact)
    return f"+963{match[1]}" if match else None


class MsgPlusDeliveryError(Exception):
    def __init__(self, reason: str, *, retryable: bool = False, retry_after: int | None = None):
        super().__init__(reason)
        self.retryable = retryable
        self.retry_after = retry_after


def _retry_seconds(value: str) -> int | None:
    if value.isascii() and value.isdecimal() and len(value) < 10:
        return int(value)
    try:
        return max(0, int(parsedate_to_datetime(value).timestamp() - time.time()))
    except (ValueError, OverflowError, OSError):
        return None


def _template_variables(code: str, student_name: str) -> dict[str, str]:
    if settings.MSGPLUS_TEMPLATE_ID == 1:
        return {"P1": code}
    clean_name = "".join(char for char in student_name if not unicodedata.category(char).startswith("C"))
    first_name = next(iter(clean_name.split()), "الطالب")[:12]
    return {"P1": first_name, "P2": "برّاق", "P3": code}


def send_registration_code(phone: str, code: str, idempotency_key: str, *, student_name: str) -> int:
    sender = (
        {"sender_id": settings.MSGPLUS_SENDER_ID}
        if settings.MSGPLUS_SENDER_ID
        else {"sender_name": settings.MSGPLUS_SENDER_NAME}
    )
    try:
        response = requests.post(
            SEND_URL,
            headers={
                "Authorization": f"Bearer {settings.MSGPLUS_API_KEY}",
                "X-Timestamp": str(int(time.time())),
                "Accept": "application/json",
            },
            json={
                "channel": "sms",
                "numbers": [phone.removeprefix("+")],
                "template_id": settings.MSGPLUS_TEMPLATE_ID,
                "vars": _template_variables(code, student_name),
                **sender,
                "idempotency_key": idempotency_key,
            },
            timeout=(3, 8),
            allow_redirects=False,
        )
    except (requests.Timeout, requests.ConnectionError):
        raise MsgPlusDeliveryError("network_error", retryable=True) from None
    except requests.RequestException:
        raise MsgPlusDeliveryError("request_error") from None

    if response.status_code != 202:
        raise MsgPlusDeliveryError(
            f"http_{response.status_code}",
            retryable=response.status_code == 429 or 500 <= response.status_code < 600,
            retry_after=_retry_seconds(response.headers.get("Retry-After", "")),
        )

    try:
        body = response.json()
        if body["success"] is True:
            for delivery in body["requests"]:
                if delivery["channel"] == "sms" and delivery["success"] is True:
                    log_id = delivery["sms_log_id"]
                    if type(log_id) is int and log_id > 0:
                        return log_id
    except (KeyError, TypeError, ValueError):
        pass
    raise MsgPlusDeliveryError("unexpected_response")
