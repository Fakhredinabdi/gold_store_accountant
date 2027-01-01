"""Counter workspace endpoints."""
import json
import uuid
from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.core.paginator import Paginator
from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import Q, Sum
from django.http import Http404, JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from shop.exports import workbook
from shop.services import is_set_code
from shop.models import Code, Customer, Location, Piece, percent_fee_weight
from shop.presentation import PERSIAN, jalali_birthday, jalali_date, key, local_minute, manager, mobile_key
from shop.query import inventory_queryset
from shop.views import inventory_context, locations_context

from . import counter_forms as forms
from . import counter_reports as reports
from . import counter_services as services
from .access import allowed
from .attachments import files_for, read_attachment
from .counter_report_views import STORE_HEADINGS, document_rows, export_allowed
from .documents import Document, DocumentRevision, Expense, IntakePhoto, PanelStatus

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
    if previous := query.get("previous"):
        return reverse("accounting:edit", args=[int(previous)]) + f"?draft={draft_id}" if previous.isdecimal() else ""
    return reverse("accounting:entry", args=[direction]) + f"?draft={draft_id}"


def review_signature(data, priced, revision=None):
    facts = {
        "document": {field: data[field] for field in (
            "direction", "request_key", "panel", "traded_at", "gram_rate", "adjustment", "description",
        )},
        "customer": [priced.customer.pk, priced.customer.full_name, priced.customer.mobile_key,
                     priced.customer.national_id, priced.customer.birthday],
        "lines": [(line.piece.pk if line.piece else None, line.snapshot()) for line in priced.lines],
    }
    if priced.debt_amount:
        facts["debt_amount"] = priced.debt_amount
    if revision:
        facts["revision"] = [revision.previous.pk, revision.panel.pk, revision.status, revision.rate,
                             data["reason"], sorted((index, line.pk) for index, line in revision.kept.items()),
                             sorted((piece, place.pk) for piece, place in revision.restock.items()),
                             sorted(revision.removed)]
    encoded = json.dumps(facts, cls=DjangoJSONEncoder, sort_keys=True)
    return salted_hmac("kamand-counter-review", encoded, algorithm="sha256").hexdigest()


@never_cache
@require_GET
def dashboard(request):
    sale = services.can_post(request.user, SALE)
    buy = services.can_post(request.user, Document.Direction.BUY)
    read = services.can_view(request.user)
    if not (sale or buy or read):
        raise PermissionDenied
    rows = Document.objects.all() if read else Document.objects.filter(actor=request.user)
    rows = rows.filter(log_exclusion__isnull=True)
    pending = reports.include_panel(rows.filter(supersession__isnull=True).select_related("revision")).filter(
        Q(panel_status=PanelStatus.PENDING, reversal__isnull=True) | Q(panel_status=PanelStatus.MATCH),
    )
    start, end = reports.date_window({})
    today = reports.documents(dict(start=start, end=end), rows)
    return render(request, "counter/dashboard.html", {
        "sale": sale, "buy": buy, "read": read, "pending": pending[:6], "pending_count": pending.count(),
        "totals": reports.store_totals(today),
    })


def piece_payload(piece, retained=None):
    photos = []
    if piece.photo:
        def add_photo(label, prefix=""):
            photos.append({"label": label, "thumb": reverse("photo", args=[piece.code, prefix + "thumb"]),
                           "preview": reverse("photo", args=[piece.code, prefix + "preview"])})
        shared = piece.set_photo
        if shared and piece.photo.name == shared.name:
            add_photo("عکس مجموعه")
        else:
            add_photo("عکس قطعه")
            if shared:
                add_photo("عکس مجموعه", "set-")
    source = retained or piece
    if retained:
        weighted = (percent_fee_weight(source.net_weight, source.fee_amount)
                    if source.kind == Piece.Kind.GOLD and source.fee_method == Piece.Fee.PERCENT else None)
        location = retained.location_name
    else:
        weighted = piece.weight_with_fee
        location = piece.location.name if piece.location else ""
    return {
        "photos": photos,
        "code": piece.code, "name": retained.piece_name if retained else piece.name,
        "kind": source.kind, "used": source.used, "location": location or "بدون محل",
        "weight": str(source.net_weight) if source.net_weight is not None else "",
        "weight_with_fee": str(weighted) if weighted is not None else "",
        "fee_method": source.fee_method,
        "fee_amount": str(source.fee_amount) if source.fee_amount is not None else "",
        "complete": retained is not None or not any(label in piece.missing for label in ("وزن خالص", "اجرت")),
        "edit": reverse("piece-edit", args=[piece.code]),
    }


def selected_pieces(line_forms, previous=None):
    codes = {key(form["code"].value() or "") for form in line_forms}
    retained = {line.piece_id: line for line in previous.lines.all()} if previous else {}
    available = Q(piece__available=True) | Q(piece_id__in=retained)
    selected = Code.objects.filter(available, pk__in=codes, piece__deleted_at__isnull=True)
    return {match.pk: piece_payload(match.piece, retained.get(match.piece_id))
            for match in selected.select_related("piece__location", "piece__intake_batch", "piece__set_revision")}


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
    whole_set = is_set_code(term)
    if whole_set:
        exact = None
    rows = inventory_queryset({"q": term, "status": "available", "sort": "code"})
    kind = request.GET.get("kind")
    if kind in Piece.Kind.values:
        rows = rows.filter(kind=kind)
    wrong = exact and kind in Piece.Kind.values and exact.piece.kind != kind
    if exact and not wrong:
        rows = rows.exclude(pk=exact.piece_id)
    pieces = ([piece_payload(exact.piece)] if exact and not wrong else []) + [piece_payload(piece) for piece in rows[:40 if whole_set else 18]]
    return JsonResponse({"pieces": pieces, "exact": exact.piece.code if exact and not wrong else "",
                         "different_kind": piece_payload(exact.piece) if wrong else None})


@never_cache
@require_GET
def piece_picker(request):
    if not services.can_post(request.user, SALE):
        raise PermissionDenied
    if request.GET.get("browse") == "stands":
        return render(request, "shop/location_browser.html", locations_context(request, picker=True))
    context = inventory_context(request, picker=True)
    if not context["grouped_coins"]:
        for piece in context["page"]:
            piece.picker_payload = json.dumps(piece_payload(piece), ensure_ascii=False)
    return render(request, "counter/piece_picker.html", context)


@never_cache
@require_http_methods(["GET", "POST"])
def piece_picker_page(request, draft_id):
    _, raw = draft_query(request, draft_id)
    if raw.get("direction") != SALE:
        raise Http404
    previous = get_object_or_404(Document, pk=raw["previous"], direction=SALE) if raw.get("previous") else None
    if not (services.can_reverse(request.user) if previous else services.can_post(request.user, SALE)):
        raise PermissionDenied
    if previous and (hasattr(previous, "supersession") or hasattr(previous, "reversal")):
        return redirect("accounting:document", pk=previous.pk)
    back = draft_url(request, str(draft_id))
    if request.method == "POST":
        piece = Piece.objects.filter(code=request.POST.get("code", "")[:40], available=True).first()
        rows = forms.SALE_LINES(raw, prefix="rows")
        if not piece:
            messages.error(request, "این قطعه دیگر در موجودی قابل انتخاب نیست.")
        elif not rows.management_form.is_valid():
            return redirect(back)
        else:
            active = [row for row in rows if not row.fields["DELETE"].clean(row["DELETE"].value())]
            codes = {key(row["code"].value() or "") for row in active}
            blank = next((row for row in active if not row["code"].value()), None)
            if Code.objects.filter(pk__in=codes, piece=piece).exists():
                messages.info(request, "این قطعه قبلاً انتخاب شده است.")
            elif blank is None and (len(active) >= rows.max_num or len(rows) >= rows.absolute_max):
                messages.error(request, "حداکثر ۴۰ قطعه در هر سند قابل ثبت است.")
            else:
                prefix = blank.prefix if blank else f"rows-{len(rows)}"
                if blank is None:
                    raw["rows-TOTAL_FORMS"] = str(len(rows) + 1)
                raw[f"{prefix}-kind"] = piece.kind
                raw[f"{prefix}-code"] = piece.code
                store_draft(request, draft_id, raw.dict())
                messages.success(request, "قطعه به فرم فروش اضافه شد.")
                return redirect(back)
    return render(request, "counter/piece_picker_page.html", {
        **inventory_context(request, picker=True), "picker_page": True, "back": back,
    })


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
        "birthday": jalali_birthday(customer.birthday),
    }})


def parse_entry(raw, direction, initial_piece=None, previous=None, *, legacy_sale=False, whole_set=False, files=None):
    initial = {"request_key": uuid.uuid4()}
    lines = None
    if previous:
        current = services.latest_panel(previous)
        initial.update(
            mobile=previous.customer_mobile, full_name=previous.customer_name if previous.customer_id else "", national_id=previous.customer_national_id,
            birthday=jalali_birthday(previous.customer_birthday),
            traded_date=jalali_date(previous.traded_at), traded_time=local_minute(previous.traded_at),
            description=previous.description, gram_rate=previous.gram_rate, adjustment=previous.adjustment,
            panel=current.status if current.status != PanelStatus.MATCH else PanelStatus.PENDING, panel_rate=current.rate,
        )
        if raw is None:
            lines = []
            for line in previous.lines.select_related("piece__category"):
                fields = {"kind": line.kind}
                if direction == SALE:
                    fields.update(code=line.piece.code if line.piece else line.code,
                                  sale_price=services.whole(line.amount))
                else:
                    location = Code.objects.filter(pk=key(line.location_code), location__deleted_at__isnull=True).first()
                    if line.piece:
                        fields.update(used=line.piece.used, non_gold_weight=line.piece.non_gold_weight,
                                      fee_method=line.piece.fee_method, fee_amount=line.piece.fee_amount)
                    fields.update(previous_line=line.pk, name=line.piece_name, net_weight=line.net_weight,
                                  purchase_price=services.whole(line.amount) if line.kind == Piece.Kind.GOLD else None, entered_weight=line.entered_weight, coin_adjustment=line.coin_adjustment,
                                  intake=bool(line.piece_id), category=line.piece.category_id if line.piece else None,
                                  location=location.location_id if location else None)
                lines.append(fields)
    elif initial_piece:
        items = [initial_piece]
        if whole_set and direction == SALE and initial_piece.intake_batch_id and initial_piece.intake_batch.is_set:
            items = initial_piece.intake_batch.pieces.filter(available=True).order_by("pk")
        lines = [{"code": item.code, "kind": item.kind} for item in items]
    if previous and direction == SALE:
        initial["debt_amount"] = previous.debt_amount
    form = forms.DocumentForm(raw, direction=direction, correction=bool(previous), initial=initial)
    factory = forms.BUY_LINES
    if direction == SALE:
        factory = forms.LEGACY_SALE_LINES if legacy_sale else forms.SALE_LINES
    rows = factory(raw, files=files, prefix="rows", initial=lines)
    return form, rows


def legacy_sale_draft(raw):
    line_fields = {name.rsplit("-", 1)[-1] for name in raw if name.startswith("rows-")}
    return "sale_price" not in line_fields and bool({"entered_weight", "coin_adjustment"} & line_fields)


def upgrade_sale_draft(raw, previous):
    if not legacy_sale_draft(raw):
        return raw
    form, rows = parse_entry(raw, SALE, previous=previous, legacy_sale=True)
    try:
        rate = form.fields["gram_rate"].clean(raw.get("gram_rate"))
    except ValidationError:
        return raw
    if not rate:
        return raw
    updated = raw.copy()
    pieces = selected_pieces(rows, previous)
    for row in rows:
        if not row.is_valid() or row.cleaned_data.get("DELETE"):
            continue
        data = row.cleaned_data
        piece = pieces.get(key(data["code"]))
        if not piece:
            continue
        if piece["kind"] == Piece.Kind.COIN and piece["weight"] and data["coin_adjustment"] is not None:
            amount = Decimal(piece["weight"]) * rate + data["coin_adjustment"]
        elif piece["kind"] == Piece.Kind.GOLD and data["entered_weight"] is not None:
            amount = data["entered_weight"] * rate
        else:
            continue
        updated[f"{row.prefix}-sale_price"] = str(services.whole(amount))
    return updated


def valid_entry(form, rows):
    valid = form.is_valid()
    if not rows.is_valid() or not valid:
        return None
    return {
        **form.cleaned_data,
        "rows": [row.cleaned_data for row in rows if row.cleaned_data and not row.cleaned_data.get("DELETE")],
    }


def render_entry(request, direction, form, rows, previous=None, dependency=None):
    sale = direction == SALE
    locations = Location.objects.exists()
    pieces = selected_pieces(rows, previous) if sale else {}
    if sale:
        for row in rows:
            row.piece_info = pieces.get(key(row["code"].value() or ""))
        if not previous:
            last_rate = Document.active().order_by("-created_at", "-pk").values_list("gram_rate", flat=True).first()
            if last_rate is not None:
                reference = f"{last_rate:,.0f}".translate(PERSIAN).replace(",", "٬")
                form.fields["gram_rate"].widget.attrs["placeholder"] = f"نرخ معاملهٔ قبلی: {reference}"
    return render(request, "counter/entry.html", {
        "form": form, "rows": rows, "sale": sale, "direction": direction,
        "title": f"ویرایش {previous.code}" if previous else Document.Direction(direction).label,
        "has_locations": locations, "previous": previous, "dependency": dependency,
        "next": return_path(request, form.data.get("next")),
        "selected_pieces": pieces,
    })


@never_cache
@require_http_methods(["GET", "POST"])
def entry(request, direction):
    if direction not in Document.Direction.values:
        raise Http404
    if not services.can_post(request.user, direction):
        raise PermissionDenied
    return entry_form(request, direction)


@never_cache
@require_http_methods(["GET", "POST"])
def edit(request, pk):
    if not services.can_reverse(request.user):
        raise PermissionDenied
    previous = get_object_or_404(Document, pk=pk)
    if hasattr(previous, "supersession"):
        return redirect("accounting:document", pk=previous.supersession.document_id)
    if hasattr(previous, "reversal"):
        return redirect("accounting:document", pk=pk)
    return entry_form(request, previous.direction, previous)


def entry_form(request, direction, previous=None):
    raw = None
    initial_piece = None
    if request.method == "POST":
        raw = request.POST
    elif token := request.GET.get("draft"):
        try:
            _, raw = draft_query(request, uuid.UUID(token))
        except ValueError as error:
            raise Http404 from error
        if raw.get("direction") != direction:
            raise Http404
        if raw.get("previous", "") != (str(previous.pk) if previous else ""):
            raise Http404
        if direction == SALE:
            raw = upgrade_sale_draft(raw, previous)
    elif code := request.GET.get("code", "")[:40]:
        if direction == SALE and request.GET.get("set") == "1":
            initial_piece = Piece.objects.filter(set_code__iexact=key(code), available=True).order_by("pk").first()
        if not initial_piece:
            record = Code.objects.filter(pk=key(code), piece__available=True, piece__deleted_at__isnull=True).select_related("piece").first()
            initial_piece = record.piece if record else None
    form, rows = parse_entry(raw, direction, initial_piece, previous, whole_set=request.GET.get("set") == "1",
                             files=request.FILES if request.method == "POST" and direction != SALE else None)
    if request.method != "POST":
        return render_entry(request, direction, form, rows, previous)

    operation = request.POST.get("operation", "review")
    if operation == "pick" and direction == SALE:
        try:
            draft_id = uuid.UUID(request.POST.get("request_key", ""))
        except ValueError as error:
            raise Http404 from error
        store_draft(request, draft_id, draft_payload(request, direction, previous))
        return redirect("accounting:piece-picker-page", draft_id=draft_id)
    if operation.startswith("piece:"):
        if direction != SALE or not manager(request.user):
            raise PermissionDenied
        code = operation.removeprefix("piece:")[:40]
        match = get_object_or_404(Code, pk=key(code), piece__available=True, piece__deleted_at__isnull=True)
        try:
            draft_id = uuid.UUID(request.POST.get("request_key", ""))
        except ValueError as error:
            raise Http404 from error
        store_draft(request, draft_id, draft_payload(request, direction, previous))
        return redirect(reverse("piece-edit", args=[match.piece.code]) + f"?draft={draft_id}")

    data = valid_entry(form, rows)
    if operation == "preview":
        if data:
            try:
                price, _ = price_entry(data, previous)
            except ValidationError:
                pass
            else:
                preview = {"amount": str(price.amount), "profit": format(price.profit, "f")}
                if direction == SALE:
                    preview.update(
                        sold_grams=format(price.sold_grams, "f"),
                        profit_grams=format(price.grams, "f"),
                        debt_grams=format(price.debt_grams, "f"),
                        received_amount=str(price.received_amount),
                    )
                return JsonResponse(preview)
        return JsonResponse({"amount": None})
    if direction != SALE:
        stage_photos(request.user, rows)
        if any(rows.errors):
            data = None
    dependency = None
    if data:
        try:
            price, revision = price_entry(data, previous)
        except ValidationError as error:
            form.add_error(None, error)
            dependency = error_link(error)
        else:
            payload = draft_payload(request, direction, previous)
            for row in rows:
                if staged := row.cleaned_data.get("staged"):
                    payload[row.add_prefix("staged")] = str(staged)
            store_draft(request, data["request_key"], payload,
                        review_signature(data, price, revision))
            return redirect("accounting:review", draft_id=data["request_key"])
    return render_entry(request, direction, form, rows, previous, dependency)


def stage_photos(actor, rows):
    """Retain valid images through validation errors and review, without creating inventory."""
    IntakePhoto.objects.filter(created_at__lt=timezone.now() - timedelta(days=1)).delete()
    for row in rows:
        values = row.cleaned_data
        if not values.get("intake") or values.get("DELETE"):
            continue
        token = values.get("staged")
        if photo := values.get("photo"):
            photo.seek(0)
            token = IntakePhoto.objects.create(actor=actor, name=photo.name, content=photo.read()).pk
            row.data = row.data.copy()
            row.data[row.add_prefix("staged")] = str(token)
            values["staged"] = token
        elif token and not IntakePhoto.objects.filter(actor=actor, pk=token).exists():
            row.add_error("photo", "عکس منقضی شده است. دوباره عکس را انتخاب کنید.")
            row.data = row.data.copy()
            row.data.pop(row.add_prefix("staged"), None)


def price_entry(data, previous):
    return services.revision_quote(previous, data) if previous else (services.quote(data), None)


def return_path(request, fallback=""):
    return reports.workspace_return(request.GET.get("next") or request.POST.get("next") or fallback)


def document_url(pk, next_url):
    path = reverse("accounting:document", args=[pk])
    return path + "?" + urlencode({"next": next_url}) if next_url else path


def error_link(error):
    params = error.error_list[0].params or {}
    if document := params.get("document"):
        return reverse("accounting:document", args=[document])
    if receipt := params.get("receipt"):
        return reverse("receipt", args=[receipt])
    return ""


def draft_payload(request, direction, previous=None):
    return {**{k: v for k, v in request.POST.items() if k not in {"csrfmiddlewaretoken", "operation"}},
            "direction": direction, "previous": str(previous.pk) if previous else "",
            "next": reports.workspace_return(request.GET.get("next") or request.POST.get("next"))}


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
    previous = get_object_or_404(Document, pk=raw["previous"]) if raw.get("previous") else None
    if not (services.can_reverse(request.user) if previous else services.can_post(request.user, direction)):
        raise PermissionDenied
    if not draft["review"]:
        return redirect(draft_url(request, str(draft_id)))
    legacy = direction == SALE and legacy_sale_draft(raw)
    form, rows = parse_entry(raw, direction, previous=previous, legacy_sale=legacy)
    data = valid_entry(form, rows)
    back = draft_url(request, str(draft_id))
    if not data:
        return redirect(back)

    staged_ids = []
    for row in data["rows"]:
        if row.get("intake") and row.get("staged"):
            image = IntakePhoto.objects.filter(actor=request.user, pk=row["staged"]).first()
            if not image:
                messages.error(request, "عکس منقضی شده است. دوباره عکس را انتخاب کنید.")
                return redirect(back)
            row["photo"] = ContentFile(bytes(image.content), name=image.name)
            staged_ids.append(image.pk)

    def verify(price, revision=None):
        if not constant_time_compare(draft["review"], review_signature(data, price, revision)):
            raise ValidationError("مشخصات سند پس از بازبینی تغییر کرده است. دوباره سند را مرور کنید.")

    if request.method == "POST":
        try:
            document = services.post(
                data, request.user, verify_review=verify, previous_id=previous.pk if previous else None,
                attachment=read_attachment(request) if request.FILES else None,
            )
        except ValidationError as error:
            messages.error(request, " ".join(error.messages))
            return redirect(back)
        IntakePhoto.objects.filter(pk__in=staged_ids).delete()
        clear_draft(request, draft_id)
        messages.success(request, "سند ثبت شد.")
        return redirect(document_url(document.pk, reports.workspace_return(raw.get("next"))))

    try:
        price, revision = price_entry(data, previous)
        verify(price, revision)
    except ValidationError as error:
        messages.error(request, " ".join(error.messages))
        return redirect(back)
    return render(request, "counter/review.html", {
        "data": data, "price": price, "sale": direction == SALE, "back": back,
        "lines": [(line, line.purchase_weight_at(price.rate, direction)) for line in price.lines],
        "panel_label": PanelStatus(revision.status).label if revision else dict(forms.panel_choices(direction == SALE))[data["panel"]],
        "previous": previous, "revision": revision,
    })


def document_access(user, document):
    return services.can_view(user) or (document.actor_id == user.pk and services.can_post(user, document.direction))


@never_cache
@require_http_methods(["GET", "POST"])
def detail(request, pk):
    document = get_object_or_404(Document.objects.select_related(
        "customer", "revision", "supersession", "reversal__panel_for_reconciliation",
    ), pk=pk)
    if not document_access(request.user, document):
        raise PermissionDenied
    can_attach = services.can_post(request.user, document.direction)
    if request.method == "POST":
        if not can_attach:
            raise PermissionDenied
        try:
            document.transactionattachment_set.create(actor=request.user, **read_attachment(request))
            messages.success(request, "فاکتور ذخیره شد.")
        except ValidationError as error:
            messages.error(request, " ".join(error.messages))
        return redirect("accounting:document", pk=pk)
    attachments = files_for(document)
    if not allowed(request.user, "read_ledger", "read_evidence"):
        attachments = attachments.filter(Q(actor=request.user) | Q(document__actor=request.user)) if can_attach else []
    events = list(document.panel_events.select_related("actor", "execution__document"))
    latest = events[0]
    sale = document.direction == SALE
    reversed_doc = hasattr(document, "reversal")
    matching = services.needs_match(document, latest)
    superseded = hasattr(document, "supersession")
    root = document.revision.root_id if hasattr(document, "revision") else document.pk
    next_url = return_path(request)
    history = DocumentRevision.objects.filter(root_id=root).select_related(
        "document__revision", "previous__revision",
    ).order_by("-pk")
    return render(request, "counter/detail.html", {
        "attachments": attachments, "can_attach": can_attach,
        "document": document, "sale": sale, "events": events, "current": latest,
        "lines": [(line, line.purchase_weight_at(document.gram_rate)) for line in document.lines.select_related("document", "piece")],
        "initial_grams": document.initial_profit / document.gram_rate,
        "final_grams": latest.profit / (latest.rate or document.gram_rate),
        "difference": latest.profit - document.initial_profit,
        "can_resolve": not superseded and (
            (not reversed_doc and latest.status == PanelStatus.PENDING and services.can_post(request.user, document.direction))
            or (matching and services.can_reverse(request.user))
        ),
        "can_reverse": not reversed_doc and not superseded and services.can_reverse(request.user),
        "reversed_doc": reversed_doc, "superseded": superseded, "history": history,
        "matching": matching,
        "next": next_url,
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
    latest = services.latest_panel(document)
    matching = services.needs_match(document, latest)
    reversed_doc = hasattr(document, "reversal")
    next_url = return_path(request)
    if not (services.can_reverse(request.user) if matching or reversed_doc else services.can_post(request.user, document.direction)):
        raise PermissionDenied
    form = forms.PanelForm(request.POST if request.method == "POST" else None, matching=matching, reversed_doc=reversed_doc)
    if request.method == "POST" and form.is_valid():
        try:
            services.resolve(pk, request.user, form.cleaned_data["status"], form.cleaned_data["rate"],
                             reference=form.cleaned_data.get("reference", ""), note=form.cleaned_data.get("note", ""))
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "وضعیت پنل ثبت شد.")
            return redirect(document_url(pk, next_url))
    elif request.method == "GET" and (
        (not matching and latest.status != PanelStatus.PENDING) or hasattr(document, "supersession")
    ):
        return redirect(document_url(pk, next_url))
    return render(request, "counter/action.html", {
        "document": document, "form": form, "title": "تطبیق پنل" if matching else "تعیین تکلیف پنل",
        "submit": "ثبت وضعیت پنل", "panel_action": True, "next": next_url,
    })


@never_cache
@require_http_methods(["GET", "POST"])
def reversal(request, pk):
    if not services.can_reverse(request.user):
        raise PermissionDenied
    document = get_object_or_404(Document, pk=pk)
    sale = document.direction == SALE
    next_url = return_path(request)
    dependency = ""
    form = forms.ReversalForm(request.POST if request.method == "POST" else None, sale=sale)
    if request.method == "POST" and form.is_valid():
        try:
            services.reverse_document(pk, request.user, reason=form.cleaned_data["reason"],
                                      location=form.cleaned_data.get("location"))
        except ValidationError as error:
            form.add_error(None, error)
            dependency = error_link(error)
        else:
            messages.success(request, "سند معکوس ثبت شد.")
            return redirect(document_url(pk, next_url))
    elif request.method == "GET" and (hasattr(document, "reversal") or hasattr(document, "supersession")):
        return redirect(document_url(pk, next_url))
    return render(request, "counter/action.html", {
        "document": document, "form": form, "title": "ابطال و ثبت سند معکوس", "submit": "تأیید ابطال",
        "sale": sale, "next": next_url, "dependency": dependency,
    })


def log_queryset(filters):
    return reports.documents(filters)


@never_cache
@require_GET
def log(request):
    if not services.can_view(request.user):
        raise PermissionDenied
    form = forms.LogFilters(request.GET)
    valid = form.is_valid()
    rows = log_queryset(form.cleaned_data) if valid else reports.documents({}, Document.objects.none())
    export = export_allowed(request.user)
    if request.GET.get("export") == "xlsx":
        if not export:
            raise PermissionDenied
        return workbook("counter-documents.xlsx", "معاملات", STORE_HEADINGS, document_rows(rows))
    params = request.GET.copy()
    params.pop("page", None)
    params.pop("export", None)
    back = return_path(request)
    page = Paginator(rows, 25).get_page(request.GET.get("page"))
    next_url = back or request.get_full_path()
    active_filters = []
    for field in form:
        if not field.value() or field.name in ("start", "end"):
            continue
        choices = dict(getattr(field.field, "choices", ()))
        active_filters.append(choices.get(field.value(), f"{field.label} · {field.value()}"))
    if form["start"].value() or form["end"].value():
        active_filters.insert(0, f"{form['start'].value() or 'ابتدا'} تا {form['end'].value() or 'امروز'}")
    return render(request, "counter/log.html", {
        "form": form, "page": page, "next": next_url, "back": back,
        "totals": reports.store_totals(rows), "can_export": export, "export_query": params.urlencode(),
        "can_edit": services.can_reverse(request.user),
        "active_filters": active_filters,
    })


@never_cache
@require_http_methods(["GET", "POST"])
def expenses(request):

    if not manager(request.user):
        raise PermissionDenied
    form = forms.ExpenseForm(request.POST if request.method == "POST" else None,
                             initial={"request_key": uuid.uuid4()})
    if form.is_valid():
        values = form.cleaned_data.copy()
        Expense.objects.get_or_create(request_key=values.pop("request_key"), defaults=dict(actor=request.user, **values))
        messages.success(request, "هزینه ثبت شد.")
        return redirect("accounting:expenses")
    rows = Expense.objects.order_by("-created_at", "-pk")
    return render(request, "counter/expenses.html", {
        "form": form, "total": rows.aggregate(total=Sum("amount"))["total"] or 0,
        "page": Paginator(rows, 30).get_page(request.GET.get("page")),
    })
