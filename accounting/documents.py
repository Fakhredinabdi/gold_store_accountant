"""Posted counter documents and their append-only events."""
import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from shop.models import Piece


class PanelStatus(models.TextChoices):
    DONE = "done", "انجام شد"
    PENDING = "pending", "در انتظار پنل"
    SKIPPED = "skipped", "وارد پنل نمی‌شود"
    MATCH = "match", "نیاز به تطبیق پنل"


class Document(models.Model):
    class Direction(models.TextChoices):
        SALE = "sale", "فروش به مشتری"
        BUY = "buy", "خرید از مشتری"

    request_key = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    direction = models.CharField(max_length=4, choices=Direction)
    customer = models.ForeignKey("shop.Customer", on_delete=models.PROTECT, related_name="documents", null=True)
    customer_name = models.CharField(max_length=150)
    customer_mobile = models.CharField(max_length=11)
    customer_national_id = models.CharField(max_length=10, blank=True)
    customer_birthday = models.DateField(null=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    actor_name = models.CharField(max_length=150)
    traded_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    description = models.CharField(max_length=500, blank=True)
    gram_rate = models.DecimalField(max_digits=12, decimal_places=0)
    adjustment = models.DecimalField(max_digits=24, decimal_places=0)
    subtotal = models.DecimalField(max_digits=48, decimal_places=8)
    amount = models.DecimalField(max_digits=24, decimal_places=0)
    debt_amount = models.DecimalField(max_digits=24, decimal_places=0, default=0, db_default=0)
    debt_grams = models.DecimalField(max_digits=36, decimal_places=12, default=0, db_default=0)
    debt_origin = models.ForeignKey("self", on_delete=models.PROTECT, null=True, editable=False, related_name="+")
    initial_profit = models.DecimalField(max_digits=48, decimal_places=8)
    initial_panel = models.CharField(max_length=7, choices=PanelStatus)
    receipt = models.OneToOneField("shop.Receipt", null=True, on_delete=models.PROTECT, related_name="counter_document")

    class Meta:
        ordering = ["-traded_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(gram_rate__gt=0, amount__gte=0, adjustment__gte=0),
                name="counter_document_valid_amounts",
            ),
            models.CheckConstraint(
                condition=Q(debt_amount=0, debt_grams=0, debt_origin__isnull=True)
                | Q(direction="sale", debt_amount__gt=0, debt_amount__lte=models.F("amount"), debt_grams__gt=0),
                name="counter_document_valid_debt",
            ),
        ]

    @property
    def code(self):
        origin = self.revision.root_id if hasattr(self, "revision") else self.pk
        return f"K-{origin:06d}"

    @property
    def received_amount(self):
        return self.amount - self.debt_amount

    @property
    def debt_lot_id(self):
        return self.debt_origin_id or self.pk

    @classmethod
    def active(cls):
        return cls.objects.filter(reversal__isnull=True, supersession__isnull=True)


class DocumentRevision(models.Model):
    document = models.OneToOneField(Document, on_delete=models.PROTECT, related_name="revision")
    previous = models.OneToOneField(Document, on_delete=models.PROTECT, related_name="supersession")
    root = models.ForeignKey(Document, on_delete=models.PROTECT, related_name="versions")
    reason = models.CharField(max_length=300)


class DocumentLine(models.Model):
    document = models.ForeignKey(Document, on_delete=models.PROTECT, related_name="lines")
    piece = models.ForeignKey("shop.Piece", null=True, on_delete=models.PROTECT, related_name="document_lines")
    code = models.CharField(max_length=40, blank=True)
    piece_name = models.CharField(max_length=100)
    kind = models.CharField(max_length=4, choices=Piece.Kind)
    used = models.BooleanField()
    category_name = models.CharField(max_length=100, blank=True)
    location_name = models.CharField(max_length=100, blank=True)
    location_code = models.CharField(max_length=40, blank=True)
    net_weight = models.DecimalField(max_digits=10, decimal_places=3)
    entered_weight = models.DecimalField(max_digits=10, decimal_places=3)
    basis_weight = models.DecimalField(max_digits=32, decimal_places=8)
    fee_method = models.CharField(max_length=10, choices=Piece.Fee, blank=True)
    fee_amount = models.DecimalField(max_digits=20, decimal_places=3)
    fixed_cost = models.DecimalField(max_digits=36, decimal_places=8)
    coin_adjustment = models.DecimalField(max_digits=24, decimal_places=0)
    amount = models.DecimalField(max_digits=48, decimal_places=8)
    initial_profit = models.DecimalField(max_digits=48, decimal_places=8)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(fields=["document", "piece"], name="counter_one_line_per_piece"),
        ]

    def purchase_weight_at(self, rate):
        if self.document.direction == Document.Direction.BUY:
            return self.entered_weight
        if self.kind == Piece.Kind.COIN:
            return self.net_weight
        return self.basis_weight + self.fixed_cost / rate

    @property
    def purchase_weight(self):
        return self.purchase_weight_at(self.document.gram_rate)


class PanelEvent(models.Model):
    document = models.ForeignKey(Document, on_delete=models.PROTECT, related_name="panel_events")
    initial = models.BooleanField(default=False)
    status = models.CharField(max_length=7, choices=PanelStatus)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    rate = models.DecimalField(max_digits=12, decimal_places=0, null=True)
    profit = models.DecimalField(max_digits=48, decimal_places=8)
    execution = models.ForeignKey("self", null=True, on_delete=models.PROTECT, related_name="references")
    reference = models.CharField(max_length=150, blank=True)
    note = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.UniqueConstraint(fields=["document"], condition=Q(initial=True), name="counter_one_initial_panel"),
            models.CheckConstraint(
                condition=Q(status=PanelStatus.DONE, rate__gt=0, rate__isnull=False)
                | Q(status__in=[PanelStatus.PENDING, PanelStatus.SKIPPED, PanelStatus.MATCH], rate__isnull=True),
                name="counter_panel_status_matches_rate",
            ),
        ]

    @property
    def weight(self):
        return self.document.received_amount / self.rate if self.rate else None


class DocumentReversal(models.Model):
    document = models.OneToOneField(Document, on_delete=models.PROTECT, related_name="reversal")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=300)
    restock_location = models.ForeignKey("shop.Location", null=True, on_delete=models.PROTECT)
    panel_for_reconciliation = models.ForeignKey(PanelEvent, null=True, on_delete=models.PROTECT)

    @property
    def amount(self):
        return -self.document.amount


class Expense(models.Model):
    request_key = models.UUIDField(unique=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    title = models.CharField(max_length=120)
    amount = models.DecimalField(max_digits=24, decimal_places=0)
    description = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)


class IntakePhoto(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    content = models.BinaryField()
    name = models.CharField(max_length=255)


class LogExclusion(models.Model):
    document = models.OneToOneField(Document, on_delete=models.PROTECT, related_name="log_exclusion")
    reason = models.CharField(max_length=150)
    created_at = models.DateTimeField(auto_now_add=True)
