"""What a mailbox provider can judge from the OTP and reset messages themselves.

These tests pin the properties that decide inbox versus spam and that code
controls: a real sender name, a Message-ID in Baraq's domain, a text part
matching the HTML part, no links in an OTP message, one honest link in a reset
message, and the automatic-mail headers. Authentication (SPF/DKIM/DMARC) is DNS
and provider configuration and is covered by docs/EMAIL_DELIVERABILITY.md.
"""

import email
import re
from email import policy
from html import unescape
from html.parser import HTMLParser
from unittest import mock

from django.core import mail
from django.test import SimpleTestCase, TestCase, override_settings

from .emailing import (
    build_otp_email,
    build_password_reset_email,
    build_security_notice_email,
    build_welcome_email,
)
from .tasks import send_email_otp, send_password_reset_email

SETTINGS = {
    'DEFAULT_FROM_EMAIL': 'barraq.ai.team@gmail.com',
    'EMAIL_REPLY_TO': '',
    'EMAIL_MESSAGE_ID_DOMAIN': 'baraqapp.com',
    'EMAIL_BACKEND': 'django.core.mail.backends.locmem.EmailBackend',
}


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        if tag == 'a':
            self.links.append(dict(attrs).get('href'))


def parsed(message):
    """The message as a receiving server sees it: serialised, then parsed again."""
    return email.message_from_bytes(message.message().as_bytes(), policy=policy.default)


def parts(message):
    msg = parsed(message)
    text = msg.get_body(preferencelist=('plain',)).get_content()
    html = msg.get_body(preferencelist=('html',)).get_content()
    return msg, text, html


@override_settings(**SETTINGS)
class OtpMessageTests(SimpleTestCase):
    def build(self, code='482913'):
        return build_otp_email('student@example.com', code, 10)

    def test_the_code_is_in_both_parts_but_never_in_the_subject(self):
        """A subject line is shown on lock screens and in inbox lists.

        Putting the code there hands it to anyone who can see the phone without
        unlocking it, so the subject names the message and the body carries the
        code.
        """
        msg, text, html = parts(self.build())

        self.assertEqual(str(msg['Subject']), 'رمز التحقق الخاص بحسابك في برّاق')
        self.assertNotIn('482913', str(msg['Subject']))
        self.assertIn('482913', text)
        self.assertIn('482913', html)

    def test_the_code_is_not_in_the_inbox_preview_line_either(self):
        _, _, html = parts(self.build())
        preheader = re.search(r'display:none[^>]*>(.*?)</div>', html, re.S).group(1)

        self.assertNotIn('482913', preheader)

    def test_the_requested_arabic_copy_is_rendered_verbatim(self):
        _, text, html = parts(self.build())
        for line in (
            'مرحباً بك في برّاق!',
            'خطوة واحدة تفصلك عن بدء رحلتك التعليمية مع برّاق.',
            'لإكمال إنشاء حسابك والتحقق من بريدك الإلكتروني، يرجى إدخال رمز التحقق التالي داخل التطبيق:',
            'حفاظاً على أمان حسابك، لا تشارك هذا الرمز مع أي شخص. '
            'إذا لم تطلب رمز التحقق، يمكنك تجاهل هذه الرسالة بأمان.',
            'مع أطيب التمنيات بالتوفيق والنجاح،',
            'فريق برّاق',
            'هذه رسالة آلية متعلقة بأمان حسابك.',
        ):
            self.assertIn(line, text, line)
            self.assertIn(line, html, line)

    def test_the_expiry_shown_is_the_configured_one_not_a_hard_coded_number(self):
        for ttl in (5, 10, 17):
            _, text, html = parts(build_otp_email('student@example.com', '482913', ttl))
            self.assertIn(f'صالح لمدة {ttl} دقائق', text)
            self.assertIn(f'صالح لمدة {ttl} دقائق', html)

    def test_the_message_is_arabic_first_and_right_to_left(self):
        _, _, html = parts(self.build())

        self.assertIn('<html lang="ar" dir="rtl"', html)
        # The Arabic heading must precede the English block in source order.
        self.assertLess(html.index('مرحباً بك في برّاق!'), html.index('dir="ltr"'))

    def test_the_brand_palette_is_applied_inline(self):
        _, _, html = parts(self.build())

        self.assertIn('#101B40', html)
        self.assertIn('#D4A438', html)
        self.assertIn('Noto Kufi Arabic', html)

    def test_the_password_recovery_variant_uses_its_own_copy(self):
        msg, text, html = parts(
            build_otp_email('student@example.com', '482913', 10, purpose='password_recovery')
        )

        self.assertEqual(str(msg['Subject']), 'رمز استعادة كلمة المرور في برّاق')
        self.assertIn('استعادة كلمة المرور', text)
        self.assertIn('482913', html)
        self.assertNotIn('482913', str(msg['Subject']))

    def test_an_unknown_purpose_is_refused(self):
        with self.assertRaises(ValueError):
            build_otp_email('student@example.com', '482913', 10, purpose='anything_else')

    def test_it_is_multipart_alternative_with_matching_text_and_html(self):
        msg, text, html = parts(self.build())

        self.assertEqual(msg.get_content_type(), 'multipart/alternative')
        self.assertEqual([p.get_content_type() for p in msg.iter_parts()], ['text/plain', 'text/html'])
        # The HTML part must not say anything the text part does not.
        words = lambda value: set(re.findall(r'[\w؀-ۿ]+', re.sub(r'<[^>]+>', ' ', value)))  # noqa: E731
        self.assertEqual(words(text) - words(html), set())

    def test_both_parts_are_utf8_and_carry_arabic_and_english(self):
        msg, text, _ = parts(self.build())

        for part in msg.iter_parts():
            self.assertEqual(part.get_content_charset(), 'utf-8')
        self.assertIn('لا تشارك هذا الرمز مع أي شخص', text)
        self.assertIn('Never share it with anyone', text)

    def test_the_sender_has_a_display_name_and_a_valid_address(self):
        msg, _, _ = parts(self.build())

        sender = msg['From']
        self.assertEqual(sender.addresses[0].addr_spec, 'barraq.ai.team@gmail.com')
        self.assertEqual(sender.addresses[0].display_name, 'برّاق')

    def test_a_configured_display_name_is_kept(self):
        with override_settings(DEFAULT_FROM_EMAIL='Baraq <no-reply@baraqapp.com>'):
            msg, _, _ = parts(self.build())
        self.assertEqual(msg['From'].addresses[0].display_name, 'Baraq')
        self.assertEqual(msg['From'].addresses[0].addr_spec, 'no-reply@baraqapp.com')

    def test_the_message_id_belongs_to_a_domain_baraq_owns(self):
        msg, _, _ = parts(self.build())

        self.assertTrue(re.fullmatch(r'<[\w.\-]+@baraqapp\.com>', str(msg['Message-ID'])), msg['Message-ID'])

    def test_each_message_gets_its_own_message_id(self):
        self.assertNotEqual(
            parsed(self.build())['Message-ID'], parsed(self.build())['Message-ID']
        )

    def test_it_is_marked_as_automatic_mail(self):
        msg, _, _ = parts(self.build())

        self.assertEqual(msg['Auto-Submitted'], 'auto-generated')
        self.assertEqual(msg['X-Auto-Response-Suppress'], 'All')
        self.assertEqual(msg['Content-Language'], 'ar')

    def test_it_has_no_reply_to_unless_one_is_configured(self):
        self.assertIsNone(parsed(self.build())['Reply-To'])
        with override_settings(EMAIL_REPLY_TO='support@baraqapp.com'):
            self.assertEqual(str(parsed(self.build())['Reply-To']), 'support@baraqapp.com')

    def test_an_otp_message_has_no_links_images_scripts_or_tracking(self):
        _, text, html = parts(self.build())
        collector = _Links()
        collector.feed(html)

        self.assertNotIn('http', text.lower())
        self.assertNotIn('http', html.lower())
        self.assertEqual(collector.links, [])
        for tag in ('img', 'script', 'iframe', 'link', 'style', 'form', 'video', 'object'):
            self.assertNotIn(tag, collector.tags)

    def test_it_is_short_and_not_shouty(self):
        _, text, html = parts(self.build())
        letters = re.findall(r'[A-Za-z]', text)

        self.assertLess(len(text), 700)
        # The branded shell (table layout, inline styles, palette) costs about
        # 4.5 KB. The bound exists to catch bloat, not to forbid a design: the
        # real cliff is Gmail's 102 KB clipping, and a message that has to be
        # expanded to reach its code is a broken message. 6 KB keeps a wide
        # margin under that while still failing if a template starts growing.
        self.assertLess(len(html), 6000)
        upper = sum(1 for ch in letters if ch.isupper())
        self.assertLess(upper / max(len(letters), 1), 0.15)
        self.assertNotRegex(text + html, r'!{2,}|\bFREE\b|\bwinner\b|\bclick here\b')

    def test_the_header_block_has_no_injection(self):
        msg, _, _ = parts(self.build())
        for name in ('Subject', 'From', 'To'):
            self.assertNotRegex(str(msg[name]), r'[\r\n]')

    def test_only_a_numeric_code_is_accepted(self):
        for bad in ('12', 'abcd12', '123456\nBcc: x@example.com', '', '1' * 11, '12 34 56'):
            with self.assertRaises(ValueError, msg=bad):
                self.build(bad)


@override_settings(**SETTINGS)
class ResetMessageTests(SimpleTestCase):
    URL = 'https://web.baraqapp.com/ar/reset-password?uid=Mg&token=cc3x9z-8f5d2a1b3c4e5f6a7b8c9d0e1f2a3b4c'

    def build(self):
        return build_password_reset_email('student@example.com', self.URL)

    def test_there_is_exactly_one_link_and_its_text_is_its_destination(self):
        _, text, html = parts(self.build())
        collector = _Links()
        collector.feed(html)

        self.assertEqual(collector.links, [self.URL])
        self.assertIn(self.URL, text)
        # What the link shows is where it goes (the phishing tell is the opposite).
        visible = re.search(r'<a [^>]*>(.*?)</a>', html, re.S).group(1)
        self.assertEqual(unescape(visible), self.URL)

    def test_it_carries_the_same_headers_as_the_otp_message(self):
        msg, _, _ = parts(self.build())

        self.assertEqual(msg['Auto-Submitted'], 'auto-generated')
        self.assertEqual(msg['From'].addresses[0].display_name, 'برّاق')
        self.assertTrue(str(msg['Message-ID']).endswith('@baraqapp.com>'))

    def test_a_non_http_link_is_refused(self):
        for bad in ('javascript:alert(1)', '//evil.example/x', 'ftp://x', ''):
            with self.assertRaises(ValueError, msg=bad):
                build_password_reset_email('student@example.com', bad)

    def test_html_in_the_link_cannot_break_out(self):
        _, _, html = parts(build_password_reset_email('s@example.com', 'https://x.example/?a=1"><script>alert(1)</script>'))
        self.assertNotIn('<script>', html)


@override_settings(**SETTINGS)
class DeliveryPathTests(TestCase):
    """The tasks the application actually runs, through a real mail backend."""

    def test_the_otp_task_sends_one_message_to_the_student(self):
        accepted = send_email_otp('student@example.com', '482913')

        self.assertEqual(accepted, 1)
        self.assertEqual(len(mail.outbox), 1)
        sent = mail.outbox[0]
        self.assertEqual(sent.to, ['student@example.com'])
        self.assertNotIn('482913', sent.subject)
        self.assertEqual(sent.alternatives[0][1], 'text/html')

    def test_the_reset_task_sends_one_message(self):
        send_password_reset_email('student@example.com', 'https://web.baraqapp.com/ar/reset-password?uid=1&token=t')
        self.assertEqual(len(mail.outbox), 1)

    def test_a_backend_that_accepts_nothing_is_a_failure_not_a_success(self):
        """Zero accepted used to look exactly like a delivered code."""
        with (
            mock.patch('django.core.mail.EmailMultiAlternatives.send', return_value=0),
            mock.patch.object(send_email_otp, 'retry', side_effect=RuntimeError('retried')) as retry,
            self.assertRaises(RuntimeError),
        ):
            send_email_otp('student@example.com', '482913')
        self.assertEqual(retry.call_count, 1)

    def test_nothing_identifying_reaches_the_log(self):
        with self.assertLogs('apps.users.tasks', level='INFO') as logs:
            send_email_otp('private.student@example.com', '482913')
        joined = ' '.join(logs.output) + ' ' + ' '.join(str(r.__dict__) for r in logs.records)
        self.assertNotIn('482913', joined)
        self.assertNotIn('private.student', joined)
        self.assertIn('otp_email_handed_to_smtp', joined)


@override_settings(**SETTINGS)
class WelcomeMessageTests(SimpleTestCase):
    """Courtesy mail after activation. No code, so no code may leak into it."""

    def test_it_greets_by_name_when_there_is_one(self):
        _, text, html = parts(build_welcome_email('student@example.com', 'سارة'))

        self.assertIn('أهلاً سارة،', text)
        self.assertIn('أهلاً سارة،', html)

    def test_it_still_reads_correctly_without_a_name(self):
        _, text, _ = parts(build_welcome_email('student@example.com'))

        self.assertIn('أهلاً بك،', text)
        self.assertIn('تم التحقق من بريدك الإلكتروني بنجاح', text)

    def test_a_name_cannot_inject_html(self):
        _, _, html = parts(build_welcome_email('s@example.com', '<script>alert(1)</script>'))

        self.assertNotIn('<script>', html)

    def test_it_carries_no_tracking_and_no_remote_image(self):
        _, _, html = parts(build_welcome_email('student@example.com', 'سارة'))
        collector = _Links()
        collector.feed(html)

        self.assertEqual(collector.links, [])
        for tag in ('img', 'script', 'iframe', 'style', 'form'):
            self.assertNotIn(tag, collector.tags)

    def test_it_is_automatic_mail_in_baraq_s_own_domain(self):
        msg, _, _ = parts(build_welcome_email('student@example.com'))

        self.assertEqual(str(msg['Subject']), 'تم تفعيل حسابك في برّاق')
        self.assertEqual(msg['Auto-Submitted'], 'auto-generated')
        self.assertTrue(str(msg['Message-ID']).endswith('@baraqapp.com>'))


@override_settings(**SETTINGS)
class SecurityNoticeTests(SimpleTestCase):
    def test_each_event_has_its_own_subject_and_wording(self):
        changed = parsed(build_security_notice_email('s@example.com', 'password_changed'))
        reset = parsed(build_security_notice_email('s@example.com', 'password_reset_completed'))

        self.assertEqual(str(changed['Subject']), 'تم تغيير كلمة المرور في حسابك')
        self.assertEqual(str(reset['Subject']), 'تم إعادة تعيين كلمة المرور في حسابك')

    def test_it_tells_the_reader_what_to_do_if_it_was_not_them(self):
        _, text, html = parts(build_security_notice_email('s@example.com', 'password_changed'))

        self.assertIn('إذا لم تقم بهذا التغيير', text)
        self.assertIn('إذا لم تقم بهذا التغيير', html)

    def test_it_contains_no_link_so_it_cannot_be_imitated_by_a_phish(self):
        """The safe action is one the reader starts in the app, not one we link to."""
        _, text, html = parts(build_security_notice_email('s@example.com', 'password_changed'))
        collector = _Links()
        collector.feed(html)

        self.assertEqual(collector.links, [])
        self.assertNotIn('http', text.lower())

    def test_an_unknown_event_is_refused(self):
        with self.assertRaises(ValueError):
            build_security_notice_email('s@example.com', 'account_deleted')


@override_settings(**SETTINGS)
class LogoTests(SimpleTestCase):
    def test_the_wordmark_is_used_when_no_logo_is_hosted(self):
        _, _, html = parts(build_otp_email('s@example.com', '482913', 10))
        collector = _Links()
        collector.feed(html)

        self.assertNotIn('img', collector.tags)
        self.assertIn('برّاق', html)

    def test_a_configured_https_logo_is_rendered_with_alt_text(self):
        with override_settings(EMAIL_LOGO_URL='https://web.baraqapp.com/brand/logo.png'):
            _, _, html = parts(build_welcome_email('s@example.com'))

        self.assertIn('<img src="https://web.baraqapp.com/brand/logo.png"', html)
        self.assertIn('alt="برّاق | Baraq"', html)

    def test_a_non_https_logo_is_ignored_rather_than_rendered(self):
        for bad in ('http://x.example/l.png', 'javascript:alert(1)', '  '):
            with override_settings(EMAIL_LOGO_URL=bad):
                _, _, html = parts(build_welcome_email('s@example.com'))
            collector = _Links()
            collector.feed(html)
            self.assertNotIn('img', collector.tags, bad)
