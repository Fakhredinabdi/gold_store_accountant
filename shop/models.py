import uuid
from pathlib import Path

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


def percent_fee_weight(weight, percent):
    return weight * (1 + percent / 100)


def photo_path(instance, filename):
    return f"originals/{uuid.uuid4().hex}{Path(filename).suffix.lower()}"


class InventoryState(models.Model):
    """Serialize inventory changes and the snapshots that observe them."""


class Category(models.Model):
    allows_parts = models.BooleanField(default=False, db_default=False)
    name = models.CharField(max_length=100, unique=True)
    prefix = models.CharField(max_length=16)
    prefix_key = models.CharField(max_length=16, unique=True)
    next_number = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class ActiveInventoryManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(deleted_at__isnull=True)


class Location(models.Model):
    class Kind(models.TextChoices):
        MANNEQUIN = "mannequin", "مانکن"
        SAFE = "safe", "گاوصندوق"

    class Side(models.TextChoices):
        LEFT = "left", "چپ"
        RIGHT = "right", "راست"

    code = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=100)
    kind = models.CharField(max_length=12, choices=Kind)
    color = models.CharField(max_length=60, blank=True)
    size = models.CharField(max_length=60, blank=True)
    side = models.CharField(max_length=5, choices=Side, blank=True)
    photo = models.FileField(upload_to=photo_path, blank=True)
    deleted_at = models.DateTimeField(null=True, editable=False)

    objects = ActiveInventoryManager()
    all_objects = models.Manager()

    class Meta:
        ordering = ["name", "code"]

    def __str__(self):
        return self.name


class DisplayGroup(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)


class IntakeBatch(models.Model):
    photo = models.FileField(upload_to=photo_path, blank=True, db_default="")
    is_set = models.BooleanField(default=False, db_default=False)
    request_key = models.UUIDField(unique=True, editable=False)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)


class SetRevision(models.Model):
    """The original intake stays immutable, including its first cover photo."""
    batch = models.ForeignKey(IntakeBatch, on_delete=models.PROTECT, related_name="revisions")
    name = models.CharField(max_length=100)
    category = models.ForeignKey(Category, on_delete=models.PROTECT)
    photo = models.FileField(upload_to=photo_path, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)


class RemovalBatch(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-pk"]


class Piece(models.Model):
    # The stock category belongs to the collection. This is the component's own type.
    component_category = models.ForeignKey(Category, null=True, blank=True, on_delete=models.PROTECT,
                                           related_name="components")
    part_request_key = models.UUIDField(null=True, unique=True, editable=False)
    set_revision = models.ForeignKey(SetRevision, null=True, on_delete=models.PROTECT, editable=False)
    set_code = models.CharField(max_length=40, null=True, db_index=True, editable=False)
    class Kind(models.TextChoices):
        GOLD = "gold", "طلا"
        COIN = "coin", "سکه"

    class Fee(models.TextChoices):
        PERCENT = "percent", "درصد ارزش طلا"
        PER_GRAM = "per_gram", "تومان برای هر گرم"
        FIXED = "fixed", "تومان برای قطعه"

    code = models.CharField(max_length=40, unique=True)
    category = models.ForeignKey(Category, on_delete=models.PROTECT)
    name = models.CharField(max_length=100, blank=True)
    photo = models.FileField(upload_to=photo_path, blank=True)
    kind = models.CharField(max_length=4, choices=Kind, default=Kind.GOLD)
    used = models.BooleanField(default=False)
    net_weight = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    non_gold_weight = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    fee_method = models.CharField(max_length=10, choices=Fee, blank=True)
    fee_amount = models.DecimalField(max_digits=20, decimal_places=3, null=True, blank=True)
    location = models.ForeignKey(Location, null=True, blank=True, on_delete=models.PROTECT)
    group = models.ForeignKey(DisplayGroup, null=True, blank=True, on_delete=models.PROTECT)
    intake_batch = models.ForeignKey(IntakeBatch, null=True, on_delete=models.PROTECT, related_name="pieces")
    available = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    modified_at = models.DateTimeField(auto_now=True, null=True)
    deleted_at = models.DateTimeField(null=True, editable=False)

    objects = ActiveInventoryManager()
    all_objects = models.Manager()

    class Meta:
        ordering = ["code"]

    def save(self, *args, update_fields=None, **kwargs):
        if update_fields:
            update_fields = {*update_fields, "modified_at"}
        super().save(*args, update_fields=update_fields, **kwargs)

    @property
    def collection_name(self):
        if self.set_revision_id:
            return self.set_revision.name
        title, separator, _ = self.name.partition(" · ")
        return title if separator and title else self.category.name

    @property
    def component_name(self):
        return self.name.partition(" · ")[2] or self.name or self.category.name

    @property
    def set_photo(self):
        if self.set_revision_id:
            return self.set_revision.photo
        if self.intake_batch_id and self.intake_batch.is_set:
            return self.intake_batch.photo
        return None

    @property
    def weight_with_fee(self):
        if self.kind == self.Kind.GOLD and self.fee_method == self.Fee.PERCENT:
            if self.net_weight is not None and self.fee_amount is not None:
                return percent_fee_weight(self.net_weight, self.fee_amount)
        return None

    @property
    def missing(self):
        return [
            label for missing, label in (
                (self.net_weight is None, "وزن خالص"),
                (not self.fee_method or self.fee_amount is None
                 or (self.kind == self.Kind.COIN and self.fee_method != self.Fee.FIXED), "اجرت"),
                (self.available and self.location_id is None, "محل"),
            ) if missing
        ]

    def __str__(self):
        return self.code


class Code(models.Model):
    key = models.CharField(max_length=40, primary_key=True)
    label = models.CharField(max_length=40)
    piece = models.ForeignKey(Piece, null=True, blank=True, on_delete=models.PROTECT, related_name="code_set")
    location = models.ForeignKey(Location, null=True, blank=True, on_delete=models.PROTECT, related_name="code_set")
    is_alias = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(piece__isnull=False, location__isnull=True)
                    | Q(piece__isnull=True, location__isnull=False)
                ),
                name="code_has_one_target",
            ),
        ]


class Customer(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    full_name = models.CharField(max_length=150)
    national_id = models.CharField(max_length=10, unique=True, null=True, blank=True)
    mobile = models.CharField(max_length=20, blank=True)
    mobile_key = models.CharField(max_length=11, unique=True, null=True, editable=False)
    birthday = models.DateField(null=True, blank=True)

    archived_at = models.DateTimeField(null=True, editable=False)
    deleted_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        ordering = ["full_name", "id"]
        indexes = [models.Index(fields=["mobile"], name="shop_customer_phone_idx")]

    def __str__(self):
        return self.full_name


class Receipt(models.Model):
    request_key = models.UUIDField(unique=True, editable=False)
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="receipts", null=True)
    buyer_name = models.CharField(max_length=150)
    buyer_national_id = models.CharField(max_length=10)
    seller = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    seller_name = models.CharField(max_length=150)
    purchased_at = models.DateTimeField()
    gram_rate = models.DecimalField(max_digits=18, decimal_places=0)
    estimate = models.DecimalField(max_digits=28, decimal_places=0)
    final_amount = models.DecimalField(max_digits=28, decimal_places=0)
    difference = models.DecimalField(max_digits=29, decimal_places=0)
    @property
    def reversed_at(self):
        return self.return_event.event_at if hasattr(self, "return_event") else None

    @property
    def reversal_reason(self):
        return self.return_event.reason if hasattr(self, "return_event") else ""

    @property
    def restock_location(self):
        return self.return_event.location if hasattr(self, "return_event") else None

    @property
    def reversed_by(self):
        return self.return_event.actor if hasattr(self, "return_event") else None

    class Meta:
        ordering = ["-purchased_at", "-pk"]


class ReceiptReturn(models.Model):
    receipt = models.OneToOneField(Receipt, on_delete=models.PROTECT, related_name="return_event")
    event_at = models.DateTimeField()
    recorded_at = models.DateTimeField(db_default=models.functions.Now())
    reason = models.CharField(max_length=300)
    location = models.ForeignKey(Location, null=True, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)


class SaleLine(models.Model):
    receipt = models.ForeignKey(Receipt, on_delete=models.PROTECT, related_name="lines")
    piece = models.ForeignKey(Piece, on_delete=models.PROTECT, related_name="sale_lines")
    code = models.CharField(max_length=40)
    piece_name = models.CharField(max_length=100)
    net_weight = models.DecimalField(max_digits=10, decimal_places=3)
    fee_method = models.CharField(max_length=10, choices=Piece.Fee)
    fee_amount = models.DecimalField(max_digits=20, decimal_places=3)
    gram_rate = models.DecimalField(max_digits=18, decimal_places=0)
    estimate = models.DecimalField(max_digits=28, decimal_places=0)
    previous_location = models.ForeignKey(Location, null=True, blank=True, on_delete=models.PROTECT)
    previous_location_code = models.CharField(max_length=40, blank=True)
    previous_location_name = models.CharField(max_length=100, blank=True)
    seller_name = models.CharField(max_length=150)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(fields=["receipt", "piece"], name="unique_receipt_piece"),
        ]


class Stocktake(models.Model):
    location = models.ForeignKey(Location, on_delete=models.PROTECT)
    started_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    started_at = models.DateTimeField(auto_now_add=True)
    movement_watermark = models.PositiveBigIntegerField(default=0)
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
        related_name="closed_stocktakes",
    )

    class Meta:
        ordering = ["-started_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["location"], condition=Q(closed_at__isnull=True),
                name="one_open_count_per_location",
            ),
        ]


class Observation(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "در انتظار شمارش"
        CONFIRMED = "confirmed", "تأیید شده"
        MISSING = "missing", "کسری"
        UNEXPECTED = "unexpected", "غیرمنتظره"
        MOVED = "moved", "جابه‌جا شده در شمارش"

    stocktake = models.ForeignKey(Stocktake, on_delete=models.PROTECT, related_name="observations")
    code = models.CharField(max_length=40)
    key = models.CharField(max_length=40)
    piece = models.ForeignKey(Piece, null=True, blank=True, on_delete=models.PROTECT)
    expected = models.BooleanField(default=False)
    observed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status, default=Status.PENDING)

    class Meta:
        ordering = ["code"]
        constraints = [
            models.UniqueConstraint(fields=["stocktake", "key"], name="one_observation_per_code"),
        ]


class Movement(models.Model):
    class Kind(models.TextChoices):
        INTAKE = "intake", "ورود"
        MOVE = "move", "انتقال"
        SALE = "sale", "فروش"
        REVERSAL = "reversal", "برگشت فروش"
        CORRECTION = "correction", "اصلاح موجودی"
        REMOVAL = "removal", "حذف از موجودی"
        RESTORE = "restore", "بازیابی در موجودی"

    kind = models.CharField(max_length=10, choices=Kind)
    piece = models.ForeignKey(Piece, on_delete=models.PROTECT, related_name="movements")
    from_location = models.ForeignKey(
        Location, null=True, blank=True, on_delete=models.PROTECT, related_name="+",
    )
    to_location = models.ForeignKey(
        Location, null=True, blank=True, on_delete=models.PROTECT, related_name="+",
    )
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    receipt = models.ForeignKey(Receipt, null=True, blank=True, on_delete=models.PROTECT)
    stocktake = models.ForeignKey(Stocktake, null=True, blank=True, on_delete=models.PROTECT)
    removal_batch = models.ForeignKey(RemovalBatch, null=True, blank=True, on_delete=models.PROTECT)
    reason = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        indexes = [models.Index(fields=["piece", "id"])]


class IntakePreference(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    category = models.ForeignKey(Category, on_delete=models.CASCADE)


class InventoryEvent(models.Model):
    created_at = models.DateTimeField()
    actor_id = models.BigIntegerField(null=True)
    actor_name = models.CharField(max_length=150)
    action = models.CharField(max_length=24)
    target = models.CharField(max_length=24)
    target_id = models.BigIntegerField()
    code = models.CharField(max_length=40)
    changes = models.JSONField()

    class Meta:
        managed = False
        db_table = '"logs"."inventory_event"'
        ordering = ["-pk"]
