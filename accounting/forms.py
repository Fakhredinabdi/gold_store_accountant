from datetime import datetime
from decimal import Decimal
import re
from uuid import UUID, uuid4

from django import forms
from django.contrib.auth import get_user_model, password_validation
from django.core.exceptions import ValidationError
from django.utils import timezone

from shop.forms import JalaliDateField, NationalID, PersianDecimal, PhotoField
from shop.models import Customer
from shop.presentation import TEHRAN, digits, jalali_date
from .models import CustomerEntry, Direction
from .services import normalized_phone, sots


def money(label, *, required=True, minimum=0):
    return PersianDecimal(label=label, min_value=minimum, max_digits=15, decimal_places=0, required=required)


def grams(label, *, required=True, minimum="0.001"):
    return PersianDecimal(label=label, min_value=Decimal(minimum), max_digits=12, decimal_places=3, required=required)


class DatedForm(forms.Form):
    day = JalaliDateField(label="تاریخ رویداد (شمسی)", required=False)
    clock = forms.CharField(label="ساعت تهران", max_length=8, required=False, widget=forms.TextInput(
        attrs={"dir": "ltr", "placeholder": "۱۴:۳۰", "inputmode": "numeric"},
    ))

    def clean_clock(self):
        value = digits(self.cleaned_data["clock"])
        if value and not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?", value):
            raise ValidationError("ساعت را به صورت ۱۴:۳۰ وارد کنید.")
        return datetime.strptime(value, "%H:%M:%S" if len(value) == 8 else "%H:%M").time() if value else None

    def clean(self):
        data = super().clean()
        now = timezone.localtime(timezone.now(), TEHRAN)
        if data.get("day") is None and data.get("clock") is None:
            data["event_at"] = now
        elif data.get("day") is None or data.get("clock") is None:
            raise ValidationError("تاریخ و ساعت را با هم وارد کنید یا هر دو را برای زمان فعلی خالی بگذارید.")
        else:
            data["event_at"] = datetime.combine(data["day"], data["clock"], tzinfo=TEHRAN)
        return data


class RequestForm(DatedForm):
    request_key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4)


class EvidenceForm(forms.Form):
    uploads = forms.CharField(required=False, widget=forms.HiddenInput, max_length=1500)
    waiver = forms.CharField(label="دلیل استثنای عکس", required=False, max_length=300)
    payment_amount = money("تسویهٔ تأییدشده (تومان)", required=False, minimum=1)
    payment_method = forms.ChoiceField(
        label="روش تسویه", required=False, choices=[("", "انتخاب روش"), *CustomerEntry.Method.choices],
    )
    app_weight = grams("وزن اجرای آب‌شده (گرم)", required=False)
    app_amount = money("مبلغ خالص اجرای آب‌شده (تومان)", required=False, minimum=1)

    def clean_uploads(self):
        try:
            return [UUID(token) for token in self.cleaned_data["uploads"].split()]
        except ValueError as error:
            raise ValidationError("شناسهٔ عکس معتبر نیست.") from error

    def clean(self):
        data = super().clean()
        amount, method = data.get("payment_amount"), data.get("payment_method")
        weight, app_amount = data.get("app_weight"), data.get("app_amount")
        if bool(amount) != bool(method):
            self.add_error("payment_amount", "مبلغ و روش تسویه را با هم وارد کنید.")
        if bool(weight) != bool(app_amount):
            self.add_error("app_weight", "وزن و مبلغ اجرای آب‌شده را با هم وارد کنید.")
        return data

    def posting_extras(self):
        data = self.cleaned_data
        return dict(
            uploads=data["uploads"], waiver=data["waiver"],
            payment={"amount": data["payment_amount"], "method": data["payment_method"]} if data["payment_amount"] else None,
            execution={"weight": sots(data["app_weight"]), "amount": data["app_amount"]} if data["app_weight"] else None,
        )


class TradeForm(RequestForm, EvidenceForm):
    direction = forms.ChoiceField(label="نوع معامله", choices=Direction.choices)
    customer = forms.ModelChoiceField(
        queryset=Customer.objects.all(), to_field_name="public_id", required=False,
        widget=forms.HiddenInput,
    )
    full_name = forms.CharField(label="نام مشتری جدید", required=False, max_length=150)
    phone = forms.CharField(label="تلفن مشتری جدید", required=False, max_length=20, widget=forms.TextInput(
        attrs={"dir": "ltr", "inputmode": "tel"},
    ))
    national_id = NationalID(label="کد ملی مشتری جدید", required=False, max_length=10)
    weight = grams("وزن معادل ۱۸ عیار (گرم)")
    rate = money("نرخ هر گرم طلای ۱۸ عیار (تومان)", minimum=1)
    agreed = money("مبلغ توافق‌شده (تومان)")

    @property
    def evidence_fields(self):
        return [self[name] for name in EvidenceForm.base_fields]

    def clean_phone(self):
        return normalized_phone(self.cleaned_data["phone"])


class UploadForm(forms.Form):
    photo = PhotoField(label="عکس")


class PaymentForm(RequestForm):
    amount = money("مبلغ (تومان)", minimum=1)
    method = forms.ChoiceField(label="روش پرداخت", choices=CustomerEntry.Method.choices)


class ExecutionForm(RequestForm):
    weight = grams("وزن اجرای آب‌شده (گرم)")
    amount = money("مبلغ خالص (تومان)", minimum=1)


class ReasonForm(DatedForm):
    reason = forms.CharField(label="دلیل", max_length=300, widget=forms.Textarea(attrs={"rows": 2}))


class CorrectionForm(RequestForm, ReasonForm):
    weight = grams("وزن درست (گرم)")
    agreed = money("مبلغ توافق درست (تومان)")


class ReopenForm(forms.Form):
    day = JalaliDateField(label="روز حسابداری (شمسی)")
    reason = forms.CharField(label="دلیل بازگشایی", max_length=300, widget=forms.Textarea(attrs={"rows": 2}))


class RateForm(DatedForm):
    rate = money("نرخ هر گرم طلای ۱۸ عیار (تومان)", minimum=1)


class ActivationForm(RateForm):
    physical = grams("طلای فیزیکی افتتاحیه (گرم)", minimum="0")
    app = grams("طلای آب‌شده افتتاحیه (گرم)", minimum="0")
    balances = forms.CharField(label="مانده‌های افتتاحیهٔ مشتریان", widget=forms.HiddenInput, required=False, max_length=120000)

    def clean_balances(self):
        rows = {}
        for line in self.cleaned_data["balances"].splitlines():
            try:
                public_id, raw = line.split()
                public_id = UUID(public_id)
                negative = raw.startswith("-") or raw.startswith("−")
                amount = money("مانده").clean(raw[1:] if negative else raw)
            except (ValueError, ValidationError) as error:
                raise ValidationError("مبلغ ماندهٔ مشتری را بررسی کنید.") from error
            if public_id in rows or not amount:
                raise ValidationError("برای هر مشتری یک ماندهٔ غیرصفر وارد کنید.")
            rows[public_id] = -amount if negative else amount
        customers = Customer.objects.in_bulk(rows, field_name="public_id")
        if len(customers) != len(rows):
            raise ValidationError("مشتری افتتاحیه پیدا نشد.")
        return {customers[pk]: amount for pk, amount in rows.items()}


class AccountForm(forms.Form):
    username = forms.CharField(label="نام کاربری", max_length=150)
    full_name = forms.CharField(label="نام نمایشی", max_length=150)
    password = forms.CharField(label="رمز جدید", widget=forms.PasswordInput, required=False, max_length=256)
    active = forms.BooleanField(label="حساب فعال", required=False)

    def __init__(self, *args, account=None, permissions=(), **kwargs):
        self.account = account
        super().__init__(*args, **kwargs)
        self.fields["permissions"] = forms.MultipleChoiceField(
            label="دسترسی‌ها", choices=permissions, required=False, widget=forms.CheckboxSelectMultiple,
        )

    def clean_username(self):
        username = self.cleaned_data["username"]
        get_user_model()._meta.get_field("username").run_validators(username)
        if get_user_model().objects.filter(username=username).exclude(pk=self.account.pk if self.account else None).exists():
            raise ValidationError("نام کاربری قبلاً ثبت شده است.")
        return username

    def clean_password(self):
        password = self.cleaned_data["password"]
        if not password and not self.account:
            raise ValidationError("برای حساب جدید رمز تعیین کنید.")
        if password:
            user = get_user_model()(username=self.cleaned_data.get("username", ""), first_name=self.cleaned_data.get("full_name", ""))
            password_validation.validate_password(password, user)
        return password


PRESETS = [
    ("today", "امروز"), ("yesterday", "دیروز"), ("week", "این هفته"),
    ("last-week", "هفتهٔ قبل"), ("month", "این ماه"), ("last-month", "ماه قبل"),
    ("year", "امسال"), ("all", "همه"), ("custom", "بازهٔ دلخواه"),
]


class ReportForm(forms.Form):
    period = forms.ChoiceField(label="بازه", choices=PRESETS, required=False)
    start = JalaliDateField(label="از تاریخ", required=False)
    end = JalaliDateField(label="تا تاریخ", required=False)
    q = forms.CharField(label="کد، نام یا تلفن", max_length=150, required=False)
    direction = forms.ChoiceField(label="نوع معامله", choices=[("", "همه"), *Direction.choices], required=False)
    status = forms.ChoiceField(label="وضعیت", required=False, choices=[
        ("", "همه"), ("pending", "در انتظار تکمیل آب‌شده"), ("matched", "تکمیل آب‌شده"),
        ("mixed", "اختلاف نقدی"), ("returned", "برگشت خورده"),
        ("paid", "تسویه شده"), ("due", "مانده‌دار"), ("receivable", "دریافتنی"),
        ("payable", "پرداختنی"), ("partial", "تسویهٔ جزئی"),
    ])
    actor = forms.CharField(label="کاربر ثبت‌کننده", max_length=150, required=False)
    amount = money("مبلغ توافق (تومان)", required=False)
    weight = grams("وزن معامله (گرم)", required=False)

    def clean(self):
        data = super().clean()
        if data.get("start") and data.get("end") and data["start"] > data["end"]:
            self.add_error("end", "تاریخ پایان باید بعد از تاریخ شروع باشد.")
        return data
