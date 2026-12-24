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

    def test_component_and_shared_photos(self):
        import io
        import tempfile
        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image

        def upload(color):
            data = io.BytesIO()
            Image.new("RGB", (20, 20), color).save(data, "PNG")
            return SimpleUploadedFile("photo.png", data.getvalue(), "image/png")

        self.enable()
        with tempfile.TemporaryDirectory() as root, self.settings(MEDIA_ROOT=root):
            bad = SimpleUploadedFile("fake.png", b"invalid")
            self.assertEqual(self.client.post(self.url, self.payload | {"parts-0-photo": bad}).status_code, 200)
            self.assertFalse(Piece.objects.exists())
            response = self.client.post(self.url, self.payload | {
                "photo": upload("red"), "parts-0-photo-camera": upload("blue"),
            })
            self.assertEqual(response.status_code, 302)
            a, b = Piece.objects.order_by("pk")
            self.assertNotEqual(a.photo.name, a.set_photo.name)
            self.assertEqual(b.photo.name, a.set_photo.name)
            entry = self.client.get(reverse("accounting:entry", args=["sale"]), {"code": a.code, "set": "1"})
            first, second = [row.piece_info["photos"] for row in entry.context["rows"]]
            self.assertEqual([len(first), len(second)], [2, 1])
            for photo, channel in [(first[0], 2), (first[1], 0), (second[0], 0)]:
                for key in ("thumb", "preview"):
                    image = self.client.get(photo[key])
                    self.assertEqual(image.status_code, 200)
                    with Image.open(io.BytesIO(b"".join(image.streaming_content))) as result:
                        self.assertGreater(result.getpixel((0, 0))[channel], 245)
            self.post(self.terms("sale", [dict(code=a.code, sale_price=D("30000000"))]))
            self.assertEqual(self.client.get(first[1]["preview"]).status_code, 200)

    def test_one_number_per_set_and_search(self):
        from shop.models import Code
        self.enable()
        names = ["گوشواره قلب", "پلاک زنجیر قلب", "انگشتر", "دستبند", "گوشواره", "سنجاق"]
        for number in ("0001", "0002"):
            data = self.payload | {"request_key": str(uuid.uuid4()), "parts-TOTAL_FORMS": len(names)}
            for i, name in enumerate(names):
                data.update({f"parts-{i}-name": name, f"parts-{i}-net_weight": "1",
                             f"parts-{i}-fee_method": "percent", f"parts-{i}-fee_amount": "5"})
            self.assertEqual(self.client.post(self.url, data).status_code, 302)
            base = "KT" + number
            items = list(Piece.objects.filter(set_code=base).order_by("pk"))
            labels = [base + x for x in ["G", "Mz", "Ang", "Dst", "G2", "Snja"]]
            self.assertEqual([item.code for item in items], labels)
            if number == "0001":
                Code.objects.create(key=base.lower(), label=base, piece=items[0], is_alias=True)
            result = self.client.get(reverse("search"), {"q": base.lower()})
            self.assertCountEqual([item.code for item in result.context["page"]], labels)
            result = self.client.get(reverse("accounting:piece-search"), {"q": base.lower()}).json()
            self.assertFalse(result["exact"])
            self.assertCountEqual([item["code"] for item in result["pieces"]], labels)

    def test_future_component_categories(self):
        from shop.services import create_category

        self.enable()
        create_category("سنجاق سینه", "Pin")
        create_category("زنجیر عینک", "Eye")
        response = self.client.post(self.url, self.payload | {
            "parts-0-name": "سنجاق‌ سینه گل", "parts-1-name": "زنجير عينك",
        })
        self.assertEqual(response.status_code, 302)
        self.assertCountEqual(Piece.objects.values_list("code", flat=True), ["KT0001Pin", "KT0001Eye"])

    def test_suffix_collisions(self):
        from shop.set_codes import component_suffixes
        names = ["گوشواره", "سنجاق", "گوشواره", "سنجاق", "آویز"]
        self.assertEqual(list(component_suffixes(names, [("سنجاق", "g")])),
                         ["G", "g2", "G3", "g4", "Avyz"])
