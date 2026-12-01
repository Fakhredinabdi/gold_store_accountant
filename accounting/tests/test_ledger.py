import hashlib
import io
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, close_old_connections, connections, transaction
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook
from PIL import Image

from accounting import reports, services
from accounting.forms import TradeForm
from accounting.models import Activation, AppExecution, Audit, Correction, Customer, CustomerEntry, Direction, Gold, Owner, Rate, Result, Trade
from shop.forms import CheckoutForm
from shop.models import Location, Piece, Receipt
from shop.presentation import jalali_date, local_minute
from shop.services import confirm_sale, create_category, intake, reverse_receipt


def photo_bytes():
    stream = io.BytesIO()
    Image.new("RGB", (800, 600), "#b28a38").save(stream, "PNG")
    return stream.getvalue()


class LedgerFixtures:
    def opening(self):
        self.owner = get_user_model().objects.create_user("verified-owner", password="An-owner-password97")
        Owner.objects.create(user=self.owner)
        self.customer = Customer.objects.create(full_name="نام مشتری", mobile="09123456789")
        self.now = timezone.now()
        self.today = services.business_day(self.now)
        self.open_date = services.midnight(self.today - timedelta(days=1))
        services.activate(actor=self.owner, event_at=self.open_date, physical=77450,
                          app=10000, rate=6800000, balances={})
        self.client.force_login(self.owner)

    def trade(self, *, direction=Direction.SALE, weight=10000, agreed=14000000, **changes):
        args = {
            "actor": self.owner, "request_key": uuid4(), "customer": self.customer,
            "event_at": self.open_date + timedelta(hours=10), "weight": weight,
            "direction": direction, "rate": 6800000, "agreed": agreed, "waiver": "تصویب مدیر",
        }
        return services.post_trade(**{**args, **changes})


class LedgerTests(LedgerFixtures, TestCase):
    def setUp(self):
        self.opening()

    def test_examples_and_rate_history(self):
        start, end = None, services.midnight(self.today + timedelta(days=1))
        self.assertEqual(reports.overview(start, end)["valuation"], 594660000)
        sale = self.trade(execution={"weight": 10200, "amount": 14000000})
        purchase = self.trade(direction=Direction.PURCHASE, weight=14000, execution={"weight": 13900, "amount": 14000000})
        self.assertEqual(sale.results.get().sots, 200)
        self.assertEqual(purchase.results.get().sots, 100)
        self.assertEqual(reports.overview(start, end)["gold_total"], 87750)
        self.assertEqual(reports.overview(start, end)["matched"], 300)
        services.rate_entry(self.owner, self.now, 7000000)
        self.assertEqual(reports.overview(start, end)["valuation"], 614250000)
        self.assertEqual(reports.overview(start, end)["matched"], 300)
        self.assertEqual(reports.overview(start, end)["stock"]["physical"]["opening"], 77450)

    def test_payment_execution_and_mixed_as_of(self):
        purchase = self.trade(direction=Direction.PURCHASE, weight=14000,
                              payment={"amount": 13900000, "method": "card"})
        services.execute(self.owner, purchase, uuid4(), purchase.event_at, 7000, 7000000)
        yesterday = services.midnight(self.today)
        self.assertIsNone(reports.trades({}, None, yesterday).get(pk=purchase.pk).result_kind)
        self.assertEqual(reports.trades({}, None, yesterday).get(pk=purchase.pk).balance, -100000)
        services.settle(self.owner, purchase, uuid4(), self.now, 100000, "transfer")
        services.execute(self.owner, purchase, uuid4(), self.now, 6900, 6900000)
        services.close_mixed(self.owner, purchase, self.now, "اختلاف عمدی")
        end = services.midnight(self.today + timedelta(days=1))
        current = reports.trades({}, None, end).get(pk=purchase.pk)
        self.assertEqual((current.balance, current.result_kind, current.result_sots, current.result_residual),
                         (0, "mixed", 100, -100000))
        self.assertEqual(reports.overview(yesterday, end)["outflow"], 100000)
        self.assertEqual(reports.overview(None, end)["matched"], 0)

    def test_lower_agreement_and_exact_arithmetic(self):
        trade = self.trade(direction=Direction.PURCHASE, weight=14000, rate=1000000, agreed=13900000,
                           payment={"amount": 13900000, "method": "cash"})
        self.assertEqual(trade.quote, 14000000)
        self.assertEqual(services.total(trade.customer_entries.all(), "tomans"), 0)
        self.assertEqual(services.quote_for(1, 500), 1)
        self.assertEqual(services.quote_for(1, 499), 0)
        for value in ("۴٫۸۰۰", "٤٫٨٠٠", "4.800"):
            form = TradeForm({"request_key": uuid4(), "direction": "sale", "weight": value,
                              "full_name": "مشتری", "phone": "09123456789", "app_weight": value, "agreed": "۳۲۶۴۰۰۰۰"})
            self.assertTrue(form.is_valid(), form.errors)
            self.assertEqual(services.sots(form.cleaned_data["weight"]), 4800)
        self.assertFalse(TradeForm({"weight": "۴٫۸۰۰۱"}).is_valid())

    def test_correction_preserves_genuine_events(self):
        trade = self.trade(weight=5000, payment={"amount": 14000000, "method": "cash"},
                           execution={"weight": 5200, "amount": 14000000})
        change = services.correct(self.owner, trade, uuid4(), self.now, "وزن درست", weight=4800, agreed=14000000)
        physical = trade.gold_entries.filter(account=Gold.Account.PHYSICAL).order_by("id")
        self.assertEqual(list(physical.values_list("sots", flat=True)), [-5000, 5000, -4800])
        self.assertEqual(physical.get(correction=change, reverses__isnull=False).reverses, physical.first())
        self.assertEqual(trade.executions.count(), 1)
        self.assertEqual(trade.customer_entries.filter(kind="cash").count(), 1)
        historical = reports.trades({}, None, services.midnight(self.today)).get(pk=trade.pk)
        current = reports.trades({}, None, services.midnight(self.today + timedelta(days=1))).get(pk=trade.pk)
        self.assertEqual((historical.current_weight, current.current_weight), (5000, 4800))
        self.assertEqual((historical.result_sots, current.result_sots), (200, 400))

    def test_day_close_boundary_and_final_import(self):
        trade = self.trade()
        close = self.open_date + timedelta(days=2)
        services.assert_event(trade.event_at, now=close - timedelta(microseconds=1))
        with self.assertRaisesMessage(ValidationError, "روز حسابداری بسته است"):
            services.assert_event(trade.event_at, now=close)
        with patch("accounting.services.timezone.now", return_value=close + timedelta(minutes=5)):
            services.assert_event(trade.event_at, actor=self.owner)
            services.finish_import(self.owner)
            with self.assertRaises(ValidationError):
                services.assert_event(trade.event_at, actor=self.owner)
        with patch("accounting.services.timezone.now", return_value=close + timedelta(days=1)):
            services.settle(self.owner, trade, uuid4(), close + timedelta(days=1), 100, "cash")

    def checkout_data(self):
        category = create_category("گردنبند", "Neck")
        location = Location.objects.create(code="safe", name="گاوصندوق", kind="safe")
        piece = intake(Piece(category=category, location=location, net_weight="10.000",
                             fee_method="fixed", fee_amount=0), self.owner)
        return location, piece, {
            "request_key": uuid4(), "selection": [{"code": piece.code}], "gram_rate": 1400000,
            "final_amount": 14000000, "national_id": "0001234567", "full_name": "خریدار",
            "mobile": "", "birthday": None, "purchased_at": self.now,
        }

    def test_checkout_and_return_are_independent(self):
        location, piece, data = self.checkout_data()
        receipt = confirm_sale(data, self.owner)
        self.assertEqual(confirm_sale(data, self.owner).pk, receipt.pk)
        reverse_receipt(receipt.pk, location, "بازگشت", self.owner)
        piece.refresh_from_db()
        self.assertTrue(piece.available)
        self.assertFalse(Trade.objects.exists())
        self.assertEqual(Customer.objects.count(), 1)
        self.assertFalse(CustomerEntry.objects.exists())

    def test_full_reversal_keeps_original_and_cancels_both_sides(self):
        trade = self.trade(execution={"weight": 10200, "amount": 14000000},
                           payment={"amount": 14000000, "method": "card"})
        now = timezone.now()
        key = uuid4()
        self.client.post(reverse("accounting:action", args=[trade.code, "reverse"]),
                         {"request_key": key, "reason": "ثبت اشتباه"})
        services.correct(self.owner, trade, key, timezone.now(), "ثبت اشتباه", returning=True)
        end = services.midnight(self.today + timedelta(days=1))
        self.assertEqual(trade.corrections.count(), 1)
        self.assertEqual(services.total(trade.gold_entries.all(), "sots"), 0)
        self.assertEqual(services.total(trade.customer_entries.all(), "tomans"), 0)
        self.assertEqual(services.total(trade.results.all(), "sots"), 0)
        self.assertEqual(reports.overview(None, end)["inflow"], 0)
        self.assertEqual(reports.overview(None, now)["inflow"], 14000000)
        self.assertEqual(reports.overview(services.midnight(self.today), end)["matched"], -200)
        self.assertTrue(reports.trades({}, None, end).get(pk=trade.pk).returned)
        self.assertEqual(self.client.get(reverse("accounting:action", args=[trade.code, "correction"])).status_code, 404)
        with self.assertRaises(ValidationError):
            services.correct(self.owner, trade, uuid4(), timezone.now(), "تکرار", returning=True)

    def test_evidence_excel_and_permissions(self):
        original = photo_bytes()
        with TemporaryDirectory() as directory, self.settings(MEDIA_ROOT=directory):
            staged = []
            for name in ("one.png", "two.png"):
                response = self.client.post(reverse("accounting:upload"), {
                    "photo": SimpleUploadedFile(name, original, "image/png"),
                })
                self.assertEqual(response.status_code, 201)
                staged.append(response.json()["id"])
            trade = self.trade(uploads=staged, waiver="")
            self.assertEqual(trade.evidence.count(), 2)
            receipt_url = reverse("accounting:trade", args=[trade.code])
            original_url = reverse("accounting:photo", args=[trade.code, staged[0], "original"])
            thumb_url = reverse("accounting:photo", args=[trade.code, staged[0], "thumb"])
            self.assertContains(self.client.get(receipt_url), "در انتظار تکمیل آب‌شده")
            photo = self.client.get(original_url)
            self.assertEqual(hashlib.sha256(b"".join(photo.streaming_content)).hexdigest(),
                             trade.evidence.first().upload.sha256)
            thumb = self.client.get(thumb_url)
            self.assertEqual(Image.open(io.BytesIO(b"".join(thumb.streaming_content))).width, 640)
            for section in ("trades", "customers", "open", "cash", "profit", "rates", "photos"):
                self.assertEqual(self.client.get(reverse("accounting:report", args=[section])).status_code, 200)
            export_url = reverse("accounting:report", args=["export"])
            response = self.client.get(export_url)
            book = load_workbook(io.BytesIO(b"".join(response.streaming_content)))
            self.assertEqual(len(book.sheetnames), 5)
            self.assertTrue(all(sheet.sheet_view.rightToLeft for sheet in book))
            valuation_sheet = book["سود و موجودی"]
            self.assertEqual(valuation_sheet.cell(valuation_sheet.max_row, 2).data_type, "f")
            self.assertEqual(book.active["E2"].value, "09123456789")
            self.assertEqual(book.active["G2"].data_type, "n")
            self.assertTrue(book.active["A2"].hyperlink.target.endswith(receipt_url))
            staff = get_user_model().objects.create_user("limited-staff")
            staff.user_permissions.add(Permission.objects.get(codename="read_ledger"))
            self.client.force_login(staff)
            self.assertEqual(self.client.get(receipt_url).status_code, 200)
            for url in (original_url, export_url, "/customers/", "/checkout/buyer/?national_id=0001234567"):
                self.assertEqual(self.client.get(url).status_code, 403, url)
            self.client.logout()
            self.assertEqual(self.client.get(receipt_url).status_code, 302)
            self.assertGreaterEqual(Audit.objects.filter(action="denied").count(), 5)

    def test_database_rejects_rewrites(self):
        trade = self.trade()
        with self.assertRaises(DatabaseError), transaction.atomic():
            Trade.objects.filter(pk=trade.pk).update(weight=1)
        with self.assertRaises(DatabaseError), transaction.atomic():
            Gold.objects.filter(trade=trade).delete()
        with self.assertRaises(DatabaseError), transaction.atomic():
            Audit.objects.update(action="rewritten")
        self.assertEqual(trade.gold_entries.get().sots, -10000)


class ConcurrentLedgerTests(LedgerFixtures, TransactionTestCase):
    def setUp(self):
        self.opening()

    def concurrent(self, action):
        def run():
            close_old_connections()
            try:
                return action()
            except ValidationError:
                return None
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            return [future.result() for future in [pool.submit(run), pool.submit(run)]]

    def test_idempotent_installments_and_corrections(self):
        trade = self.trade(agreed=100)
        key = uuid4()
        results = self.concurrent(lambda: services.settle(self.owner, trade, key, self.now, 60, "cash").pk)
        self.assertIsNotNone(results[0])
        self.assertEqual(results[0], results[1])
        self.assertEqual(self.concurrent(lambda: services.settle(self.owner, trade, uuid4(), self.now, 30, "cash").pk).count(None), 1)
        key = uuid4()
        results = self.concurrent(lambda: services.correct(self.owner, trade, key, self.now,
                                                           "اصلاح", weight=4800, agreed=100).pk)
        self.assertIsNotNone(results[0])
        self.assertEqual(results[0], results[1])
        self.assertEqual(Correction.objects.count(), 1)
        self.assertEqual(CustomerEntry.objects.filter(kind="cash").count(), 2)

    def test_idempotent_active_checkout(self):
        category = create_category("گردنبند", "C")
        piece = intake(Piece(category=category, net_weight="10.000",
                             fee_method="fixed", fee_amount=0), self.owner)
        payload = {
            "request_key": uuid4(), "selection": f'[{{"code":"{piece.code}"}}]',
            "gram_rate": 1400000, "final_amount": 14000000,
            "national_id": "0001234567", "full_name": "مشتری",
            "purchase_date": jalali_date(self.now), "purchase_time": local_minute(self.now),
        }
        form = CheckoutForm(payload)
        self.assertTrue(form.is_valid(), form.errors)
        ids = self.concurrent(lambda: confirm_sale(form.cleaned_data, self.owner).pk)
        self.assertIsNotNone(ids[0])
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(Receipt.objects.count(), 1)
        self.assertEqual(Trade.objects.count(), 0)
