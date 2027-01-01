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
            card, = result.context["page"]
            self.assertEqual(card.code, base)
            self.assertCountEqual([item.code for item in card.members], labels)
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

    def test_collection_grouping_sort_pagination_and_partial_sale(self):
        self.enable()
        self.client.post(self.url, self.payload)
        a, b = Piece.objects.order_by("pk")
        location = reverse("location", args=[a.location.code])
        for url in [location, reverse("inventory") + "?view=rows", reverse("search") + "?q=گل"]:
            page = self.client.get(url)
            self.assertContains(page, 'class="piece-card set-card"', count=1)
            self.assertEqual(page.context["page"][0].weight, D("3.500"))
        for _ in range(24):
            self.piece(net_weight=D("2"))
        listing = self.client.get(reverse("inventory"), {"sort": "heavy"})
        self.assertEqual(listing.context["page"][0].code, "KT0001")
        self.assertEqual(listing.context["page"].paginator.count, 25)
        self.assertEqual(listing.context["result_totals"]["count"], 26)
        self.assertEqual(listing.context["result_totals"]["weight"], D("51.5"))
        self.post(self.terms("sale", [dict(code=a.code, sale_price=D("30000000"))]))
        listing = self.client.get(reverse("inventory"), {"q": a.set_code, "status": "available"})
        card, = listing.context["page"]
        self.assertEqual(len(card.members), 2)
        self.assertEqual(card.matching, [b])
        self.assertContains(listing, "فروش جزئی")
        self.assertEqual(card.remaining_weight, D("1"))
        self.assertEqual(self.client.post(reverse("piece-delete", args=[a.code])).status_code, 409)
        sale = self.client.get(reverse("accounting:entry", args=["sale"]), {"code": a.set_code, "set": 1})
        self.assertEqual([row["code"].value() for row in sale.context["rows"]], [b.code])

    def test_component_add_edit_delete_and_reuse(self):
        from shop import services
        self.enable()
        ring = services.create_category("انگشتر", "Ring")
        earrings = services.create_category("گوشواره", "Ear")
        self.client.post(self.url, self.payload)
        add = reverse("component-add", args=["KT0001"])
        detail = reverse("set-detail", args=["KT0001"])
        data = dict(component_category=ring.pk, name="گل", net_weight="۱٫۲۷", fee_method="percent",
                    fee_amount="۶", request_key=uuid.uuid4(), location=self.location.pk)
        for _ in range(2):
            self.assertRedirects(self.client.post(add, data), detail)
        self.assertEqual(Piece.objects.count(), 3)
        new = Piece.objects.get(code="KT0001Ang2")
        self.assertEqual(new.component_name, "انگشتر گل")
        self.assertEqual(new.component_category, ring)
        self.assertEqual(new.movements.count(), 1)
        edit = reverse("piece-edit", args=[new.code])
        data.update(component_category=earrings.pk, name="قلب", version=services.component_version(new))
        self.assertRedirects(self.client.post(edit, data), detail)
        new.refresh_from_db()
        self.assertEqual(new.code, "KT0001G")
        self.assertEqual(services.resolve_code("KT0001Ang2").piece, new)
        self.assertContains(self.client.post(edit, data), "این جزء تغییر کرده است")
        self.assertEqual(new.name, "نیم ست گل · گوشواره قلب")
        self.assertRedirects(self.client.post(reverse("piece-delete", args=[new.code])), detail)
        self.assertEqual(Piece.objects.count(), 2)
        self.assertTrue(Piece.all_objects.filter(pk=new.pk, deleted_at__isnull=False).exists())
        self.assertRedirects(self.client.post(add, data | {"request_key": uuid.uuid4()}), detail)
        self.assertTrue(Piece.objects.filter(code="KT0001G2").exists())
        self.client.force_login(type(self.manager).objects.create_user("clerk"))
        self.assertEqual(self.client.post(add, data).status_code, 403)
        self.assertNotContains(self.client.get(detail), "افزودن جزء")

    def test_part_category_sets_name_and_takes_priority_over_description(self):
        from shop import services
        self.enable()
        ring = services.create_category("انگشتر", "Ring")
        self.client.post(self.url, self.payload | {"parts-0-component_category": ring.pk,
                                                 "parts-0-name": "طرح پلاک زنجیر"})
        item = Piece.objects.get(code="KT0001Ang")
        self.assertEqual(item.component_name, "انگشتر طرح پلاک زنجیر")
        self.assertEqual(item.component_category, ring)
        self.assertEqual(Piece.objects.get(code="KT0001Ang2").component_name, "انگشتر")

    def test_existing_set_title_and_sale_while_editing(self):
        from shop import services
        self.enable()
        earrings = services.create_category("گوشواره", "Ear")
        self.client.post(self.url, self.payload | {"name": "", "parts-0-name": "گوشواره قلب تکی",
                                                  "parts-1-name": "پلاک زنجیر قلب تکی"})
        item = Piece.objects.get(code="KT0001G")
        detail = reverse("set-detail", args=[item.set_code])
        self.assertContains(self.client.get(detail), "نیم ست قلب تکی")
        edit = reverse("piece-edit", args=[item.code])
        form = self.client.get(edit).context["form"]
        self.assertEqual(form.initial["component_category"], earrings)
        self.post(self.terms("sale", [dict(code=item.code, sale_price=D("30000000"))]))
        self.assertRedirects(self.client.post(edit, {
            "component_category": earrings.pk, "net_weight": "4", "fee_method": "percent", "fee_amount": "6",
            "version": form.initial["version"], "request_key": uuid.uuid4(),
        }), detail)
        item.refresh_from_db()
        self.assertEqual(item.net_weight, D("2.5"))
        self.assertFalse(item.available)

    def test_shared_edit_keeps_component_codes_photos_and_original_batch(self):
        from tempfile import TemporaryDirectory
        from django.core.files.uploadedfile import SimpleUploadedFile
        from shop import services
        from shop.models import Location, SetRevision
        from .test_club_workspace import photo

        self.enable()
        with TemporaryDirectory() as root, self.settings(MEDIA_ROOT=root):
            self.client.post(self.url, self.payload | {"photo": photo(), "parts-0-photo": photo()})
            first, second = Piece.objects.order_by("pk")
            original = first.set_photo.name
            personal = first.photo.name
            destination = Location.objects.create(name="محل تازه", code="NewShelf", kind="mannequin")
            category = services.create_category("سرویس", "Srv", allows_parts=True)
            edit = reverse("set-edit", args=[first.set_code])
            detail = reverse("set-detail", args=[first.set_code])
            self.assertContains(self.client.get(detail), edit)
            version = self.client.get(edit).context["form"]["version"].value()
            data = dict(version=version, name="سرویس گل", category=category.pk, condition="used",
                        destination=destination.pk)
            self.assertContains(self.client.post(edit, data | {"photo": SimpleUploadedFile("bad.png", b"x")}),
                                "عکس معتبر")
            self.assertFalse(SetRevision.objects.exists())
            self.assertRedirects(self.client.post(edit, data | {"photo": photo()}), detail)
            first.refresh_from_db()
            second.refresh_from_db()
            self.assertEqual(first.intake_batch.photo.name, original)
            self.assertNotEqual(first.set_photo.name, original)
            self.assertEqual(first.photo.name, personal)
            self.assertEqual(second.photo.name, first.set_photo.name)
            self.assertEqual(first.name, "سرویس گل · گردنبند")
            self.assertEqual(first.category, category)
            self.assertEqual(first.location, destination)
            self.assertTrue(second.used)
            self.assertEqual(first.movements.filter(kind="move").count(), 1)
            self.assertEqual((first.code, second.code), ("KT0001Grd", "KT0001Ang"))
            self.assertEqual((first.net_weight, second.fee_amount), (D("2.5"), D("20000")))
            self.assertContains(self.client.post(edit, data), "اجزای مجموعه تغییر کرده‌اند")
            self.assertEqual(SetRevision.objects.count(), 1)
            self.client.post(reverse("component-add", args=[first.set_code]), {
                "name": "گوشواره", "net_weight": "1", "fee_method": "percent",
                "fee_amount": "5", "request_key": uuid.uuid4(), "location": destination.pk,
            })
            added = Piece.objects.get(code="KT0001G")
            self.assertEqual(added.photo.name, first.set_photo.name)
            self.assertEqual(added.name, "سرویس گل · گوشواره")
            data.update(version=self.client.get(edit).context["form"]["version"].value())
            self.assertRedirects(self.client.post(edit, data | {"photo-clear": "on"}), detail)
            added.refresh_from_db()
            first.refresh_from_db()
            self.assertFalse(added.set_photo)
            self.assertFalse(added.photo)
            self.assertEqual(first.photo.name, personal)

    def test_set_edit_access_and_sold_history(self):
        self.enable()
        self.client.post(self.url, self.payload)
        a, b = Piece.objects.order_by("pk")
        edit = reverse("set-edit", args=[a.set_code])
        detail = reverse("set-detail", args=[a.set_code])
        data = dict(name="نیم ست نیلوفر", category=a.category_id, destination="unassigned", condition="used")
        data["version"] = self.client.get(edit).context["form"]["version"].value()
        sale = self.post(self.terms("sale", [dict(code=a.code, sale_price=D("30000000"))]))
        self.assertContains(self.client.post(edit, data), "اجزای مجموعه تغییر کرده‌اند")
        data["version"] = self.client.get(edit).context["form"]["version"].value()
        self.assertRedirects(self.client.post(edit, data), detail)
        a.refresh_from_db()
        b.refresh_from_db()
        self.assertFalse(a.available)
        self.assertFalse(a.used)
        self.assertIsNone(a.location)
        self.assertIsNone(b.location)
        self.assertTrue(b.used)
        self.assertEqual(sale.lines.get().piece_name, "نیم ست گل · گردنبند")
        self.client.force_login(type(self.manager).objects.create_user("set-reader"))
        self.assertNotContains(self.client.get(detail), edit)
        self.assertEqual(self.client.get(edit).status_code, 403)
        self.assertEqual(self.client.post(edit, data).status_code, 403)
