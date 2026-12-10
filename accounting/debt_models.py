"""Posted debts, payments, and allocations."""
import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q


class DebtSettlement(models.Model):
    class Mode(models.TextChoices):
        TOMAN = "toman", "تسویه تومانی"
        GOLD = "gold", "تسویه به گرم طلا"

    request_key = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    customer = models.ForeignKey("shop.Customer", on_delete=models.PROTECT, related_name="debt_settlements")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    actor_name = models.CharField(max_length=150)
    created_at = models.DateTimeField(auto_now_add=True)
    mode = models.CharField(max_length=5, choices=Mode)
    amount = models.DecimalField(max_digits=24, decimal_places=0)
    gram_rate = models.DecimalField(max_digits=12, decimal_places=0)
    applied_toman = models.DecimalField(max_digits=24, decimal_places=0)
    applied_grams = models.DecimalField(max_digits=36, decimal_places=12)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gt=0, gram_rate__gt=0, applied_toman__gte=0, applied_grams__gte=0)
                & (Q(mode="toman", applied_toman=models.F("amount")) | Q(mode="gold", applied_grams__gt=0)),
                name="counter_debt_settlement_valid",
            ),
        ]


class ManualDebt(models.Model):
    is_direct_debt = True

    request_key = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    customer = models.ForeignKey("shop.Customer", on_delete=models.PROTECT, related_name="manual_debts")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    actor_name = models.CharField(max_length=150)
    created_at = models.DateTimeField(auto_now_add=True)
    debt_amount = models.DecimalField(max_digits=24, decimal_places=0)
    gram_rate = models.DecimalField(max_digits=12, decimal_places=0)
    debt_grams = models.DecimalField(max_digits=36, decimal_places=12)
    description = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(debt_amount__gt=0, gram_rate__gt=0, debt_grams__gt=0), name="counter_manual_debt_valid",
            ),
        ]


class DebtAllocation(models.Model):
    settlement = models.ForeignKey(DebtSettlement, on_delete=models.PROTECT, related_name="allocations")
    document = models.ForeignKey("accounting.Document", null=True, on_delete=models.PROTECT, related_name="debt_allocations")
    manual_debt = models.ForeignKey(ManualDebt, null=True, on_delete=models.PROTECT, related_name="allocations")
    toman = models.DecimalField(max_digits=24, decimal_places=0)
    grams = models.DecimalField(max_digits=36, decimal_places=12)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["settlement", "document"], name="counter_debt_allocation_unique"),
            models.UniqueConstraint(fields=["settlement", "manual_debt"], name="counter_manual_debt_allocation_unique"),
            models.CheckConstraint(
                condition=Q(document__isnull=False, manual_debt__isnull=True)
                | Q(document__isnull=True, manual_debt__isnull=False),
                name="counter_debt_allocation_single_source",
            ),
            models.CheckConstraint(
                condition=Q(toman__gte=0, grams__gte=0) & (Q(toman__gt=0) | Q(grams__gt=0)),
                name="counter_debt_allocation_valid",
            ),
        ]
