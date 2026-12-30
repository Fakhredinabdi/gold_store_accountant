import uuid

from django.conf import settings
from django.db import models
from django.core.serializers.json import DjangoJSONEncoder
from django.db.models.functions import Now

from shop.models import photo_path


class Event(models.Model):
    event_at = models.DateTimeField(db_index=True)
    recorded_at = models.DateTimeField(db_default=Now())
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    actor_name = models.CharField(max_length=150)

    class Meta:
        abstract = True


class Owner(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(pk=1), name="accounting_one_owner")]
        permissions = [
            ("read_ledger", "مشاهدهٔ دفتر حسابداری"),
            ("post_trade", "ثبت معامله و تسویه"),
            ("read_customers", "مشاهدهٔ مشتریان و رسیدها"),
            ("use_checkout", "ثبت فروش از موجودی"),
            ("read_evidence", "مشاهدهٔ عکس‌های معامله"),
            ("export_ledger", "دریافت خروجی حسابداری"),
        ]


class Activation(Event):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(pk=1), name="accounting_one_activation")]


class Rate(Event):
    tomans = models.PositiveBigIntegerField()


class Reopening(Event):
    day = models.DateField(db_index=True)
    expires_at = models.DateTimeField()
    reason = models.CharField(max_length=300)


class Audit(models.Model):
    recorded_at = models.DateTimeField(db_default=Now(), db_index=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)
    actor_name = models.CharField(max_length=150, blank=True)
    action = models.CharField(max_length=40)
    details = models.JSONField(default=dict)


class CustomerRemoval(models.Model):
    customer_id = models.PositiveBigIntegerField(unique=True)
    public_id = models.UUIDField(unique=True)
    customer_name = models.CharField(max_length=150)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    actor_name = models.CharField(max_length=150)
    created_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=300)
    profile = models.JSONField(encoder=DjangoJSONEncoder)
    history = models.JSONField(encoder=DjangoJSONEncoder)

    class Meta:
        ordering = ["-pk"]


class Direction(models.TextChoices):
    SALE = "sale", "فروش به مشتری"
    PURCHASE = "purchase", "خرید از مشتری"


class Customer(models.Model):
    created_at = models.DateTimeField(db_default=Now())
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    full_name = models.CharField(max_length=150)
    mobile = models.CharField(max_length=20, db_index=True)

    class Meta:
        ordering = ["full_name", "pk"]

    def __str__(self):
        return self.full_name


class Trade(Event):
    code = models.CharField(max_length=30, unique=True)
    request_key = models.UUIDField(unique=True, editable=False)
    receipt = models.OneToOneField("shop.Receipt", null=True, on_delete=models.PROTECT, related_name="ledger_trade")
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="ledger_trades")
    customer_name = models.CharField(max_length=150)
    customer_phone = models.CharField(max_length=20, blank=True)
    customer_national_id = models.CharField(max_length=10, blank=True)
    direction = models.CharField(max_length=8, choices=Direction)
    weight = models.PositiveBigIntegerField()
    quote = models.DecimalField(max_digits=30, decimal_places=0)
    agreed = models.DecimalField(max_digits=30, decimal_places=0)
    rate = models.PositiveBigIntegerField()
    photo_waiver = models.CharField(max_length=300, blank=True)


class Correction(Event):
    code = models.CharField(max_length=30, unique=True)
    request_key = models.UUIDField(unique=True, editable=False)
    trade = models.ForeignKey(Trade, on_delete=models.PROTECT, related_name="corrections")
    previous = models.OneToOneField("self", null=True, on_delete=models.PROTECT, related_name="successor")
    reason = models.CharField(max_length=300)
    weight = models.PositiveBigIntegerField()
    quote = models.DecimalField(max_digits=30, decimal_places=0)
    agreed = models.DecimalField(max_digits=30, decimal_places=0)
    is_return = models.BooleanField(default=False)


class AppExecution(Event):
    trade = models.ForeignKey(Trade, on_delete=models.PROTECT, related_name="executions")
    request_key = models.UUIDField(unique=True, editable=False)
    weight = models.PositiveBigIntegerField()
    tomans = models.DecimalField(max_digits=30, decimal_places=0)


class Gold(Event):
    class Account(models.TextChoices):
        PHYSICAL = "physical", "طلای فیزیکی"
        APP = "app", "آب‌شده"

    account = models.CharField(max_length=8, choices=Account)
    sots = models.BigIntegerField()
    trade = models.ForeignKey(Trade, null=True, on_delete=models.PROTECT, related_name="gold_entries")
    correction = models.ForeignKey(Correction, null=True, on_delete=models.PROTECT, related_name="gold_entries")
    execution = models.OneToOneField(AppExecution, null=True, on_delete=models.PROTECT)
    reverses = models.OneToOneField("self", null=True, on_delete=models.PROTECT, related_name="reversal")


class CustomerEntry(Event):
    class Kind(models.TextChoices):
        OPENING = "opening", "ماندهٔ افتتاحیه"
        AGREEMENT = "agreement", "مبلغ توافق"
        REVERSAL = "reversal", "برگشت توافق"
        CASH = "cash", "تسویه"

    class Method(models.TextChoices):
        CASH = "cash", "نقد"
        CARD = "card", "کارت"
        TRANSFER = "transfer", "انتقال بانکی"
        OTHER = "other", "سایر"

    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="ledger_entries")
    trade = models.ForeignKey(Trade, null=True, on_delete=models.PROTECT, related_name="customer_entries")
    correction = models.ForeignKey(Correction, null=True, on_delete=models.PROTECT)
    reverses = models.OneToOneField("self", null=True, on_delete=models.PROTECT, related_name="reversal")
    kind = models.CharField(max_length=9, choices=Kind)
    tomans = models.DecimalField(max_digits=30, decimal_places=0)
    method = models.CharField(max_length=8, choices=Method, blank=True)
    request_key = models.UUIDField(null=True, unique=True, editable=False)


class Result(Event):
    class Kind(models.TextChoices):
        MATCHED = "matched", "تکمیل آب‌شده"
        MIXED = "mixed", "تکمیل با اختلاف نقدی"

    trade = models.ForeignKey(Trade, on_delete=models.PROTECT, related_name="results")
    kind = models.CharField(max_length=7, choices=Kind)
    sots = models.BigIntegerField()
    residual = models.DecimalField(max_digits=30, decimal_places=0, default=0)
    reason = models.CharField(max_length=300, blank=True)
    reverses = models.OneToOneField("self", null=True, on_delete=models.PROTECT, related_name="reversal")


class Upload(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    photo = models.FileField(upload_to=photo_path)
    sha256 = models.CharField(max_length=64)
    format = models.CharField(max_length=10)
    recorded_at = models.DateTimeField(db_default=Now())


class Evidence(models.Model):
    trade = models.ForeignKey(Trade, on_delete=models.PROTECT, related_name="evidence")
    upload = models.OneToOneField(Upload, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(db_default=Now())


class CodeCounter(models.Model):
    year = models.PositiveSmallIntegerField(primary_key=True)
    next_number = models.PositiveBigIntegerField(default=1)


# Register the counter models alongside the historical ledger.
from .documents import Document, DocumentLine, DocumentReversal, DocumentRevision, PanelEvent  # noqa: E402,F401
from .vault_models import VaultAccount, VaultAllocation, VaultEvent, VaultRule  # noqa: E402,F401
from .debt_models import DebtAllocation, DebtSettlement, ManualDebt  # noqa: E402,F401


class TransactionAttachment(models.Model):
    """Private originals, kept with the financial record in database backups."""
    document = models.ForeignKey(Document, null=True, on_delete=models.PROTECT)
    event = models.ForeignKey(VaultEvent, null=True, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    extension = models.CharField(max_length=5)
    content = models.BinaryField()

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(document__isnull=False, event__isnull=True)
                | models.Q(document__isnull=True, event__isnull=False),
                name="attachment_one_transaction",
            ),
        ]
