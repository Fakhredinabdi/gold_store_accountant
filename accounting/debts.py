"""Balances and payments for customer receivables."""
from decimal import Decimal, ROUND_HALF_UP, localcontext

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import F, OuterRef, Subquery, Sum, Value
from django.db.models.functions import Coalesce

from shop import services as stock
from shop.models import Customer
from shop.presentation import PERSIAN

from .access import actor_name, can_manage_customer_club
from .debt_models import DebtAllocation, DebtSettlement, ManualDebt
from .documents import Document

ZERO = Decimal(0)
GRAM_UNIT = Decimal("0.000000000001")


def grams_at(amount, rate):
    with localcontext() as context:
        context.prec = 60
        return (amount / rate).quantize(GRAM_UNIT, rounding=ROUND_HALF_UP)


def _remaining(rows, allocation_field, lot_field):
    applied = DebtAllocation.objects.filter(**{allocation_field: OuterRef(lot_field)}).order_by().values(allocation_field)
    return rows.annotate(
        remaining_toman=F("debt_amount") - Coalesce(
            Subquery(applied.annotate(total=Sum("toman")).values("total")), Value(ZERO),
        ),
        remaining_grams=F("debt_grams") - Coalesce(
            Subquery(applied.annotate(total=Sum("grams")).values("total")), Value(ZERO),
        ),
    )


def sale_debts(rows=None):
    if rows is None:
        rows = Document.active().filter(debt_amount__gt=0)
    return _remaining(rows.annotate(lot_id=Coalesce("debt_origin_id", "pk")), "document_id", "lot_id")


def manual_debts(rows=None):
    return _remaining(ManualDebt.objects.all() if rows is None else rows, "manual_debt_id", "pk")


def balances(rows):
    return rows.aggregate(toman=Sum("remaining_toman", default=ZERO), grams=Sum("remaining_grams", default=ZERO))


def customer_balances(customer=None):
    sales, manual = sale_debts(), manual_debts()
    if customer is not None:
        sales, manual = sales.filter(customer=customer), manual.filter(customer=customer)
    sale_balance, manual_balance = balances(sales), balances(manual)
    with localcontext() as context:
        context.prec = 60
        return {unit: sale_balance[unit] + manual_balance[unit] for unit in sale_balance}


def totals_by_customer(rows):
    sales, manual = (
        source.filter(customer_id=OuterRef("pk")).order_by().values("customer_id")
        for source in (sale_debts(), manual_debts())
    )

    def total(source, unit):
        return Coalesce(Subquery(source.annotate(total=Sum(f"remaining_{unit}")).values("total")), Value(ZERO))

    return rows.annotate(**{
        f"debt_{unit}": total(sales, unit) + total(manual, unit) for unit in ("toman", "grams")
    })


@transaction.atomic
def record_manual_debt(customer, actor, data):
    if not can_manage_customer_club(actor):
        raise PermissionDenied
    stock.lock_inventory()

    amount, rate = data["amount"], data["gram_rate"]
    description = data.get("description", "").strip()
    if existing := ManualDebt.objects.filter(request_key=data["request_key"]).first():
        if (existing.actor_id, existing.customer_id, existing.debt_amount, existing.gram_rate, existing.description) != (
            actor.pk, customer.pk, amount, rate, description,
        ):
            raise ValidationError("این درخواست بدهی قبلاً با اطلاعات دیگری ثبت شده است.")
        return existing
    if not Customer.objects.filter(pk=customer.pk, deleted_at__isnull=True, archived_at__isnull=True).exists():
        raise ValidationError("برای ثبت بدهی، ابتدا مشتری را از بایگانی بازیابی کنید.")
    if not ZERO < amount < 10 ** 24 or not ZERO < rate < 10 ** 12:
        raise ValidationError("مبلغ بدهی و نرخ هر گرم طلا را بررسی کنید.")
    return ManualDebt.objects.create(
        request_key=data["request_key"], customer=customer, actor=actor, actor_name=actor_name(actor),
        debt_amount=amount, gram_rate=rate, debt_grams=grams_at(amount, rate), description=description,
    )


def _settlement_lots(customer):
    sales = sale_debts().filter(customer=customer, remaining_toman__gt=0).annotate(
        issued_at=Coalesce("debt_origin__created_at", "created_at"),
    )
    manual = manual_debts().filter(customer=customer, remaining_toman__gt=0).annotate(issued_at=F("created_at"))
    return sorted([*sales, *manual], key=lambda lot: (lot.issued_at, lot.pk))


def _split(lots, amount, gold):
    left = amount
    for lot in lots:
        balance = lot.remaining_grams if gold else lot.remaining_toman
        applied = min(balance, left)
        if applied == balance:
            toman, grams = lot.remaining_toman, lot.remaining_grams
        elif gold:
            grams = applied
            remaining = lot.remaining_grams - grams
            # Revalue the remaining fraction against the lot's original rate to avoid cumulative whole-toman rounding.
            remainder_toman = (lot.debt_amount * remaining / lot.debt_grams).quantize(Decimal(1), rounding=ROUND_HALF_UP)
            toman = lot.remaining_toman - max(Decimal(1), min(lot.remaining_toman, remainder_toman))
        else:
            toman = applied
            grams = min(lot.remaining_grams - GRAM_UNIT, grams_at(lot.remaining_grams * toman, lot.remaining_toman))
        source = {"manual_debt_id": lot.pk} if isinstance(lot, ManualDebt) else {"document_id": lot.lot_id}
        yield DebtAllocation(toman=toman, grams=grams, **source)
        left -= applied
        if not left:
            break


def can_settle(actor):
    from .counter_services import can_post

    return can_manage_customer_club(actor) or can_post(actor, Document.Direction.SALE)


@transaction.atomic
def settle(customer, actor, data):
    from .counter_services import whole

    if not can_settle(actor):
        raise PermissionDenied
    stock.lock_inventory()
    request_key, mode, amount, rate = (data[key] for key in ("request_key", "mode", "amount", "gram_rate"))
    if existing := DebtSettlement.objects.filter(request_key=request_key).first():
        if (existing.actor_id, existing.customer_id, existing.mode, existing.amount, existing.gram_rate) != (
            actor.pk, customer.pk, mode, amount, rate,
        ):
            raise ValidationError("این درخواست تسویه قبلاً با اطلاعات دیگری ثبت شده است.")
        return existing
    if mode not in DebtSettlement.Mode.values or amount <= ZERO or rate <= ZERO:
        raise ValidationError("روش، مبلغ و نرخ تسویه را بررسی کنید.")
    if not Customer.objects.filter(pk=customer.pk, deleted_at__isnull=True).exists():
        raise ValidationError("پروندهٔ این مشتری حذف شده است.")
    lots = _settlement_lots(customer)
    if not lots:
        raise ValidationError("این مشتری بدهی باز ندارد.")

    with localcontext() as context:
        context.prec = 60
        gold = mode == DebtSettlement.Mode.GOLD
        balance = sum((lot.remaining_grams if gold else lot.remaining_toman for lot in lots), ZERO)
        cash_limit = max(Decimal(1), whole(balance * rate)) if gold else balance
        if amount > cash_limit:
            limit = f"{cash_limit:,.0f}".translate(PERSIAN).replace(",", "٬")
            raise ValidationError(f"مبلغ دریافتی از مانده بیشتر است. حداکثر مبلغ تسویه {limit} تومان است.")
        credit = (balance if amount == cash_limit else grams_at(amount, rate)) if gold else amount
        if credit <= ZERO or credit > balance:
            raise ValidationError("مبلغ تسویه از ماندهٔ بدهی بیشتر است.")
        allocations = list(_split(lots, credit, gold))
        applied_toman = sum((line.toman for line in allocations), ZERO)
        applied_grams = sum((line.grams for line in allocations), ZERO)
        if applied_toman >= 10 ** 24 or applied_grams >= 10 ** 24:
            raise ValidationError("مبلغ تسویه از محدودهٔ قابل ثبت بیشتر است. تسویه را در چند بخش ثبت کنید.")
        payment = DebtSettlement.objects.create(
            request_key=request_key, customer=customer, actor=actor, actor_name=actor_name(actor),
            mode=mode, amount=amount, gram_rate=rate, applied_toman=applied_toman, applied_grams=applied_grams,
        )
        for allocation in allocations:
            allocation.settlement = payment
        DebtAllocation.objects.bulk_create(allocations)
        return payment
