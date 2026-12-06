import re
from datetime import datetime
from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from shop.forms import ClubCustomerForm, JalaliDateField, PersianDecimal, weight_field
from shop.models import Category, Location, Piece
from shop.presentation import TEHRAN, code_label, digits, jalali_date, local_minute

from .documents import Document, PanelStatus

SALE = Document.Direction.SALE


def toman(label, *, required=True, min_value=0, max_digits=12, initial=None):
    return PersianDecimal(label=label, min_value=min_value, max_digits=max_digits, decimal_places=0,
                          required=required, initial=initial)


def panel_choices(sale):
    if sale:
        return [
            (PanelStatus.DONE, "طلای آب‌شده از پنل خریداری شد"),
            (PanelStatus.PENDING, "فعلاً نتوانستم بخرم"),
            (PanelStatus.SKIPPED, "وارد پنل خرید نمی‌کنم"),
        ]
    return [
        (PanelStatus.DONE, "طلای آب‌شده در پنل فروخته شد"),
        (PanelStatus.PENDING, "فعلاً نتوانستم بفروشم"),
        (PanelStatus.SKIPPED, "وارد پنل فروش نمی‌کنم"),
    ]


class DocumentForm(ClubCustomerForm):
    request_key = forms.UUIDField(widget=forms.HiddenInput)
    traded_date = JalaliDateField(label="تاریخ شمسی معامله")
    traded_time = forms.CharField(label="ساعت تهران", widget=forms.TextInput(
        attrs={"dir": "ltr", "inputmode": "numeric", "maxlength": 5},
    ))
    description = forms.CharField(label="شرح", required=False, max_length=500,
                                  widget=forms.Textarea(attrs={"rows": 2}))
    gram_rate = toman("نرخ هر گرم طلا (تومان)", min_value=1)
    adjustment = toman("", required=False, max_digits=24, initial=0)
    panel = forms.ChoiceField(label="وضعیت پنل آب‌شده", widget=forms.RadioSelect, initial=PanelStatus.DONE)

    def __init__(self, *args, direction, **kwargs):
        now = timezone.now()
        initial = {"traded_date": jalali_date(now), "traded_time": local_minute(now), **kwargs.pop("initial", {})}
        super().__init__(*args, initial=initial, **kwargs)
        self.direction = direction
        self.fields["panel"].choices = panel_choices(direction == SALE)
        self.fields["adjustment"].label = ("تخفیف کل فروش (تومان)" if direction == SALE
                                           else "مبلغ اضافه‌تر خرید (تومان)")

    def clean_traded_time(self):
        value = digits(self.cleaned_data["traded_time"])
        if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
            raise ValidationError("ساعت را به صورت ۱۱:۲۰ وارد کنید.")
        return datetime.strptime(value, "%H:%M").time()

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("traded_date") and cleaned.get("traded_time"):
            cleaned["traded_at"] = datetime.combine(cleaned["traded_date"], cleaned["traded_time"], TEHRAN)
        cleaned.update(direction=self.direction, adjustment=cleaned.get("adjustment") or Decimal(0))
        return cleaned


class SaleLineForm(forms.Form):
    code = forms.CharField(label="کد قطعه", max_length=40, widget=forms.TextInput(
        attrs={"dir": "ltr", "readonly": True, "data-piece-code": ""},
    ))
    entered_weight = weight_field(label="وزن فروش (گرم)", min_value=Decimal("0.001"), required=False)
    coin_adjustment = toman("اجرت فروش سکه (تومان)", required=False, max_digits=24)

    def clean_code(self):
        return code_label(self.cleaned_data["code"])


class PurchaseLineForm(forms.Form):
    kind = forms.ChoiceField(label="نوع کالا", choices=Piece.Kind, initial=Piece.Kind.GOLD)
    name = forms.CharField(label="نام قطعه", max_length=100, required=False)
    net_weight = weight_field(label="وزن خالص ترازو (گرم)", min_value=Decimal("0.001"))
    entered_weight = weight_field(label="وزن توافقی خرید (گرم)", min_value=Decimal("0.001"), required=False)
    coin_adjustment = toman("سود گرفته‌شده از مشتری (تومان)", required=False, max_digits=24, initial=0)
    intake = forms.BooleanField(label="ورود به موجودی", required=False, initial=True)
    category = forms.ModelChoiceField(label="دسته", queryset=Category.objects.all(), required=False)
    location = forms.ModelChoiceField(label="محل", queryset=Location.objects.all(), required=False)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("kind") == Piece.Kind.GOLD and not cleaned.get("entered_weight") and "entered_weight" not in self.errors:
            self.add_error("entered_weight", "وزن توافقی خرید را وارد کنید.")
        cleaned["coin_adjustment"] = cleaned.get("coin_adjustment") or Decimal(0)
        if cleaned.get("intake"):
            for name in ("category", "location"):
                if not cleaned.get(name) and name not in self.errors:
                    self.add_error(name, "برای ورود قطعه به موجودی این گزینه را انتخاب کنید.")
        else:
            cleaned.update(category=None, location=None)
        return cleaned


class Lines(forms.BaseFormSet):
    deletion_widget = forms.HiddenInput

    def clean(self):
        if not any(self.errors) and not any(
            form.cleaned_data and not self._should_delete_form(form) for form in self.forms
        ):
            raise ValidationError("حداقل یک قطعه وارد کنید.")


SALE_LINES = forms.formset_factory(SaleLineForm, formset=Lines, extra=0, can_delete=True,
                                   min_num=1, max_num=40, validate_max=True, absolute_max=80)
BUY_LINES = forms.formset_factory(PurchaseLineForm, formset=Lines, extra=0, can_delete=True,
                                  min_num=1, max_num=40, validate_max=True, absolute_max=80)


class PanelForm(forms.Form):
    status = forms.ChoiceField(
        label="تصمیم نهایی پنل", choices=[(PanelStatus.DONE, "انجام شد"), (PanelStatus.SKIPPED, "وارد پنل نمی‌کنم")],
        widget=forms.RadioSelect, initial=PanelStatus.DONE,
    )
    rate = toman("نرخ اجرا (تومان برای هر گرم)", required=False, min_value=1)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("status") == PanelStatus.DONE and not cleaned.get("rate") and "rate" not in self.errors:
            self.add_error("rate", "نرخ اجرای پنل را وارد کنید.")
        if cleaned.get("status") == PanelStatus.SKIPPED:
            cleaned["rate"] = None
        return cleaned


class ReversalForm(forms.Form):
    reason = forms.CharField(label="دلیل برگشت", max_length=300, widget=forms.Textarea(attrs={"rows": 3}))
    location = forms.ModelChoiceField(label="محل بازگشت", queryset=Location.objects.all())

    def __init__(self, *args, sale, **kwargs):
        super().__init__(*args, **kwargs)
        if not sale:
            del self.fields["location"]


class LogFilters(forms.Form):
    start = JalaliDateField(label="از تاریخ شمسی", required=False)
    end = JalaliDateField(label="تا تاریخ شمسی", required=False)
    customer = forms.CharField(label="نام یا موبایل مشتری", max_length=150, required=False)
    code = forms.CharField(label="کد قطعه", max_length=40, required=False)
    direction = forms.ChoiceField(label="جهت معامله", choices=[("", "همه"), *Document.Direction.choices], required=False)
    status = forms.ChoiceField(label="وضعیت پنل", choices=[("", "همه"), *PanelStatus.choices], required=False)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("start") and cleaned.get("end") and cleaned["start"] > cleaned["end"]:
            self.add_error("end", "تاریخ پایان باید بعد از تاریخ شروع یا برابر آن باشد.")
        return cleaned
