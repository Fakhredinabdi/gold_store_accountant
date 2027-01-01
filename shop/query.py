from decimal import Decimal
import re

from django.db.models import Count, F, Prefetch, Q, Subquery, Sum
from django.db.models.functions import Coalesce

from .models import Code, Location, Piece, Receipt
from .presentation import PERSIAN, digits, key

INVENTORY_SORTS = {
    "recent": ("آخرین ویرایش", F("last_edit").desc(), "code"),
    "code": ("کد قطعه (صعودی)", "code"),
    "heavy": ("بیشترین وزن", F("net_weight").desc(nulls_last=True), "code"),
    "light": ("کمترین وزن", F("net_weight").asc(nulls_last=True), "code"),
    "oldest": ("قدیمی‌ترین ویرایش", F("last_edit").asc(), "code"),
}


def weight_limit(value):
    normalized = digits(value).replace("٫", ".").replace("٬", "").replace(",", "").strip()
    return Decimal(normalized) if re.fullmatch(r"[0-9]{1,7}(?:\.[0-9]{1,3})?", normalized) else None


def sot_weight(value):
    normalized = digits(value).replace("٬", "").replace(",", "").strip()
    return Decimal(normalized).scaleb(-3) if re.fullmatch(r"[0-9]{1,10}", normalized) else None


def numeric_id(value):
    return value if value.isascii() and value.isdecimal() and len(value) < 19 else None


def inventory_queryset(params, location=None):
    stock = Piece.objects.select_related("category", "location", "group", "intake_batch", "set_revision").prefetch_related(
        Prefetch("group__piece_set", queryset=Piece.objects.filter(available=True).select_related("category"),
                 to_attr="linked_pieces"),
    )
    if location is not None:
        stock = stock.filter(location=location, available=True)
    if category_id := numeric_id(params.get("category", "")):
        stock = stock.filter(Q(category_id=category_id) | Q(component_category_id=category_id))
    if (kind := params.get("kind")) in Piece.Kind.values:
        stock = stock.filter(kind=kind)
    if (condition := params.get("condition")) in {"new", "used"}:
        stock = stock.filter(used=condition == "used")
    if location is None:
        place = params.get("location", "")
        if place == "unassigned":
            stock = stock.filter(available=True, location__isnull=True)
        elif place_id := numeric_id(place):
            stock = stock.filter(location_id=place_id)
        status = params.get("status")
        if status in {"available", "sold"}:
            stock = stock.filter(available=status == "available")
    if params.get("incomplete") == "1":
        stock = stock.filter(
            Q(net_weight__isnull=True) | Q(fee_method="") | Q(fee_amount__isnull=True)
            | (Q(kind=Piece.Kind.COIN) & ~Q(fee_method=Piece.Fee.FIXED))
            | Q(available=True, location__isnull=True),
        )
    if params.get("photo") == "yes":
        stock = stock.exclude(photo="")
    elif params.get("photo") == "no":
        stock = stock.filter(photo="")
    for parameter, lookup in (("min_weight", "net_weight__gte"), ("max_weight", "net_weight__lte")):
        limit = weight_limit(params.get(parameter, ""))
        if limit is not None:
            stock = stock.filter(**{lookup: limit})
    if kind == Piece.Kind.COIN:
        if params.get("coin_variant") == "unweighted":
            stock = stock.filter(net_weight__isnull=True)
        for parameter, lookup in (
            ("weight_sot", "net_weight"), ("min_sot", "net_weight__gte"), ("max_sot", "net_weight__lte"),
        ):
            limit = sot_weight(params.get(parameter, ""))
            if limit is not None:
                stock = stock.filter(**{lookup: limit})
    if term := params.get("q", "").strip()[:100]:
        code_matches = Code.objects.filter(key__contains=key(term)).values("piece_id")
        names = Q(name__icontains=term)
        persian = digits(term).translate(PERSIAN).replace(".", "٫")
        if persian != term:
            names |= Q(name__icontains=persian)
        if Piece.all_objects.filter(set_code__iexact=key(term)).exists():
            stock = stock.filter(set_code__iexact=key(term))
        else:
            stock = stock.filter(Q(pk__in=Subquery(code_matches)) | names)
    ordering = INVENTORY_SORTS.get(params.get("sort"), INVENTORY_SORTS["recent"])
    return stock.annotate(last_edit=Coalesce("modified_at", "created_at")).order_by(*ordering[1:])


def inventory_totals(stock, *, group_sets=False):
    return stock.aggregate(
        count=Count("pk"), weight=Sum("net_weight", default=Decimal(0)),
        missing_weight=Count("pk", filter=Q(net_weight__isnull=True)),
        **({"component_count": Count("set_code")} if group_sets else {}),
    )


def location_queryset(term):
    places = Location.objects.all()
    if term:
        matches = Code.objects.filter(key__contains=key(term)).values("location_id")
        places = places.filter(
            Q(pk__in=Subquery(matches)) | Q(name__icontains=term) | Q(code__icontains=digits(term))
            | Q(color__icontains=term) | Q(size__icontains=term)
        )
    return places


def receipt_queryset(params):
    sales = Receipt.objects.select_related("customer").filter(counter_document__supersession__isnull=True)
    if term := params.get("q", "").strip()[:100]:
        code_pieces = Code.objects.filter(key__contains=key(term)).values("piece_id")
        sales = sales.filter(
            Q(buyer_name__icontains=term) | Q(buyer_national_id__contains=digits(term))
            | Q(lines__piece_id__in=Subquery(code_pieces)),
        ).distinct()
    if params.get("status") == "reversed":
        sales = sales.filter(return_event__isnull=False)
    elif params.get("status") == "valid":
        sales = sales.filter(return_event__isnull=True)
    return sales
