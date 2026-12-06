"""Counter workspace endpoints."""
import json
import uuid
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import Count, DecimalField, ExpressionWrapper, F, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Coalesce
from django.http import Http404, JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from shop.exports import workbook
from shop.models import Code, Customer, Location, Piece
from shop.presentation import digits, jalali_date, key, local_minute, manager, mobile_key
from shop.query import inventory_queryset

from . import counter_forms as forms
from . import counter_services as services
from .access import allowed
from .documents import Document, PanelEvent, PanelStatus

SALE = Document.Direction.SALE


def saved_drafts(request):
    return request.session.get("counter_drafts", {})


def store_draft(request, draft_id, payload, fingerprint=""):
    drafts = saved_drafts(request)
    drafts.pop(str(draft_id), None)
    if len(drafts) >= 8:
        drafts.pop(next(iter(drafts)))
    drafts[str(draft_id)] = {"payload": payload, "review": fingerprint}
    request.session["counter_drafts"] = drafts


def clear_draft(request, draft_id):
    drafts = saved_drafts(request)
    if drafts.pop(str(draft_id), None):
        request.session["counter_drafts"] = drafts


def draft_query(request, draft_id):
    draft = saved_drafts(request).get(str(draft_id))
    if not draft:
        raise Http404
    query = QueryDict(mutable=True)
    query.update(draft["payload"])
    return draft, query


def draft_url(request, token):
    try:
        draft_id = uuid.UUID(token)
        _, query = draft_query(request, draft_id)
    except (ValueError, Http404):
        return ""
    direction = query.get("direction")
    if direction not in Document.Direction.values:
        return ""
    return reverse("accounting:entry", args=[direction]) + f"?draft={draft_id}"


def review_signature(data, priced):
    facts = {
        "document": {field: data[field] for field in (
            "direction", "request_key", "panel", "traded_at", "gram_rate", "adjustment", "description",
        )},
        "customer": [priced.customer.pk, priced.customer.full_name, priced.customer.mobile_key,
                     priced.customer.national_id, priced.customer.birthday],
        "lines": [line.snapshot() for line in priced.lines],
    }
    encoded = json.dumps(facts, cls=DjangoJSONEncoder, sort_keys=True)
    return salted_hmac("kamand-counter-review", encoded, algorithm="sha256").hexdigest()


def include_panel(queryset):
    latest = PanelEvent.objects.filter(document_id=OuterRef("pk")).order_by("-pk")
    return queryset.annotate(
        panel_status=Subquery(latest.values("status")[:1]), profit=Subquery(latest.values("profit")[:1]),
        result_rate=Coalesce(Subquery(latest.values("rate")[:1]), "gram_rate"),
    ).annotate(
        profit_grams=ExpressionWrapper(F("profit") / F("result_rate"), output_field=DecimalField()),
    )


@never_cache
@require_GET
def dashboard(request):
    sale = services.can_post(request.user, SALE)
    buy = services.can_post(request.user, Document.Direction.BUY)
    read = services.can_view(request.user)
    if not (sale or buy or read):
        raise PermissionDenied
    rows = Document.objects.all() if read else Document.objects.filter(actor=request.user)
    pending = include_panel(rows.filter(reversal__isnull=True)).filter(panel_status=PanelStatus.PENDING)
    return render(request, "counter/dashboard.html", {
        "sale": sale, "buy": buy, "read": read, "pending": pending[:6], "pending_count": pending.count(),
    })


def piece_payload(piece):
    return {
        "code": piece.code, "name": piece.name, "kind": piece.kind, "used": piece.used,
        "location": piece.location.name if piece.location else "بدون محل",
        "weight": str(piece.net_weight) if piece.net_weight is not None else "",
        "fee_method": piece.fee_method,
        "fee_amount": str(piece.fee_amount) if piece.fee_amount is not None else "",
        "complete": not any(label in piece.missing for label in ("وزن خالص", "اجرت")),
        "edit": reverse("piece-edit", args=[piece.code]),
    }


def selected_pieces(line_forms):
    codes = {key(form["code"].value() or "") for form in line_forms}
    selected = Code.objects.filter(pk__in=codes, piece__available=True, piece__deleted_at__isnull=True)
    return {match.pk: piece_payload(match.piece) for match in selected.select_related("piece__location")}


@never_cache
@require_GET
def piece_search(request):
    if not services.can_post(request.user, SALE):
        raise PermissionDenied
    term = request.GET.get("q", "").strip()[:100]
    if not term:
        return JsonResponse({"pieces": []})
    exact = Code.objects.filter(pk=key(term), piece__available=True, piece__deleted_at__isnull=True).select_related(
        "piece__location",
    ).first()
    rows = inventory_queryset({"q": term, "status": "available", "sort": "code"})
    if exact:
        rows = rows.exclude(pk=exact.piece_id)
    pieces = ([piece_payload(exact.piece)] if exact else []) + [piece_payload(piece) for piece in rows[:18]]
    return JsonResponse({"pieces": pieces, "exact": exact.piece.code if exact else ""})


@never_cache
@require_GET
def customer_lookup(request):
    if not any(services.can_post(request.user, direction) for direction in Document.Direction.values):
        raise PermissionDenied
    number = mobile_key(request.GET.get("mobile", ""))
    customer = Customer.objects.filter(mobile_key=number).first() if number else None
    if not customer:
        return JsonResponse({"customer": None})
    return JsonResponse({"customer": {
        "full_name": customer.full_name, "mobile": customer.mobile_key,
        "national_id": customer.national_id or "",
        "birthday": jalali_date(customer.birthday) if customer.birthday else "",
    }})


def parse_entry(raw, direction, initial_code=""):
    form = forms.DocumentForm(raw, direction=direction, initial={"request_key": uuid.uuid4()})
    factory = forms.SALE_LINES if direction == SALE else forms.BUY_LINES
    rows = factory(raw, prefix="rows", initial=[{"code": initial_code}] if initial_code and raw is None else None)
    return form, rows


def valid_entry(form, rows):
    valid = form.is_valid()
    if not rows.is_valid() or not valid:
        return None
    return {
        **form.cleaned_data,
        "rows": [row.cleaned_data for row in rows if row.cleaned_data and not row.cleaned_data.get("DELETE")],
    }


def render_entry(request, direction, form, rows):
    sale = direction == SALE
    locations = Location.objects.exists()
    return render(request, "counter/entry.html", {
        "form": form, "rows": rows, "sale": sale, "direction": direction,
        "title": Document.Direction(direction).label, "has_locations": locations,
        "selected_pieces": selected_pieces(rows) if sale else {},
    })


@never_cache
@require_http_methods(["GET", "POST"])
def entry(request, direction):
    if direction not in Document.Direction.values:
        raise Http404
    if not services.can_post(request.user, direction):
        raise PermissionDenied
    raw = None
    if request.method == "POST":
        raw = request.POST
    elif token := request.GET.get("draft"):
        try:
            _, raw = draft_query(request, uuid.UUID(token))
        except ValueError as error:
            raise Http404 from error
        if raw.get("direction") != direction:
            raise Http404
    elif initial_code := request.GET.get("code", "")[:40]:
        initial_code = digits(initial_code)
    else:
        initial_code = ""
    form, rows = parse_entry(raw, direction, initial_code if raw is None else "")
    if request.method != "POST":
        return render_entry(request, direction, form, rows)

    operation = request.POST.get("operation", "review")
    if operation.startswith("piece:"):
        if direction != SALE or not manager(request.user):
            raise PermissionDenied
        code = operation.removeprefix("piece:")[:40]
        match = get_object_or_404(Code, pk=key(code), piece__available=True, piece__deleted_at__isnull=True)
        try:
            draft_id = uuid.UUID(request.POST.get("request_key", ""))
        except ValueError as error:
            raise Http404 from error
        store_draft(request, draft_id, draft_payload(request, direction))
        return redirect(reverse("piece-edit", args=[match.piece.code]) + f"?draft={draft_id}")

    data = valid_entry(form, rows)
    if operation == "preview":
        if data:
            try:
                price = services.quote(data)
            except ValidationError:
                pass
            else:
                return JsonResponse({"amount": str(price.amount), "profit": str(price.profit)})
        return JsonResponse({"amount": None})
    if data:
        try:
            price = services.quote(data)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            store_draft(request, data["request_key"], draft_payload(request, direction), review_signature(data, price))
            return redirect("accounting:review", draft_id=data["request_key"])
    return render_entry(request, direction, form, rows)


def draft_payload(request, direction):
    return {**{k: v for k, v in request.POST.items() if k not in {"csrfmiddlewaretoken", "operation"}},
            "direction": direction}


@never_cache
@require_http_methods(["GET", "POST"])
def review(request, draft_id):
    try:
        existing = services.matching_request(draft_id, request.user)
    except ValidationError as error:
        raise PermissionDenied from error
    if existing:
        return redirect("accounting:document", pk=existing.pk)

    draft, raw = draft_query(request, draft_id)
    direction = raw.get("direction")
    if not services.can_post(request.user, direction):
        raise PermissionDenied
    if not draft["review"]:
        return redirect(draft_url(request, str(draft_id)))
    form, rows = parse_entry(raw, direction)
    data = valid_entry(form, rows)
    back = draft_url(request, str(draft_id))
    if not data:
        return redirect(back)

    def verify(price):
        if not constant_time_compare(draft["review"], review_signature(data, price)):
            raise ValidationError("مشخصات سند پس از بازبینی تغییر کرده است. دوباره سند را مرور کنید.")

    if request.method == "POST":
        try:
            document = services.post(data, request.user, verify_review=verify)
        except ValidationError as error:
            messages.error(request, " ".join(error.messages))
            return redirect(back)
        clear_draft(request, draft_id)
        messages.success(request, "سند ثبت شد.")
        return redirect("accounting:document", pk=document.pk)

    try:
        price = services.quote(data)
        verify(price)
    except ValidationError as error:
        messages.error(request, " ".join(error.messages))
        return redirect(back)
    return render(request, "counter/review.html", {
        "data": data, "price": price, "sale": direction == SALE, "back": back,
        "lines": [(line, line.purchase_weight_at(price.rate, direction)) for line in price.lines],
        "panel_label": dict(forms.panel_choices(direction == SALE))[data["panel"]],
    })


def document_access(user, document):
    return services.can_view(user) or (document.actor_id == user.pk and services.can_post(user, document.direction))


@never_cache
@require_GET
def detail(request, pk):
    document = get_object_or_404(Document.objects.select_related("customer", "reversal__panel_for_reconciliation"), pk=pk)
    if not document_access(request.user, document):
        raise PermissionDenied
    events = list(document.panel_events.select_related("actor"))
    latest = events[0]
    sale = document.direction == SALE
    reversed_doc = hasattr(document, "reversal")
    return render(request, "counter/detail.html", {
        "document": document, "sale": sale, "events": events, "current": latest,
        "lines": [(line, line.purchase_weight_at(document.gram_rate)) for line in document.lines.select_related("document", "piece")],
        "initial_grams": document.initial_profit / document.gram_rate,
        "final_grams": latest.profit / (latest.rate or document.gram_rate),
        "difference": latest.profit - document.initial_profit,
        "can_resolve": not reversed_doc and latest.status == PanelStatus.PENDING and services.can_post(request.user, document.direction),
        "can_reverse": not reversed_doc and services.can_reverse(request.user),
        "reversed_doc": reversed_doc,
    })


@never_cache
@require_GET
def receipt(request, pk):
    document = get_object_or_404(Document, pk=pk)
    if not allowed(request.user, "read_customers", legacy=True):
        raise PermissionDenied
    return render(request, "counter/receipt.html", {
        "document": document, "sale": document.direction == SALE, "lines": document.lines.all(),
    })


@never_cache
@require_http_methods(["GET", "POST"])
def panel(request, pk):
    document = get_object_or_404(Document, pk=pk)
    if not services.can_post(request.user, document.direction):
        raise PermissionDenied
    form = forms.PanelForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            services.resolve(pk, request.user, form.cleaned_data["status"], form.cleaned_data["rate"])
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "وضعیت پنل ثبت شد.")
            return redirect("accounting:document", pk=pk)
    elif request.method == "GET" and (
        hasattr(document, "reversal") or document.panel_events.first().status != PanelStatus.PENDING
    ):
        return redirect("accounting:document", pk=pk)
    return render(request, "counter/action.html", {
        "document": document, "form": form, "title": "تعیین تکلیف پنل", "submit": "ثبت وضعیت پنل",
        "panel_action": True,
    })


@never_cache
@require_http_methods(["GET", "POST"])
def reversal(request, pk):
    if not services.can_reverse(request.user):
        raise PermissionDenied
    document = get_object_or_404(Document, pk=pk)
    sale = document.direction == SALE
    form = forms.ReversalForm(request.POST if request.method == "POST" else None, sale=sale)
    if request.method == "POST" and form.is_valid():
        try:
            services.reverse_document(pk, request.user, reason=form.cleaned_data["reason"],
                                      location=form.cleaned_data.get("location"))
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "سند معکوس ثبت شد.")
            return redirect("accounting:document", pk=pk)
    elif request.method == "GET" and hasattr(document, "reversal"):
        return redirect("accounting:document", pk=pk)
    return render(request, "counter/action.html", {
        "document": document, "form": form, "title": "ثبت سند معکوس", "submit": "تأیید سند معکوس",
        "sale": sale,
    })


def log_queryset(filters):
    rows = include_panel(Document.objects.select_related("reversal"))
    if value := filters.get("start"):
        rows = rows.filter(traded_at__date__gte=value)
    if value := filters.get("end"):
        rows = rows.filter(traded_at__date__lte=value)
    if value := filters.get("customer"):
        rows = rows.filter(Q(customer_name__icontains=value) | Q(customer_mobile__contains=mobile_key(value) or digits(value)))
    if value := filters.get("code"):
        codes = Code.objects.filter(key__contains=key(value)).values("piece_id")
        match = Q(lines__code__icontains=digits(value)) | Q(lines__piece_id__in=Subquery(codes))
        rows = rows.filter(pk__in=Document.objects.filter(match).order_by().values("pk"))
    if value := filters.get("direction"):
        rows = rows.filter(direction=value)
    if value := filters.get("status"):
        rows = rows.filter(panel_status=value)
        if value == PanelStatus.PENDING:
            rows = rows.filter(reversal__isnull=True)
    return rows


@never_cache
@require_GET
def log(request):
    if not services.can_view(request.user):
        raise PermissionDenied
    form = forms.LogFilters(request.GET or None)
    rows = log_queryset(form.cleaned_data) if form.is_valid() else (
        include_panel(Document.objects.select_related("reversal")) if not form.is_bound else include_panel(Document.objects.none())
    )
    export = allowed(request.user, "read_ledger", "export_ledger")
    if request.GET.get("export") == "xlsx":
        if not export:
            raise PermissionDenied
        return workbook("counter-documents.xlsx", "لاگ معاملات",
                        ("سند", "تاریخ", "عملیات", "مشتری", "مبلغ قطعی (تومان)", "وضعیت پنل", "سود (تومان)", "معکوس"),
                        ((d.code, f"{jalali_date(d.traded_at)} {local_minute(d.traded_at)}", d.get_direction_display(),
                          d.customer_name, d.amount, PanelStatus(d.panel_status).label,
                          0 if hasattr(d, "reversal") else d.profit, "بله" if hasattr(d, "reversal") else "")
                         for d in rows.iterator()))
    totals = rows.filter(reversal__isnull=True).aggregate(
        total_profit=Sum("profit", default=Decimal(0)), total_grams=Sum("profit_grams", default=Decimal(0)), count=Count("pk"),
    )
    params = request.GET.copy()
    params.pop("page", None)
    return render(request, "counter/log.html", {
        "form": form, "page": Paginator(rows, 25).get_page(request.GET.get("page")),
        "totals": totals, "can_export": export, "export_query": params.urlencode(),
    })
