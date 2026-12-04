from decimal import Decimal

from django import template

from shop.presentation import PERSIAN, jalali_date, local_minute

register = template.Library()


@register.filter
def fa(value):
    return str(value).translate(PERSIAN)


@register.filter
def toman(value):
    return f"{int(value):,}".translate(PERSIAN).replace(",", "٬")


@register.filter
def weight(value):
    if value is None:
        return "—"
    return f"{value:.3f}".translate(PERSIAN).replace(".", "٫")


@register.filter
def amount(value):
    if value is None:
        return "—"
    return format(value.normalize(), "f").translate(PERSIAN).replace(".", "٫")


@register.filter
def jalali(value):
    return jalali_date(value).translate(PERSIAN) if value else "—"


@register.filter
def minute(value):
    return local_minute(value).translate(PERSIAN) if value else "—"


@register.simple_tag(takes_context=True)
def page_query(context, number):
    query = context["request"].GET.copy()
    query["page"] = number
    return query.urlencode()


@register.filter
def grams(value):
    return weight(Decimal(value) / 1000)


@register.filter
def absolute(value):
    return abs(value)


@register.filter
def fee(piece):
    from shop.presentation import fee_label
    return fee_label(piece)


@register.simple_tag(takes_context=True)
def category_query(context, category_id):
    query = context["request"].GET.copy()
    query.pop("page", None)
    if query.get("q"):
        query["match"] = "list"
    query["category"] = category_id
    return query.urlencode()


@register.filter
def audit_action(value):
    return {
        "intake": "ثبت قطعه", "edit": "ویرایش قطعه", "location": "ثبت یا ویرایش محل",
        "alias": "افزودن نام مستعار", "bind": "اتصال", "detach": "قطع اتصال", "move": "انتقال", "sale": "فروش",
        "return": "برگشت فروش", "insert": "ثبت", "update": "ویرایش", "delete": "حذف",
    }.get(value, value)


@register.filter
def audit_field(value):
    return {
        "alias": "کد جایگزین", "code": "کد", "name": "نام", "category_id": "شناسهٔ دسته", "photo": "فایل عکس",
        "net_weight": "وزن خالص", "non_gold_weight": "وزن غیرطلا", "fee_method": "روش اجرت",
        "fee_amount": "مقدار اجرت", "location_id": "شناسهٔ محل", "group_id": "شناسهٔ اتصال",
        "available": "وضعیت فروش", "kind": "نوع محل", "color": "رنگ", "size": "اندازه", "side": "سمت",
        "deleted_at": "وضعیت ثبت",
    }.get(value, value)


@register.filter
def audit_value(value, field):
    if field == "deleted_at":
        return "حذف‌شده" if value else "فعال"
    if value is None or value == "":
        return "—"
    if field == "available":
        return "موجود" if value else "فروخته‌شده"
    if field == "fee_method":
        return {"percent": "درصد ارزش طلا", "per_gram": "تومان / گرم", "fixed": "تومان / قطعه"}.get(value, value)
    if field in {"kind", "side"}:
        return {"mannequin": "مانکن", "safe": "گاوصندوق", "left": "چپ", "right": "راست"}.get(value, value)
    if field in {"net_weight", "non_gold_weight"}:
        return f"{weight(Decimal(str(value)))} گرم"
    if field == "fee_amount":
        return amount(Decimal(str(value)))
    return value
