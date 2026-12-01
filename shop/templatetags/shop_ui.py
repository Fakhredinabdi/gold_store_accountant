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
