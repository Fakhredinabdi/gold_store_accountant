import uuid
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import DatabaseError, transaction
from django.test import TestCase
from django.urls import reverse

from accounting import customer_audit, debts
from accounting.models import CustomerRemoval
from accounting.vault_models import VaultAccount
from shop import services
from shop.models import Customer

from .test_counter import CounterFixture


class CustomerRemovalTests(CounterFixture, TestCase):
    def customer(self, *, number="09123456789"):
        return services.create_club_customer({
            "full_name": "مشتری آزمون حذف", "mobile": number, "national_id": "", "birthday": None,
        }, self.manager)

    def test_manager_can_permanently_delete_unlinked_customer_with_an_audit_record(self):
        customer = self.customer()
        self.client.force_login(self.manager)
        url = reverse("customer-delete", args=[customer.public_id])
        self.assertContains(self.client.get(url), "تأیید حذف دائمی")
        with self.assertRaises(DatabaseError), transaction.atomic():
            Customer.objects.filter(pk=customer.pk).delete()
        response = self.client.post(url, {"reason": "حذف پروندهٔ تکراری"})
        removal = CustomerRemoval.objects.get()
        self.assertRedirects(response, reverse("customer-removal-detail", args=[removal.pk]))
        self.assertFalse(Customer.objects.filter(pk=customer.pk).exists())
        self.assertEqual(removal.history[0]["label"], "افزودن مشتری")
        self.assertEqual(removal.profile["mobile"], customer.mobile)
        self.assertContains(self.client.get(reverse("inventory-history") + "?show=customers"), customer.full_name)
        for action in (lambda: CustomerRemoval.objects.filter(pk=removal.pk).update(reason="تغییر"),
                       lambda: CustomerRemoval.objects.filter(pk=removal.pk).delete()):
            with self.assertRaises(DatabaseError), transaction.atomic():
                action()

    def test_history_survives_profile_removal_and_identity_can_be_reused(self):
        customer = self.customer()
        sale = self.post(self.terms(
            "sale", [{"code": self.piece().code, "sale_price": D(120000000)}],
            full_name=customer.full_name, mobile=customer.mobile_key,
        ))
        charge = debts.record_manual_debt(customer, self.manager, {
            "request_key": uuid.uuid4(), "amount": D(30000000), "gram_rate": D(10000000), "description": "ماندهٔ قبلی",
        })
        payment = debts.settle(customer, self.manager, {
            "request_key": uuid.uuid4(), "mode": "toman", "amount": D(30000000), "gram_rate": D(12000000),
        })
        self.client.force_login(self.manager)
        profile = reverse("customer", args=[customer.public_id])
        before = self.client.get(profile)
        self.assertContains(before, "data-auto-filter")
        self.assertEqual([entry.timeline_kind for entry in before.context["page"]], ["payment", "direct", "document"])
        self.assertEqual(list(self.client.get(profile, {"history": "buy"}).context["page"]), [])
        self.assertEqual([entry.pk for entry in self.client.get(profile, {"history": "settlements"}).context["page"]],
                         [payment.pk])

        removal = customer_audit.remove_customer(customer.pk, self.manager, "درخواست حذف")
        self.assertEqual(self.client.get(profile).status_code, 404)
        customer.refresh_from_db()
        self.assertTrue(customer.deleted_at)
        self.assertIsNone(customer.mobile_key)
        self.assertEqual(sale.lines.count(), 1)
        self.assertEqual(charge.allocations.get().settlement_id, payment.pk)
        self.assertNotEqual(self.customer().pk, customer.pk)
        history = self.client.get(reverse("customer-removal-detail", args=[removal.pk]))
        for marker in (sale.code, "ماندهٔ قبلی", "تسویه تومانی", "درخواست حذف"):
            self.assertContains(history, marker)

    def test_delete_requires_manager_and_blocks_financial_obligations(self):
        customer = self.customer()
        other = get_user_model().objects.create_user("club-reader")
        other.user_permissions.add(Permission.objects.get(codename="read_customers"))
        url = reverse("customer-delete", args=[customer.public_id])
        self.client.force_login(other)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url, {"reason": "آزمایش"}).status_code, 403)
        self.assertEqual(self.client.get(reverse("inventory-history") + "?show=customers").status_code, 403)
        self.client.force_login(self.manager)
        VaultAccount.objects.create(customer=customer, actor=self.manager)
        self.assertContains(self.client.post(url, {"reason": "آزمایش"}), "ابتدا حساب صندوق طلای مشتری را بایگانی کنید.")
        debts.record_manual_debt(customer, self.manager, {
            "request_key": uuid.uuid4(), "amount": D(30000000), "gram_rate": D(10000000), "description": "",
        })
        self.assertContains(self.client.post(url, {"reason": "آزمایش"}), "ابتدا بدهی باز مشتری را تسویه کنید.")
        self.assertFalse(CustomerRemoval.objects.exists())
