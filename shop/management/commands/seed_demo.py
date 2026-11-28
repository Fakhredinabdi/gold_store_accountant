from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files import File
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from shop.models import Category, Code, Location, Piece
from shop.services import add_alias, create_category, intake, lock_inventory, make_group, reserve


class Command(BaseCommand):
    help = "Seed the isolated demo with sample locations, stock and a demo manager."

    @transaction.atomic
    def handle(self, *args, **options):
        if not settings.DEMO_MODE or connection.settings_dict["NAME"] != settings.DEMO_DB_NAME:
            raise CommandError("Seeding requires GANJINEH_DEMO=1 and a ganjineh_demo database.")
        lock_inventory()
        if Code.objects.filter(pk="sabzjack01l").exists():
            self.stdout.write("Demo already seeded.")
            return
        if Category.objects.exists() or Location.objects.exists() or get_user_model().objects.exists():
            raise CommandError("Use a fresh demo database.")

        manager = get_user_model().objects.create_superuser(
            "manager", password="DemoGanjineh2026!", first_name="مدیر", last_name="فروشگاه",
        )
        left = self.location(
            "Sabzjack01L", "مانکن سبز چپ", Location.Kind.MANNEQUIN, "left.png",
            color="سبز", size="متوسط", side=Location.Side.LEFT,
        )
        right = self.location(
            "Sabzjack01R", "مانکن سبز راست", Location.Kind.MANNEQUIN, "right.png",
            color="سبز", size="کوچک", side=Location.Side.RIGHT,
        )
        safe = self.location("Safe01", "گاوصندوق اصلی", Location.Kind.SAFE, "safe.png", color="ذغالی")
        add_alias("SabzjackL01", location=left)
        add_alias("SabzjackR01", location=right)

        sets = create_category("نیم‌ست", "NimS")
        chains = create_category("زنجیر", "zj")
        rings = create_category("انگشتر", "Ang")
        bracelets = create_category("دستبند", "Dst")
        self.piece(sets, 12, "نیم‌ست آفتاب", "half-set.jpg", left, manager, "2.400", "percent", "7.5")
        self.piece(chains, 3, "زنجیر ظریف", "chain.jpg", left, manager, "1.125", "per_gram", "175000")
        self.piece(rings, 1, "انگشتر حلقه‌ای", "ring.jpg", right, manager, "1.850", "fixed", "450000")
        self.piece(bracelets, 1, "دستبند طلایی", "bracelet.jpg", safe, manager, "3.200", "percent", "5")
        self.piece(sets, 13, "نیم‌ست در انتظار تکمیل", "", right, manager)
        make_group(left, ["NimS0012", "zj0003"])
        self.stdout.write(self.style.SUCCESS("Demo inventory is ready."))

    def attach(self, target, filename):
        path = settings.BASE_DIR / "demo" / "photos" / filename
        if filename and path.is_file():
            with path.open("rb") as original:
                target.photo.save(filename, File(original), save=False)

    def location(self, code, name, kind, filename, **details):
        place = Location(code=code, name=name, kind=kind, **details)
        self.attach(place, filename)
        place.save()
        reserve(code, location=place)
        return place

    def piece(self, category, number, name, filename, location, actor, weight=None, method="", fee=None):
        Category.objects.filter(pk=category.pk).update(next_number=number)
        piece = Piece(
            name=name, category=category, location=location,
            net_weight=Decimal(weight) if weight else None, fee_method=method,
            fee_amount=Decimal(fee) if fee else None,
        )
        self.attach(piece, filename)
        return intake(piece, actor)
