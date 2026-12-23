import uuid

from django.test import TestCase
from django.urls import reverse

from shop.models import Category, Piece
from .test_counter import CounterFixture, D


class SetTests(CounterFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.manager)
        self.url = reverse("piece-create")
        self.edit = reverse("categories") + f"?edit={self.category.pk}"
        self.payload = {
            "kind": "gold", "category": self.category.pk, "location": self.location.pk,
            "name": "گل", "split": "on", "request_key": str(uuid.uuid4()),
            "parts-TOTAL_FORMS": "2", "parts-INITIAL_FORMS": "0",
            "parts-0-name": "گردنبند", "parts-0-net_weight": "۲٫۵",
            "parts-1-name": "انگشتر", "parts-1-net_weight": "۱",
            "parts-0-fee_method": "percent", "parts-0-fee_amount": "۷",
            "parts-1-fee_method": "fixed", "parts-1-fee_amount": "۲۰۰۰۰",
        }

    def enable(self):
        self.assertRedirects(self.client.post(self.edit, {
            "name": "نیم ست", "prefix": self.category.prefix, "allows_parts": "on",
        }), reverse("categories"))

    def test_category_and_atomic_validation(self):
        self.assertRedirects(self.client.post(reverse("categories"), {"name": "زنجیر", "prefix": "Chain"}),
                             reverse("categories"))
        self.assertFalse(Category.objects.get(prefix="Chain").allows_parts)
        self.assertEqual(self.client.post(self.url, self.payload).status_code, 200)
        self.enable()
        self.assertEqual(self.client.post(self.url, self.payload | {"parts-1-net_weight": ""}).status_code, 200)
        self.assertEqual(self.client.post(self.url, self.payload | {"parts-TOTAL_FORMS": "3"}).status_code, 200)
        self.assertFalse(Piece.objects.exists())
        self.client.force_login(type(self.manager).objects.create_user("other"))
        self.assertEqual(self.client.post(self.edit, {}).status_code, 403)

    def test_set_sales(self):
        self.enable()
        for whole in (False, True):
            self.payload["request_key"] = str(uuid.uuid4())
            for _ in range(2):
                response = self.client.post(self.url, self.payload)
                self.assertEqual(response.status_code, 302)
            a, b = Piece.objects.filter(intake_batch__request_key=self.payload["request_key"]).order_by("pk")
            self.assertEqual((a.name, b.net_weight), ("نیم ست گل · گردنبند", D(1)))
            self.assertContains(self.client.get(reverse("piece", args=[a.code])), b.code)
            def selected(piece):
                response = self.client.get(reverse("accounting:entry", args=["sale"]),
                                           {"code": piece.code, "set": "1"})
                return [row["code"].value() for row in response.context["rows"]]
            self.assertEqual(selected(a), [a.code, b.code])
            pieces = [a, b] if whole else [a]
            self.post(self.terms("sale", [dict(code=p.code, sale_price=D("30000000")) for p in pieces]))
            a.refresh_from_db()
            b.refresh_from_db()
            self.assertFalse(a.available)
            self.assertEqual(b.available, not whole)
            if not whole:
                self.assertEqual(selected(b), [b.code])
