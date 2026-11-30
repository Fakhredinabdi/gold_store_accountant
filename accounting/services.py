from datetime import datetime, time, timedelta
import re
from uuid import uuid4

import jdatetime
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Sum
from django.utils import timezone

from shop.models import Customer, Receipt
from shop.presentation import TEHRAN, digits
from .access import actor_name, allowed, audit, is_owner
from .models import (
    Activation, AppExecution, CodeCounter, Correction, CustomerEntry, Direction, Evidence,
    Gold, Rate, Reopening, Result, Trade, Upload,
)


def lock_ledger():
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [77221, 1])


def midnight(day):
    return datetime.combine(day, time.min, tzinfo=TEHRAN)


def business_day(event_at):
    return event_at.astimezone(TEHRAN).date()


def event_fields(actor, event_at):
    return {"actor": actor, "actor_name": actor_name(actor), "event_at": event_at}


def normalized_phone(value):
    phone = digits(value).replace(" ", "").replace("-", "").strip()
    if phone and not re.fullmatch(r"\+?[0-9]{5,15}", phone):
        raise ValidationError("شماره تلفن معتبر وارد کنید.")
    return phone


def whole(value, *, minimum=0, maximum=10**30 - 1):
    if value is None or value != int(value) or not minimum <= value <= maximum:
        raise ValidationError("عدد از محدودهٔ قابل ثبت خارج است.")
    return int(value)


def sots(grams):
    return whole(grams * 1000, minimum=1, maximum=10**15)


def quote_for(weight, rate):
    product = weight * rate
    return (product + 500) // 1000 if product >= 0 else -((-product + 500) // 1000)


def identify_code(prefix, event_at):
    year = jdatetime.date.fromgregorian(date=business_day(event_at)).year
    counter, _ = CodeCounter.objects.get_or_create(year=year)
    code = f"{prefix}-{year}-{counter.next_number:06d}"
    counter.next_number += 1
    counter.save(update_fields=["next_number"])
    return code


def assert_event(event_at, *, at_least=None, now=None):
    now = now or timezone.now()
    opening = Activation.objects.first()
    if not opening:
        raise ValidationError("ابتدا مانده‌های افتتاحیه را ثبت کنید.")
    day = business_day(event_at)
    if event_at > now or event_at < opening.event_at or (at_least and event_at < at_least):
        raise ValidationError("زمان رویداد باید از زمان افتتاحیه و رویداد مرتبط تا اکنون باشد.")
    if now >= midnight(day + timedelta(days=2)) and not Reopening.objects.filter(
        day=day, event_at__lte=now, expires_at__gt=now,
    ).exists():
        raise ValidationError("روز حسابداری بسته است.")
    return opening


def require_owner(actor):
    if not is_owner(actor):
        raise PermissionDenied


def require_poster(actor):
    if not allowed(actor, "post_trade"):
        raise PermissionDenied


@transaction.atomic
def activate(*, actor, event_at, physical, app, rate, balances):
    require_owner(actor)
    # This is the same lock order used during checkout and checkout returns.
    from shop.services import lock_inventory

    lock_inventory()
    lock_ledger()
    if Activation.objects.exists():
        raise ValidationError("دفتر پیش از این فعال شده است.")
    event_at = event_at.replace(microsecond=0)
    if event_at > timezone.now() or Receipt.objects.filter(purchased_at__gte=event_at).exists():
        raise ValidationError("زمان افتتاحیه باید تا اکنون و پس از تمام رسیدهای قبلی باشد.")
    values = event_fields(actor, event_at)
    opening = Activation.objects.create(**values)
    for account, weight in [(Gold.Account.PHYSICAL, physical), (Gold.Account.APP, app)]:
        Gold.objects.create(account=account, sots=whole(weight, maximum=10**15), **values)
    for customer, balance in balances.items():
        CustomerEntry.objects.create(
            customer=customer, kind=CustomerEntry.Kind.OPENING,
            tomans=whole(balance, minimum=-(10**30 - 1)), **values,
        )
    Rate.objects.create(tomans=whole(rate, minimum=1, maximum=10**15), **values)
    audit("activation", actor, cutoff=event_at.isoformat())
    return opening


@transaction.atomic
def reopen(actor, day, reason):
    require_owner(actor)
    lock_ledger()
    now = timezone.now()
    opening = Activation.objects.first()
    reason = reason.strip()
    if not reason or not opening or day < business_day(opening.event_at) or now < midnight(day + timedelta(days=2)):
        raise ValidationError("یک روز بسته پس از افتتاحیه و دلیل بازگشایی را مشخص کنید.")
    row = Reopening.objects.create(
        day=day, expires_at=now + timedelta(minutes=30), reason=reason, **event_fields(actor, now),
    )
    audit("day_reopened", actor, day=day.isoformat(), reason=reason, expires=row.expires_at.isoformat())
    return row


@transaction.atomic
def rate_entry(actor, event_at, rate):
    require_owner(actor)
    lock_ledger()
    assert_event(event_at)
    row = Rate.objects.create(tomans=whole(rate, minimum=1, maximum=10**15), **event_fields(actor, event_at))
    audit("rate_posted", actor, row=row.pk)
    return row


def sign(trade):
    return 1 if trade.direction == Direction.SALE else -1


def total(rows, field):
    return rows.aggregate(value=Sum(field))["value"] or 0


def latest_correction(trade):
    return trade.corrections.order_by("-event_at", "-pk").first()


def post_terms(trade, terms, values, correction=None):
    Gold.objects.create(
        trade=trade, correction=correction, account=Gold.Account.PHYSICAL,
        sots=-sign(trade) * terms.weight, **values,
    )
    CustomerEntry.objects.create(
        trade=trade, customer=trade.customer, correction=correction,
        kind=CustomerEntry.Kind.AGREEMENT, tomans=sign(trade) * terms.agreed, **values,
    )


def same_actor(row, actor):
    if row.actor_id != actor.pk:
        raise ValidationError("شناسهٔ درخواست معتبر نیست.")
    return row


def bind_evidence(trade, actor, uploads, waiver):
    staged = list(Upload.objects.filter(pk__in=uploads, actor=actor, evidence__isnull=True))
    if len(staged) != len(set(uploads)):
        raise ValidationError("عکس‌های انتخاب‌شده معتبر نیستند. دوباره بارگذاری کنید.")
    if waiver and not is_owner(actor):
        raise PermissionDenied
    if not staged and not waiver:
        raise ValidationError("یک عکس بارگذاری کنید یا مدیر اصلی دلیل استثنا را ثبت کند.")
    Evidence.objects.bulk_create([Evidence(trade=trade, upload=upload) for upload in staged])


@transaction.atomic
def post_trade(
    *, actor, request_key, event_at, direction, weight, rate, agreed, customer=None,
    full_name="", phone="", national_id=None, receipt=None, quote=None,
    uploads=(), waiver="", payment=None, execution=None,
):
    if receipt is None:
        require_poster(actor)
    elif not allowed(actor, "use_checkout", "read_customers", legacy=True):
        raise PermissionDenied
    lock_ledger()
    if existing := Trade.objects.filter(request_key=request_key).first():
        if existing.receipt_id != (receipt.pk if receipt else None):
            raise ValidationError("شناسهٔ درخواست معتبر نیست.")
        return same_actor(existing, actor)
    assert_event(event_at)
    if direction not in Direction.values:
        raise ValidationError("نوع معامله معتبر نیست.")
    if customer is None:
        phone = normalized_phone(phone)
        if not full_name.strip() or not phone:
            raise ValidationError("مشتری موجود را انتخاب کنید یا نام و تلفن مشتری جدید را وارد کنید.")
        if Customer.objects.filter(mobile=phone).exists():
            raise ValidationError("این شماره در پروندهٔ مشتریان هست. مشتری موردنظر را انتخاب کنید.")
        if national_id and Customer.objects.filter(national_id=national_id).exists():
            raise ValidationError("مشتری را از میان پرونده‌های موجود انتخاب کنید.")
        customer = Customer.objects.create(full_name=full_name, mobile=phone, national_id=national_id or None)
    weight = whole(weight, minimum=1, maximum=10**15)
    rate = whole(rate, minimum=1, maximum=10**15)
    waiver = waiver.strip()
    trade = Trade.objects.create(
        request_key=request_key, receipt=receipt, direction=direction,
        code=identify_code("TR", event_at), customer=customer, customer_name=customer.full_name,
        customer_phone=customer.mobile, customer_national_id=customer.national_id or "",
        weight=weight, rate=rate, quote=whole(quote if quote is not None else quote_for(weight, rate)),
        agreed=whole(agreed), photo_waiver=waiver, **event_fields(actor, event_at),
    )
    bind_evidence(trade, actor, uploads, waiver)
    post_terms(trade, trade, event_fields(actor, event_at))
    if payment:
        _settle(actor, trade, None, event_at, **payment)
    if execution:
        _execute(actor, trade, uuid4(), event_at, **execution)
    audit("trade_posted", actor, code=trade.code, photo_waiver=waiver)
    return trade


def post_checkout(receipt, actor, extras):
    lock_ledger()
    if not Activation.objects.exists():
        audit("receipt_posted", actor, receipt=receipt.pk)
        return None
    return post_trade(
        actor=actor, receipt=receipt, request_key=receipt.request_key, event_at=receipt.purchased_at,
        customer=receipt.customer, direction=Direction.SALE,
        weight=sots(sum(line.net_weight for line in receipt.lines.all())),
        rate=receipt.gram_rate, quote=receipt.estimate, agreed=receipt.final_amount, **extras,
    )


def _settle(actor, trade, request_key, event_at, amount, method, customer=None):
    terms = (latest_correction(trade) or trade) if trade else None
    assert_event(event_at, at_least=terms.event_at if terms else None)
    rows = CustomerEntry.objects.filter(trade=trade, customer=trade.customer if trade else customer)
    # A backdated payment must fit both the historical balance and today's remaining balance.
    balance = total(rows, "tomans")
    then = total(rows.filter(event_at__lte=event_at), "tomans")
    if method not in CustomerEntry.Method.values or not balance or not then or (balance > 0) != (then > 0):
        raise ValidationError("برای این زمان ماندهٔ قابل تسویه وجود ندارد.")
    amount = whole(amount, minimum=1)
    if amount > min(abs(balance), abs(then)):
        raise ValidationError("مبلغ تسویه از مانده بیشتر است.")
    # Keep installments chronological within their obligation. Otherwise a past-dated
    # payment could overpay between a later installment and an intervening adjustment.
    if rows.filter(kind=CustomerEntry.Kind.CASH, event_at__gt=event_at).exists():
        raise ValidationError("زمان تسویه نباید قبل از آخرین پرداخت این حساب باشد.")
    customer = trade.customer if trade else customer
    row = CustomerEntry.objects.create(
        trade=trade, customer=customer, request_key=request_key, kind=CustomerEntry.Kind.CASH,
        tomans=-amount if balance > 0 else amount, method=method, **event_fields(actor, event_at),
    )
    audit("cash_posted", actor, row=row.pk, code=trade.code if trade else "", customer=customer.pk)
    return row


@transaction.atomic
def settle(actor, trade, request_key, event_at, amount, method, customer=None):
    require_poster(actor)
    lock_ledger()
    if existing := CustomerEntry.objects.filter(request_key=request_key).first():
        if existing.trade_id != (trade.pk if trade else None) or (customer and existing.customer_id != customer.pk):
            raise ValidationError("شناسهٔ درخواست معتبر نیست.")
        return same_actor(existing, actor)
    return _settle(actor, trade, request_key, event_at, amount, method, customer)


def active_result(trade):
    return trade.results.filter(reverses__isnull=True, reversal__isnull=True).first()


def recognize(actor, trade, terms, event_at, mixed_reason=""):
    app = total(trade.executions.all(), "tomans")
    residual = sign(trade) * (int(terms.agreed) - int(app))
    if residual == 0 and not mixed_reason:
        kind = Result.Kind.MATCHED
    elif residual and mixed_reason:
        kind = Result.Kind.MIXED
    else:
        return None
    movement = total(trade.gold_entries.all(), "sots")
    row = Result.objects.create(
        trade=trade, kind=kind, sots=movement, residual=residual, reason=mixed_reason,
        **event_fields(actor, event_at),
    )
    audit("app_completed", actor, code=trade.code, result=row.pk, kind=kind)
    return row


def _execute(actor, trade, request_key, event_at, weight, amount):
    terms = latest_correction(trade) or trade
    assert_event(event_at, at_least=terms.event_at)
    if getattr(terms, "is_return", False) or active_result(trade):
        raise ValidationError("معامله بسته شده است.")
    if trade.executions.filter(event_at__gt=event_at).exists():
        raise ValidationError("زمان اجرا نباید قبل از آخرین اجرای این معامله باشد.")
    row = AppExecution.objects.create(
        trade=trade, request_key=request_key, weight=whole(weight, minimum=1, maximum=10**15),
        tomans=whole(amount, minimum=1), **event_fields(actor, event_at),
    )
    Gold.objects.create(
        trade=trade, execution=row, account=Gold.Account.APP,
        sots=sign(trade) * row.weight, **event_fields(actor, event_at),
    )
    recognize(actor, trade, terms, event_at)
    audit("app_executed", actor, code=trade.code, execution=row.pk)
    return row


@transaction.atomic
def execute(actor, trade, request_key, event_at, weight, amount):
    require_poster(actor)
    lock_ledger()
    if existing := AppExecution.objects.filter(request_key=request_key).first():
        if existing.trade_id != trade.pk:
            raise ValidationError("شناسهٔ درخواست معتبر نیست.")
        return same_actor(existing, actor)
    return _execute(actor, trade, request_key, event_at, weight, amount)


@transaction.atomic
def close_mixed(actor, trade, event_at, reason):
    require_owner(actor)
    lock_ledger()
    terms = latest_correction(trade) or trade
    last_execution = trade.executions.order_by("-event_at").first()
    assert_event(event_at, at_least=max(terms.event_at, last_execution.event_at) if last_execution else terms.event_at)
    reason = reason.strip()
    if getattr(terms, "is_return", False) or active_result(trade) or not reason:
        raise ValidationError("برای بستن معاملهٔ فعال دلیل اختلاف لازم است.")
    row = recognize(actor, trade, terms, event_at, reason)
    if not row:
        raise ValidationError("اختلاف نقدی وجود ندارد.")
    return row


@transaction.atomic
def correct(actor, trade, request_key, event_at, reason, *, weight=None, agreed=None, returning=False):
    require_owner(actor)
    lock_ledger()
    if existing := Correction.objects.filter(request_key=request_key).first():
        if existing.trade_id != trade.pk:
            raise ValidationError("شناسهٔ درخواست معتبر نیست.")
        return same_actor(existing, actor)
    previous = latest_correction(trade)
    terms = previous or trade
    result = active_result(trade)
    latest_activity = max(
        row for row in [
            terms.event_at, result.event_at if result else None,
            trade.executions.order_by("-event_at").values_list("event_at", flat=True).first(),
            trade.customer_entries.order_by("-event_at").values_list("event_at", flat=True).first(),
        ] if row is not None
    )
    assert_event(event_at, at_least=latest_activity)
    reason = reason.strip()
    if not reason or getattr(terms, "is_return", False):
        raise ValidationError("برای اصلاح معاملهٔ فعال دلیل وارد کنید.")
    if (returning and not trade.receipt_id) or (trade.receipt_id and not returning):
        raise ValidationError("تغییر رسید باید از صفحهٔ برگشت فروش انجام شود.")
    if not returning:
        weight = whole(weight, minimum=1, maximum=10**15)
        agreed = whole(agreed)
    values = event_fields(actor, event_at)
    correction = Correction.objects.create(
        trade=trade, previous=previous, request_key=request_key, code=identify_code("CR", event_at),
        reason=reason, weight=0 if returning else weight, agreed=0 if returning else agreed,
        quote=0 if returning else quote_for(weight, trade.rate), is_return=returning, **values,
    )
    gold = trade.gold_entries.get(
        account=Gold.Account.PHYSICAL, correction=previous, reverses__isnull=True,
    )
    agreement = trade.customer_entries.get(kind=CustomerEntry.Kind.AGREEMENT, correction=previous)
    Gold.objects.create(
        trade=trade, correction=correction, sots=-gold.sots, account=gold.account, reverses=gold, **values,
    )
    CustomerEntry.objects.create(
        trade=trade, customer=trade.customer, correction=correction, tomans=-agreement.tomans,
        kind=CustomerEntry.Kind.REVERSAL, reverses=agreement, **values,
    )
    if result:
        Result.objects.create(
            trade=trade, kind=result.kind, sots=-result.sots, residual=-result.residual, reverses=result,
            reason=reason, **values,
        )
    if not returning:
        post_terms(trade, correction, values, correction)
        if trade.executions.exists():
            recognize(actor, trade, correction, event_at)
    audit("trade_corrected", actor, original=trade.code, correction=correction.code, reason=reason)
    return correction
