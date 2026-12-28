"""Price and post vault operations using the rule attached to each deposit."""
import json
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_DOWN
from uuid import UUID

import jdatetime
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError, connection, transaction
from django.db.models import Q, Sum
from django.utils import timezone

from shop.models import Customer
from shop.presentation import TEHRAN, manager
from shop.services import lock_inventory

from .access import actor_name
from .counter_services import whole
from .vault_models import VaultAccount, VaultAllocation, VaultEvent, VaultRule, new_vault_receipt_number

ZERO = Decimal(0)
GRAM_STEP = Decimal("0.0001")


def require_manager(actor):
    if not manager(actor):
        raise PermissionDenied


def lock_vault(account_id):
    # The web role can insert ledger facts but cannot acquire a row UPDATE lock.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, hashint8(%s::bigint))", [183681, account_id])


def validate_national_id(value):
    if len(value) != 10 or not value.isascii() or not value.isdigit() or len(set(value)) == 1:
        raise ValidationError("کد ملی معتبر وارد کنید.")
    check = sum(int(digit) * (10 - index) for index, digit in enumerate(value[:9])) % 11
    if int(value[-1]) != (check if check < 2 else 11 - check):
        raise ValidationError("کد ملی معتبر وارد کنید.")


@transaction.atomic
def enroll(actor, *, mobile, full_name, national_id, birthday=None):
    require_manager(actor)
    national_id = national_id or None
    if national_id:
        validate_national_id(national_id)
    lock_inventory()
    customer = Customer.objects.filter(mobile_key=mobile).first()
    national = Customer.objects.filter(national_id=national_id).first() if national_id else None
    if (national and national != customer) or (national_id and customer and customer.national_id and customer.national_id != national_id):
        raise ValidationError("موبایل و کد ملی با اطلاعات باشگاه مطابقت ندارند. پروندهٔ مشتری را بررسی کنید.")
    if customer:
        if full_name and customer.full_name != full_name:
            raise ValidationError("نام با پروندهٔ باشگاه مطابقت ندارد. پروندهٔ مشتری را بررسی کنید.")
        if national_id and not customer.national_id:
            customer.national_id = national_id
            customer.save(update_fields=["national_id"])
    else:
        customer = Customer.objects.create(mobile=mobile, mobile_key=mobile, full_name=full_name or mobile,
                                           national_id=national_id, birthday=birthday)
    account, _ = VaultAccount.objects.get_or_create(customer=customer, defaults={"actor": actor})
    require_active_account(account)
    return account


def require_active_account(account):
    if not VaultAccount.objects.active().filter(pk=account.pk).exists():
        raise ValidationError("این حساب حذف شده است. برای فعال‌سازی، آن را از تاریخچه بازیابی کنید.")


@transaction.atomic
def set_rule(actor, *, duration, unit, penalty_rate):
    require_manager(actor)
    lock_vault(0)
    current = VaultRule.objects.order_by("-pk").first()
    if current and (current.duration, current.unit, current.penalty_rate) == (duration, unit, penalty_rate):
        return current
    return VaultRule.objects.create(actor=actor, duration=duration, unit=unit, penalty_rate=penalty_rate)


def maturity_date(day, rule):
    if rule.unit == VaultRule.Unit.DAYS:
        return day + timedelta(days=rule.duration)
    local = jdatetime.date.fromgregorian(date=day)
    year, month = divmod(local.year * 12 + local.month - 1 + rule.duration, 12)
    month += 1
    last = 31 if month <= 6 else 30 if month < 12 or jdatetime.date(year, 1, 1).isleap() else 29
    return jdatetime.date(year, month, min(local.day, last)).togregorian()


def available_lots(account):
    deposits = account.events.current().filter(kind=VaultEvent.Kind.DEPOSIT).select_related("rule").reverse()
    active_withdrawals = account.events.current().filter(kind=VaultEvent.Kind.WITHDRAW)
    deposits = deposits.annotate(used=Sum(
        "consumptions__grams", filter=Q(consumptions__withdrawal__in=active_withdrawals), default=ZERO,
    ))
    return [(deposit, deposit.grams - deposit.used) for deposit in deposits if deposit.grams > deposit.used]


def balances(account, day):
    lots = available_lots(account)
    free = sum((grams for deposit, grams in lots if deposit.maturity <= day), ZERO)
    locked = sum((grams for deposit, grams in lots if deposit.maturity > day), ZERO)
    release = min((deposit.maturity for deposit, _ in lots if deposit.maturity > day), default=None)
    next_grams = sum((grams for deposit, grams in lots if deposit.maturity == release), ZERO)
    return dict(total=free + locked, free=free, locked=locked, release=release, next_grams=next_grams)


@dataclass
class VaultQuote:
    kind: str
    effective_at: datetime
    rate: Decimal
    grams: Decimal
    balance: Decimal
    gross: Decimal
    net: Decimal
    watermark: int
    rule_id: int | None = None
    maturity: date | None = None
    change: Decimal = ZERO
    suggested_penalty: Decimal = ZERO
    penalty: Decimal = ZERO
    penalty_reason: str = ""
    receivable: Decimal = ZERO
    free: Decimal = ZERO
    early: Decimal = ZERO
    external_fund_id: int | None = None
    direct_gold: bool = False
    allocations: tuple = ()


def effective_time(day, when):
    now = timezone.localtime(timezone.now(), TEHRAN)
    if day > now.date() or (day == now.date() and when and when > now.time()):
        raise ValidationError("زمان عملیات نمی‌تواند در آینده باشد.")
    return datetime.combine(day, when or time.min, TEHRAN)


def quote(account, kind, data):
    require_active_account(account)
    now = timezone.localtime(timezone.now(), TEHRAN)
    day = data["effective_date"]
    when = data["effective_time"]
    last = account.events.current().first()
    if when is None:
        when = now.time().replace(second=0, microsecond=0) if day == now.date() else time.min
        if last and timezone.localdate(last.effective_at, TEHRAN) == day:
            when = max(timezone.localtime(last.effective_at, TEHRAN).time(), when)
    effective = effective_time(day, when)
    if last and effective < last.effective_at:
        raise ValidationError("سوابق هر حساب باید به ترتیب تاریخ و ساعت ثبت شوند.")
    balance, watermark = (last.balance, last.pk) if last else (ZERO, 0)
    fund = data.get("external_fund")
    fund_id = fund.pk if fund else None
    direct = kind == VaultEvent.Kind.DEPOSIT and data.get("mode") == "gold"
    rate = ZERO if direct else data["rate"]
    if kind == VaultEvent.Kind.DEPOSIT:
        rule = VaultRule.objects.order_by("-pk").first()
        if not rule:
            raise ValidationError("ابتدا قانون واریز را در تنظیمات صندوق ثبت کنید.")
        values = deposit_values(data, direct, rate)
        balance += values["grams"]
        if balance >= 10 ** 13:
            raise ValidationError("وزن از محدودهٔ قابل ثبت بیشتر است.")
        return VaultQuote(kind, effective, rate, balance=balance, watermark=watermark,
                          rule_id=rule.pk, maturity=maturity_date(day, rule),
                          direct_gold=direct, external_fund_id=fund_id, **values)
    grams = data["grams"]
    if grams > balance:
        raise ValidationError("وزن برداشت از ماندهٔ حساب بیشتر است.")
    allocations, early, suggested = allocate(grams, day, available_lots(account))
    penalty = data.get("penalty")
    penalty = suggested if penalty is None else penalty
    reason = data.get("penalty_reason") or ""
    values = withdrawal_values(grams, rate, early, suggested, penalty, reason)
    return VaultQuote(kind, effective, rate, grams, balance - grams, watermark=watermark,
                      free=grams - early, early=early, external_fund_id=fund_id, allocations=allocations, **values)


def deposit_values(data, direct, rate):
    gross = ZERO if direct else data["amount"]
    grams = data["grams"] if direct else (gross / rate).quantize(GRAM_STEP, rounding=ROUND_DOWN)
    if not grams:
        raise ValidationError("مبلغ برای خرید ۰٫۰۰۰۱ گرم کافی نیست.")
    net = whole(grams * rate)
    return dict(grams=grams, gross=gross, net=net, change=gross-net)


def allocate(grams, day, lots):
    remaining, early, suggested = grams, ZERO, ZERO
    allocations = []
    for deposit, available in sorted(lots, key=lambda lot: lot[0].maturity > day):
        taken = min(remaining, available)
        if not taken:
            break
        is_early = deposit.maturity > day
        allocations.append((deposit.pk, taken, is_early))
        if is_early:
            early += taken
            suggested += deposit.rule.penalty_rate * taken
        remaining -= taken
    if remaining:
        raise ValidationError("ماندهٔ طلا برای انجام برداشت کافی نیست.")
    return tuple(allocations), early, whole(suggested)


def withdrawal_values(grams, rate, early, suggested, penalty, reason):
    if not early and penalty:
        raise ValidationError("برداشت از وزن آزاد جریمه ندارد.")
    if penalty != suggested and not reason:
        raise ValidationError("دلیل تغییر جریمه را بنویسید.")
    gross = whole(grams * rate)
    if max(gross, suggested, penalty) >= 10 ** 24:
        raise ValidationError("مبلغ از محدودهٔ قابل ثبت بیشتر است.")
    return dict(gross=gross, net=max(ZERO, gross - penalty), suggested_penalty=suggested,
                penalty=penalty, penalty_reason=reason, receivable=max(ZERO, penalty - gross))


def review_token(account, actor, request_key, data, priced):
    facts = asdict(priced)
    # An automatic Tehran time follows the actual confirmation minute.
    if data["effective_time"] is None:
        facts["effective_at"] = priced.effective_at.date()
    payload = json.loads(json.dumps([account.pk, actor.pk, str(request_key), facts], cls=DjangoJSONEncoder))
    return signing.dumps(payload, salt="kamand-vault-review")


def verify_token(token, account, actor, request_key, data, priced):
    try:
        submitted = signing.loads(token, salt="kamand-vault-review", max_age=3600)
    except signing.BadSignature as error:
        raise ValidationError("بازبینی معتبر نیست. دوباره بازبینی کنید.") from error
    fresh = signing.loads(review_token(account, actor, request_key, data, priced), salt="kamand-vault-review")
    if submitted != fresh:
        raise ValidationError("مانده، قانون یا تخصیص وزن تغییر کرده است. دوباره بازبینی کنید.")


def posted(account, actor, request_key, kind):
    existing = VaultEvent.objects.filter(request_key=request_key).first()
    if existing and (existing.account_id != account.pk or existing.actor_id != actor.pk or existing.kind != kind):
        raise PermissionDenied
    return existing


@transaction.atomic
def confirm(account, actor, kind, data, request_key: UUID, token):
    require_manager(actor)
    if kind == VaultEvent.Kind.DEPOSIT:
        lock_vault(0)
    lock_vault(account.pk)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", [183682, str(request_key)])
    require_active_account(account)
    if existing := posted(account, actor, request_key, kind):
        return existing
    priced = quote(account, kind, data)
    verify_token(token, account, actor, request_key, data, priced)
    fields = asdict(priced)
    for field in ("watermark", "free", "early", "allocations"):
        del fields[field]
    return post_event(account, actor, actor_name(actor), request_key, priced.allocations, **fields)


def post_event(account, actor, name, request_key, allocations, **fields):
    while True:
        receipt_number = new_vault_receipt_number()
        try:
            with transaction.atomic():
                event = VaultEvent.objects.create(
                    account=account, request_key=request_key, receipt_number=receipt_number,
                    actor=actor, actor_name=name, **fields,
                )
            break
        except IntegrityError:
            if not VaultEvent.objects.filter(receipt_number=receipt_number).exists():
                raise
    VaultAllocation.objects.bulk_create(
        VaultAllocation(withdrawal=event, deposit_id=deposit, grams=grams, early=early)
        for deposit, grams, early in allocations
    )
    return event
