import io
import tempfile
import uuid
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook
from PIL import Image

from accounting import counter_services
from accounting.documents import Document, PanelStatus
from shop import services
from shop.models import IntakeBatch, InventoryEvent, Movement, Piece

from .test_workflows import Fixture


class IntakeBatchTests(Fixture, TestCase):
    def coin_data(self, **changes):
        return {
            "category": self.category.pk, "location": self.left.pk, "kind": Piece.Kind.COIN,
            "coin_weight": "۴۰۰", "coin_unit": "sot", "quantity": "۲۰", "request_key": uuid.uuid4(),
            "fee_amount": "۵۰۰۰۰",
        } | changes

    def test_batch_codes_stocktake_audit_and_sale(self):
        count = services.start_stocktake(self.left, self.manager)
        url = reverse("piece-create")
        payload = self.coin_data()
        self.assertEqual(self.client.get(url).context["form"]["quantity"].value(), 1)
        batch_url = reverse("intake-batch", args=[payload["request_key"]])
        self.assertRedirects(self.client.post(url, payload), batch_url)
        self.assertRedirects(self.client.post(url, payload), batch_url)
        pieces = list(IntakeBatch.objects.get().pieces.order_by("pk"))
        self.assertEqual(len(pieces), 20)
        self.assertEqual(len({piece.code for piece in pieces}), 20)
        self.assertTrue(all(piece.net_weight == Decimal(".400") and piece.name == "سکه پارسیان ۴۰۰ سوت"
                            and piece.fee_method == Piece.Fee.FIXED for piece in pieces))
        self.assertEqual(count.observations.filter(piece__in=pieces).count(), 20)
        self.assertEqual(Movement.objects.filter(kind=Movement.Kind.INTAKE, piece__in=pieces).count(), 20)
        self.assertEqual(InventoryEvent.objects.filter(action="intake", actor_id=self.manager.pk).count(), 20)
        self.assertContains(self.client.get(batch_url), "چاپ برچسب‌ها")
        self.assertEqual(self.client.get(reverse("qr", args=[pieces[-1].code]))["Content-Type"], "image/png")
        counter_services.post({
            "request_key": uuid.uuid4(), "direction": Document.Direction.SALE, "traded_at": timezone.now(),
            "description": "", "gram_rate": Decimal(10000000), "adjustment": Decimal(0), "panel": PanelStatus.SKIPPED,
            "full_name": "مشتری", "mobile": "09123456789", "national_id": "", "birthday": None,
            "rows": [dict(code=pieces[0].code, kind=Piece.Kind.COIN, coin_adjustment=Decimal(60000))],
        }, self.manager, verify_review=lambda _: None)
        self.assertEqual(Piece.objects.filter(available=True, kind=Piece.Kind.COIN).count(), 19)

    def test_coin_filter_combines_with_search_location_and_export(self):
        gold = self.piece(name="قطعه طلا")
        data = self.coin_data(quantity=1, coin_unit="gram", coin_weight="۱")
        self.assertEqual(self.client.post(reverse("piece-create"), data).status_code, 302)
        coin = Piece.objects.get(kind=Piece.Kind.COIN)
        self.assertEqual(coin.name, "سکه پارسیان ۱ گرم")
        params = {"kind": "coin", "location": self.left.pk}
        listing = self.client.get(reverse("inventory"), params)
        self.assertEqual(list(listing.context["page"]), [coin])
        self.assertContains(listing, 'aria-current="page"')
        self.assertEqual(listing.context["result_totals"]["weight"], Decimal(1))
        search = self.client.get(reverse("search"), {"kind": "coin", "q": "پارسیان 1 گرم"})
        self.assertEqual(list(search.context["page"]), [coin])
        mismatched_code = self.client.get(reverse("search"), {"kind": "coin", "q": gold.code})
        self.assertEqual(list(mismatched_code.context["page"]), [])
        location = self.client.get(reverse("location", args=[self.left.code]), {"kind": "coin"})
        self.assertEqual(list(location.context["pieces"]), [coin])
        export = self.client.get(reverse("inventory-export"), params)
        with io.BytesIO(b"".join(export.streaming_content)) as file:
            rows = list(load_workbook(file, read_only=True).active.values)[1:]
        self.assertEqual([row[0] for row in rows], [coin.code])

    def test_invalid_or_interrupted_batch_registers_nothing(self):
        url = reverse("piece-create")
        for payload in (self.coin_data(quantity=0), self.coin_data(coin_weight="۴۰۰٫۵")):
            response = self.client.post(url, payload)
            self.assertTrue(response.context["form"].errors)
        reserve = services.reserve

        def fail_second(label, **kwargs):
            if label.endswith("0002"):
                raise ValidationError("کد ثبت نشد.")
            return reserve(label, **kwargs)

        with patch("shop.services.reserve", side_effect=fail_second):
            self.assertEqual(self.client.post(url, self.coin_data()).status_code, 200)
        self.assertFalse(Piece.objects.exists())
        self.assertFalse(IntakeBatch.objects.exists())
        self.assertFalse(Movement.objects.exists())
        self.category.refresh_from_db()
        self.assertEqual(self.category.next_number, 1)

    def test_batch_reuses_photo_and_keeps_gold_quantity_default(self):
        with tempfile.TemporaryDirectory() as media, self.settings(MEDIA_ROOT=media):
            data = io.BytesIO()
            Image.new("RGB", (10, 10), "white").save(data, format="PNG")
            photo = SimpleUploadedFile("coin.png", data.getvalue(), content_type="image/png")
            self.assertEqual(self.client.post(reverse("piece-create"), self.coin_data(quantity=2, photo=photo)).status_code, 302)
            photos = set(Piece.objects.values_list("photo", flat=True))
            self.assertEqual(len(photos), 1)
            self.assertTrue(Piece.objects.first().photo.storage.exists(photos.pop()))
        self.assertEqual(self.client.post(reverse("piece-create"), {
            "category": self.category.pk, "location": self.left.pk, "net_weight": "۲",
        }).status_code, 302)
        self.assertEqual(Piece.objects.filter(kind=Piece.Kind.GOLD).count(), 1)
