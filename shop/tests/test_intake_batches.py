import io
import tempfile
import uuid
from decimal import Decimal
from importlib import import_module
from unittest.mock import patch

from django.apps import apps
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook
from PIL import Image

from accounting import counter_services
from accounting.documents import Document, PanelStatus
from shop import services
from shop.forms import BirthdayField
from shop.models import Customer, IntakeBatch, InventoryEvent, Movement, Piece, RemovalBatch
from shop.presentation import jalali_birthday, parse_jalali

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

    def test_coin_family_links_open_matching_individual_pieces(self):
        for weight, quantity in ((400, 14), (1200, 3)):
            self.assertEqual(self.client.post(reverse("piece-create"), self.coin_data(
                coin_weight=str(weight), quantity=quantity,
            )).status_code, 302)
        inventory = self.client.get(reverse("inventory"), {"kind": "coin"})
        family, = inventory.context["page"]
        self.assertEqual((family["count"], family["available"]), (17, 17))
        variant, other = family["variants"]
        self.assertEqual((variant["quantity"], other["quantity"]), (14, 3))
        pieces = self.client.get(f'{reverse("inventory")}?{variant["query"]}').context["page"]
        self.assertEqual(len(pieces), 14)
        self.assertEqual({piece.net_weight for piece in pieces}, {Decimal(".400")})
        formatted = self.client.get(reverse("inventory"), {"kind": "coin", "weight_sot": "۱٬۲۰۰"})
        self.assertEqual(len(formatted.context["page"]), 3)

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
            if label.endswith("002"):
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

    def test_coin_codes_partition_by_sot_and_keep_existing_labels_resolvable(self):
        self.category = services.create_category("سکه‌های پارسیان", "sekkeParsian")
        legacy = self.piece(net_weight=Decimal(".040"))
        Piece.objects.filter(pk=legacy.pk).update(kind=Piece.Kind.COIN)
        migration = import_module("shop.migrations.0009_weighted_coin_codes")
        with connection.schema_editor(atomic=False) as editor:
            migration.apply_weighted_codes(apps, editor)
        saved = Piece.objects.get(pk=legacy.pk)
        self.assertEqual(saved.code, "40sekkeParsian001")
        self.assertTrue(services.resolve_code(legacy.code).is_alias)
        self.assertEqual(services.resolve_code(legacy.code).piece_id, saved.pk)
        self.client.post(reverse("piece-create"), self.coin_data(coin_weight="۴۰", quantity=2))
        self.client.post(reverse("piece-create"), self.coin_data(coin_weight="۱٫۵", coin_unit="gram", quantity=1))
        self.assertEqual(list(Piece.objects.order_by("pk").values_list("code", flat=True)), [
            "40sekkeParsian001", "40sekkeParsian002", "40sekkeParsian003", "1500sekkeParsian001",
        ])

    def test_coin_sot_filters_and_sale_picker_share_available_inventory(self):
        coin = self.piece(kind=Piece.Kind.COIN, fee_method=Piece.Fee.FIXED, net_weight=Decimal(".040"))
        sold = self.piece(kind=Piece.Kind.COIN, fee_method=Piece.Fee.FIXED, net_weight=Decimal(".040"))
        Piece.objects.filter(pk=sold.pk).update(available=False)
        other = self.piece(kind=Piece.Kind.COIN, fee_method=Piece.Fee.FIXED, net_weight=Decimal(".400"))
        gold = self.piece(net_weight=Decimal(".040"))
        services.add_alias("tiny-parsian", piece=coin)
        params = {"kind": "coin", "view": "rows", "min_sot": "۴۰", "max_sot": "۵۰"}
        inventory = self.client.get(reverse("inventory"), params)
        self.assertEqual(set(inventory.context["page"]), {coin, sold})
        self.assertContains(inventory, "piece-gallery piece-rows")
        self.assertEqual(list(self.client.get(reverse("inventory"), {"kind": "gold", "view": "rows"}).context["page"]), [gold])
        picker_url = reverse("accounting:piece-picker")
        grouped_params = {"kind": "coin", "status": "available"}
        grouped_inventory = self.client.get(reverse("inventory"), grouped_params)
        grouped_picker = self.client.get(picker_url, grouped_params | {"status": "sold"})
        self.assertTrue(grouped_picker.context["grouped_coins"])
        self.assertEqual(list(grouped_picker.context["page"]), list(grouped_inventory.context["page"]))
        self.assertContains(grouped_picker, 'class="coin-variant"')
        self.assertNotContains(grouped_picker, "data-picker-piece")
        variant = list(grouped_picker.context["page"])[0]["variants"][0]
        self.assertEqual(list(self.client.get(picker_url + "?" + variant["query"]).context["page"]), [coin])
        picker = self.client.get(picker_url, {**params, "status": "sold", "q": "tiny-parsian"})
        self.assertEqual(list(picker.context["page"]), [coin])
        self.assertContains(picker, "data-picker-payload")
        self.assertContains(picker, "data-picker-piece")
        exact = self.client.get(picker_url, {"kind": "coin", "weight_sot": "۴۰۰", "location": self.left.pk})
        self.assertEqual(list(exact.context["page"]), [other])
        self.client.force_login(self.clerk)
        self.assertEqual(self.client.get(picker_url).status_code, 403)

    def test_inventory_layout_links_work_without_an_open_inventory_session(self):
        coin = self.piece(kind=Piece.Kind.COIN, fee_method=Piece.Fee.FIXED, net_weight=Decimal(".040"))
        session = self.client.session
        session.pop("inventory_open", None)
        session.save()
        rows = self.client.get(reverse("inventory"), {"view": "rows"})
        self.assertContains(rows, '?view=cards#inventory-layout')
        cards = self.client.get(reverse("inventory"), {"view": "cards"})
        self.assertEqual(cards.status_code, 200)
        self.assertNotContains(cards, "piece-gallery piece-rows")
        search = self.client.get(reverse("search"), {"kind": "coin", "q": coin.code, "match": "list"})
        self.assertContains(search, 'match=list&amp;view=rows#inventory-layout')
        self.assertEqual(list(search.context["page"]), [coin])

    def test_bulk_removal_snapshot_audits_and_restores_every_filtered_page(self):
        self.client.post(reverse("piece-create"), self.coin_data(quantity=26))
        unrelated = self.piece(kind=Piece.Kind.COIN, fee_method=Piece.Fee.FIXED)
        gold = self.piece()
        coin_ids = list(Piece.objects.filter(net_weight=Decimal(".400")).values_list("pk", flat=True))
        url = reverse("coin-remove") + "?kind=coin&weight_sot=400"
        preview = self.client.post(url, {"mode": "all"})
        self.assertEqual(preview.context["count"], 26)
        token = preview.context["token"]
        added = self.piece(kind=Piece.Kind.COIN, fee_method=Piece.Fee.FIXED, net_weight=Decimal(".400"))
        self.assertEqual(self.client.post(url, {"confirm": token}).status_code, 302)
        self.assertFalse(RemovalBatch.objects.exists())
        self.assertTrue(Piece.objects.filter(pk=added.pk).exists())
        token = self.client.post(url, {"mode": "all"}).context["token"]
        self.client.force_login(self.clerk)
        self.assertEqual(self.client.post(url, {"confirm": token}).status_code, 403)
        self.client.force_login(self.manager)
        result = self.client.post(url, {"confirm": token})
        batch = RemovalBatch.objects.get()
        details = reverse("inventory-removal", args=[batch.pk])
        self.assertRedirects(result, details)
        self.assertEqual(self.client.get(details).context["pending"], 27)
        batches = self.client.get(reverse("inventory-history"), {"show": "removals"}).context["page"]
        self.assertEqual([(row.count, row.pending) for row in batches], [(27, 27)])
        self.assertEqual(set(Piece.objects.all()), {unrelated, gold})
        self.assertEqual(InventoryEvent.objects.filter(action="delete", actor_id=self.manager.pk).count(), 27)
        self.assertRedirects(self.client.post(details), details)
        self.assertEqual(Piece.objects.filter(pk__in=[*coin_ids, added.pk], location=self.left).count(), 27)
        self.assertEqual(Movement.objects.filter(kind=Movement.Kind.RESTORE, removal_batch=batch).count(), 27)
        self.client.post(details)
        self.assertEqual(Movement.objects.filter(kind=Movement.Kind.RESTORE, removal_batch=batch).count(), 27)

    def test_legacy_birth_year_is_hidden_and_same_birthday_preserves_it(self):
        original = parse_jalali("1375/02/07")
        customer = Customer.objects.create(full_name="مشتری", mobile="09123456789", mobile_key="09123456789", birthday=original)
        lookup = self.client.get(reverse("accounting:club-lookup"), {"mobile": customer.mobile})
        self.assertEqual(lookup.json()["customer"]["birthday"], "02/07")
        services.update_customer(customer.pk, {"mobile": customer.mobile, "full_name": "مشتری",
                                                "national_id": None, "birthday": BirthdayField().clean("۰۲/۰۷")})
        customer.refresh_from_db()
        self.assertEqual(customer.birthday, original)
        self.assertEqual(jalali_birthday(BirthdayField().clean("۱۲/۳۰")), "12/30")
        with self.assertRaises(ValidationError):
            BirthdayField().clean("۰۷/۳۱")

    def test_sale_picker_page_keeps_unfinished_entry_and_prevents_duplicates(self):
        coin = self.piece(kind=Piece.Kind.COIN, fee_method=Piece.Fee.FIXED, net_weight=Decimal(".040"))
        gold = self.piece()
        draft = uuid.uuid4()
        picker_url = reverse("accounting:piece-picker-page", args=[draft])
        sale_url = reverse("accounting:entry", args=["sale"])
        back = f"{sale_url}?draft={draft}"
        payload = {
            "operation": "pick", "request_key": draft, "full_name": "مشتری موقت", "description": "شرح موقت",
            "rows-TOTAL_FORMS": 1, "rows-INITIAL_FORMS": 0, "rows-0-kind": "gold", "rows-0-code": "",
        }
        self.assertRedirects(self.client.post(sale_url, payload), picker_url)
        grouped = self.client.get(picker_url, {"kind": "coin"})
        self.assertTrue(grouped.context["grouped_coins"])
        self.assertContains(grouped, 'class="coin-variant"')
        self.assertContains(self.client.get(picker_url, {"kind": "coin", "weight_sot": "۴۰"}), coin.code)
        self.assertRedirects(self.client.post(f"{picker_url}?kind=coin", {"code": coin.code}), back)
        entry = self.client.get(back)
        self.assertEqual(entry.context["form"]["full_name"].value(), payload["full_name"])
        self.assertEqual(entry.context["form"]["description"].value(), payload["description"])
        self.assertEqual(entry.context["rows"][0]["kind"].value(), Piece.Kind.COIN)
        self.assertEqual(entry.context["rows"][0]["code"].value(), coin.code)
        self.assertContains(self.client.post(picker_url, {"code": coin.code}), "این قطعه قبلاً انتخاب شده است.")
        self.assertRedirects(self.client.post(picker_url, {"code": gold.code}), back)
        self.assertEqual([row["code"].value() for row in self.client.get(back).context["rows"]], [coin.code, gold.code])
        self.assertFalse(Document.objects.exists())

    def test_bulk_removal_can_select_more_than_one_page_across_types(self):
        _, gold = services.register_pieces(Piece(category=self.category, location=self.left), self.manager, quantity=26)
        coin = self.piece(kind=Piece.Kind.COIN, fee_method=Piece.Fee.FIXED)
        sold = self.piece()
        Piece.objects.filter(pk=sold.pk).update(available=False)
        url = reverse("bulk-remove")
        for kind in ("gold", "coin", ""):
            response = self.client.get(reverse("inventory"), {"kind": kind})
            self.assertContains(response, "انتخاب گروهی")
        selected = [*gold, coin]
        selected_ids = ",".join(str(piece.pk) for piece in selected)
        preview = self.client.post(f"{url}?kind=gold", {"mode": "selected", "selected_ids": selected_ids})
        self.assertEqual(preview.context["count"], 27)
        self.assertEqual(self.client.post(url, {
            "mode": "selected", "selected_ids": f"{selected_ids},{sold.pk}",
        }).status_code, 302)
        self.assertFalse(RemovalBatch.objects.exists())
        response = self.client.post(url, {"confirm": preview.context["token"]})
        batch = RemovalBatch.objects.get()
        batch_url = reverse("inventory-removal", args=[batch.pk])
        self.assertRedirects(response, batch_url)
        self.assertEqual(list(Piece.objects.all()), [sold])
        self.assertRedirects(self.client.post(batch_url), batch_url)
        self.assertEqual(Piece.objects.count(), 28)
