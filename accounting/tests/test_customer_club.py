import uuid
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.test import TestCase
from django.urls import reverse

from accounting import debts
from accounting.debt_models import DebtSettlement, ManualDebt
from accounting.models import Audit, Owner
from shop.models import Customer

from .test_counter import CounterFixture


class CustomerClubTests(CounterFixture, TestCase):
    def setUp(self):
        super().setUp()
        Owner.objects.create(user=self.manager)
        self.clerk = get_user_model().objects.create_user("club-clerk")
        self.clerk.user_permissions.add(Permission.objects.get(codename="read_customers"))
        self.shop_manager = get_user_model().objects.create_user("club-manager")
        self.shop_manager.groups.add(Group.objects.get(name="managers"))
        self.client.force_login(self.shop_manager)

    def customer(self):
        profile = self.client.post(reverse("customer-create"), {
            "full_name": "مشتری مستقل", "mobile": "۰۹۱۲۳۴۵۶۷۸۹", "national_id": "۰۰۰۰۰۰۰۰۰۱", "birthday": "",
        })
        customer = Customer.objects.get(mobile_key="09123456789")
        self.assertRedirects(profile, reverse("customer", args=[customer.public_id]))
        return customer

    def direct_debt(self, customer, *, amount="۳۰۰۰۰۰۰۰"):
        url = reverse("customer-debt-create", args=[customer.public_id])
        data = {"request_key": uuid.uuid4(), "amount": amount, "gram_rate": "۱۲٬۵۰۰٬۰۰۰", "description": "ماندهٔ قبلی"}
        result = self.client.post(url, data)
        self.assertRedirects(result, reverse("customer", args=[customer.public_id]) + "?history=direct")
        return ManualDebt.objects.get(request_key=data["request_key"]), data

    def test_manager_adds_and_archives_standalone_customer_with_restore(self):
        customer = self.customer()
        profile_url = reverse("customer", args=[customer.public_id])
        archive_url = reverse("customer-archive", args=[customer.public_id])
        profile = self.client.get(profile_url)
        self.assertContains(profile, "ایجاد بدهی")
        self.assertContains(profile, "disabled aria-describedby")
        self.assertEqual(list(self.client.get(reverse("customers")).context["page"]), [customer])
        self.assertFalse(customer.documents.exists())
        self.assertRedirects(self.client.post(archive_url, {"action": "archive"}), reverse("customers"))
        self.assertEqual(list(self.client.get(reverse("customers")).context["page"]), [])
        self.assertEqual(list(self.client.get(reverse("customers"), {"club": "archived"}).context["page"]), [customer])
        self.assertContains(self.client.get(profile_url), "این مشتری بایگانی شده است")
        self.assertNotContains(self.client.get(profile_url), "ایجاد بدهی")
        self.assertRedirects(self.client.post(archive_url, {"action": "restore"}), profile_url)
        self.assertIsNone(Customer.objects.get(pk=customer.pk).archived_at)
        self.assertEqual(set(Audit.objects.filter(actor=self.shop_manager, action__startswith="customer_").values_list("action", flat=True)),
                         {"customer_created", "customer_archived", "customer_restored"})

    def test_direct_debt_filters_permissions_and_settlement(self):
        customer = self.customer()
        profile_url = reverse("customer", args=[customer.public_id])
        direct_url = reverse("customer-debt-create", args=[customer.public_id])
        archive_url = reverse("customer-archive", args=[customer.public_id])
        entry, data = self.direct_debt(customer)
        self.assertEqual((entry.debt_amount, entry.debt_grams, entry.actor), (D(30000000), D("2.4"), self.shop_manager))
        self.assertRedirects(self.client.post(direct_url, data), profile_url + "?history=direct")
        self.assertContains(self.client.post(direct_url, data | {"amount": 1}), "قبلاً با اطلاعات دیگری")
        profile = self.client.get(profile_url, {"history": "open"})
        self.assertContains(profile, "تسویه بدهی")
        self.assertContains(profile, "بدهی مستقیم")
        self.assertContains(profile, "ماندهٔ قبلی")
        self.assertEqual(profile.context["totals"]["sales"], 0)
        self.assertEqual(list(self.client.get(reverse("customers"), {"debt": "open"}).context["page"]), [customer])
        self.assertContains(self.client.post(archive_url, {"action": "archive"}), "ابتدا بدهی باز مشتری را تسویه کنید")
        self.assertIsNone(Customer.objects.get(pk=customer.pk).archived_at)

        settle = reverse("customer-settle", args=[customer.public_id])
        self.assertRedirects(self.client.post(settle, {
            "request_key": uuid.uuid4(), "mode": "gold", "amount": "۲۴٬۰۰۰٬۰۰۰", "gram_rate": "۱۰٬۰۰۰٬۰۰۰",
        }), profile_url)
        allocation = DebtSettlement.objects.get().allocations.get()
        self.assertEqual((allocation.document_id, allocation.manual_debt, allocation.grams), (None, entry, D("2.4")))
        self.assertEqual(debts.customer_balances(customer), {"toman": D(0), "grams": D(0)})
        self.assertFalse(customer.documents.exists())
        with self.assertRaises(DatabaseError), transaction.atomic():
            ManualDebt.objects.filter(pk=entry.pk).update(debt_amount=1)
        self.client.force_login(self.clerk)
        for url in (reverse("customer-create"), archive_url, direct_url, settle):
            self.assertEqual(self.client.get(url).status_code, 403)

    def test_settlement_can_span_direct_and_sale_debts_in_posted_order(self):
        customer = self.customer()
        first, _ = self.direct_debt(customer, amount="۲۰۰۰۰۰۰۰")
        piece = self.piece()
        sale = self.post(self.terms(
            "sale", [{"code": piece.code, "sale_price": D(120000000)}],
            full_name=customer.full_name, mobile=customer.mobile_key, national_id=customer.national_id,
            debt_amount=D(30000000),
        ))
        payment = debts.settle(customer, self.shop_manager, {
            "request_key": uuid.uuid4(), "mode": "toman", "amount": D(25000000), "gram_rate": D(14000000),
        })
        self.assertEqual(set(payment.allocations.values_list("manual_debt_id", "document_id", "toman")),
                         {(first.pk, None, D(20000000)), (None, sale.pk, D(5000000))})
        self.assertEqual(debts.customer_balances(customer), {"toman": D(25000000), "grams": D("2.5")})
        self.client.get(reverse("customer", args=[customer.public_id]))
