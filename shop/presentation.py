import re
from contextvars import ContextVar
from zoneinfo import ZoneInfo

import jdatetime
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone

TEHRAN = ZoneInfo("Asia/Tehran")
DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
PERSIAN = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}\Z")


def digits(value):
    return str(value).translate(DIGITS)


def code_label(value):
    label = digits(value).strip()
    if not CODE.fullmatch(label):
        raise ValidationError("کد باید با حرف یا عدد لاتین شروع شود و حداکثر ۴۰ کاراکتر داشته باشد.")
    return label


def key(value):
    return digits(value).strip().lower()


def mobile_key(value):
    value = re.sub(r"[\s\-]", "", digits(value))
    for prefix in ("+98", "0098"):
        if value.startswith(prefix):
            value = "0" + value[len(prefix):]
            break
    return value if re.fullmatch(r"09[0-9]{9}", value) else None


# Only populated by middleware for the lifetime of a read-only request.
request_roles = ContextVar("request_roles", default=None)


def manager(user):
    if not user.is_authenticated or user.is_superuser:
        return user.is_authenticated
    roles = request_roles.get()
    key = ("manager", user.pk)
    if roles is None:
        return user.groups.filter(name="managers").exists()
    if key not in roles:
        roles[key] = user.groups.filter(name="managers").exists()
    return roles[key]


def context(request):
    return {"is_manager": manager(request.user), "demo_mode": settings.DEMO_MODE}


def jalali_date(value):
    local = timezone.localtime(value, TEHRAN).date() if hasattr(value, "hour") else value
    return jdatetime.date.fromgregorian(date=local).strftime("%Y/%m/%d")


def jalali_birthday(value):
    return jalali_date(value).split("/", 1)[1] if value else ""


def local_minute(value):
    return timezone.localtime(value, TEHRAN).strftime("%H:%M")


def parse_jalali(value):
    raw = digits(value).strip()
    match = re.fullmatch(r"([0-9]{4})[/\-]([0-9]{1,2})[/\-]([0-9]{1,2})", raw)
    if not match:
        raise ValidationError("تاریخ شمسی را به صورت ۱۴۰۵/۰۹/۰۷ وارد کنید.")
    try:
        return jdatetime.date(*map(int, match.groups())).togregorian()
    except (ValueError, OverflowError):
        raise ValidationError("تاریخ شمسی معتبر نیست.")


def parse_birthday(value):
    raw = digits(value).strip()
    if re.fullmatch(r"[0-9]{4}[/\-][0-9]{1,2}[/\-][0-9]{1,2}", raw):
        return parse_jalali(raw)
    if not re.fullmatch(r"[0-9]{1,2}[/\-][0-9]{1,2}", raw):
        raise ValidationError("ماه و روز را به صورت ۰۹/۰۷ وارد کنید.")
    # A fixed leap year keeps the DateField compatible with older birthdays, including Esfand 30.
    return parse_jalali(f"1399/{raw}")


def fee_label(piece):
    if piece.fee_amount is None or not piece.fee_method:
        return "ثبت نشده"
    whole, _, decimals = f"{piece.fee_amount:,f}".partition(".")
    decimals = decimals.rstrip("0")
    number = whole + ("." + decimals if decimals else "")
    if piece.fee_method == "percent":
        return "\u2066" + number + "%\u2069 ارزش طلا"
    suffix = " تومان / گرم" if piece.fee_method == "per_gram" else " تومان / قطعه"
    return number.translate(PERSIAN).replace(",", "٬").replace(".", "٫") + suffix
