import io
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.db import DatabaseError, close_old_connections, connections, transaction
from django.http import QueryDict
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from accounting import counter_services as counter
from accounting import counter_views
from accounting.documents import Document, PanelStatus
from accounting.models import Owner
from shop import services as stock
from shop.models import Customer, Location, Piece, Receipt
from shop.presentation import jalali_date, local_minute

D = Decimal


class CounterFixture:
    def setUp(self):
        super().setUp()
        self.manager = get_user_model().objects.create_superuser("counter-manager", password="secret")
        self.category = stock.create_category("طلای فروشگاه", "KT")
        self.location = Location.objects.create(code="Shelf", name="مانکن", kind=Location.Kind.MANNEQUIN)
        stock.reserve(self.location.code, location=self.location)

    def piece(self, **fields):
        defaults = dict(category=self.category, location=self.location, net_weight=D("10"),
                        name="انگشتر", fee_method=Piece.Fee.PERCENT, fee_amount=D("5"))
        return stock.intake(Piece(**(defaults | fields)), self.manager)

    def terms(self, direction, rows, **fields):
        return dict(request_key=uuid.uuid4(), direction=direction, rows=rows, traded_at=timezone.now(),
                    description="", gram_rate=D("10000000"), panel=PanelStatus.PENDING,
                    adjustment=D(0), full_name="پریسا محمدی", national_id="", mobile="09123456789",
                    birthday=None) | fields

    def sell(self, piece, *, weight="11", fee=None):
        return dict(code=piece.code, entered_weight=D(weight), coin_adjustment=D(fee) if fee else None)

    def buy(self, *, kind=Piece.Kind.GOLD, weight="16", entered="15.7", fee="0", intake=True):
        return dict(kind=kind, net_weight=D(weight), entered_weight=D(entered), coin_adjustment=D(fee),
                    intake=intake, category=self.category if intake else None,
                    location=self.location if intake else None, name="")

    def post(self, data):
        return counter.post(data, self.manager, verify_review=lambda _: None)


class CounterTests(CounterFixture, TestCase):
    def test_numeric_acceptance(self):
        gold = self.piece()
        sale = self.post(self.terms("sale", [self.sell(gold)], adjustment=D("500000")))
        self.assertEqual((sale.amount, sale.initial_profit, sale.initial_profit / sale.gram_rate),
                         (D("109500000"), D("4500000"), D("0.450")))
        sold_event = counter.resolve(sale.pk, self.manager, PanelStatus.DONE, D("11000000"))
        self.assertEqual(sold_event.weight.quantize(D(".001")), D("9.955"))
        self.assertEqual(sold_event.profit, D("-6000000"))

        purchase = self.post(self.terms("buy", [self.buy()], adjustment=D("2000000")))
        self.assertEqual((purchase.amount, purchase.initial_profit, purchase.initial_profit / purchase.gram_rate),
                         (D("159000000"), D("1000000"), D("0.100")))
        bought_event = counter.resolve(purchase.pk, self.manager, PanelStatus.DONE, D("9000000"))
        self.assertEqual(bought_event.weight.quantize(D(".001")), D("17.667"))
        self.assertEqual(bought_event.profit, D("-15000000"))

        coin = self.piece(kind=Piece.Kind.COIN, net_weight=D(1), fee_method=Piece.Fee.FIXED, fee_amount=D(200000))
        coin_sale = self.post(self.terms("sale", [self.sell(coin, fee="500000")], adjustment=D(50000), panel=PanelStatus.DONE))
        self.assertEqual((coin_sale.amount, coin_sale.initial_profit, coin_sale.initial_profit / coin_sale.gram_rate),
                         (D("10450000"), D("250000"), D("0.025")))
        coin_buy = self.post(self.terms("buy", [self.buy(kind=Piece.Kind.COIN, weight="1", fee="150000", intake=False)],
                                        panel=PanelStatus.SKIPPED))
        self.assertEqual((coin_buy.amount, coin_buy.initial_profit, coin_buy.initial_profit / coin_buy.gram_rate),
                         (D("9850000"), D("150000"), D("0.015")))
        self.assertIsNone(coin_buy.lines.get().piece_id)
        self.assertEqual(Customer.objects.count(), 1)

    def test_mixed_sale_resale_and_reversal(self):
        purchase = self.post(self.terms("buy", [self.buy()], panel=PanelStatus.DONE))
        piece = purchase.lines.get().piece
        self.assertTrue(piece.used)
        self.assertEqual((piece.net_weight, piece.fee_amount), (D(16), D(0)))
        coin = self.piece(kind=Piece.Kind.COIN, net_weight=D(1), fee_method=Piece.Fee.FIXED, fee_amount=D(200000))
        sale_terms = self.terms("sale", [self.sell(piece, weight="16"), self.sell(coin, fee="500000")])
        sale = self.post(sale_terms)
        self.assertEqual(sale.lines.count(), 2)
        self.assertEqual(sale.initial_profit, D(300000))
        self.assertEqual(self.post(sale_terms), sale)
        self.assertEqual(Receipt.objects.count(), 1)
        with self.assertRaisesMessage(ValidationError, "سند فروش وابسته"):
            counter.reverse_document(purchase.pk, self.manager, reason="ثبت اشتباه")
        event = counter.resolve(sale.pk, self.manager, PanelStatus.SKIPPED, None)
        self.assertEqual(counter.resolve(sale.pk, self.manager, PanelStatus.SKIPPED, None), event)
        with self.assertRaises(ValidationError):
            counter.resolve(sale.pk, self.manager, PanelStatus.DONE, D(10000000))
        counter.reverse_document(sale.pk, self.manager, reason="ثبت اشتباه", location=self.location)
        self.assertTrue(Piece.objects.get(pk=piece.pk).available)
        reversal = counter.reverse_document(purchase.pk, self.manager, reason="ثبت اشتباه")
        self.assertIsNotNone(reversal.panel_for_reconciliation_id)
        self.assertFalse(Piece.objects.filter(pk=piece.pk).exists())
        self.assertEqual(sale.panel_events.count(), 2)
        self.assertEqual(purchase.panel_events.count(), 1)

    def test_legacy_fee_cost_stays_fixed_at_later_rate(self):
        fixed = self.piece(fee_method=Piece.Fee.FIXED, fee_amount=D(200000))
        by_weight = self.piece(fee_method=Piece.Fee.PER_GRAM, fee_amount=D(30000))
        sale = self.post(self.terms("sale", [self.sell(fixed), self.sell(by_weight)]))
        self.assertEqual(sale.initial_profit, D(19500000))
        self.assertEqual(sale.lines.first().purchase_weight, D("10.02"))
        self.assertEqual(counter.resolve(sale.pk, self.manager, PanelStatus.DONE, D(11000000)).profit, D(-500000))
        with self.assertRaises(DatabaseError), transaction.atomic():
            Document.objects.filter(pk=sale.pk).update(amount=D(1))

    def test_identity_conflict_rolls_back_stock_and_receipt(self):
        self.post(self.terms("buy", [self.buy(intake=False)], national_id="0001234567"))
        piece = self.piece()
        with self.assertRaisesMessage(ValidationError, "کد ملی"):
            self.post(self.terms("sale", [self.sell(piece)], national_id="0001234567", mobile="09120000000"))
        piece.refresh_from_db()
        self.assertTrue(piece.available)
        self.assertFalse(Receipt.objects.exists())
        self.assertEqual(Customer.objects.count(), 1)

    def test_review_form_receipt_and_permissions(self):
        piece = self.piece()
        owner = Owner.objects.create(user=self.manager)
        viewer = get_user_model().objects.create_user("plain")
        self.client.force_login(viewer)
        self.assertEqual(self.client.get(reverse("accounting:log")).status_code, 403)
        self.assertEqual(self.client.get(reverse("accounting:entry", args=["sale"])).status_code, 403)
        self.assertEqual(self.client.get(reverse("customers")).status_code, 403)
        self.client.force_login(owner.user)
        self.assertRedirects(self.client.get("/"), reverse("sections"))
        self.assertContains(self.client.get(reverse("sections")), "صندوق طلا")
        self.assertRedirects(self.client.get(reverse("open-inventory")), "/")
        self.assertContains(self.client.get("/"), "وزن خالص نتایج")
        self.assertRedirects(self.client.get("/checkout/", {"code": piece.code}),
                             reverse("accounting:entry", args=["sale"]) + "?code=" + piece.code)
        now = timezone.now()
        request_key = uuid.uuid4()
        payload = {
            "request_key": request_key, "mobile": "۰۰۹۸۹۱۲۳۴۵۶۷۸۹", "full_name": "پریسا محمدی",
            "birthday": "۱۳۷۵/۰۲/۰۷", "traded_date": jalali_date(now), "traded_time": local_minute(now),
            "gram_rate": "۱۰٬۰۰۰٬۰۰۰", "adjustment": "۵۰۰٬۰۰۰", "panel": "pending",
            "rows-TOTAL_FORMS": 1, "rows-INITIAL_FORMS": 0, "rows-0-code": piece.code, "rows-0-sale_price": "۱۱۰٬۰۰۰٬۰۰۰",
        }
        review = reverse("accounting:review", args=[request_key])
        response = self.client.post(reverse("accounting:entry", args=["sale"]), payload)
        self.assertRedirects(response, review)
        response = self.client.post(review, {}, follow=True)
        self.assertContains(response, "تعیین تکلیف پنل")
        document = Document.objects.get(request_key=request_key)
        self.assertRedirects(self.client.post(review, {}), reverse("accounting:document", args=[document.pk]))
        json = self.client.get(reverse("accounting:club-lookup"), {"mobile": "+۹۸۹۱۲۳۴۵۶۷۸۹"}).json()
        self.assertEqual(json["customer"]["mobile"], "09123456789")
        receipt = self.client.get(reverse("accounting:document-receipt", args=[document.pk]))
        self.assertContains(receipt, "۱۰۹٬۵۰۰٬۰۰۰")
        self.assertNotContains(receipt, "۴٬۵۰۰٬۰۰۰")
        self.assertNotContains(receipt, "در انتظار پنل")
        self.assertContains(self.client.get(reverse("customer", args=[document.customer.public_id])), document.code)
        self.assertContains(self.client.get(reverse("accounting:log"), {"status": "pending", "code": piece.code}), document.code)
        self.assertEqual(self.client.get(reverse("accounting:log"), {"export": "xlsx"}).status_code, 200)
        viewer.user_permissions.add(Permission.objects.get(codename="read_ledger"))
        self.client.force_login(viewer)
        self.assertContains(self.client.get(reverse("accounting:log")), document.code)
        self.assertEqual(self.client.get(reverse("accounting:log"), {"export": "xlsx"}).status_code, 403)

    def test_sale_prices_and_mesghal_use_the_server_quote(self):
        gold = self.piece()
        coin = self.piece(kind=Piece.Kind.COIN, net_weight=D(1), fee_method=Piece.Fee.FIXED, fee_amount=D(200000))
        self.client.force_login(self.manager)
        entry = reverse("accounting:entry", args=["sale"])
        now = timezone.now()
        draft = uuid.uuid4()
        payload = {
            "request_key": draft, "mobile": "09123456789", "full_name": "پریسا محمدی",
            "traded_date": jalali_date(now), "traded_time": local_minute(now),
            "mesghal_rate": "۴۳٬۳۱۸٬۰۰۲", "adjustment": "۵۰۰٬۰۰۰", "panel": "pending",
            "rows-TOTAL_FORMS": 2, "rows-INITIAL_FORMS": 0,
            "rows-0-kind": "gold", "rows-0-code": gold.code, "rows-0-sale_price": "۱۱۰٬۰۰۰٬۰۰۱",
            "rows-1-kind": "coin", "rows-1-code": coin.code, "rows-1-sale_price": "۹٬۹۰۰٬۰۰۰",
        }
        preview = self.client.post(entry, payload | {"operation": "preview"}).json()
        self.assertEqual(preview["amount"], "119400001")
        self.assertEqual(D(preview["profit"]), D(4200001))
        self.assertEqual(D(preview["sold_grams"]), D("11.9400001"))
        for changes in ({"mesghal_rate": ""}, {"mesghal_rate": "1"}, {"gram_rate": "10000000"},
                        {"rows-1-sale_price": ""}):
            self.assertEqual(self.client.post(entry, payload | changes | {"operation": "preview"}).json(),
                             {"amount": None})

        review = reverse("accounting:review", args=[draft])
        self.assertRedirects(self.client.post(entry, payload), review)
        self.assertContains(self.client.get(review), "وزن گرم فروخته‌شده")
        self.client.post(review)
        document = Document.objects.get(request_key=draft)
        self.assertEqual(document.gram_rate, D(10000000))
        self.assertEqual(document.amount, D(119400001))
        self.assertEqual(list(document.lines.values_list("amount", "coin_adjustment")),
                         [(D(110000001), D(0)), (D(9900000), D(-100000))])
        entry_page = self.client.get(entry)
        self.assertIsNone(entry_page.context["form"]["gram_rate"].value())
        self.assertIsNone(entry_page.context["form"]["mesghal_rate"].value())
        self.assertContains(entry_page, 'placeholder="نرخ معاملهٔ قبلی: ۱۰٬۰۰۰٬۰۰۰"')

    def test_pre_release_sale_draft_preserves_reviewed_transaction(self):
        gold = self.piece()
        self.client.force_login(self.manager)
        draft = uuid.uuid4()
        now = timezone.now()
        payload = {
            "request_key": str(draft), "direction": "sale", "previous": "", "mobile": "09123456789",
            "full_name": "پریسا محمدی", "traded_date": jalali_date(now), "traded_time": local_minute(now),
            "gram_rate": "10000001", "panel": "pending", "rows-TOTAL_FORMS": "1", "rows-INITIAL_FORMS": "0",
            "rows-0-kind": "gold", "rows-0-code": gold.code, "rows-0-entered_weight": "11.125",
        }
        raw = QueryDict(mutable=True)
        raw.update(payload)
        form, rows = counter_views.parse_entry(raw, "sale", legacy_sale=True)
        data = counter_views.valid_entry(form, rows)
        price = counter.quote(data)
        session = self.client.session
        session["counter_drafts"] = {
            str(draft): {"payload": payload, "review": counter_views.review_signature(data, price)},
        }
        session.save()

        review = reverse("accounting:review", args=[draft])
        response = self.client.get(review)
        self.assertContains(response, "بازبینی فروش")
        self.assertEqual(self.client.get(response.context["back"]).context["rows"][0]["sale_price"].value(),
                         "111250011")
        self.client.post(review)
        self.assertEqual(Document.objects.get(request_key=draft).lines.get().amount, D("111250011.125"))

    def test_percentage_weight_appears_in_gold_details_and_sale_selection(self):
        gold = self.piece(net_weight=D("3.470"), fee_amount=D(6))
        coin = self.piece(kind=Piece.Kind.COIN, fee_method=Piece.Fee.FIXED)
        self.client.force_login(self.manager)
        detail = self.client.get(reverse("piece", args=[gold.code]))
        self.assertContains(detail, "وزن ترازو با اجرت")
        self.assertContains(detail, "۳٫۶۷۸")
        self.assertNotContains(self.client.get(reverse("piece", args=[coin.code])), "وزن ترازو با اجرت")
        selection = self.client.get(reverse("accounting:piece-search"), {"q": gold.code, "kind": "gold"}).json()
        self.assertEqual(D(selection["pieces"][0]["weight_with_fee"]), D("3.6782"))
        entry = self.client.get(reverse("accounting:entry", args=["sale"]), {"code": gold.code})
        self.assertContains(entry, "وزن ترازو با اجرت · ۳٫۶۷۸ گرم")

    def test_paged_filtered_weight_matches_workbook(self):
        for index in range(26):
            self.piece(name="مجموع تست", used=True, net_weight=None if index == 0 else D("1.125"))
        self.piece(name="مجموع تست", used=False)
        self.client.force_login(self.manager)
        params = dict(q="مجموع تست", category=self.category.pk, location=self.location.pk,
                      status="available", condition="used", page=2)
        response = self.client.get("/", params)
        self.assertEqual(response.context["result_totals"], {"count": 26, "weight": D("28.125"), "missing_weight": 1})
        self.assertEqual(len(response.context["page"].object_list), 2)
        exported = self.client.get(reverse("inventory-export"), params)
        book = load_workbook(io.BytesIO(b"".join(exported.streaming_content)))
        rows = list(book.active.values)[1:]
        self.assertEqual(len(rows), 26)
        self.assertEqual(sum(D(str(row[3])) for row in rows if row[3] is not None), D("28.125"))
        response = self.client.get("/", params | {"q": "ناموجود"})
        self.assertEqual(response.context["result_totals"], {"count": 0, "weight": D(0), "missing_weight": 0})


class CounterRaceTests(CounterFixture, TransactionTestCase):
    def test_two_sellers_cannot_sell_same_piece_or_resolve_twice(self):
        piece = self.piece()
        second = get_user_model().objects.create_superuser("counter-other", password="secret")
        sellers = (self.manager, second)
        barrier = Barrier(2)

        def post(actor):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return counter.post(self.terms("sale", [self.sell(piece)]), actor, verify_review=lambda _: None).pk
            except ValidationError:
                return None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(post, sellers))
        self.assertEqual(sum(pk is not None for pk in result), 1)
        self.assertEqual(Receipt.objects.count(), 1)
        doc = Document.objects.get()
        barrier = Barrier(2)

        def resolve(rate):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return counter.resolve(doc.pk, self.manager, PanelStatus.DONE, D(rate)).pk
            except ValidationError:
                return None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(resolve, ("10000000", "11000000")))
        self.assertEqual(sum(pk is not None for pk in result), 1)
        self.assertEqual(doc.panel_events.count(), 2)
