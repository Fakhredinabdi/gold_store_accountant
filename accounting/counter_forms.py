import re
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from shop.forms import ClubCustomerForm, JalaliDateField, PieceForm, PhotoField, PersianDecimal, weight_field
from shop.models import Category, Location, Piece
from shop.presentation import TEHRAN, code_label, digits, jalali_date, local_minute

from .documents import Document, PanelStatus

SALE = Document.Direction.SALE
MESGHAL_FACTOR = Decimal("4.3318")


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
    mesghal_rate = toman("نرخ مظنه (تومان)", min_value=1, max_digits=13, required=False)
    adjustment = toman("", required=False, max_digits=24, initial=0)
    debt_amount = toman("مبلغ بدهکارشدهٔ مشتری (تومان)", required=False, max_digits=24)
    panel = forms.ChoiceField(label="وضعیت پنل آب‌شده", widget=forms.RadioSelect, initial=PanelStatus.DONE)
    reason = forms.CharField(label="دلیل اصلاح", max_length=300, widget=forms.Textarea(attrs={"rows": 2}))
    panel_rate = toman("نرخ واقعی اجرای پنل (تومان برای هر گرم)", required=False, min_value=1)
    return_location = forms.ModelChoiceField(label="محل بازگشت قطعه‌های حذف‌شده", queryset=Location.objects.all(),
                                             required=False, empty_label="محل قبلی قطعه")

    def __init__(self, *args, direction, correction=False, **kwargs):
        now = timezone.now()
        initial = {"traded_date": jalali_date(now), "traded_time": local_minute(now), **kwargs.pop("initial", {})}
        super().__init__(*args, initial=initial, **kwargs)
        self.direction = direction
        self.fields["panel"].choices = panel_choices(direction == SALE)
        self.fields["gram_rate"].required = False
        self.rate_factor = str(MESGHAL_FACTOR)
        for name in ("gram_rate", "mesghal_rate"):
            self.fields[name].widget.attrs["inputmode"] = "numeric"
        if direction == SALE:
            self.fields["mobile"].required = self.fields["full_name"].required = False
            self.fields["debt_amount"].help_text = "اگر کل مبلغ دریافت شد، این کادر را خالی بگذارید."
        else:
            del self.fields["national_id"], self.fields["debt_amount"]
        self.fields["adjustment"].label = ("تخفیف کل فروش (تومان)" if direction == SALE
                                           else "مبلغ اضافه‌تر خرید (تومان)")
        if not correction:
            for name in ("reason", "panel_rate", "return_location"):
                del self.fields[name]
        elif direction != SALE:
            del self.fields["return_location"]

    def clean_mobile(self):
        return super().clean_mobile() if self.cleaned_data["mobile"] else ""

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
        if not {"gram_rate", "mesghal_rate"} & self.errors.keys():
            gram_rate, mesghal_rate = cleaned.get("gram_rate"), cleaned.get("mesghal_rate")
            if gram_rate is None and mesghal_rate is None:
                self.add_error("gram_rate", "نرخ هر گرم طلا یا نرخ مظنه را وارد کنید.")
            elif gram_rate is not None and mesghal_rate is not None:
                self.add_error("mesghal_rate", "فقط یکی از دو نرخ را وارد کنید.")
            elif mesghal_rate is not None:
                rate = (mesghal_rate / MESGHAL_FACTOR).quantize(Decimal(1), rounding=ROUND_HALF_UP)
                try:
                    cleaned["gram_rate"] = self.fields["gram_rate"].clean(str(rate))
                except ValidationError:
                    self.add_error("mesghal_rate", "نرخ هر گرم محاسبه‌شده از محدودهٔ قابل ثبت خارج است.")
        return cleaned


class SaleLineForm(forms.Form):
    kind = forms.ChoiceField(choices=Piece.Kind, required=False, widget=forms.HiddenInput, initial=Piece.Kind.GOLD)
    code = forms.CharField(label="کد قطعه", max_length=40, widget=forms.TextInput(
        attrs={"dir": "ltr", "readonly": True, "data-piece-code": ""},
    ))
    sale_price = toman("قیمت فروش (تومان)", min_value=1, max_digits=24)

    def clean_code(self):
        return code_label(self.cleaned_data["code"])


class LegacySaleLineForm(SaleLineForm):
    sale_price = None
    entered_weight = weight_field(label="وزن فروش (گرم)", min_value=Decimal("0.001"), required=False)
    coin_adjustment = toman("اجرت فروش سکه (تومان)", required=False, max_digits=24)


class PurchaseLineForm(forms.Form):
    kind = forms.ChoiceField(label="نوع کالا", choices=Piece.Kind, initial=Piece.Kind.GOLD, widget=forms.HiddenInput)
    previous_line = forms.IntegerField(required=False, widget=forms.HiddenInput, min_value=1)
    name = forms.CharField(label="نام قطعه", max_length=100, required=False)
    net_weight = weight_field(label="وزن خالص ترازو (گرم)", min_value=Decimal("0.001"))
    photo = PhotoField(label="عکس قطعه", required=False)
    staged = forms.UUIDField(required=False, widget=forms.HiddenInput)
    non_gold_weight = PieceForm.base_fields["non_gold_weight"]
    fee_method = PieceForm.base_fields["fee_method"]
    fee_amount = PieceForm.base_fields["fee_amount"]
    used = forms.BooleanField(label="کارکرده است", initial=True, required=False)
    purchase_price = toman("مبلغ خرید (تومان)", required=False, min_value=1, max_digits=24)
    entered_weight = weight_field(label="وزن توافقی خرید (گرم)", min_value=Decimal("0.001"), required=False)
    coin_adjustment = toman("سود گرفته‌شده از مشتری (تومان)", required=False, max_digits=24, initial=0)
    intake = forms.BooleanField(label="ورود به موجودی", required=False, initial=True)
    category = forms.ModelChoiceField(label="دسته", queryset=Category.objects.all(), required=False)
    location = forms.ModelChoiceField(label="محل", queryset=Location.objects.all(), required=False)

    def clean(self):
        cleaned = super().clean()
        if (cleaned.get("kind") == Piece.Kind.GOLD and not cleaned.get("purchase_price")
                and not cleaned.get("entered_weight") and "purchase_price" not in self.errors):
            self.add_error("purchase_price", "مبلغ خرید را وارد کنید.")
        cleaned["coin_adjustment"] = cleaned.get("coin_adjustment") or Decimal(0)
        if cleaned.get("intake"):
            if not self.errors and self.data.get(self.add_prefix("details")):
                piece = PieceForm(self.data, prefix=self.prefix)
                if piece.is_valid():
                    for field in ("name", "fee_method", "fee_amount", "non_gold_weight", "used"):
                        cleaned[field] = piece.cleaned_data[field]
                    cleaned["details"] = True
                else:
                    for field, errors in piece.errors.items():
                        self.add_error(field if field in self.fields else None, errors)

            for name in ("category", "location"):
                if name == "location" and cleaned.get("previous_line"):
                    continue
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
LEGACY_SALE_LINES = forms.formset_factory(LegacySaleLineForm, formset=Lines, extra=0, can_delete=True,
                                          min_num=1, max_num=40, validate_max=True, absolute_max=80)
BUY_LINES = forms.formset_factory(PurchaseLineForm, formset=Lines, extra=0, can_delete=True,
                                  min_num=1, max_num=40, validate_max=True, absolute_max=80)


class PanelForm(forms.Form):
    status = forms.ChoiceField(
        label="تصمیم نهایی پنل", choices=[(PanelStatus.DONE, "انجام شد"), (PanelStatus.SKIPPED, "وارد پنل نمی‌کنم")],
        widget=forms.RadioSelect, initial=PanelStatus.DONE,
    )
    rate = toman("نرخ اجرا (تومان برای هر گرم)", required=False, min_value=1)
    reference = forms.CharField(label="مرجع تطبیق", required=False, max_length=150)
    note = forms.CharField(label="نتیجهٔ تطبیق خارج سامانه", required=False, max_length=300,
                           widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, matching=False, reversed_doc=False, **kwargs):
        super().__init__(*args, **kwargs)
        if matching:
            self.fields["reference"].required = self.fields["note"].required = True
            self.fields["status"].choices = [(PanelStatus.DONE, "اجرای سند اصلاحی ثبت شد"),
                                            (PanelStatus.SKIPPED, "تطبیق انجام شد")]
        else:
            del self.fields["reference"], self.fields["note"]
        if reversed_doc:
            self.fields["status"].choices = [(PanelStatus.SKIPPED, "تطبیق ابطال انجام شد")]
            self.fields["status"].initial = PanelStatus.SKIPPED

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("status") == PanelStatus.DONE and not cleaned.get("rate") and "rate" not in self.errors:
            self.add_error("rate", "نرخ اجرای پنل را وارد کنید.")
        if cleaned.get("status") == PanelStatus.SKIPPED:
            cleaned["rate"] = None
        return cleaned


class ReversalForm(forms.Form):
    reason = forms.CharField(label="دلیل ابطال", max_length=300, widget=forms.Textarea(attrs={"rows": 3}))
    location = forms.ModelChoiceField(label="محل بازگشت", queryset=Location.objects.all(),
                                      required=False, empty_label="محل قبلی هر قطعه")

    def __init__(self, *args, sale, **kwargs):
        super().__init__(*args, **kwargs)
        if not sale:
            del self.fields["location"]


class LogFilters(forms.Form):
    q = forms.CharField(label="نام، موبایل، شمارهٔ سند یا کد قطعه", max_length=150, required=False)
    start = JalaliDateField(label="از تاریخ شمسی", required=False)
    end = JalaliDateField(label="تا تاریخ شمسی", required=False)
    customer = forms.CharField(label="نام یا موبایل مشتری", max_length=150, required=False)
    code = forms.CharField(label="کد قطعه", max_length=40, required=False)
    direction = forms.ChoiceField(label="جهت معامله", choices=[("", "همه"), *Document.Direction.choices], required=False)
    status = forms.ChoiceField(label="وضعیت پنل", choices=[("", "همه"), *PanelStatus.choices], required=False)
    kind = forms.ChoiceField(label="نوع کالا", choices=[("", "همه"), ("gold", "حاوی طلا"), ("coin", "حاوی سکه")],
                             required=False)
    history = forms.ChoiceField(label="وضعیت سند و تاریخچه", choices=[
        ("", "فعال"), ("void", "ابطال شده"), ("previous", "نسخهٔ قبلی"), ("all", "همهٔ نسخه‌ها"),
        ("queue", "اسناد جاری و ابطال‌های نیازمند تطبیق"),
    ], required=False)
    result = forms.ChoiceField(label="نوع نتیجه", choices=[("", "همه"), ("fixed", "قطعی"), ("estimated", "برآورد")],
                               required=False)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("start") and cleaned.get("end") and cleaned["start"] > cleaned["end"]:
            self.add_error("end", "تاریخ پایان باید بعد از تاریخ شروع یا برابر آن باشد.")
        return cleaned


class ExpenseForm(forms.Form):
    request_key = forms.UUIDField(widget=forms.HiddenInput)
    title = forms.CharField(label="عنوان", max_length=120)
    amount = toman("مبلغ (تومان)", min_value=1, max_digits=24)
    description = forms.CharField(label="شرح", widget=forms.Textarea(attrs={"rows": 2}), max_length=500)
