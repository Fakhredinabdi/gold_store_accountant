from django.db.models import Q, Subquery

from .models import Code, Location, Piece, Receipt
from .presentation import digits, key


def numeric_id(value):
    return value if value.isascii() and value.isdecimal() and len(value) < 19 else None


def inventory_queryset(params, location=None):
    stock = Piece.objects.select_related("category", "location", "group")
    if location is not None:
        stock = stock.filter(location=location, available=True)
    if category_id := numeric_id(params.get("category", "")):
        stock = stock.filter(category_id=category_id)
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
            | Q(available=True, location__isnull=True),
        )
    if term := params.get("q", "").strip()[:100]:
        code_matches = Code.objects.filter(key__contains=key(term)).values("piece_id")
        stock = stock.filter(Q(pk__in=Subquery(code_matches)) | Q(name__icontains=term))
    return stock


def location_queryset(term):
    places = Location.objects.all()
    if term:
        matches = Code.objects.filter(key__contains=key(term)).values("location_id")
        places = places.filter(Q(pk__in=Subquery(matches)) | Q(name__icontains=term))
    return places


def receipt_queryset(params):
    sales = Receipt.objects.select_related("customer")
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
