import io
import uuid
from decimal import Decimal as D

from PIL import Image
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounting import vault_services
from accounting.documents import Document, Expense, IntakePhoto
from accounting.vault_views import EnrollmentForm, OperationForm
from shop.models import Customer, Piece
from shop.presentation import jalali_date
from .test_counter import CounterFixture


class RefreshTests(CounterFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.manager)

    def test_vault_phone_and_time(self):
        for mobile in ("09121111111", "09122222222"):
            form = EnrollmentForm({"mobile": mobile})
            self.assertTrue(form.is_valid(), form.errors)
            self.assertIsNone(vault_services.enroll(self.manager, **form.cleaned_data).customer.national_id)
        form = OperationForm({"effective_date": jalali_date(timezone.now()), "effective_time": "۱۴:۲۵",
                              "request_key": uuid.uuid4(), "amount": "5000", "mesghal_rate": "43318"}, kind="deposit")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["rate"], 10000)
        self.assertEqual(form.cleaned_data["effective_time"].hour, 14)

    def test_sale_scope(self):
        coin = self.piece(name="سکه پارسیان", kind="coin", fee_method="fixed")
        guest = self.terms("sale", [dict(code=coin.code, sale_price=D(5000))], mobile="", full_name="")
        with self.assertRaises(ValidationError):
            self.post(guest | {"debt_amount": D(100)})
        with self.assertRaises(ValidationError):
            self.post(guest | {"rows": guest["rows"] + [self.sell(self.piece())]})
        document = self.post(guest)
        self.assertIsNone(document.customer_id)
        self.assertFalse(Customer.objects.exists())
        self.assertEqual(self.client.get(reverse("accounting:document", args=[document.pk])).status_code, 200)

    def test_purchase(self):
        image = io.BytesIO()
        Image.new("RGB", (4, 4)).save(image, "PNG")
        key = uuid.uuid4()
        payload = dict(request_key=key, mobile="09123456789", full_name="آزمایش", panel="pending",
                       traded_date=jalali_date(timezone.now()), traded_time="10:20", mesghal_rate="43318000")
        payload.update({"rows-TOTAL_FORMS": 1, "rows-INITIAL_FORMS": 0})
        payload.update({"rows-0-" + k: v for k, v in dict(
            net_weight="2", purchase_price="15000123", category=self.category.pk, location=self.location.pk,
            kind="gold", details=1, intake="on", fee_method="percent", fee_amount=3,
            photo=SimpleUploadedFile("test.png", image.getvalue(), "image/png")).items()})
        result = self.client.post(reverse("accounting:entry", args=["buy"]), payload)
        review = reverse("accounting:review", args=[key])
        self.assertRedirects(result, review)
        self.assertFalse(Piece.objects.exists())
        self.client.post(review, {"attachment": SimpleUploadedFile("invoice.png", image.getvalue(), "image/png")})
        document = Document.objects.get()
        self.assertEqual(bytes(document.transactionattachment_set.get().content), image.getvalue())
        line = document.lines.get()
        self.assertEqual((line.entered_weight, line.amount), (D("1.500"), 15000123))
        self.assertTrue(line.piece.photo)
        self.assertEqual(line.piece.fee_amount, 3)
        self.assertFalse(IntakePhoto.objects.exists())

    def test_expense(self):
        url = reverse("accounting:expenses")
        key = uuid.uuid4()
        for _ in range(2):
            self.assertRedirects(self.client.post(url, dict(request_key=key, title="تعمیر", amount="۵۰۰", description="زنجیر")), url)
        self.assertEqual(Expense.objects.get().amount, 500)

    def test_purchase_initial_fields_and_invalid_submission(self):
        url = reverse("accounting:entry", args=["buy"])
        page = self.client.get(url)
        self.assertContains(page, 'name="rows-0-net_weight"')
        self.assertNotContains(page, 'name="national_id"')
        response = self.client.post(url, {"rows-TOTAL_FORMS": 1, "rows-INITIAL_FORMS": 0, "rows-0-kind": "gold"})
        self.assertContains(response, "مبلغ خرید را وارد کنید.")

    def test_exclusion_preserves_reversal_and_other_sales(self):
        from accounting import counter_services
        from accounting.documents import LogExclusion
        from accounting.counter_views import log_queryset

        document = self.post(self.terms("sale", [self.sell(self.piece())]))
        other = self.post(self.terms("sale", [self.sell(self.piece())]))
        counter_services.reverse_document(document.pk, self.manager, reason="نمونه", location=self.location)
        LogExclusion.objects.create(document=document, reason="آزمایش")
        self.assertEqual(list(log_queryset({})), [other])
        self.assertTrue(Document.objects.filter(pk=document.pk, reversal__isnull=False).exists())
