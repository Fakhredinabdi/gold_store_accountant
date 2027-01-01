import json
import re
import uuid
from datetime import datetime
from decimal import Decimal

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db.models import Q
from PIL import Image

from .models import Category, Customer, Location, Piece
from .presentation import PERSIAN, TEHRAN, code_label, digits, key, mobile_key, parse_birthday, parse_jalali


class PersianDecimal(forms.DecimalField):
    widget = forms.TextInput

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.widget.attrs.update({"inputmode": "decimal", "dir": "ltr", "data-group-digits": ""})

    def to_python(self, value):
        if value:
            value = digits(value).replace("٫", ".").replace("٬", ",").strip()
            if "," in value:
                if not re.fullmatch(r"[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?", value):
                    raise ValidationError("جداکننده‌های عدد را بررسی کنید.")
                value = value.replace(",", "")
            if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
                raise ValidationError("یک عدد معتبر وارد کنید.")
        return super().to_python(value)


class PersianInteger(forms.IntegerField):
    widget = forms.TextInput(attrs={"inputmode": "numeric", "dir": "ltr", "data-group-digits": ""})

    def to_python(self, value):
        if isinstance(value, str):
            value = digits(value).strip().replace("٬", ",")
            if "," in value:
                if not re.fullmatch(r"[0-9]{1,3}(?:,[0-9]{3})+", value):
                    raise ValidationError("جداکننده‌های عدد را بررسی کنید.")
                value = value.replace(",", "")
        return super().to_python(value)


def weight_field(**kwargs):
    return PersianDecimal(max_digits=10, decimal_places=3, **kwargs)


def fee_field(**kwargs):
    return PersianDecimal(max_digits=12, decimal_places=3, **kwargs)


class PhotoInput(forms.ClearableFileInput):
    template_name = "shop/photo_input.html"

    def value_from_datadict(self, data, files, name):
        if camera := files.get(f"{name}-camera"):
            files = files.copy()
            files[name] = camera
        return super().value_from_datadict(data, files, name)


class PhotoField(forms.FileField):
    widget = PhotoInput(attrs={"accept": "image/*"})

    def clean(self, data, initial=None):
        uploaded = super().clean(data, initial)
        if not data or uploaded is False:
            return uploaded
        if uploaded.size > 15 * 1024 * 1024:
            raise ValidationError("حجم عکس باید حداکثر ۱۵ مگابایت باشد.")
        try:
            with Image.open(uploaded) as image:
                if image.format not in {"JPEG", "PNG", "WEBP", "HEIF", "HEIC"}:
                    raise ValueError("Unsupported photo format")
                if image.width * image.height > 50_000_000:
                    raise ValueError("Photo exceeds pixel limit")
                image.verify()
            uploaded.seek(0)
        except (OSError, ValueError, Image.DecompressionBombError):
            raise ValidationError("عکس معتبر JPEG، PNG، WEBP یا HEIC انتخاب کنید.")
        return uploaded


class CategoryForm(forms.ModelForm):
    prefix = forms.CharField(
        label="پیشوند لاتین", max_length=16,
        validators=[RegexValidator(r"^[A-Za-z][A-Za-z0-9]{0,15}\Z", "پیشوندی مانند NimS وارد کنید.")],
        widget=forms.TextInput(attrs={"dir": "ltr", "placeholder": "NimS"}),
    )

    class Meta:
        model = Category
        fields = ["name", "prefix", "allows_parts"]
        labels = {"name": "نام فارسی دسته", "allows_parts": "قابلیت ثبت جزئی"}

    def clean_prefix(self):
        value = self.cleaned_data["prefix"]
        if Category.objects.filter(prefix_key=key(value)).exclude(pk=self.instance.pk).exists():
            raise ValidationError("این پیشوند قبلاً ثبت شده است.")
        return value


class LocationForm(forms.ModelForm):
    OPTIONS = {"color": ("سفید", "سبز", "قرمز", "زرد"), "size": ("کوچک", "متوسط", "بزرگ")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, options in self.OPTIONS.items():
            existing = getattr(self.instance, name)
            if existing and existing not in options:
                options = (*options, existing)
            self.fields[name] = forms.ChoiceField(
                label=self.fields[name].label, required=False,
                choices=[("", "انتخاب کنید"), *((item, item) for item in options)],
            )

    photo = PhotoField(label="عکس محل", required=False)

    class Meta:
        model = Location
        fields = ["code", "name", "kind", "color", "size", "side", "photo"]
        labels = {
            "code": "کد محل", "name": "نام محل", "kind": "نوع محل",
            "color": "رنگ", "size": "اندازه", "side": "سمت",
        }
        widgets = {"code": forms.TextInput(attrs={"dir": "ltr", "placeholder": "Sabzjack01L"})}

    def clean_code(self):
        return code_label(self.cleaned_data["code"])


class PieceForm(forms.ModelForm):
    photo = PhotoField(label="عکس قطعه", required=False)
    net_weight = weight_field(label="وزن خالص طلا (گرم)", min_value=Decimal("0.001"), required=False)
    non_gold_weight = weight_field(label="وزن غیرطلا (گرم)", min_value=0, required=False)
    fee_amount = fee_field(label="مقدار اجرت", min_value=0, required=False)

    class Meta:
        model = Piece
        fields = ["category", "name", "kind", "used", "photo", "net_weight", "non_gold_weight", "fee_method", "fee_amount", "location"]
        labels = {"category": "دسته", "name": "نام قطعه", "kind": "نوع کالا",
                  "used": "کارکرده است", "fee_method": "روش اجرت", "location": "محل"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # A stock form opened before the new fields were introduced can still be saved.
        if self.is_bound and self.add_prefix("kind") not in self.data:
            self.data = self.data.copy()
            self.data[self.add_prefix("kind")] = self.instance.kind
            if self.instance.used:
                self.data[self.add_prefix("used")] = "on"
        self.fields["fee_amount"].help_text = "اجرت خرید سکه به تومان برای هر قطعه است."
        if self.instance.pk and self.instance.set_photo:
            self.fields["photo"].label = "عکس جزء"
            self.fields["photo"].help_text = "با حذف عکس جزء، عکس مجموعه نمایش داده می‌شود."
        if self.instance.pk:
            self.fields["code"] = forms.CharField(
                label="کد قطعه", max_length=40, initial=self.instance.code,
                widget=forms.TextInput(attrs={"dir": "ltr"}),
            )
            self.order_fields(["code", *self.Meta.fields])

    def clean_code(self):
        return code_label(self.cleaned_data["code"])

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("kind") == Piece.Kind.COIN:
            cleaned["fee_method"] = Piece.Fee.FIXED if cleaned.get("fee_amount") is not None else ""
        if cleaned.get("fee_amount") is None:
            if not self.instance.pk and cleaned.get("fee_method") == Piece.Fee.PERCENT:
                cleaned["fee_method"] = ""
            elif cleaned.get("fee_method"):
                self.add_error("fee_amount", "مقدار اجرت را وارد کنید.")
        elif not cleaned.get("fee_method"):
            self.add_error("fee_method", "روش اجرت را انتخاب کنید.")
        if not self.instance.pk and cleaned.get("kind") != Piece.Kind.COIN and (category := cleaned.get("category")):
            name = cleaned.get("name", "")
            if not name:
                cleaned["name"] = category.name
            elif not (name == category.name or name.startswith(category.name + " ")):
                name = category.name + " " + name
                if len(name) > 100:
                    self.add_error("name", "نام قطعه به همراه دسته باید حداکثر ۱۰۰ حرف باشد.")
                else:
                    cleaned["name"] = name
        return cleaned


class PartForm(forms.Form):
    component_category = forms.ModelChoiceField(
        label="دستهٔ جزء", queryset=Category.objects.filter(allows_parts=False),
        required=False, empty_label="سایر (نام دلخواه)",
        widget=forms.Select(attrs={"data-part-category": ""}),
    )
    name = forms.CharField(label="نام جزء", max_length=100, required=False,
                           widget=forms.TextInput(attrs={"data-part-name": ""}))
    net_weight = weight_field(label="وزن خالص طلا (گرم)", min_value=Decimal("0.001"))
    non_gold_weight = weight_field(label="وزن غیرطلا (گرم)", min_value=0, required=False)
    fee_method = forms.ChoiceField(label="روش اجرت", choices=Piece.Fee, initial=Piece.Fee.PERCENT)
    fee_amount = fee_field(label="مقدار اجرت", min_value=0)
    photo = PhotoField(label="عکس جزء (اختیاری)", required=False)

    def clean_name(self):
        name = self.cleaned_data["name"]
        category = self.cleaned_data.get("component_category")
        if category and name != category.name and not name.startswith(category.name + " "):
            name = f"{category.name} {name}".strip()
        if not name:
            raise ValidationError("دسته را انتخاب کنید یا نام جزء را وارد کنید.")
        return name


class ComponentForm(PartForm):
    location = forms.ModelChoiceField(label="محل نگهداری", queryset=Location.objects.all(), required=False,
                                      empty_label="بدون محل")
    request_key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid.uuid4)
    version = forms.CharField(widget=forms.HiddenInput, required=False)


PartForms = forms.formset_factory(PartForm, extra=0, min_num=2, validate_min=True,
                                 max_num=40, validate_max=True, absolute_max=40)


class PieceIntakeForm(PieceForm):
    split = forms.BooleanField(label="ثبت جزئی", required=False)
    kind = forms.ChoiceField(label="نوع کالا", choices=Piece.Kind, initial=Piece.Kind.GOLD, widget=forms.RadioSelect)
    quantity = PersianInteger(label="تعداد", min_value=1, max_value=500, initial=1, required=False)
    coin_weight = weight_field(label="وزن هر سکه", min_value=Decimal("0.001"), required=False,
                               widget=forms.TextInput(attrs={"placeholder": "۴۰۰"}))
    coin_unit = forms.ChoiceField(label="واحد وزن", choices=[("sot", "سوت"), ("gram", "گرم")],
                                 initial="sot", required=False)
    request_key = forms.UUIDField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial.setdefault("request_key", uuid.uuid4())
        self.fields["name"].label = "نام قطعه یا سکه"

    def clean(self):
        cleaned = super().clean()
        cleaned["quantity"] = cleaned.get("quantity") or 1
        if cleaned.get("split"):
            category = cleaned.get("category")
            if cleaned.get("kind") != Piece.Kind.GOLD or not category or not category.allows_parts:
                self.add_error(None, "ثبت جزئی برای این دسته و نوع کالا فعال نیست.")
            if cleaned["quantity"] != 1:
                self.add_error(None, "در ثبت جزئی هر بار یک مجموعه ثبت کنید.")
        if cleaned.get("kind") != Piece.Kind.COIN:
            return cleaned
        weight = cleaned.get("net_weight")
        if (entered := cleaned.get("coin_weight")) is not None:
            if cleaned.get("coin_unit") != "gram":
                if entered != entered.to_integral_value():
                    self.add_error("coin_weight", "وزن را به سوت کامل یا به گرم وارد کنید.")
                    return cleaned
                entered /= 1000
            weight = cleaned["net_weight"] = entered
        category = cleaned.get("category")
        if not cleaned.get("name") or (category and cleaned["name"] == category.name):
            cleaned["name"] = cleaned.get("name") or "سکه پارسیان"
            if weight is not None:
                number, unit = (weight * 1000, "سوت") if weight < 1 else (weight, "گرم")
                label = format(number.normalize(), "f").translate(PERSIAN).replace(".", "٫")
                cleaned["name"] += f" {label} {unit}"
        return cleaned


class AliasForm(forms.Form):
    alias = forms.CharField(
        label="نام مستعار کد", max_length=40, widget=forms.TextInput(attrs={"dir": "ltr"}),
    )

    def clean_alias(self):
        return code_label(self.cleaned_data["alias"])


class MoveForm(forms.Form):
    location = forms.ModelChoiceField(queryset=Location.objects.all(), label="محل مقصد", required=False, empty_label="بدون محل")
    mode = forms.ChoiceField(
        label="شیوه انتقال",
        choices=[("piece", "انتقال قطعه"), ("group", "انتقال همهٔ اعضای گروه"), ("detach", "جدا کردن قطعه و انتقال آن")],
    )
    reason = forms.CharField(label="دلیل", max_length=300, required=False)

    def __init__(self, *args, grouped, **kwargs):
        super().__init__(*args, **kwargs)
        if grouped:
            self.fields["mode"].choices = self.fields["mode"].choices[1:]
        else:
            self.fields["mode"].choices = self.fields["mode"].choices[:1]


class ReverseForm(forms.Form):
    location = forms.ModelChoiceField(queryset=Location.objects.all(), label="محل بازگشت به موجودی")
    reason = forms.CharField(label="دلیل برگشت", max_length=300, widget=forms.Textarea(attrs={"rows": 3}))


class NationalID(forms.CharField):
    def to_python(self, value):
        return digits(super().to_python(value))

    def validate(self, value):
        super().validate(value)
        if value and not re.fullmatch(r"[0-9]{10}", value):
            raise ValidationError("کد ملی را با ۱۰ رقم وارد کنید.")


class JalaliPicker(forms.TextInput):
    template_name = "shop/jalali_input.html"


class BirthdayPicker(JalaliPicker):
    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        context["widget"]["birthday"] = True
        return context


class JalaliDateField(forms.CharField):
    widget = JalaliPicker(attrs={"dir": "ltr", "placeholder": "۱۴۰۵/۰۹/۰۷", "inputmode": "text",
                                "data-jalali-input": ""})

    def clean(self, value):
        value = super().clean(value)
        return parse_jalali(value) if value else None


class BirthdayField(forms.CharField):
    widget = BirthdayPicker(attrs={"dir": "ltr", "placeholder": "۰۹/۰۷", "inputmode": "text",
                                   "autocomplete": "off", "data-jalali-input": ""})

    def clean(self, value):
        value = super().clean(value)
        return parse_birthday(value) if value else None


class CustomerForm(forms.Form):
    national_id = NationalID(label="کد ملی (اختیاری)", required=False, widget=forms.TextInput(attrs={"dir": "ltr", "inputmode": "numeric", "maxlength": 10}))
    full_name = forms.CharField(label="نام و نام خانوادگی", max_length=150)
    mobile = forms.CharField(label="موبایل", max_length=20, required=False, widget=forms.TextInput(attrs={"dir": "ltr", "inputmode": "tel"}))
    birthday = BirthdayField(label="ماه و روز تولد شمسی", help_text="ماه/روز", required=False)

    def clean_mobile(self):
        value = digits(self.cleaned_data["mobile"]).replace(" ", "").replace("-", "")
        if value and not re.fullmatch(r"\+?[0-9]{5,15}", value):
            raise ValidationError("شماره همراه معتبر وارد کنید.")
        return value


class ClubCustomerForm(CustomerForm):
    mobile = forms.CharField(label="موبایل", max_length=24, widget=forms.TextInput(
        attrs={"dir": "ltr", "inputmode": "tel", "autocomplete": "tel"},
    ))

    def clean_mobile(self):
        if value := mobile_key(self.cleaned_data["mobile"]):
            return value
        raise ValidationError("شمارهٔ همراه را با ۰۹ یا کد کشور ۹۸ وارد کنید.")


class CheckoutForm(CustomerForm):
    national_id = NationalID(label="کد ملی", widget=CustomerForm.base_fields["national_id"].widget)
    full_name = forms.CharField(label="نام و نام خانوادگی", max_length=150, required=False)
    request_key = forms.UUIDField(widget=forms.HiddenInput)
    selection = forms.CharField(widget=forms.HiddenInput, max_length=180_000)
    buyer_confirmed = forms.BooleanField(label="هویت خریدار را بررسی کردم", required=False)
    purchase_date = JalaliDateField(label="تاریخ فروش")
    purchase_time = forms.CharField(label="ساعت تهران", widget=forms.TextInput(attrs={"dir": "ltr", "placeholder": "۱۱:۲۰", "inputmode": "numeric"}))
    gram_rate = PersianDecimal(label="نرخ هر گرم طلای ۱۸ عیار (تومان)", min_value=1, max_digits=12, decimal_places=0)
    final_amount = PersianDecimal(label="مبلغ توافق‌شده (تومان)", min_value=0, max_digits=15, decimal_places=0)

    def clean_purchase_time(self):
        raw = digits(self.cleaned_data["purchase_time"])
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?", raw, flags=re.ASCII):
            raise ValidationError("ساعت را به صورت ۱۱:۲۰ وارد کنید.")
        return datetime.strptime(raw, "%H:%M:%S" if len(raw) == 8 else "%H:%M").time()

    def clean_selection(self):
        try:
            raw = json.loads(self.cleaned_data["selection"])
            if not isinstance(raw, list) or not 1 <= len(raw) <= 500:
                raise ValueError
            seen = set()
            selection = []
            for row in raw:
                if not isinstance(row, dict):
                    raise ValueError
                code = code_label(row.get("code", ""))
                if key(code) in seen:
                    raise ValueError
                seen.add(key(code))
                fields = {}
                for name, field in (
                    ("net_weight", weight_field(min_value=Decimal("0.001"), required=False)),
                    ("fee_amount", fee_field(min_value=0, required=False)),
                    ("fee_method", forms.ChoiceField(choices=Piece.Fee.choices, required=False)),
                ):
                    value = row.get(name, "")
                    if not isinstance(value, str):
                        raise ValueError
                    fields[name] = field.clean(value)
                selection.append({"code": code, **fields})
            return selection
        except (ValueError, ValidationError) as error:
            if isinstance(error, ValidationError):
                raise error
            raise ValidationError("یک یا چند قطعهٔ معتبر و یکتا به فروش اضافه کنید.")

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("purchase_date") and cleaned.get("purchase_time"):
            cleaned["purchased_at"] = datetime.combine(
                cleaned["purchase_date"], cleaned["purchase_time"], tzinfo=TEHRAN,
            )
        return cleaned


class StaffCreateForm(UserCreationForm):
    role = forms.ChoiceField(label="نقش", choices=[("viewer", "کاربر عادی"), ("manager", "مدیر")])

    class Meta(UserCreationForm.Meta):
        model = get_user_model()
        fields = ("username", "first_name", "last_name")


class CollectionForm(forms.Form):
    name = forms.CharField(label="نام مجموعه", max_length=100)
    category = forms.ModelChoiceField(label="دستهٔ مجموعه", queryset=Category.objects.filter(allows_parts=True),
                                      empty_label=None)
    photo = PhotoField(label="عکس کامل مجموعه", required=False)
    destination = forms.ChoiceField(label="محل نگهداری", required=False)
    condition = forms.ChoiceField(label="وضعیت طلا", required=False, choices=[
        ("", "بدون تغییر"), ("new", "صفر"), ("used", "کارکرده"),
    ])
    version = forms.CharField(widget=forms.HiddenInput)

    def __init__(self, *args, collection, **kwargs):
        super().__init__(*args, **kwargs)
        first = collection.members[0]
        self.fields["category"].queryset = Category.objects.filter(
            Q(allows_parts=True) | Q(pk=first.category_id)
        )
        self.fields["destination"].choices = [
            ("", "بدون تغییر"), ("unassigned", "بدون محل"),
            *((str(place.pk), f"{place.name} · {place.code}") for place in Location.objects.all()),
        ]
        if not collection.available:
            del self.fields["destination"], self.fields["condition"]

    def clean_name(self):
        name = self.cleaned_data["name"]
        if " · " in name:
            raise ValidationError("نشانهٔ «·» برای جدا کردن نام مجموعه و جزء است.")
        return name
