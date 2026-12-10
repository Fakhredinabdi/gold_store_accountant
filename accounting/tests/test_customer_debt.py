import uuid
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounting import counter_services, debts
from accounting.debt_models import DebtAllocation, DebtSettlement
from accounting.documents import Document, PanelStatus
from shop.presentation import jalali_date, local_minute

from .test_counter import CounterFixture


class CustomerDebtTests(CounterFixture, TestCase):
    def sale(self, price, debt, *, rate="10000000", panel=PanelStatus.DONE, **terms):
        return self.post(self.terms(
            "sale", [{"code": self.piece().code, "sale_price": D(price)}],
            gram_rate=D(rate), debt_amount=D(debt), panel=panel, **terms,
        ))

    def balance(self, customer):
        return debts.balances(debts.sale_debts().filter(customer=customer))

    def test_partial_sale_preview_and_panel_use_distinct_amounts(self):
        self.client.force_login(self.manager)
        now = timezone.now()
        piece = self.piece()
        entry = reverse("accounting:entry", args=["sale"])
        payload = {
            "request_key": uuid.uuid4(), "mobile": "۰۹۱۲۳۴۵۶۷۸۹", "full_name": "سارا احمدی",
            "traded_date": jalali_date(now), "traded_time": local_minute(now),
            "gram_rate": "۱۰٬۰۰۰٬۰۰۰", "debt_amount": "۴۰٬۰۰۰٬۰۰۰", "panel": "done",
            "rows-TOTAL_FORMS": 1, "rows-INITIAL_FORMS": 0, "rows-0-code": piece.code,
            "rows-0-sale_price": "۱۲۰٬۰۰۰٬۰۰۰",
        }
        preview = self.client.post(entry, payload | {"operation": "preview"}).json()
        self.assertEqual(preview["received_amount"], "80000000")
        self.assertEqual(D(preview["debt_grams"]), 4)
        self.assertEqual(D(preview["profit_grams"]), D("1.5"))
        for debt in ("120000001", "120000000"):
            self.assertEqual(self.client.post(entry, payload | {"operation": "preview", "debt_amount": debt}).json(),
                             {"amount": None})

        review = reverse("accounting:review", args=[payload["request_key"]])
        self.assertRedirects(self.client.post(entry, payload), review)
        self.assertContains(self.client.get(review), "۴۰٬۰۰۰٬۰۰۰ تومان")
        self.client.post(review)
        posted = Document.objects.get(request_key=payload["request_key"])
        self.assertEqual((posted.amount, posted.received_amount, posted.debt_amount, posted.debt_grams),
                         (D(120000000), D(80000000), D(40000000), D(4)))
        self.assertEqual(posted.panel_events.get().weight, D(8))
        self.assertEqual(self.balance(posted.customer), {"toman": D(40000000), "grams": D(4)})

    def test_mixed_settlement_modes_reduce_both_denominations_fifo(self):
        first = self.sale("120000000", "20000000")
        second = self.sale("160000000", "40000000", rate="20000000")
        customer = first.customer
        self.client.force_login(self.manager)
        settle_url = reverse("customer-settle", args=[customer.public_id])
        customer_url = reverse("customer", args=[customer.public_id])
        self.assertContains(self.client.get(settle_url), "تسویه به گرم طلا")
        data = {"request_key": uuid.uuid4(), "amount": "۲۵٬۰۰۰٬۰۰۰", "gram_rate": "۲۵٬۰۰۰٬۰۰۰", "mode": "gold"}
        self.assertRedirects(self.client.post(settle_url, data), customer_url)
        self.assertRedirects(self.client.post(settle_url, data), customer_url)
        self.assertContains(self.client.post(settle_url, data | {"amount": "۳۰۰۰۰۰۰۰"}), "قبلاً با اطلاعات دیگری")
        gold = DebtSettlement.objects.get()
        self.assertEqual((gold.applied_toman, gold.applied_grams), (D(10000000), D(1)))

        cash = debts.settle(customer, self.manager, {
            "request_key": uuid.uuid4(), "amount": D(30000000), "gram_rate": D(25000000), "mode": "toman",
        })
        allocations = cash.allocations.order_by("document_id").values_list("document_id", "toman", "grams")
        self.assertEqual(list(allocations), [(first.pk, D(10000000), D(1)), (second.pk, D(20000000), D(1))])
        self.assertEqual(self.balance(customer), {"toman": D(20000000), "grams": D(1)})
        detail = self.client.get(customer_url, {"history": "open"})
        self.assertEqual([document.pk for document in detail.context["page"]], [second.pk])
        self.assertContains(self.client.get(customer_url, {"history": "settlements"}), "تسویه به گرم طلا")
        club = self.client.get(reverse("customers"), {"debt": "open"})
        self.assertEqual(club.context["debt_totals"], {"toman": D(20000000), "grams": D(1)})
        self.assertEqual(list(club.context["page"]), [customer])
        with self.assertRaisesMessage(ValidationError, "از مانده بیشتر"):
            debts.settle(customer, self.manager, {
                "request_key": uuid.uuid4(), "amount": D(20000001), "gram_rate": D(25000000), "mode": "toman",
            })
        with self.assertRaises(DatabaseError), transaction.atomic():
            DebtAllocation.objects.filter(pk=gold.allocations.get().pk).update(grams=0)
        clerk = get_user_model().objects.create_user("debt-clerk")
        self.client.force_login(clerk)
        self.assertEqual(self.client.get(settle_url).status_code, 403)

    def test_gold_closure_accepts_the_whole_toman_equivalent(self):
        posted = self.sale("120000000", "10000001")
        payment = debts.settle(posted.customer, self.manager, {
            "request_key": uuid.uuid4(), "amount": D(8000001), "gram_rate": D(8000000), "mode": "gold",
        })
        self.assertEqual(payment.applied_grams, D("1.0000001"))
        self.assertEqual(payment.applied_toman, D(10000001))
        self.assertEqual(self.balance(posted.customer), {"toman": D(0), "grams": D(0)})

    def test_revisions_keep_allocations_and_unpaid_reversals_remove_debt(self):
        first = self.sale("120000000", "20000000")
        customer = first.customer
        debts.settle(customer, self.manager, {
            "request_key": uuid.uuid4(), "amount": D(10000000), "gram_rate": D(13000000), "mode": "toman",
        })
        line = first.lines.get()
        data = self.terms("sale", [{"code": line.code, "sale_price": D(120000000)}],
                          debt_amount=D(20000000), reason="اصلاح شرح")
        revision = counter_services.post(data, self.manager, previous_id=first.pk, verify_review=lambda *_: None)
        self.assertEqual(revision.debt_origin_id, first.pk)
        self.assertEqual(self.balance(customer), {"toman": D(10000000), "grams": D(1)})
        with self.assertRaisesMessage(ValidationError, "تسویهٔ بدهی"):
            counter_services.reverse_document(revision.pk, self.manager, reason="ابطال")
        with self.assertRaisesMessage(ValidationError, "روی این بدهی تسویه ثبت شده"):
            counter_services.post(data | {"request_key": uuid.uuid4(), "debt_amount": D(20000001)}, self.manager,
                                  previous_id=revision.pk, verify_review=lambda *_: None)
        opened = self.sale("150000000", "30000000", panel=PanelStatus.PENDING)
        counter_services.reverse_document(opened.pk, self.manager, reason="ابطال")
        self.assertEqual(self.balance(customer), {"toman": D(10000000), "grams": D(1)})
