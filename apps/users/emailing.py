"""Transactional emails that have to reach the inbox, not the spam folder.

A verification code that lands in spam is, for the student, a code that never
arrived. What a mailbox provider can judge from the message itself, and what
this module therefore controls:

* a real display name on a valid From address, and a Message-ID in a domain
  Baraq owns (not the container's hostname);
* multipart/alternative with a text part that says the same as the HTML part
  (HTML-only or text-less mail is a classic spam signal);
* no links, images or tracking in an OTP message, and in a reset message exactly
  one link whose visible text is its destination (a link that shows one address
  and goes to another is what phishing looks like);
* the headers that mark mail as automatic, so out-of-office replies and mailing
  list software do not answer it;
* plain, short wording in the language the student reads, with the English
  equivalent below it.

Rendering rules for the Baraq house style (deep navy #101B40, gold #D4A438,
white page): every layout is a table, every style is an inline attribute, and
there is no <style> block at all. Outlook on Windows renders with Word, which
ignores div-based layout and flexbox, and Gmail strips <style> on its mobile
apps, so a stylesheet could not be relied on anyway -- but the reason it is
absent is stronger than that. A webfont @import or any other remote asset in a
security message is a request the mailbox makes to a third party at the moment
the student opens it, which is the same signal a tracking pixel carries. Noto
Kufi Arabic is therefore named first in the font stack and used when the device
already has it; Tahoma and Segoe UI, which every target client ships with full
Arabic coverage, carry the message everywhere else. The layout is fluid rather
than media-queried, so it reflows on a phone without a stylesheet.

Authentication (SPF, DKIM, DMARC for the sending domain) is DNS and provider
configuration, not code: see docs/EMAIL_DELIVERABILITY.md.
"""

from __future__ import annotations

import re
from email.utils import formataddr, make_msgid, parseaddr

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.utils.html import escape

BRAND_AR = 'برّاق'
BRAND_EN = 'Baraq'
_CODE_PATTERN = re.compile(r'^\d{4,10}$')

# House palette. Only these three carry brand meaning; the greys are neutral
# text tones derived from the navy so the message reads as one object.
NAVY = '#101B40'
GOLD = '#D4A438'
WHITE = '#FFFFFF'
PAGE = '#F4F5F8'
INK = '#1B2238'
MUTED = '#5A6176'
RULE = '#E4E6ED'

# Noto Kufi Arabic is the brand face. Mail clients that strip <style> never load
# a webfont, so the inline stack must already look right: Tahoma and Segoe UI
# both carry complete, well-hinted Arabic, and sans-serif catches the rest.
_FONT = "'Noto Kufi Arabic','Segoe UI',Tahoma,'Dubai','Geeza Pro',Arial,sans-serif"
# Digits in a code container are read left to right even inside an RTL message.
_CODE_FONT = "'SFMono-Regular',Consolas,'Liberation Mono',Menlo,monospace"


def _sender() -> str:
    """The configured From, with a display name even when only an address is set."""
    name, address = parseaddr(settings.DEFAULT_FROM_EMAIL)
    return formataddr((name or BRAND_AR, address))


def _headers() -> dict[str, str]:
    headers = {
        # Marks the message as machine-generated: auto-responders must not reply to it.
        'Auto-Submitted': 'auto-generated',
        'X-Auto-Response-Suppress': 'All',
        'Content-Language': 'ar',
        'Message-ID': make_msgid(domain=getattr(settings, 'EMAIL_MESSAGE_ID_DOMAIN', 'baraqapp.com')),
    }
    return headers


def _compose(subject: str, text: str, html: str, recipient: str) -> EmailMultiAlternatives:
    reply_to = getattr(settings, 'EMAIL_REPLY_TO', '')
    message = EmailMultiAlternatives(
        subject=subject,
        body=text,
        from_email=_sender(),
        to=[recipient],
        reply_to=[reply_to] if reply_to else None,
        headers=_headers(),
    )
    message.attach_alternative(html, 'text/html')
    return message


def _logo() -> str:
    """The masthead: the official mark when it is hosted, the wordmark otherwise.

    ``EMAIL_LOGO_URL`` must be an absolute HTTPS URL to the approved logo asset.
    It is deliberately unset by default: Gmail and Outlook both hide remote
    images until the reader clicks "show images", so a message that only reads
    correctly once an image loads is a broken message. The typographic wordmark
    below is the fallback and is itself on-brand, and the alt text repeats the
    name so a blocked image still says who sent this.
    """

    url = str(getattr(settings, 'EMAIL_LOGO_URL', '') or '').strip()
    wordmark = (
        f'<span style="font-family:{_FONT};font-size:26px;font-weight:700;'
        f'color:{NAVY};letter-spacing:0">{BRAND_AR}</span>'
        f'<span style="font-family:{_FONT};font-size:15px;font-weight:600;'
        f'color:{GOLD};padding:0 8px">|</span>'
        f'<span style="font-family:{_FONT};font-size:15px;font-weight:600;'
        f'color:{MUTED};letter-spacing:2px">{BRAND_EN}</span>'
    )
    if url.lower().startswith('https://'):
        safe = escape(url)
        return (
            f'<img src="{safe}" width="132" height="40" alt="{BRAND_AR} | {BRAND_EN}" '
            f'style="display:block;margin:0 auto;border:0;outline:none;text-decoration:none;'
            f'height:40px;width:auto;max-width:180px">'
        )
    return wordmark


def _shell(*, preheader: str, inner: str) -> str:
    """The page every message shares: white card on a light page, gold rule, footer.

    ``preheader`` is the line mail clients show next to the subject in the
    inbox list. It is rendered in a zero-size, transparent cell so it fills that
    preview without appearing twice in the open message. It must never contain a
    one-time code: the inbox list is exactly the surface a shoulder-surfer or a
    lock-screen notification exposes.
    """

    return (
        '<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="x-apple-disable-message-reformatting">'
        '<meta name="color-scheme" content="light">'
        f'<title>{BRAND_AR}</title></head>'
        f'<body style="margin:0;padding:0;background:{PAGE}">'
        f'<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:transparent;'
        f'height:0;width:0;font-size:1px">{escape(preheader)}</div>'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        f'style="background:{PAGE}">'
        '<tr><td align="center" style="padding:28px 12px">'
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0" '
        'style="max-width:560px;width:100%">'
        f'<tr><td align="center" style="padding:0 0 18px">{_logo()}</td></tr>'
        f'<tr><td style="background:{WHITE};border:1px solid {RULE};border-top:3px solid {GOLD};'
        f'border-radius:14px;padding:30px 28px;font-family:{_FONT};color:{INK}" dir="rtl" align="right">'
        f'{inner}</td></tr>'
        f'<tr><td align="center" dir="rtl" style="padding:18px 10px 0;font-family:{_FONT};'
        f'font-size:12px;line-height:1.9;color:{MUTED}">هذه رسالة آلية متعلقة بأمان حسابك.<br>'
        f'{BRAND_AR} | {BRAND_EN}</td></tr>'
        '</table></td></tr></table></body></html>'
    )


def _heading(text: str) -> str:
    return (
        f'<h1 style="margin:0 0 18px;font-family:{_FONT};font-size:22px;line-height:1.6;'
        f'font-weight:700;color:{NAVY};text-align:right">{text}</h1>'
    )


def _para(text: str, *, muted: bool = False, space: int = 14) -> str:
    color = MUTED if muted else INK
    return (
        f'<p style="margin:0 0 {space}px;font-family:{_FONT};font-size:15px;line-height:1.95;'
        f'color:{color};text-align:right">{text}</p>'
    )


def _code_container(code: str) -> str:
    """The code itself: large, LTR, selectable, and never a link or an image."""

    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        'style="margin:4px 0 18px"><tr><td align="center" '
        f'style="background:{PAGE};border:1px solid {RULE};border-radius:12px;padding:18px 12px">'
        f'<div dir="ltr" style="font-family:{_CODE_FONT};font-size:34px;'
        f'font-weight:700;letter-spacing:10px;color:{NAVY};direction:ltr;unicode-bidi:plaintext;'
        f'text-align:center;margin:0">{code}</div>'
        '</td></tr></table>'
    )


def _divider() -> str:
    return f'<div style="border-top:1px solid {RULE};height:1px;line-height:1px;margin:22px 0 16px">&nbsp;</div>'


def _english(inner: str) -> str:
    """The English equivalent, kept below the Arabic in a quieter tone."""

    return (
        f'<div dir="ltr" style="font-family:{_FONT};font-size:13px;line-height:1.8;'
        f'color:{MUTED};text-align:left">{inner}</div>'
    )


def _signoff() -> str:
    return (
        f'<p style="margin:0 0 2px;font-family:{_FONT};font-size:15px;line-height:1.9;'
        f'color:{INK};text-align:right">مع أطيب التمنيات بالتوفيق والنجاح،</p>'
        f'<p style="margin:0;font-family:{_FONT};font-size:15px;line-height:1.9;font-weight:700;'
        f'color:{NAVY};text-align:right">فريق برّاق</p>'
    )


# --------------------------------------------------------------------------
# Messages
# --------------------------------------------------------------------------

VERIFICATION = 'verification'
PASSWORD_RECOVERY = 'password_recovery'


def build_otp_email(recipient: str, code: str, ttl_minutes: int, purpose: str = VERIFICATION):
    """A one-time code message. No link, image or tracking, and no code in the subject.

    ``purpose`` selects the account-verification copy (the registration flow) or
    the password-recovery copy. The code is rendered from the value the server
    generated and the lifetime from the configured TTL; neither is hard-coded in
    the template. The code never appears in the subject or the preheader,
    because both are shown on lock screens and in inbox lists.
    """

    if not _CODE_PATTERN.match(code):
        raise ValueError('An OTP must be 4-10 digits.')
    if purpose not in (VERIFICATION, PASSWORD_RECOVERY):
        raise ValueError('Unknown OTP email purpose.')
    safe_code = escape(code)
    minutes = int(ttl_minutes)

    security_ar = (
        'حفاظاً على أمان حسابك، لا تشارك هذا الرمز مع أي شخص. '
        'إذا لم تطلب رمز التحقق، يمكنك تجاهل هذه الرسالة بأمان.'
    )
    validity_ar = f'هذا الرمز صالح لمدة {minutes} دقائق من وقت إرساله.'

    if purpose == VERIFICATION:
        subject = 'رمز التحقق الخاص بحسابك في برّاق'
        preheader = 'رمز التحقق الخاص بك جاهز لإكمال إنشاء حسابك.'
        heading = 'مرحباً بك في برّاق!'
        intro = 'خطوة واحدة تفصلك عن بدء رحلتك التعليمية مع برّاق.'
        instruction = (
            'لإكمال إنشاء حسابك والتحقق من بريدك الإلكتروني، '
            'يرجى إدخال رمز التحقق التالي داخل التطبيق:'
        )
        english_text = (
            f'Your {BRAND_EN} verification code: {code}\n'
            f'It is valid for {minutes} minutes. Never share it with anyone. '
            'If you did not request it, you can safely ignore this message.\n'
        )
        english = (
            f'<p style="margin:0 0 6px"><strong>Your {BRAND_EN} verification code:</strong> {safe_code}</p>'
            f'<p style="margin:0">It is valid for {minutes} minutes. Never share it with anyone. '
            'If you did not request it, you can safely ignore this message.</p>'
        )
    else:
        subject = 'رمز استعادة كلمة المرور في برّاق'
        preheader = 'رمز استعادة كلمة المرور الخاص بحسابك جاهز.'
        heading = 'استعادة كلمة المرور'
        intro = 'وصلنا طلب لاستعادة كلمة المرور الخاصة بحسابك في برّاق.'
        instruction = 'لإكمال استعادة كلمة المرور، يرجى إدخال الرمز التالي داخل التطبيق:'
        english_text = (
            f'Your {BRAND_EN} password recovery code: {code}\n'
            f'It is valid for {minutes} minutes. Never share it with anyone. '
            'If you did not request it, you can safely ignore this message.\n'
        )
        english = (
            f'<p style="margin:0 0 6px"><strong>Your {BRAND_EN} password recovery code:</strong> {safe_code}</p>'
            f'<p style="margin:0">It is valid for {minutes} minutes. Never share it with anyone. '
            'If you did not request it, you can safely ignore this message.</p>'
        )

    text = (
        f'{heading}\n\n'
        f'{intro}\n'
        f'{instruction}\n\n'
        f'{code}\n\n'
        f'{validity_ar}\n'
        f'{security_ar}\n\n'
        'مع أطيب التمنيات بالتوفيق والنجاح،\n'
        'فريق برّاق\n'
        'هذه رسالة آلية متعلقة بأمان حسابك.\n'
        '\n'
        f'{english_text}'
    )

    html = _shell(
        preheader=preheader,
        inner=(
            _heading(heading)
            + _para(intro)
            + _para(instruction)
            + _code_container(safe_code)
            + _para(validity_ar, muted=True, space=10)
            + _para(security_ar, muted=True, space=18)
            + _signoff()
            + _divider()
            + _english(english)
        ),
    )
    return _compose(subject, text, html, recipient)


def build_password_reset_email(recipient: str, reset_url: str) -> EmailMultiAlternatives:
    """The reset message: exactly one link, and the text shows where it goes."""

    if not reset_url.startswith(('https://', 'http://')):
        raise ValueError('The reset link must be an absolute http(s) URL.')
    safe_url = escape(reset_url)
    heading = 'استعادة كلمة المرور'
    intro = 'وصلنا طلب لإعادة تعيين كلمة المرور الخاصة بحسابك في برّاق.'
    instruction = 'لإعادة تعيين كلمة المرور، افتح الرابط التالي:'
    validity = 'الرابط صالح لفترة محدودة.'
    security = (
        'إذا لم تطلب إعادة تعيين كلمة المرور، يمكنك تجاهل هذه الرسالة بأمان '
        'وستبقى كلمة مرورك كما هي.'
    )

    text = (
        f'{heading}\n\n'
        f'{intro}\n'
        f'{instruction}\n'
        f'{reset_url}\n\n'
        f'{validity}\n{security}\n\n'
        'مع أطيب التمنيات بالتوفيق والنجاح،\n'
        'فريق برّاق\n'
        'هذه رسالة آلية متعلقة بأمان حسابك.\n'
        '\n'
        '----\n'
        f'Use this link to reset your {BRAND_EN} password:\n{reset_url}\n'
        'The link is valid for a limited time. If you did not ask for this, ignore this message; '
        'your password stays the same.\n'
    )

    link_row = (
        f'<p style="margin:0 0 18px;font-family:{_CODE_FONT};font-size:13px;line-height:1.8;'
        f'direction:ltr;text-align:left;word-break:break-all">'
        f'<a href="{safe_url}" style="color:{NAVY};text-decoration:underline">{safe_url}</a></p>'
    )

    html = _shell(
        preheader='رابط إعادة تعيين كلمة المرور الخاص بحسابك.',
        inner=(
            _heading(heading)
            + _para(intro)
            + _para(instruction, space=10)
            + link_row
            + _para(validity, muted=True, space=10)
            + _para(security, muted=True, space=18)
            + _signoff()
            + _divider()
            + _english(
                '<p style="margin:0">Use the link above to reset your Baraq password. '
                'If you did not ask for this, ignore this message; your password stays the same.</p>'
            )
        ),
    )
    return _compose('إعادة تعيين كلمة مرور برّاق', text, html, recipient)


def build_welcome_email(recipient: str, full_name: str = '') -> EmailMultiAlternatives:
    """Sent once, after the account has actually been activated.

    It carries no code and no credential, so unlike the OTP message it may be
    read at leisure; it still carries no tracking pixel and no link that is not
    plainly what it says.
    """

    name = escape(str(full_name or '').strip())
    greeting = f'أهلاً {name}،' if name else 'أهلاً بك،'
    heading = 'تم تفعيل حسابك في برّاق'
    intro = 'تم التحقق من بريدك الإلكتروني بنجاح، وحسابك جاهز الآن للاستخدام.'
    body = (
        'يمكنك الآن الدخول إلى التطبيق واستكشاف الدروس والتمارين، '
        'ومتابعة تقدمك خطوة بخطوة.'
    )
    security = (
        'إذا لاحظت أي نشاط غير متوقع على حسابك، يرجى تغيير كلمة المرور فوراً '
        'والتواصل معنا.'
    )

    text = (
        f'{greeting}\n{heading}\n\n'
        f'{intro}\n{body}\n\n{security}\n\n'
        'مع أطيب التمنيات بالتوفيق والنجاح،\n'
        'فريق برّاق\n'
        'هذه رسالة آلية متعلقة بأمان حسابك.\n'
        '\n'
        '----\n'
        f'Your {BRAND_EN} account is now active. If you notice anything unexpected, '
        'change your password immediately and contact us.\n'
    )

    html = _shell(
        preheader='حسابك في برّاق جاهز للاستخدام.',
        inner=(
            _para(greeting, space=8)
            + _heading(heading)
            + _para(intro)
            + _para(body, space=18)
            + _para(security, muted=True, space=18)
            + _signoff()
            + _divider()
            + _english(
                f'<p style="margin:0">Your {BRAND_EN} account is now active. '
                'If you notice anything unexpected, change your password immediately and contact us.</p>'
            )
        ),
    )
    return _compose('تم تفعيل حسابك في برّاق', text, html, recipient)


PASSWORD_CHANGED = 'password_changed'
PASSWORD_RESET_COMPLETED = 'password_reset_completed'

_SECURITY_EVENTS = {
    PASSWORD_CHANGED: {
        'subject': 'تم تغيير كلمة المرور في حسابك',
        'heading': 'تم تغيير كلمة المرور',
        'intro': 'نُعلمك بأنه تم تغيير كلمة المرور الخاصة بحسابك في برّاق.',
        'english': 'The password on your Baraq account was changed.',
    },
    PASSWORD_RESET_COMPLETED: {
        'subject': 'تم إعادة تعيين كلمة المرور في حسابك',
        'heading': 'تم إعادة تعيين كلمة المرور',
        'intro': 'نُعلمك بأنه تم إعادة تعيين كلمة المرور الخاصة بحسابك في برّاق.',
        'english': 'The password on your Baraq account was reset.',
    },
}


def build_security_notice_email(recipient: str, event: str) -> EmailMultiAlternatives:
    """A short notice that something security-relevant happened to the account.

    These exist so a password change the owner did not make is visible to them
    within seconds rather than at the next login attempt. They deliberately
    carry no link and no code: the only safe action we can ask for is one the
    reader starts themselves, inside the app.
    """

    try:
        copy = _SECURITY_EVENTS[event]
    except KeyError as exc:
        raise ValueError('Unknown security notification event.') from exc

    action = (
        'إذا كنت أنت من قام بذلك، فلا حاجة لأي إجراء. '
        'وإذا لم تقم بهذا التغيير، يرجى استعادة كلمة المرور فوراً من داخل التطبيق والتواصل معنا.'
    )

    text = (
        f"{copy['heading']}\n\n{copy['intro']}\n{action}\n\n"
        'مع أطيب التمنيات بالتوفيق والنجاح،\n'
        'فريق برّاق\n'
        'هذه رسالة آلية متعلقة بأمان حسابك.\n'
        '\n'
        '----\n'
        f"{copy['english']} If this was not you, recover your password from inside the app "
        'immediately and contact us.\n'
    )

    html = _shell(
        preheader='تنبيه أمني متعلق بحسابك في برّاق.',
        inner=(
            _heading(copy['heading'])
            + _para(copy['intro'])
            + _para(action, space=18)
            + _signoff()
            + _divider()
            + _english(
                f"<p style=\"margin:0\">{copy['english']} If this was not you, recover your password "
                'from inside the app immediately and contact us.</p>'
            )
        ),
    )
    return _compose(copy['subject'], text, html, recipient)
