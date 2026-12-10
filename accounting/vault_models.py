"""Append-only customer gold vault records."""
import secrets
import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q


class VaultAccount(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    customer = models.OneToOneField("shop.Customer", on_delete=models.PROTECT, related_name="vault_account")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)


class VaultRule(models.Model):
    class Unit(models.TextChoices):
        DAYS = "days", "روز"
        MONTHS = "months", "ماه شمسی"

    duration = models.PositiveSmallIntegerField()
    unit = models.CharField(max_length=6, choices=Unit)
    penalty_rate = models.DecimalField(max_digits=18, decimal_places=0)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(penalty_rate__gte=0), name="vault_rule_penalty_positive"),
        ]


class ExternalFund(models.Model):
    name = models.CharField(max_length=100, unique=True)

    def __str__(self):
        return self.name


def new_vault_receipt_number():
    return str(10**13 + secrets.randbelow(9 * 10**13))


class VaultEvent(models.Model):
    class Kind(models.TextChoices):
        DEPOSIT = "deposit", "واریز"
        WITHDRAW = "withdraw", "برداشت"

    account = models.ForeignKey(VaultAccount, on_delete=models.PROTECT, related_name="events")
    external_fund = models.ForeignKey(ExternalFund, null=True, on_delete=models.PROTECT, related_name="events")
    direct_gold = models.BooleanField(default=False)
    receipt_number = models.CharField(max_length=14, unique=True, editable=False, default=new_vault_receipt_number)
    request_key = models.UUIDField(unique=True, editable=False)
    kind = models.CharField(max_length=8, choices=Kind)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    actor_name = models.CharField(max_length=150)
    effective_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    rule = models.ForeignKey(VaultRule, null=True, on_delete=models.PROTECT)
    maturity = models.DateField(null=True)
    grams = models.DecimalField(max_digits=17, decimal_places=4)
    balance = models.DecimalField(max_digits=17, decimal_places=4)
    rate = models.DecimalField(max_digits=12, decimal_places=0)
    gross = models.DecimalField(max_digits=24, decimal_places=0)
    net = models.DecimalField(max_digits=24, decimal_places=0)
    change = models.DecimalField(max_digits=24, decimal_places=0, default=0)
    suggested_penalty = models.DecimalField(max_digits=24, decimal_places=0, default=0)
    penalty = models.DecimalField(max_digits=24, decimal_places=0, default=0)
    penalty_reason = models.CharField(max_length=300, blank=True)
    receivable = models.DecimalField(max_digits=24, decimal_places=0, default=0)

    class Meta:
        ordering = ["-effective_at", "-pk"]
        indexes = [models.Index(fields=["account", "effective_at"], name="vault_account_effective_idx")]
        constraints = [
            models.CheckConstraint(
                condition=Q(grams__gt=0, balance__gte=0, gross__gte=0, net__gte=0,
                            change__gte=0, suggested_penalty__gte=0, penalty__gte=0, receivable__gte=0)
                & (Q(direct_gold=False, rate__gt=0) | Q(direct_gold=True, kind="deposit", rate=0, gross=0, net=0, change=0))
                & (Q(kind="deposit", rule__isnull=False, maturity__isnull=False)
                   | Q(kind="withdraw", rule__isnull=True, maturity__isnull=True)),
                name="vault_event_valid",
            ),
        ]

    @property
    def code(self):
        return f"V-{self.receipt_number}"

    @property
    def days_ago(self):
        from shop.presentation import TEHRAN
        from django.utils import timezone
        return (timezone.localdate(timezone=TEHRAN) - timezone.localdate(self.effective_at, TEHRAN)).days


class VaultAllocation(models.Model):
    withdrawal = models.ForeignKey(VaultEvent, on_delete=models.PROTECT, related_name="allocations")
    deposit = models.ForeignKey(VaultEvent, on_delete=models.PROTECT, related_name="consumptions")
    grams = models.DecimalField(max_digits=17, decimal_places=4)
    early = models.BooleanField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["withdrawal", "deposit"], name="vault_one_allocation_per_lot"),
            models.CheckConstraint(condition=Q(grams__gt=0), name="vault_allocation_positive"),
        ]
