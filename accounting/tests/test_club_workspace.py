from io import BytesIO

from PIL import Image
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounting.models import TransactionAttachment, VaultAccount
from accounting.counter_forms import DocumentForm
from shop.forms import LocationForm
from shop.models import Customer, Location
from .test_approved_workspace import VaultFixture
from .test_counter import CounterFixture


def photo():
    stream = BytesIO()
    Image.new("RGB", (4, 4)).save(stream, "PNG")
    return SimpleUploadedFile("invoice.png", stream.getvalue(), "image/png")


class ClubWorkspaceTests(CounterFixture, VaultFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.manager)

    def test_receipt_list_does_not_repeat_owner_or_return_lookups(self):
        for _ in range(4):
            self.post(self.terms("sale", [self.sell(self.piece())]))
        for _ in range(2):
            with CaptureQueriesContext(connection) as queries:
                result = self.client.get(reverse("sales"))
                self.assertEqual(len(result.context["page"]), 4)
            self.assertEqual(sum('FROM "accounting_owner"' in q["sql"] for q in queries), 1)
            self.assertFalse(any('FROM "shop_receiptreturn"' in q["sql"] for q in queries))

    def test_activity_and_timeline(self):
        identity = dict(full_name=self.customer.full_name, mobile=self.customer.mobile)
        self.post(self.terms("sale", [self.sell(self.piece())], **identity))
        self.post(self.terms("buy", [self.buy(intake=False)], **identity))
        event = self.deposit("2", self.now)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.national_id, "0123456789")
        self.assertFalse(DocumentForm(direction="sale").fields["national_id"].required)
        customer = Customer.objects.create(full_name="جدید")
        latest = VaultAccount.objects.create(customer=customer, actor=self.actor)
        self.assertEqual(self.client.get(reverse("vault")).context["page"][0], latest)
        self.assertEqual(self.client.get(reverse("vault"), {"sort": "oldest"}).context["page"][0], self.account)
        for key in ("deposited", "sold", "bought"):
            rows = self.client.get(reverse("customers"), {"activity": key, "sort": "trades"}).context["page"]
            self.assertEqual(list(rows), [self.customer])
            self.assertEqual(rows[0].trade_count, 2)
        url = reverse("customer", args=[self.customer.public_id])
        result = self.client.get(url)
        self.assertEqual(len(result.context["page"]), 3)
        self.assertContains(result, event.code)
        self.assertEqual(list(self.client.get(url, {"history": "vault"}).context["page"]), [event])

    def test_stand_scope_choices_and_legacy_values(self):
        self.location.color, self.location.size, self.location.side = "سبز", "کوچک", "left"
        self.location.save()
        other = Location.objects.create(name="دیگر", kind="mannequin", code="other", color="آبی")
        self.assertIn(("آبی", "آبی"), LocationForm(instance=other).fields["color"].choices)
        self.assertNotIn(("آبی", "آبی"), LocationForm().fields["color"].choices)
        expected = self.piece()
        self.piece(location=other)
        url = reverse("accounting:piece-picker")
        filters = dict(q="shelf", color="سبز", size="کوچک", side="left", browse="stands")
        for path in (url, reverse("locations")):
            self.assertEqual(list(self.client.get(path, filters).context["places"]), [self.location])
        response = self.client.get(url, {"stand": self.location.pk, "q": expected.name, "view": "rows"})
        self.assertEqual(list(response.context["page"]), [expected])

    def test_private_receipts_and_invoices(self):
        event = self.deposit("1", self.now)
        sale = self.post(self.terms("sale", [self.sell(self.piece())]))
        purchase = self.post(self.terms("buy", [self.buy(intake=False)]))
        for url in (reverse("vault-receipt-code", args=[self.account.public_id, event.code]),
                    reverse("accounting:document", args=[sale.pk]), reverse("accounting:document", args=[purchase.pk])):
            self.assertRedirects(self.client.post(url, {"attachment": photo()}), url)
            file = TransactionAttachment.objects.latest("pk")
            link = reverse("accounting:attachment", args=[file.pk])
            self.assertContains(self.client.get(url), link)
            self.assertEqual(self.client.get(link).content, photo().read())
            self.client.post(url, {"attachment": SimpleUploadedFile("bad.png", b"invalid")})
        self.assertEqual(TransactionAttachment.objects.count(), 3)
        self.client.force_login(get_user_model().objects.create_user("viewer"))
        for file in TransactionAttachment.objects.all():
            self.assertEqual(self.client.get(reverse("accounting:attachment", args=[file.pk])).status_code, 403)

    def test_receipt_file_survives_recalculation(self):
        from accounting import vault_corrections

        first = self.deposit("1", self.now)
        second = self.deposit("2", self.now)
        receipt = reverse("vault-receipt-code", args=[self.account.public_id, second.code])
        self.client.post(receipt, {"attachment": photo()})
        file = TransactionAttachment.objects.get()
        vault_corrections.correct_event(self.account, self.actor, first, "اصلاح")
        current = self.account.events.current().get()
        self.assertNotEqual(current.pk, second.pk)
        updated = reverse("vault-receipt-code", args=[self.account.public_id, current.code])
        self.assertContains(self.client.get(updated), reverse("accounting:attachment", args=[file.pk]))
        profile = self.client.get(reverse("customer", args=[self.customer.public_id]))
        self.assertEqual(len(profile.context["page"]), 2)
        self.assertContains(profile, current.code)
