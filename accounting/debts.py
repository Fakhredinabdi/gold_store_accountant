"""Balances and payments for customer receivables."""
from decimal import Decimal, ROUND_HALF_UP, localcontext

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import F, OuterRef, Subquery, Sum, Value
from django.db.models.functions import Coalesce

from shop import services as stock
from shop.presentation import PERSIAN

from .access import actor_name
from .debt_models import DebtAllocation, DebtSettlement
from .documents import Document

ZERO = Decimal(0)
GRAM_UNIT = Decimal("0.000000000001")


def grams_at(amount, rate):
    with localcontext() as context:
        context.prec = 60
        return (amount / rate).quantize(GRAM_UNIT, rounding=ROUND_HALF_UP)


def sale_debts(rows=None):
    """Attach the remaining amounts using allocations against each original sale lot."""
    if rows is None:
        rows = Document.active().filter(debt_amount__gt=0)
    applied = DebtAllocation.objects.filter(document_id=OuterRef("lot_id")).order_by().values("document_id")
    return rows.annotate(lot_id=Coalesce("debt_origin_id", "pk")).annotate(
        remaining_toman=F("debt_amount") - Coalesce(
            Subquery(applied.annotate(total=Sum("toman")).values("total")), Value(ZERO),
        ),
        remaining_grams=F("debt_grams") - Coalesce(
            Subquery(applied.annotate(total=Sum("grams")).values("total")), Value(ZERO),
        ),
    )


def balances(rows):
    return rows.aggregate(toman=Sum("remaining_toman", default=ZERO), grams=Sum("remaining_grams", default=ZERO))


def totals_by_customer(rows):
    by_customer = sale_debts().filter(customer_id=OuterRef("pk")).order_by().values("customer_id")
    return rows.annotate(
        debt_toman=Coalesce(Subquery(by_customer.annotate(total=Sum("remaining_toman")).values("total")), Value(ZERO)),
        debt_grams=Coalesce(Subquery(by_customer.annotate(total=Sum("remaining_grams")).values("total")), Value(ZERO)),
    )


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
        yield DebtAllocation(document_id=lot.lot_id, toman=toman, grams=grams)
        left -= applied
        if not left:
            break


@transaction.atomic
def settle(customer, actor, data):
    from .counter_services import can_post, whole

    if not can_post(actor, Document.Direction.SALE):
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
    lots = list(sale_debts().filter(customer=customer, remaining_toman__gt=0).order_by("lot_id"))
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
