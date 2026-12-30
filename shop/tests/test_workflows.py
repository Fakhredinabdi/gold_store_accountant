import io
import json
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, close_old_connections, connections, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import path, reverse
from django.utils import timezone
from openpyxl import load_workbook
from PIL import Image

from ganjineh.urls import urlpatterns as public_urls
from shop import services, views
from shop.models import Category, Code, Customer, IntakePreference, InventoryEvent, Location, Movement, Observation, Piece, Receipt
from shop.presentation import key, local_minute


# Exercise the original receipt pipeline without making it a public posting endpoint.
urlpatterns = [path("test/legacy-checkout/", views.checkout), *public_urls]


class Fixture:
    def setUp(self):
        users = get_user_model()
        self.manager = users.objects.create_superuser("manager", password="secret")
        self.clerk = users.objects.create_user("clerk")
        self.category = services.create_category("نیم‌ست", "NimS")
        self.left = Location.objects.create(code="Sabzjack01L", name="مانکن چپ", kind=Location.Kind.MANNEQUIN)
        services.reserve(self.left.code, location=self.left)
        services.add_alias("SabzjackL01", location=self.left)
        self.safe = Location.objects.create(code="Safe01", name="گاوصندوق", kind=Location.Kind.SAFE)
        services.reserve(self.safe.code, location=self.safe)
        self.client.force_login(self.manager)
        self.client.get(reverse("open-inventory"))

    def piece(self, category=None, **fields):
        details = {
            "category": category or self.category, "location": self.left,
            "net_weight": Decimal("2.400"), "fee_method": "percent", "fee_amount": Decimal("7.5"),
        }
        return services.intake(Piece(**(details | fields)), self.manager)

    def data(self, pieces, **changes):
        return {
            "request_key": str(uuid.uuid4()),
            "selection": json.dumps([{"code": piece.code} for piece in pieces]),
            "full_name": "عرفان عبدی", "national_id": "۰۰۰۱۲۳۴۵۶۷", "mobile": "", "birthday": "",
            "purchase_date": "۱۴۰۵/۰۹/۰۶", "purchase_time": "۱۱:۲۰",
            "gram_rate": "۸٬۰۰۰٬۰۰۰", "final_amount": "۲۰٬۵۰۰٬۰۰۰",
            **changes,
        }

    def xlsx(self, response):
        self.assertEqual(response.status_code, 200)
        return load_workbook(io.BytesIO(b"".join(response.streaming_content)))


@override_settings(ROOT_URLCONF=__name__)
class Workflows(Fixture, TestCase):
    def test_full_sale_count_and_receipt_history(self):
        half = self.piece()
        self.assertContains(self.client.get("/"), "موجودی فروشگاه")
        chain = self.piece(services.create_category("زنجیر", "zj"))
        group = services.make_group(self.left, [half.code, chain.code])
        count = services.start_stocktake(self.left, self.clerk)
        self.assertRedirects(self.client.get("/search/", {"q": "sabzjackl۰۱"}), "/locations/Sabzjack01L/")
        self.assertContains(self.client.get("/locations/Sabzjack01L/"), "اتصال قطعه‌ها")
        payload = self.data([half])
        confirmed = self.client.post("/test/legacy-checkout/", payload)
        self.assertEqual(confirmed.status_code, 302)
        receipt = Receipt.objects.get()
        self.assertEqual(receipt.estimate, Decimal("20640000"))
        self.assertEqual(receipt.final_amount, Decimal("20500000"))
        self.assertEqual(receipt.difference, Decimal("-140000"))
        self.assertEqual(local_minute(receipt.purchased_at), "11:20")
        delete_url = reverse("piece-delete", args=[half.code])
        self.assertEqual(self.client.post(delete_url).status_code, 409)
        self.assertTrue(Piece.objects.filter(pk=half.pk).exists())
        self.assertEqual(receipt.customer.national_id, "0001234567")
        self.assertFalse(receipt.customer.mobile)
        self.assertIsNone(receipt.customer.birthday)
        self.assertRedirects(self.client.post("/test/legacy-checkout/", payload), confirmed.url)
        self.assertEqual(Receipt.objects.count(), 1)

        chain.refresh_from_db()
        group.refresh_from_db()
        self.assertTrue(chain.available)
        self.assertEqual(chain.location, self.left)
        self.assertIsNone(chain.group)
        self.assertIsNotNone(group.closed_at)
        services.observe(count.pk, chain.code)
        services.observe(count.pk, chain.code.upper())
        services.close_stocktake(count.pk, self.clerk)
        self.assertEqual(count.observations.count(), 2)
        self.assertEqual(count.observations.get(piece=half).status, Observation.Status.MOVED)
        self.assertEqual(count.observations.get(piece=chain).status, Observation.Status.CONFIRMED)
        self.assertRedirects(self.client.get("/search/", {"q": "nims۰۰۰۱"}), "/items/NimS0001/")
        self.assertContains(self.client.get("/items/NimS0001/"), confirmed.url)

        self.client.post(reverse("customer", args=[receipt.customer.public_id]), {
            "national_id": "۰۰۰۱۲۳۴۵۶۷", "full_name": "نام به‌روز",
            "mobile": "۰۹۱۲۱۲۳۴۵۶۷", "birthday": "۱۳۷۵/۰۲/۰۷",
        })
        receipt.refresh_from_db()
        self.assertEqual(receipt.customer.full_name, "نام به‌روز")
        self.assertIsNotNone(receipt.customer.birthday)
        self.assertEqual(receipt.buyer_name, "عرفان عبدی")
        self.assertEqual(receipt.lines.get().previous_location_code, self.left.code)
        self.assertContains(self.client.get(confirmed.url), "۱۱:۲۰")

        self.client.force_login(self.clerk)
        self.assertEqual(self.client.post(f"{confirmed.url}reverse/", {"location": self.safe.pk, "reason": "برگشت"}).status_code, 403)
        self.assertEqual(self.client.get("/exports/sales.xlsx?identifying=1").status_code, 403)
        self.client.force_login(self.manager)
        self.assertEqual(self.client.post(f"{confirmed.url}reverse/", {"location": self.safe.pk, "reason": "برگشت"}).status_code, 302)
        half.refresh_from_db()
        self.assertEqual(half.location, self.safe)
        self.assertTrue(half.available)
        self.assertEqual(Movement.objects.filter(kind=Movement.Kind.REVERSAL).count(), 1)

    def test_two_lines_checkout_zero_fee_and_existing_buyer(self):
        half = self.piece()
        chain = self.piece(services.create_category("زنجیر", "zj"), net_weight=None, fee_method="", fee_amount=None)
        services.make_group(self.left, [half.code, chain.code])
        buyer = Customer.objects.create(full_name="عرفان عبدی", national_id="0001234567")
        self.assertEqual(self.client.get("/checkout/buyer/", {"national_id": "۰۰۰۱۲۳۴۵۶۷"}).json()["name"], buyer.full_name)
        payload = self.data([half, chain], selection=json.dumps([
            {"code": half.code},
            {"code": chain.code, "net_weight": "۰٫۰۰۱", "fee_method": "fixed", "fee_amount": "۰"},
        ]))
        self.assertContains(self.client.post("/test/legacy-checkout/", payload), "هویت")
        self.assertEqual(Receipt.objects.count(), 0)
        response = self.client.post("/test/legacy-checkout/", payload | {"buyer_confirmed": "on"})
        self.assertEqual(response.status_code, 302)
        receipt = Receipt.objects.get(customer=buyer)
        self.assertEqual(receipt.lines.count(), 2)
        self.assertEqual(receipt.estimate, Decimal("20648000"))
        self.assertEqual(Customer.objects.count(), 1)
        sheet = self.xlsx(self.client.get("/exports/sales.xlsx?identifying=1")).active
        rows = list(sheet.values)
        self.assertEqual(rows[1][17:], ("عرفان عبدی", "0001234567"))
        self.assertEqual(rows[1][14], 20500000)
        self.assertIsNone(rows[2][14])

    def test_group_transfer_detach_and_count_discrepancies(self):
        first, second, missing = (self.piece() for _ in range(3))
        services.make_group(self.left, [first.code, second.code])
        count = services.start_stocktake(self.left, self.manager)
        services.move_piece(first.pk, self.safe, "group", self.manager)
        second.refresh_from_db()
        self.assertEqual(second.location, self.safe)
        services.move_piece(first.pk, self.left, "detach", self.manager)
        second.refresh_from_db()
        self.assertIsNone(second.group)
        arrival = self.piece()
        services.observe(count.pk, "unknown01")
        count = services.close_stocktake(count.pk, self.manager)
        self.assertEqual(count.observations.get(piece=arrival).status, Observation.Status.MOVED)
        self.assertEqual(count.observations.get(piece=missing).status, Observation.Status.MISSING)
        self.assertEqual(count.observations.get(key="unknown01").status, Observation.Status.UNEXPECTED)
        sheet = self.xlsx(self.client.get(f"/exports/stocktake/{count.pk}.xlsx?status=missing")).active
        self.assertEqual(list(sheet.values)[1][1], missing.code)
        services.move_piece(missing.pk, self.safe, "piece", self.manager, "یافت شد", stocktake=count)
        self.assertTrue(Movement.objects.filter(stocktake=count, kind=Movement.Kind.CORRECTION).exists())

    def test_filtered_export_exceeds_500_and_keeps_native_types(self):
        items = [
            Piece(code=f"NimS{index:04d}", category=self.category, location=self.left, net_weight=Decimal("2.400"))
            for index in range(1, 521)
        ]
        items[0].name = "=1+1"
        Piece.objects.bulk_create(items)
        Code.objects.bulk_create([Code(key=key(item.code), label=item.code, piece=item) for item in items])
        self.piece(services.create_category("زنجیر", "zj"))
        response = self.client.get("/exports/inventory.xlsx", {"category": self.category.pk, "q": "nims", "sort": "code"})
        sheet = self.xlsx(response).active
        self.assertTrue(sheet.sheet_view.rightToLeft)
        self.assertEqual(sheet.max_row, 521)
        self.assertEqual((sheet["A2"].value, sheet["A2"].data_type), ("NimS0001", "s"))
        self.assertEqual((sheet["B2"].value, sheet["B2"].data_type), ("=1+1", "s"))
        self.assertEqual((sheet["D2"].value, sheet["D2"].data_type), (2.4, "n"))
        self.assertEqual(sheet["A521"].value, "NimS0520")

        bundle = self.client.get("/exports/inventory.zip", {"category": self.category.pk, "q": "nims", "page": 2})
        self.assertEqual(bundle.status_code, 200)
        with ZipFile(io.BytesIO(b"".join(bundle.streaming_content))) as archive:
            self.assertEqual(archive.namelist(), ["inventory.xlsx"])
            self.assertEqual(load_workbook(io.BytesIO(archive.read("inventory.xlsx"))).active.max_row, 521)

    def test_offline_bundle_matches_filtered_excel_and_downloaded_photos(self):
        with tempfile.TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            image = io.BytesIO()
            Image.new("RGB", (40, 30), "#ffe688").save(image, "JPEG")
            photographed = self.piece(photo=SimpleUploadedFile("camera.jpg", image.getvalue(), "image/jpeg"))
            awaiting_photo = self.piece()
            unavailable = self.piece(photo="originals/unavailable.jpg")
            self.piece(location=self.safe, photo=SimpleUploadedFile("offsite.jpg", image.getvalue(), "image/jpeg"))

            rendered = self.client.get(reverse("photo", args=[photographed.code, "stamp"]))
            expected_photo = b"".join(rendered.streaming_content)
            for endpoint, workbook_name, filters in (
                ("inventory-bundle", "inventory.xlsx", {"location": self.left.pk, "sort": "code"}),
                ("location-bundle", f"{self.left.code}.xlsx", {"sort": "code"}),
            ):
                args = [self.left.code] if endpoint == "location-bundle" else None
                response = self.client.get(reverse(endpoint, args=args), filters)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response["Content-Type"], "application/zip")
                self.assertEqual(response["Cache-Control"], "private, no-store")
                image_name = f"photos/{photographed.code}.jpeg"
                with ZipFile(io.BytesIO(b"".join(response.streaming_content))) as archive:
                    self.assertCountEqual(archive.namelist(), [workbook_name, image_name, "photo-errors.txt"])
                    self.assertEqual(archive.read(image_name), expected_photo)
                    self.assertIn(unavailable.code, archive.read("photo-errors.txt").decode())
                    sheet = load_workbook(io.BytesIO(archive.read(workbook_name))).active
                    self.assertEqual([row[0] for row in list(sheet.values)[1:]], [
                        photographed.code, awaiting_photo.code, unavailable.code,
                    ])

            self.assertContains(self.client.get("/"), reverse("inventory-bundle"))
            self.assertContains(self.client.get("/search/", {"q": "nims"}), reverse("inventory-bundle") + "?q=nims")
            self.assertContains(self.client.get(reverse("location", args=[self.left.code])), reverse(
                "location-bundle", args=[self.left.code],
            ))
            self.client.logout()
            self.assertEqual(self.client.get(reverse("inventory-bundle")).status_code, 302)

    def test_photo_upload_orientation_and_private_derivatives(self):
        with tempfile.TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            original = io.BytesIO()
            source = Image.new("RGB", (60, 30), "#ffee88")
            exif = source.getexif()
            exif[274] = 6
            source.save(original, "JPEG", exif=exif)
            response = self.client.post("/items/new/", {
                "category": self.category.pk, "name": "نمونه",
                "photo": SimpleUploadedFile("photo.jpg", original.getvalue(), "image/jpeg"),
            })
            self.assertEqual(response.status_code, 302)
            piece = Piece.objects.get()
            self.assertEqual(piece.photo.read(), original.getvalue())
            thumb_url = reverse("photo", args=[piece.code, "thumb"])
            thumb = self.client.get(thumb_url)
            self.assertEqual(Image.open(io.BytesIO(b"".join(thumb.streaming_content))).size, (30, 60))
            cached = self.client.get(thumb_url, HTTP_IF_NONE_MATCH=thumb["ETag"])
            self.assertEqual(cached.status_code, 304)
            self.assertIn("private", cached["Cache-Control"])
            preview = self.client.get(reverse("photo", args=[piece.code, "preview"]), HTTP_IF_NONE_MATCH=thumb["ETag"])
            self.assertEqual(preview.status_code, 200)
            self.assertNotEqual(preview["ETag"], thumb["ETag"])
            stamped = self.client.get(reverse("photo", args=[piece.code, "stamp"]))
            self.assertIn("attachment", stamped["Content-Disposition"])
            self.assertIn(piece.code, stamped["Content-Disposition"])
            labeled = self.client.get(reverse("photo", args=[piece.code, "labeled"]))
            self.assertIn("inline", labeled["Content-Disposition"])
            self.assertEqual(b"".join(stamped.streaming_content), b"".join(labeled.streaming_content))
            original_download = self.client.get(reverse("photo", args=[piece.code, "original"]))
            self.assertIn("attachment", original_download["Content-Disposition"])
            self.assertEqual(b"".join(original_download.streaming_content), original.getvalue())
            piece.photo.save("updated.jpg", SimpleUploadedFile("updated.jpg", original.getvalue()))
            replaced = self.client.get(thumb_url, HTTP_IF_NONE_MATCH=thumb["ETag"])
            self.assertEqual(replaced.status_code, 200)
            self.assertNotEqual(replaced["ETag"], thumb["ETag"])
            self.client.logout()
            self.assertEqual(self.client.get(thumb_url, HTTP_IF_NONE_MATCH=replaced["ETag"]).status_code, 302)
            self.assertEqual(self.client.get("/exports/inventory.xlsx").status_code, 302)

    def test_location_search_and_pagination_are_scoped(self):
        for index in range(25):
            self.piece(name=f"آویز {index}")
        other = self.piece(name="آویز ۲", location=self.safe)
        url = reverse("location", args=[self.left.code])
        first = self.client.get(url, {"q": "آویز"})
        self.assertEqual(first.context["stats"]["count"], 25)
        self.assertEqual(len(first.context["pieces"]), 24)
        self.assertContains(first, "page=2#location-pieces")
        second = self.client.get(url, {"q": "آویز", "page": 2})
        self.assertEqual(len(second.context["pieces"]), 1)
        self.assertNotContains(second, other.code)
        self.assertFalse(list(self.client.get(url, {"q": other.code}).context["pieces"]))

    def test_inventory_recency_and_weight_filters(self):
        older = self.piece(net_weight=Decimal("3.500"))
        recent = self.piece(net_weight=Decimal("2.450"))
        unknown = self.piece(net_weight=None)
        self.assertEqual(list(self.client.get("/").context["page"]), [unknown, recent, older])
        self.assertEqual(
            list(self.client.get("/", {"sort": "heavy", "min_weight": "۲٫۴۵۰"}).context["page"]),
            [older, recent],
        )
        self.assertEqual(list(self.client.get("/", {"sort": "light"}).context["page"]), [recent, older, unknown])
        older.name = "ویرایش شده"
        older.save(update_fields=["name"])
        self.assertEqual(self.client.get("/").context["page"][0], older)

    def test_manager_edit_and_read_only_history_with_code_change(self):
        piece = self.piece(name="پلاک")
        old_code = piece.code
        count = services.start_stocktake(self.left, self.manager)
        edit = reverse("piece-edit", args=[old_code])
        details = {"name": "ون کلیف پنج تایی سفید", "category": self.category.id,
                   "code": "Medalzanjir0006", "net_weight": "۲٫۴۵۰", "location": self.left.id,
                   "fee_amount": "۷", "fee_method": "percent"}
        self.client.force_login(self.clerk)
        self.assertEqual(self.client.get(edit).status_code, 403)
        self.assertEqual(self.client.post(edit, details).status_code, 403)
        self.assertEqual(self.client.get(reverse("inventory-history")).status_code, 403)
        self.assertEqual(self.client.post(reverse("count-scan", args=[count.id]), {"code": old_code}).status_code, 403)
        self.client.force_login(self.manager)
        response = self.client.get(edit)
        self.assertContains(response, old_code)
        self.assertEqual(response.context["form"].instance, piece)
        self.assertRedirects(self.client.post(edit, details), reverse("piece", args=[details["code"]]))
        piece.refresh_from_db()
        entry = InventoryEvent.objects.get(action="edit", target="piece", target_id=piece.id)
        self.assertEqual(entry.changes["code"], [old_code, details["code"]])
        self.assertEqual(entry.changes["name"], ["پلاک", details["name"]])
        self.assertEqual(entry.actor_id, self.manager.id)
        history = self.client.get(reverse("inventory-history"), {"q": details["code"]})
        self.assertContains(history, details["code"])
        self.assertContains(history, '<dd class="history-before"><span>پیش از تغییر</span><bdi>پلاک</bdi></dd>', html=True)
        self.assertContains(history, '<dd class="history-after"><span>پس از تغییر</span><bdi>ون کلیف پنج تایی سفید</bdi></dd>', html=True)
        self.assertContains(self.client.get(reverse("piece", args=[old_code])), details["name"])
        for code in (old_code, piece.code):
            self.client.post(reverse("count-scan", args=[count.id]), {"code": code})
        self.assertEqual(count.observations.filter(piece=piece).count(), 1)
        self.assertIsNotNone(count.observations.get(piece=piece).observed_at)
        with self.assertRaises(DatabaseError), transaction.atomic():
            InventoryEvent.objects.filter(pk=entry.pk).update(actor_name="تغییر")
        with self.assertRaises(DatabaseError), transaction.atomic():
            InventoryEvent.objects.filter(pk=entry.pk).delete()
        self.assertEqual(self.client.post(reverse("inventory-history"), {}).status_code, 405)

    def test_manager_location_binding_and_intake_defaults(self):
        create = reverse("location-create")
        self.assertContains(self.client.get(reverse("locations")), f'href="{create}"')
        self.assertContains(self.client.get(reverse("locations")), "ثبت مانکن جدید")
        self.assertEqual(self.client.get(create).context["form"]["kind"].value(), Location.Kind.MANNEQUIN)
        details = {"code": "Mannequin02", "name": "مانکن سبز", "kind": "mannequin", "color": "سبز",
                   "size": "کوچک", "side": "right"}
        self.assertRedirects(self.client.post(reverse("location-edit", args=[self.left.code]), details),
                             reverse("location", args=[details["code"]]))
        self.left.refresh_from_db()
        self.assertEqual(InventoryEvent.objects.get(action="location", target_id=self.left.id).changes["color"], ["", "سبز"])
        group = [self.piece() for _ in range(4)]
        self.client.post(reverse("group-create", args=[self.left.code]), {"pieces": [p.code for p in group]})
        for piece in group:
            piece.refresh_from_db()
        self.assertIsNotNone(group[0].group_id)
        self.assertTrue(all(p.group_id == group[0].group_id for p in group))
        self.assertContains(self.client.get("/"), "متصل به")
        self.client.post("/test/legacy-checkout/", self.data(group[:3]))
        for piece in group:
            piece.refresh_from_db()
            self.assertIsNone(piece.group_id)
        self.assertTrue(group[3].available)
        self.client.post("/items/new/", {
            "category": self.category.pk, "name": "آبی", "fee_method": "percent", "fee_amount": "۰",
        })
        self.assertEqual(IntakePreference.objects.get(user=self.manager).category, self.category)
        self.assertEqual(Piece.objects.latest("pk").name, self.category.name + " آبی")
        self.assertEqual(self.client.get("/items/new/").context["form"].initial["fee_method"], Piece.Fee.PERCENT)

    def test_filtered_download_uses_consistent_jpeg_names(self):
        with tempfile.TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            png = io.BytesIO()
            Image.new("RGB", (110, 75), "orange").save(png, "PNG")
            photographed = self.piece(name="ون کلیف پنج تایی سفید", photo=SimpleUploadedFile("camera.png", png.getvalue()))
            self.piece(location=self.safe, photo=SimpleUploadedFile("camera.png", png.getvalue()))
            for variant, individual in (("raw", "original"), ("labeled", "stamp")):
                args = [photographed.code, individual]
                response = self.client.get(reverse("photo", args=args))
                file = photographed.code + ".jpeg"
                self.assertIn(file, response["Content-Disposition"])
                expected = b"".join(response.streaming_content)
                self.assertEqual(Image.open(io.BytesIO(expected)).format, "JPEG")
                bulk = self.client.get(reverse("inventory-photos", args=[variant]), {"location": self.left.pk, "page": 2})
                with ZipFile(io.BytesIO(b"".join(bulk.streaming_content))) as zipped:
                    self.assertEqual(zipped.namelist(), [file])
                    self.assertEqual(zipped.read(file), expected)

    def test_manager_can_remove_duplicate_without_losing_stocktake_history(self):
        duplicate, kept = self.piece(name="تکراری"), self.piece(name="اصل")
        services.add_alias("DuplicateTest", piece=duplicate)
        group = services.make_group(self.left, [duplicate.code, kept.code])
        count = services.start_stocktake(self.left, self.manager)
        url = reverse("piece-delete", args=[duplicate.code])
        detail = reverse("piece", args=[duplicate.code])

        self.client.force_login(self.clerk)
        self.assertNotContains(self.client.get(detail), url)
        self.assertEqual(self.client.post(url).status_code, 403)
        self.client.force_login(self.manager)
        self.assertContains(self.client.get(url), "تأیید حذف")
        self.assertTrue(Piece.objects.filter(pk=duplicate.pk).exists())
        self.assertRedirects(self.client.post(url), reverse("inventory"))
        self.assertEqual(self.client.post(url).status_code, 404)
        self.assertEqual(self.client.get(reverse("piece", args=["DuplicateTest"])).status_code, 404)
        self.assertEqual(self.client.get(reverse("photo", args=[duplicate.code, "thumb"])).status_code, 404)
        self.assertNotContains(self.client.get("/"), duplicate.code)
        self.assertIsNotNone(Piece.all_objects.get(pk=duplicate.pk).deleted_at)
        group.refresh_from_db()
        kept.refresh_from_db()
        self.assertIsNotNone(group.closed_at)
        self.assertIsNone(kept.group_id)
        self.assertEqual(duplicate.movements.first().kind, Movement.Kind.REMOVAL)
        services.close_stocktake(count.pk, self.manager)
        self.assertEqual(count.observations.get(piece=duplicate).status, Observation.Status.MOVED)

        entry = InventoryEvent.objects.get(action="delete", target="piece", target_id=duplicate.pk)
        self.assertEqual(entry.actor_id, self.manager.pk)
        self.assertIsNone(entry.changes["deleted_at"][0])
        self.assertIsNotNone(entry.changes["deleted_at"][1])
        self.assertContains(self.client.get(reverse("inventory-history"), {"q": duplicate.code}), "حذف‌شده")

    def test_remove_location_keeps_products_and_closed_counts(self):
        first, second = self.piece(), self.piece()
        group = services.make_group(self.left, [first.code, second.code])
        count = services.start_stocktake(self.left, self.manager)
        url = reverse("location-delete", args=[self.left.code])
        self.client.force_login(self.clerk)
        self.assertEqual(self.client.post(url).status_code, 403)
        self.client.force_login(self.manager)
        self.assertEqual(self.client.post(url).status_code, 409)
        services.close_stocktake(count.pk, self.manager)
        self.assertContains(self.client.get(url), "بدون محل")
        self.assertRedirects(self.client.post(url), reverse("locations"))

        self.assertIsNotNone(Location.all_objects.get(pk=self.left.pk).deleted_at)
        self.assertFalse(Location.objects.filter(pk=self.left.pk).exists())
        self.assertEqual(self.client.get(reverse("location", args=["SabzjackL01"])).status_code, 404)
        self.assertContains(self.client.get(reverse("count", args=[count.pk])), self.left.name)
        self.assertContains(self.client.get("/", {"location": "unassigned"}), first.code)
        first.refresh_from_db()
        group.refresh_from_db()
        self.assertIsNone(first.location_id)
        self.assertIsNone(first.group_id)
        self.assertIsNotNone(group.closed_at)
        self.assertTrue(first.available)
        self.assertEqual(first.movements.first().from_location_id, self.left.pk)
        self.assertTrue(InventoryEvent.objects.filter(action="move", target="piece", target_id=first.pk).exists())
        entry = InventoryEvent.objects.get(action="delete", target="location", target_id=self.left.pk)
        self.assertEqual(entry.actor_id, self.manager.pk)
        self.assertIsNotNone(entry.changes["deleted_at"][1])
        self.assertIsNone(self.client.get(reverse("piece-create")).context["form"].initial["location"])

    def test_intake_prefills_original_location_of_last_registration(self):
        url = reverse("piece-create")
        data = {"category": self.category.pk, "name": "نمونه", "fee_method": "percent", "fee_amount": "۷"}
        self.assertEqual(self.client.post(url, {**data, "location": self.safe.pk}).status_code, 302)
        piece = Piece.objects.latest("pk")
        services.move_piece(piece.pk, self.left, "piece", self.manager)
        self.assertEqual(self.client.get(url).context["form"]["location"].value(), self.safe.pk)
        self.assertEqual(str(self.client.get(url, {"location": self.left.pk}).context["form"]["location"].value()),
                         str(self.left.pk))
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertIsNone(self.client.get(url).context["form"]["location"].value())

    def test_rounding_each_line(self):
        self.assertEqual(services.line_estimate(Decimal("0.001"), "fixed", Decimal(0), Decimal(500)), 1)
        self.assertEqual(services.line_estimate(Decimal("1.250"), "per_gram", Decimal("1.4"), Decimal(3)), 6)


class Concurrency(Fixture, TransactionTestCase):
    def simultaneous(self, operation, *inputs):
        barrier = Barrier(len(inputs))

        def run(value):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return operation(value)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(len(inputs)) as pool:
            return list(pool.map(run, inputs))

    def test_codes_are_allocated_atomically_in_one_namespace(self):
        services.add_alias("NimS0001", location=self.left)
        codes = self.simultaneous(lambda _: self.piece().code, *range(8))
        self.assertEqual(set(codes), {f"NimS{index:04d}" for index in range(2, 10)})
        self.assertEqual(Category.objects.get(pk=self.category.pk).next_number, 10)

    def test_clerks_competing_for_same_piece_get_one_sale(self):
        piece = self.piece()

        def sell(user):
            from shop.forms import CheckoutForm
            form = CheckoutForm(self.data([piece]))
            self.assertTrue(form.is_valid(), form.errors)
            try:
                return services.confirm_sale(form.cleaned_data, user).pk
            except services.SaleConflict as error:
                return error.codes[0]

        results = self.simultaneous(sell, self.clerk, self.manager)
        self.assertEqual(Receipt.objects.count(), 1)
        self.assertIn(piece.code, results)
        self.assertEqual(Customer.objects.count(), 1)
        self.assertEqual(Movement.objects.filter(kind=Movement.Kind.SALE).count(), 1)

    def test_concurrent_retry_returns_same_receipt(self):
        from shop.forms import CheckoutForm
        piece = self.piece()
        form = CheckoutForm(self.data([piece]))
        self.assertTrue(form.is_valid(), form.errors)
        ids = self.simultaneous(lambda _: services.confirm_sale(form.cleaned_data, self.clerk).pk, 1, 2)
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(Receipt.objects.count(), 1)
