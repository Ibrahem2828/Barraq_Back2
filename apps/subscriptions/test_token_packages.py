"""The three token cards: where they come from, how an admin changes them, and
what a student is offered.

The cards used to be ``TOKEN_WALLET["packages"]``, a secret a deploy had to
carry. They are rows now, so the tests pin the two things that matter for money:
nothing is on sale until an admin has chosen a token count, and a receipt can
only be approved against the terms it was bought on.
"""

from django.contrib.auth import get_user_model
from django.db.utils import IntegrityError
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.admin_dashboard.models import AdminPermission, AuditLog

from . import token_policy, wallet
from .wallet_models import TokenPackage, TokenPolicy

ON = {"enabled": True, "payments": True, "meter": "input_plus_output_v1"}
LEGACY = {
    **ON,
    "max_job_tokens": 80,
    "instructions": "Synthetic QA only",
    "packages": [{"code": f"qa{i}", "currency": "TST", "amount": f"{i}.00", "tokens": i * 100} for i in (1, 2, 3)],
}
PACKAGES = "/api/v1/admin/token-packages/"
POLICY = "/api/v1/admin/token-policy/"
WALLET = "/api/v1/subscriptions/wallet/"


def admin_client():
    AdminPermission.objects.get_or_create(
        code=wallet.CONFIGURE, defaults={"name": wallet.CONFIGURE, "category": "Payments"}
    )
    staff = get_user_model().objects.create_superuser("packages-admin@example.test", None)
    staff.is_verified = True
    staff.save(update_fields=["is_verified"])
    client = APIClient()
    client.force_authenticate(staff)
    return client, staff


@override_settings(TOKEN_WALLET=ON)
class FirstLookTests(TestCase):
    def test_the_three_cards_are_born_switched_off_with_no_token_count_chosen(self):
        rows = list(token_policy.packages())
        self.assertEqual([r.code for r in rows], ["pro", "plus", "ultra"])
        self.assertEqual([str(r.amount) for r in rows], ["500.00", "750.00", "1000.00"])
        self.assertEqual({r.currency for r in rows}, {"SYP"})
        self.assertEqual([r.tokens for r in rows], [0, 0, 0])
        self.assertFalse(any(r.active for r in rows))

    def test_nothing_is_on_sale_until_an_admin_chooses_the_numbers(self):
        TokenPolicy.objects.update_or_create(pk=1, defaults={"payment_link": "https://pay.example.test/x"})
        self.assertEqual(wallet.catalogue(), [])

    def test_looking_twice_does_not_duplicate_or_reset_anything(self):
        token_policy.packages()
        TokenPackage.objects.filter(code="pro").update(tokens=5000, active=True)
        token_policy.packages()
        self.assertEqual(TokenPackage.objects.count(), 3)
        self.assertEqual(TokenPackage.objects.get(code="pro").tokens, 5000)


@override_settings(TOKEN_WALLET=LEGACY)
class LegacyEnvironmentTests(TestCase):
    def test_a_deployment_that_already_chose_three_cards_keeps_them(self):
        offers = wallet.catalogue()
        self.assertEqual([o["code"] for o in offers], ["qa1", "qa2", "qa3"])
        self.assertEqual([o["tokens"] for o in offers], [100, 200, 300])

    def test_after_that_the_table_wins_and_the_environment_is_ignored(self):
        token_policy.packages()
        TokenPackage.objects.filter(code="qa1").update(tokens=999)
        self.assertEqual(wallet.catalogue()[0]["tokens"], 999)

    def test_two_cards_in_the_environment_are_not_adopted(self):
        with override_settings(TOKEN_WALLET={**LEGACY, "packages": LEGACY["packages"][:2]}):
            self.assertEqual([r.code for r in token_policy.packages()], ["pro", "plus", "ultra"])


@override_settings(TOKEN_WALLET=ON)
class AdminEditsTests(TestCase):
    def setUp(self):
        self.client, self.staff = admin_client()

    def test_the_admin_lists_the_cards_even_while_they_are_off(self):
        response = self.client.get(PACKAGES)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([c["code"] for c in response.data], ["pro", "plus", "ultra"])

    def test_setting_tokens_and_switching_on_puts_the_card_on_sale(self):
        self.client.patch(POLICY, {"payment_link": "https://pay.example.test/x"}, format="json")
        response = self.client.patch(PACKAGES + "plus/", {"tokens": 250000, "active": True}, format="json")
        self.assertEqual(response.status_code, 200)
        offers = wallet.catalogue()
        self.assertEqual([(o["code"], o["tokens"], o["amount"]) for o in offers], [("plus", 250000, "750.00")])

    def test_a_card_cannot_be_switched_on_while_it_grants_nothing(self):
        response = self.client.patch(PACKAGES + "pro/", {"active": True}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(token_policy.packages().get(code="pro").active)

    def test_the_ribbon_lives_on_one_card_at_a_time(self):
        self.client.patch(PACKAGES + "ultra/", {"featured": True}, format="json")
        featured = list(TokenPackage.objects.filter(featured=True).values_list("code", flat=True))
        self.assertEqual(featured, ["ultra"])

    def test_the_code_is_not_editable_and_an_unknown_code_is_a_404(self):
        self.client.patch(PACKAGES + "pro/", {"code": "other", "name_en": "Starter"}, format="json")
        self.assertTrue(TokenPackage.objects.filter(code="pro", name_en="Starter").exists())
        self.assertEqual(self.client.patch(PACKAGES + "nope/", {"tokens": 1}, format="json").status_code, 404)

    def test_values_the_database_would_refuse_come_back_as_400(self):
        for body in (
            {"amount": "0"},
            {"amount": "-5"},
            {"currency": "sy"},
            {"currency": "SYPP"},
            {"tokens": 10**11},
            {"features_en": ["x"] * 9},
        ):
            with self.subTest(body=body):
                self.assertEqual(self.client.patch(PACKAGES + "pro/", body, format="json").status_code, 400)

    def test_each_change_is_recorded_with_what_it_was_before(self):
        self.client.patch(PACKAGES + "pro/", {"amount": "600.00"}, format="json")
        entry = AuditLog.objects.filter(action="token_package.update").get()
        self.assertEqual(entry.metadata["before"]["amount"], "500.00")
        self.assertEqual(entry.metadata["after"]["amount"], "600.00")
        self.assertEqual(entry.actor_id, self.staff.pk)

    def test_an_admin_without_the_permission_is_refused(self):
        plain = get_user_model().objects.create_user("plain@example.test")
        plain.is_staff = True
        plain.save(update_fields=["is_staff"])
        client = APIClient()
        client.force_authenticate(plain)
        self.assertIn(client.get(PACKAGES).status_code, (401, 403))
        self.assertIn(client.patch(PACKAGES + "pro/", {"amount": "1.00"}, format="json").status_code, (401, 403))
        self.assertEqual(str(token_policy.packages().get(code="pro").amount), "500.00")

    def test_the_table_refuses_a_non_positive_price_even_without_the_api(self):
        token_policy.packages()
        with self.assertRaises(IntegrityError):
            TokenPackage.objects.filter(code="pro").update(amount=0)


@override_settings(TOKEN_WALLET=ON)
class QuoteTests(TestCase):
    def setUp(self):
        self.client, _ = admin_client()
        self.client.patch(POLICY, {"payment_instructions": "Pay then upload."}, format="json")
        self.client.patch(PACKAGES + "pro/", {"tokens": 1000, "active": True}, format="json")

    def quote(self):
        return wallet.catalogue()[0]["quote"]

    def test_changing_the_price_or_the_tokens_invalidates_the_quote(self):
        first = self.quote()
        self.client.patch(PACKAGES + "pro/", {"amount": "525.00"}, format="json")
        second = self.quote()
        self.client.patch(PACKAGES + "pro/", {"tokens": 1200}, format="json")
        self.assertEqual(len({first, second, self.quote()}), 3)

    def test_changing_the_payment_words_or_the_card_text_does_not(self):
        first = self.quote()
        self.client.patch(POLICY, {"payment_instructions": "New wording."}, format="json")
        self.client.patch(PACKAGES + "pro/", {"name_en": "Starter", "features_en": ["a"]}, format="json")
        self.assertEqual(self.quote(), first)


@override_settings(TOKEN_WALLET=ON)
class PaymentDetailsTests(TestCase):
    def setUp(self):
        self.client, _ = admin_client()

    def test_only_a_web_address_may_be_the_payment_link(self):
        for bad in ("javascript:alert(1)", "intent://x", "ftp://x.test", "not a url"):
            with self.subTest(link=bad):
                self.assertEqual(self.client.patch(POLICY, {"payment_link": bad}, format="json").status_code, 400)
        ok = self.client.patch(POLICY, {"payment_link": "https://pay.example.test/a"}, format="json")
        self.assertEqual(ok.status_code, 200)

    def test_a_student_sees_the_link_and_the_cards_only_when_something_is_on_sale(self):
        student = get_user_model().objects.create_user("buyer@example.test")
        student.is_verified = True
        student.save(update_fields=["is_verified"])
        buyer = APIClient()
        buyer.force_authenticate(student)
        closed = buyer.get(WALLET).data
        self.assertEqual(closed["packages"], [])
        self.assertEqual(closed["payment"], {"link": "", "instructions": ""})
        self.client.patch(POLICY, {"payment_link": "https://pay.example.test/a"}, format="json")
        self.client.patch(PACKAGES + "ultra/", {"tokens": 900000, "active": True}, format="json")
        opened = buyer.get(WALLET).data
        self.assertEqual([p["code"] for p in opened["packages"]], ["ultra"])
        self.assertEqual(opened["payment"]["link"], "https://pay.example.test/a")
        self.assertEqual(opened["packages"][0]["name_ar"], "ألترا")
