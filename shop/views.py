import io
import json
import re
import uuid
from functools import wraps
from hashlib import sha256
from urllib.parse import urlencode

import qrcode
from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.core import signing
from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, F, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.http import FileResponse, Http404, JsonResponse
from django.utils.cache import get_conditional_response
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounting import customer_audit, debts
from accounting.models import CustomerRemoval
from accounting.documents import Document
from accounting.vault_models import VaultAccount, VaultEvent
from accounting.access import allowed, audit, can_manage_customer_club, can_read_customer_club, is_owner, owner_id, require

from . import services
from .collections import SetCard, collection_page
from .forms import (
    AliasForm, CategoryForm, CheckoutForm, ClubCustomerForm, LocationForm, MoveForm,
    CollectionForm, ComponentForm, PartForms, PieceForm, PieceIntakeForm, ReverseForm, StaffCreateForm,
)
from .inventory_audit import audited
from .models import (
    Category, Customer, IntakeBatch, IntakePreference, InventoryEvent, Location, Movement, Observation,
    Piece, Receipt, RemovalBatch, Stocktake,
)
from .photos import download_raw, render_photo
from .presentation import PERSIAN, digits, jalali_birthday, jalali_date, key, local_minute, manager, mobile_key
from .query import (
    INVENTORY_SORTS, inventory_queryset, inventory_totals, location_queryset, numeric_id, receipt_queryset,
    sot_weight, weight_limit,
)

INVENTORY_FILTERS = (
    "sort", "kind", "category", "location", "status", "condition", "photo", "min_weight", "max_weight",
    "weight_sot", "min_sot", "max_sot", "incomplete", "view", "coin_view", "coin_variant",
)
REMOVAL_SALT = "shop.coin-removal"


def manager_required(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not manager(request.user):
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapped


def by_code(code, kind=None):
    found = services.resolve_code(code)
    if not found:
        raise Http404
    target = found.piece if kind == "piece" else found.location if kind == "location" else found.piece or found.location
    if target is None:
        raise Http404
    return target


def detail_redirect(target):
    return redirect("piece" if isinstance(target, Piece) else "location", code=target.code)


def form_page(request, form, title, submit="ذخیره", **context):
    return render(request, "shop/form.html", {"form": form, "title": title, "submit": submit, **context})


def page_for(request, rows, size=24):
    return Paginator(rows, size).get_page(request.GET.get("page"))


def inventory_weights(params):
    weight_keys = {"min_weight": weight_limit, "max_weight": weight_limit}
    if params.get("kind") == Piece.Kind.COIN:
        weight_keys.update(weight_sot=sot_weight, min_sot=sot_weight, max_sot=sot_weight)
    weights = {name: parse(params.get(name, "")) for name, parse in weight_keys.items()}
    invalid_weight = any(params.get(name) and value is None for name, value in weights.items())
    invalid_range = any(
        weights.get(low) is not None and weights.get(high) is not None and weights[low] > weights[high]
        for low, high in (("min_weight", "max_weight"), ("min_sot", "max_sot"))
    )
    return weights, invalid_weight or invalid_range


def inventory_controls(request, *, picker=False):
    params = request.GET
    selection = params.get("sort")
    kind = params.get("kind") if params.get("kind") in Piece.Kind.values else ""
    weights, invalid_weight = inventory_weights(params)
    filters = {name: params[name] for name in INVENTORY_FILTERS if params.get(name)}
    row_view = params.get("view") == "rows"
    kinds = []
    for value, label in [("", "همه"), *Piece.Kind.choices]:
        query = params.copy()
        query.pop("page", None)
        query.pop("kind", None)
        if value != Piece.Kind.COIN:
            for name in ("weight_sot", "min_sot", "max_sot", "coin_view", "coin_variant"):
                query.pop(name, None)
        if value or not query:
            query["kind"] = value
        if params.get("q"):
            query["match"] = "list"
        kinds.append((value, label, query.urlencode(), value == kind))
    chips = []
    labels = {
        "category": "دسته", "location": "محل نگهداری", "status": "وضعیت فروش", "condition": "صفر یا کارکرده", "photo": "عکس",
        "min_weight": "حداقل وزن", "max_weight": "حداکثر وزن", "incomplete": "نیاز به تکمیل",
        "weight_sot": "وزن سکه", "min_sot": "حداقل وزن سکه", "max_sot": "حداکثر وزن سکه",
    }
    choice_labels = {
        "status": {"available": "موجود", "sold": "فروخته‌شده"},
        "condition": {"new": "صفر", "used": "کارکرده"},
        "photo": {"yes": "دارای عکس", "no": "بدون عکس"},
        "location": {"unassigned": "بدون محل"},
    }
    for name in (labels.keys() & filters.keys()) - ({"status"} if picker else set()):
        if name in {"weight_sot", "min_sot", "max_sot"} and kind != Piece.Kind.COIN:
            continue
        query = params.copy()
        query.pop(name, None)
        query.pop("page", None)
        label = labels[name]
        if name in weights:
            value = digits(filters[name]).translate(PERSIAN).replace(".", "٫")
            label = f"{label} {value} {'سوت' if name.endswith('_sot') else 'گرم'}"
        elif value := choice_labels.get(name, {}).get(filters[name]):
            label = value
        elif name in {"category", "location"} and (pk := numeric_id(filters[name])):
            model = Category if name == "category" else Location
            label = model.objects.filter(pk=pk).values_list("name", flat=True).first() or label
        chips.append((label, query.urlencode()))
    view_query = params.copy()
    view_query.pop("page", None)
    if params.get("q"):
        view_query["match"] = "list"
    reset_query = {name: params[name] for name in ("kind", "view", "sort", "q", "match") if params.get(name)}
    return {
        "params": params,
        "search_filters": filters,
        "filter_chips": sorted(chips),
        "kind": kind, "kind_options": kinds,
        "row_view": row_view,
        "view_options": [
            (value, label, urlencode({**view_query.dict(), "view": value}), row_view == (value == "rows"))
            for value, label in (("cards", "کارت‌ها"), ("rows", "فهرست سطری"))
        ],
        "reset_query": urlencode(reset_query),
        "sort_options": [(key, spec[0]) for key, spec in INVENTORY_SORTS.items()],
        "sort_filters": {
            name: params[name] for name in (*INVENTORY_FILTERS, "q", "match") if name != "sort" and params.get(name)
        },
        "selected_sort": selection if selection in INVENTORY_SORTS else "recent",
        "weight_error": invalid_weight,
    }


def inventory_context(request, *, picker=False):
    params = request.GET.copy()
    if picker:
        params["status"] = "available"
    stand = None
    if picker and "stand" in params:
        stand = get_object_or_404(Location, pk=numeric_id(params["stand"]), kind=Location.Kind.MANNEQUIN)
    results = inventory_queryset(params, location=stand)
    controls = inventory_controls(request, picker=picker)
    bulk_remove = not picker and params.get("status") != "sold" and manager(request.user)
    coin_groups = None
    pieces_query = families_query = ""
    if not stand and params.get("kind") == Piece.Kind.COIN:
        families_query = params.copy()
        for name in ("page", "weight_sot", "coin_variant", "coin_view", "location", "min_sot", "max_sot", "q"):
            families_query.pop(name, None)
        families_query = families_query.urlencode()

        if not any(params.get(name) for name in (
            "weight_sot", "coin_variant", "coin_view", "location", "min_sot", "max_sot", "q",
        )):
            individual = params.copy()
            individual.pop("page", None)
            individual["coin_view"] = "pieces"
            pieces_query = individual.urlencode()
            families = {}
            variants = results.order_by("category__name", "category_id", "net_weight").values(
                "category_id", "category__name", "net_weight"
            ).annotate(quantity=Count("pk"), available=Count("pk", filter=Q(available=True)))
            for variant in variants:
                family = families.setdefault(variant["category_id"], {
                    "name": variant["category__name"], "count": 0, "available": 0, "variants": [],
                })
                query = params.copy()
                query.pop("page", None)
                query["category"] = variant["category_id"]
                weight = variant["net_weight"]
                if weight is None:
                    query["coin_variant"] = "unweighted"
                else:
                    query["weight_sot"] = int(weight * 1000)
                family["count"] += variant["quantity"]
                family["available"] += variant["available"]
                family["variants"].append({**variant, "query": query.urlencode()})
            coin_groups = list(families.values())
    totals = inventory_totals(results, group_sets=coin_groups is None and not picker)
    if coin_groups is not None or picker:
        page = page_for(request, coin_groups if coin_groups is not None else results)
    else:
        page = collection_page(results, params, totals)
    return {
        "grouped_coins": coin_groups is not None,
        "pieces_query": pieces_query,
        "families_query": families_query,
        "categories": Category.objects.all(),
        "places": Location.objects.all(),
        "page": page, "result_totals": totals,
        **controls,
        "term": request.GET.get("q", "").strip()[:100],
        "picker": picker, "place": stand,
        "bulk_remove": bulk_remove,
        "export_query": request.GET.urlencode(),
    }


@require_GET
def inventory(request):
    if not request.session.get("inventory_open") and not request.GET:
        return redirect("sections")
    stock = Piece.objects.all()
    stats = stock.aggregate(
        in_stock=Count("pk", filter=Q(available=True)),
        sold=Count("pk", filter=Q(available=False)),
        weight=Sum("net_weight", filter=Q(available=True)),
    )
    return render(request, "shop/inventory.html", {
        **inventory_context(request), "stats": stats, "location_count": Location.objects.count(),
    })


@require_GET
def sections(request):
    return render(request, "counter/sections.html")


@require_GET
def open_inventory(request):
    return inventory_redirect(request)


def inventory_redirect(request):
    request.session["inventory_open"] = True
    return redirect("inventory")


@require_GET
def search(request):
    term = request.GET.get("q", "").strip()[:100]
    if (term and request.GET.get("match") != "list" and not services.is_set_code(term)
            and (record := services.resolve_code(term))):
        kind = request.GET.get("kind")
        if kind not in Piece.Kind.values:
            return detail_redirect(record.piece or record.location)
        if record.location:
            return redirect(reverse("location", args=[record.location.code]) + f"?kind={kind}")
        if record.piece.kind == kind:
            return detail_redirect(record.piece)
    if not term:
        params = request.GET.copy()
        params.pop("q", None)
        params.pop("match", None)
        if params:
            request.session["inventory_open"] = True
            return redirect(reverse("inventory") + "?" + params.urlencode())
        return inventory_redirect(request)
    return render(request, "shop/search.html", {
        **inventory_context(request), "term": term, "matching_locations": location_queryset(term)[:24],
    })


@require_GET
def search_hints(request):
    term = request.GET.get("q", "").strip()[:100]
    found = services.resolve_code(term) if term and not services.is_set_code(term) else None
    kind = request.GET.get("kind")
    return render(request, "shop/hints.html", {
        "hint_piece": found.piece if found and found.piece and (
            kind not in Piece.Kind.values or found.piece.kind == kind
        ) else None,
        "hint_location": found.location if found else None,
    })


@manager_required
@require_http_methods(["GET", "POST"])
def category_create(request):
    category_id = request.GET.get("edit")
    category = get_object_or_404(Category, pk=numeric_id(category_id)) if category_id else None
    form = CategoryForm(request.POST if request.method == "POST" else None, instance=category)
    if request.method == "POST" and form.is_valid():
        try:
            services.create_category(instance=category, **form.cleaned_data)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "دسته ذخیره شد.")
            return redirect("categories")
    return render(request, "shop/categories.html", {
        "form": form, "editing": category, "categories": Category.objects.all(),
    })


@manager_required
@require_http_methods(["GET", "POST"])
@audited("intake")
def piece_create(request):
    if not Category.objects.exists():
        messages.info(request, "برای ثبت قطعه ابتدا یک دسته بسازید.")
        return inventory_redirect(request)
    latest = Movement.objects.filter(actor=request.user, kind=Movement.Kind.INTAKE).order_by("-pk").values(
        "piece__category_id", "to_location_id",
    ).first() or {}
    preferred_category = IntakePreference.objects.filter(user=request.user).values_list("category_id", flat=True).first()
    location_id = numeric_id(request.GET.get("location", "")) or latest.get("to_location_id")
    kind = request.GET.get("kind")
    form = PieceIntakeForm(
        request.POST if request.method == "POST" else None, request.FILES or None,
        initial={
            "location": location_id if location_id and Location.objects.filter(pk=location_id).exists() else None,
            "category": preferred_category or latest.get("piece__category_id"),
            "fee_method": Piece.Fee.PERCENT,
            "kind": kind if kind in Piece.Kind.values else Piece.Kind.GOLD,
        },
    )
    split = form.is_bound and form["split"].value()
    part_forms = PartForms(request.POST if split else None, request.FILES if split else None, prefix="parts")
    if form.is_bound:
        valid = form.is_valid()
        if split:
            valid = part_forms.is_valid() and valid
            if valid:
                for part in part_forms:
                    if not part.cleaned_data:
                        part.add_error("name", "نام جزء را وارد کنید یا این ردیف را حذف کنید.")
                        valid = False
                    elif len(form.cleaned_data["name"]) + 3 + len(part.cleaned_data["name"]) > 100:
                        part.add_error("name", "نام مجموعه و جزء با هم بیش از ۱۰۰ حرف است.")
                        valid = False
    if form.is_bound and valid:
        try:
            batch, pieces = services.register_pieces(
                form.save(commit=False), request.user, remember=True, quantity=form.cleaned_data["quantity"],
                parts=part_forms.cleaned_data if split else None,
                request_key=form.cleaned_data["request_key"] or uuid.uuid4(),
            )
        except ValidationError as error:
            form.add_error(None, error)
        else:
            if len(pieces) == 1 and Piece.all_objects.filter(intake_batch=batch).count() == 1:
                messages.success(request, "قطعه ثبت شد و کد آن آمادهٔ چاپ است.")
                return detail_redirect(pieces[0])
            return redirect("intake-batch", request_key=batch.request_key)
    return render(request, "shop/intake.html", {
        "form": form, "parts": part_forms,
        "parts_categories": list(Category.objects.filter(allows_parts=True).values_list("pk", flat=True)),
    })


@manager_required
@require_GET
def intake_batch(request, request_key):
    batch = get_object_or_404(IntakeBatch, request_key=request_key)
    pieces = list(batch.pieces.select_related("location", "category").order_by("pk"))
    return render(request, "shop/intake_batch.html", {
        "batch": batch, "pieces": pieces, "first": pieces[0] if pieces else None,
        "removable_pieces": any(piece.available for piece in pieces),
    })


def removal_rows(filters, piece_ids=None, intake=None):
    rows = inventory_queryset({**filters, "status": "available"})
    if filters.get("status") == "sold" or inventory_weights(filters)[1]:
        return rows.none()
    if piece_ids is not None:
        rows = rows.filter(pk__in=piece_ids)
    if intake:
        rows = rows.filter(intake_batch__request_key=intake)
    return rows.order_by("pk")


def removal_fingerprint(rows):
    facts = list(rows.values_list("pk", "modified_at"))
    digest = sha256(repr(facts).encode()).hexdigest()
    return len(facts), digest


@manager_required
@require_POST
def bulk_remove(request, coin_only=False):
    if token := request.POST.get("confirm"):
        try:
            data = signing.loads(token, salt=REMOVAL_SALT, max_age=900)
        except signing.BadSignature:
            messages.error(request, "مهلت تأیید حذف تمام شده است. دوباره قطعه‌ها را انتخاب کنید.")
            return redirect("open-inventory")
        if data["user"] != request.user.pk:
            raise PermissionDenied
        rows = removal_rows(data["filters"], data["ids"], data["intake"])
        try:
            with transaction.atomic():
                services.lock_inventory()
                if removal_fingerprint(rows)[1] != data["fingerprint"]:
                    raise ValidationError("موجودی تغییر کرده است. قطعه‌ها را دوباره انتخاب کنید.")
                batch = services.remove_pieces(rows, request.user)
        except ValidationError as error:
            messages.error(request, error.messages[0])
            return redirect(data["back"])
        request.session["clear_inventory_selection"] = True
        messages.success(request, "قطعه‌ها از موجودی حذف شدند. از همین صفحه می‌توانید آن‌ها را بازیابی کنید.")
        return redirect("inventory-removal", pk=batch.pk)

    filters = {name: request.GET[name] for name in (*INVENTORY_FILTERS, "q") if name in request.GET}
    if coin_only:
        filters["kind"] = Piece.Kind.COIN
    intake = None
    piece_ids = None
    request.session["inventory_open"] = True
    back = reverse("inventory") + "?" + urlencode(filters)
    mode = request.POST.get("mode")
    if mode == "intake":
        try:
            intake = str(uuid.UUID(request.POST.get("intake", "")))
        except ValueError:
            raise Http404
        get_object_or_404(IntakeBatch, request_key=intake)
        back = reverse("intake-batch", args=[intake])
        filters = {"kind": Piece.Kind.COIN} if coin_only else {}
    elif mode == "selected":
        selected = request.POST.get("selected_ids")
        requested = selected.split(",") if selected else request.POST.getlist("pieces")
        piece_ids = list(dict.fromkeys(filter(None, map(numeric_id, requested))))
        filters = {"kind": Piece.Kind.COIN} if coin_only else {}
        if not piece_ids:
            messages.error(request, "حداقل یک قطعه را انتخاب کنید.")
            return redirect(back)
    elif mode != "all":
        raise Http404

    rows = removal_rows(filters, piece_ids, intake)
    count, fingerprint = removal_fingerprint(rows)
    if not count or (piece_ids is not None and count != len(piece_ids)):
        messages.error(request, "قطعه‌های انتخاب‌شده دیگر در موجودی قابل حذف نیستند.")
        return redirect(back)
    token = signing.dumps({
        "user": request.user.pk, "filters": filters, "ids": piece_ids, "intake": intake,
        "fingerprint": fingerprint, "back": back,
    }, salt=REMOVAL_SALT, compress=True)
    return render(request, "shop/bulk_remove.html", {
        "count": count, "pieces": rows[:24], "token": token, "back": back,
    })


@manager_required
@require_http_methods(["GET", "POST"])
def inventory_removal(request, pk):
    batch = get_object_or_404(RemovalBatch.objects.select_related("actor"), pk=pk)
    if request.method == "POST":
        count = services.restore_removal_batch(batch, request.user)
        if count:
            messages.success(request, f"{str(count).translate(PERSIAN)} قطعه به موجودی برگشت.")
        else:
            messages.info(request, "قطعه‌ای برای بازیابی در این عملیات باقی نمانده است.")
        return redirect("inventory-removal", pk=pk)
    movements = batch.movement_set.filter(kind=Movement.Kind.REMOVAL).select_related("piece").order_by("pk")
    return render(request, "shop/inventory_removal.html", {
        "batch": batch, "page": page_for(request, movements), "count": movements.count(),
        "pending": services.pending_removal(batch).count(),
        "clear_selection": request.session.pop("clear_inventory_selection", False),
    })


@manager_required
@require_POST
def inventory_restore_event(request, pk):
    event = get_object_or_404(InventoryEvent, pk=pk, target="piece", action="delete")
    if services.restore_removal_event(event, request.user):
        messages.success(request, "قطعه به موجودی برگشت.")
    else:
        messages.info(request, "این رویداد دیگر قابل بازیابی نیست.")
    return redirect(reverse("inventory-history") + "?" + urlencode({"q": event.code}))


@require_GET
def piece_detail(request, code):
    from accounting.counter_services import can_view

    piece = by_code(code, "piece")
    return render(request, "shop/piece.html", {
        "set_parts": piece.intake_batch.pieces.order_by("pk")
        if piece.intake_batch_id and piece.intake_batch.is_set else [],
        "piece": piece, "members": Piece.objects.filter(group_id=piece.group_id).exclude(pk=piece.pk) if piece.group_id else [],
        "movements": piece.movements.select_related("from_location", "to_location", "actor")[:40],
        "sale_lines": piece.sale_lines.select_related("receipt", "receipt__return_event").order_by(
            "-receipt__purchased_at", "-pk",
        ) if allowed(request.user, "read_customers", legacy=True) else [],
        "aliases": piece.code_set.filter(is_alias=True),
        "purchase_line": piece.document_lines.select_related("document__revision").filter(
            document__direction="buy", document__reversal__isnull=True, document__supersession__isnull=True,
        ).first() if can_view(request.user) else None,
    })


@manager_required
@require_http_methods(["GET", "POST"])
@audited("edit")
def piece_edit(request, code):
    from accounting.counter_views import draft_url

    piece = by_code(code, "piece")
    back = draft_url(request, request.GET.get("draft", ""))
    if piece.set_code:
        return component_form(request, piece.set_code, piece, back=back)
    if request.method == "POST":
        form = services.update_piece(piece.pk, request.POST, request.FILES, request.user)
        if not form.errors:
            messages.success(request, "جزئیات قطعه ذخیره شد.")
            return redirect(back) if back else detail_redirect(form.instance)
    else:
        form = PieceForm(instance=piece)
    return form_page(request, form, "ویرایش قطعه", object_code=piece.code, return_to_draft=back)


@manager_required
@require_http_methods(["GET", "POST"])
def piece_delete(request, code):
    piece = by_code(code, "piece")
    blocked = "" if piece.available else "برای حذف قطعهٔ فروخته‌شده ابتدا برگشت فروش را ثبت کنید."
    if request.method == "POST":
        try:
            services.delete_piece(piece.pk, request.user)
        except ValidationError as error:
            blocked = error.messages[0]
        else:
            messages.success(request, "قطعه از موجودی حذف شد و رویداد آن در تاریخچه ثبت شد.")
            if piece.set_code:
                return redirect("set-detail", code=piece.set_code)
            return inventory_redirect(request)
    return render(request, "shop/confirm_delete.html", {
        "title": "حذف قطعه از موجودی", "target_name": piece.name or piece.category.name, "code": piece.code,
        "description": "قطعه از موجودی حذف می‌شود. سوابق آن در تاریخچه و گزارش‌های قبلی باقی می‌ماند.",
        "cancel_url": reverse("set-detail", args=[piece.set_code]) if piece.set_code else reverse("piece", args=[piece.code]),
        "blocked": blocked,
    }, status=409 if blocked and request.method == "POST" else 200)


@manager_required
@require_http_methods(["GET", "POST"])
@audited("move")
def piece_move(request, code):
    piece = by_code(code, "piece")
    if not piece.available:
        messages.error(request, "قطعه فروخته شده است.")
        return detail_redirect(piece)
    count_id = request.GET.get("count")
    count = None
    if count_id:
        if not manager(request.user):
            raise PermissionDenied
        count = get_object_or_404(Stocktake, pk=numeric_id(count_id), closed_at__isnull=False)
    form = MoveForm(request.POST if request.method == "POST" else None, grouped=bool(piece.group_id))
    if count:
        form.fields["reason"].required = True
    if request.method == "POST" and form.is_valid():
        try:
            services.move_piece(
                piece.pk, form.cleaned_data["location"], form.cleaned_data["mode"],
                request.user, form.cleaned_data["reason"], stocktake=count,
            )
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "انتقال ثبت شد.")
            return redirect("count", pk=count.pk) if count else detail_redirect(piece)
    title = "اصلاح موجودی" if count else "انتقال قطعه"
    return form_page(request, form, title, "ثبت انتقال", object_code=piece.code)


@manager_required
@require_POST
@audited("detach")
def piece_detach(request, code):
    piece = by_code(code, "piece")
    location = piece.location
    services.detach_piece(piece.pk)
    messages.success(request, "پیوند قطعه جدا شد.")
    if location and request.POST.get("from_location") == str(location.pk):
        return redirect(reverse("location", args=[location.code]) + "#connections")
    return detail_redirect(piece)


@manager_required
@require_http_methods(["GET", "POST"])
@audited("alias")
def alias_create(request, code):
    target = by_code(code)
    form = AliasForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        lookup = {"piece": target} if isinstance(target, Piece) else {"location": target}
        try:
            services.add_alias(form.cleaned_data["alias"], **lookup)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "نام مستعار ثبت شد.")
            return detail_redirect(target)
    return form_page(request, form, "ثبت نام مستعار", object_code=target.code)


@require_GET
def locations(request):
    return render(request, "shop/locations.html", locations_context(request))


def locations_context(request, *, picker=False):
    active_pieces = Q(piece__available=True, piece__deleted_at__isnull=True)
    places = location_queryset(request.GET.get("q", "").strip()[:100]).annotate(
        piece_count=Count("piece", filter=active_pieces),
        known_weight=Sum("piece__net_weight", filter=active_pieces),
    )
    if picker:
        places = places.filter(kind=Location.Kind.MANNEQUIN)
    options = {
        **{name: [(item, item) for item in items] for name, items in LocationForm.OPTIONS.items()},
        "side": Location.Side.choices,
    }
    filters = []
    for name, label in (("color", "رنگ"), ("size", "اندازه"), ("side", "سمت")):
        selected = request.GET.get(name, "")
        if selected in dict(options[name]):
            places = places.filter(**{name: selected})
        filters.append((name, label, options[name], selected))
    return {"places": places, "location_filters": filters, "picker": picker,
            "term": request.GET.get("q", "").strip()[:100]}


@manager_required
@require_http_methods(["GET", "POST"])
@audited("location")
def location_form(request, code=None):
    instance = by_code(code, "location") if code else None
    if request.method == "POST":
        form = services.save_location(request.POST, request.FILES, instance.pk if instance else None)
        if not form.errors:
            messages.success(request, "محل ذخیره شد.")
            return detail_redirect(form.instance)
    else:
        form = LocationForm(instance=instance) if instance else LocationForm(initial={"kind": Location.Kind.MANNEQUIN})
    return form_page(request, form, "ویرایش محل" if instance else "ثبت مانکن جدید", object_code=code)


@manager_required
@require_http_methods(["GET", "POST"])
def location_delete(request, code):
    location = by_code(code, "location")
    blocked = ""
    if request.method == "POST":
        try:
            services.delete_location(location.pk, request.user)
        except ValidationError as error:
            blocked = error.messages[0]
        else:
            messages.success(request, "محل حذف شد و رویداد آن در تاریخچه ثبت شد.")
            return redirect("locations")
    elif location.stocktake_set.filter(closed_at__isnull=True).exists():
        blocked = "قبل از حذف محل، شمارش باز آن را ببندید."
    return render(request, "shop/confirm_delete.html", {
        "title": f"حذف {location.get_kind_display()}", "target_name": location.name, "code": location.code,
        "description": "قطعه‌های این محل در موجودی می‌مانند و محلشان به «بدون محل» تغییر می‌کند.",
        "cancel_url": reverse("location", args=[location.code]), "blocked": blocked,
    }, status=409 if blocked and request.method == "POST" else 200)


@require_GET
def location_detail(request, code):
    location = by_code(code, "location")
    pieces = inventory_queryset(request.GET, location=location)
    stats = inventory_totals(pieces, group_sets=True)
    page = collection_page(pieces, request.GET, stats)
    grouped = Piece.objects.filter(location=location, available=True, group__isnull=False).select_related("category")
    groups = {}
    for piece in grouped:
        groups.setdefault(piece.group_id, []).append(piece)
    return render(request, "shop/location.html", {
        **inventory_controls(request),
        "categories": Category.objects.all(),
        "place": location, "pieces": page.object_list, "page": page, "groups": groups.items(), "stats": stats,
        "term": request.GET.get("q", "").strip()[:100],
        "unlinked": location.piece_set.filter(available=True, group__isnull=True).select_related("category"),
        "active_count": location.stocktake_set.filter(closed_at__isnull=True).first(),
        "aliases": location.code_set.filter(is_alias=True), "export_query": request.GET.urlencode(),
    })


@manager_required
@require_POST
@audited("bind")
def group_create(request, code):
    location = by_code(code, "location")
    codes = request.POST.getlist("pieces") or [
        code for code in re.split(r"[\s,،]+", request.POST.get("codes", "").strip()) if code
    ]
    group_id = numeric_id(request.POST.get("group", ""))
    try:
        if request.POST.get("group") and not group_id:
            raise ValidationError("اتصال انتخاب‌شده معتبر نیست.")
        services.make_group(location, codes, group_id=group_id)
    except ValidationError as error:
        messages.error(request, error.messages[0])
    else:
        messages.success(request, "اتصال قطعه‌ها ثبت شد.")
    return redirect(reverse("location", args=[location.code]) + "#connections")


@manager_required
@require_POST
@audited("detach")
def group_dissolve(request, code, group_id):
    location = by_code(code, "location")
    try:
        services.dissolve_group(location, group_id)
    except ValidationError as error:
        messages.error(request, error.messages[0])
    else:
        messages.success(request, "اتصال باز شد.")
    return redirect(reverse("location", args=[location.code]) + "#connections")


@never_cache
@require_GET
def inventory_history(request):
    if request.GET.get("show") == "customers":
        if not can_manage_customer_club(request.user):
            raise PermissionDenied
        term = request.GET.get("q", "").strip()[:100]
        removals = CustomerRemoval.objects.all()
        if term:
            removals = removals.filter(Q(customer_name__icontains=term) | Q(actor_name__icontains=term))
        return render(request, "shop/history.html", {
            "page": page_for(request, removals), "params": request.GET, "customer_removal_list": True,
        })
    if not manager(request.user):
        raise PermissionDenied
    term = request.GET.get("q", "").strip()[:100]
    if request.GET.get("show") == "removals":
        batches = RemovalBatch.objects.select_related("actor").annotate(
            count=Count("movement", filter=Q(movement__kind=Movement.Kind.REMOVAL), distinct=True),
            pending=Count("movement", filter=Q(
                movement__kind=Movement.Kind.REMOVAL, movement__piece__deleted_at=F("created_at"),
            ), distinct=True),
        ).order_by("-pk")
        if term:
            batches = batches.filter(
                Q(actor__username__icontains=term) | Q(movement__piece__code__icontains=term),
            ).distinct()
        return render(request, "shop/history.html", {
            "page": page_for(request, batches), "params": request.GET, "removal_list": True,
        })

    events = InventoryEvent.objects.all()
    if target := request.GET.get("target"):
        events = events.filter(target=target)
    if term:
        events = events.filter(Q(code__icontains=term) | Q(actor_name__icontains=term))
    page = page_for(request, events)
    deletions = [event for event in page if event.target == "piece" and event.action == "delete"]
    removed = dict(Piece.all_objects.filter(
        pk__in=[event.target_id for event in deletions], deleted_at__isnull=False,
    ).values_list("pk", "deleted_at"))
    for event in deletions:
        timestamp = event.changes.get("deleted_at", [None, None])[1]
        event.can_restore = timestamp and removed.get(event.target_id) == parse_datetime(timestamp)
    return render(request, "shop/history.html", {
        "page": page, "params": request.GET,
    })


@manager_required
@never_cache
@require_http_methods(["GET", "POST"])
def users_manage(request):
    form = StaffCreateForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                created = form.save()
                role = form.cleaned_data["role"]
                if role == "manager":
                    created.groups.add(Group.objects.get(name="managers"))
                audit("shop_user_created", request.user, user_id=created.pk, username=created.username, role=role)
        except IntegrityError:
            form.add_error("username", "نام کاربری قبلاً ثبت شده است.")
        else:
            messages.success(request, "کاربر جدید ثبت شد.")
            return redirect("users-manage")
    users = get_user_model().objects.prefetch_related("groups").order_by("username")
    page = page_for(request, users)
    for account in page:
        account.is_shop_manager = account.is_superuser or any(group.name == "managers" for group in account.groups.all())
    return render(request, "shop/users_manage.html", {"form": form, "page": page})


@manager_required
@require_http_methods(["GET", "POST"])
def inventory_roles(request):
    if not (request.user.is_superuser or is_owner(request.user)):
        raise PermissionDenied
    users = get_user_model().objects.exclude(is_superuser=True).exclude(pk__in=[
        pk for pk in (request.user.pk, owner_id()) if pk is not None
    ]).order_by("username")
    if request.method == "POST":
        with transaction.atomic():
            account = get_object_or_404(users.select_for_update(), pk=numeric_id(request.POST.get("user", "")))
            group = Group.objects.get(name="managers")
            role = request.POST.get("role")
            if role == "manager":
                account.groups.add(group)
            elif role == "viewer":
                account.groups.remove(group)
            else:
                raise PermissionDenied
        messages.success(request, "نقش کاربر ذخیره شد.")
        return redirect("inventory-roles")
    users = users.prefetch_related("groups")
    rows = [(u, any(group.name == "managers" for group in u.groups.all())) for u in users]
    return render(request, "shop/roles.html", {"rows": rows})


@require_GET
def stocktakes(request):
    counts = Stocktake.objects.select_related("location", "started_by")
    if request.GET.get("status") == "open":
        counts = counts.filter(closed_at__isnull=True)
    elif request.GET.get("status") == "closed":
        counts = counts.filter(closed_at__isnull=False)
    return render(request, "shop/counts.html", {"page": page_for(request, counts)})


@manager_required
@require_POST
def stocktake_start(request, code):
    location = by_code(code, "location")
    return redirect("count", pk=services.start_stocktake(location, request.user).pk)


def count_rows(count, status=None):
    rows = list(count.observations.select_related("piece"))
    services.count_statuses(count, rows)
    return [row for row in rows if not status or row.status == status]


@require_GET
def stocktake_detail(request, pk):
    count = get_object_or_404(Stocktake.objects.select_related("location", "started_by"), pk=pk)
    all_rows = count_rows(count)
    status = request.GET.get("status")
    rows = [row for row in all_rows if not status or row.status == status]
    return render(request, "shop/count.html", {
        "count": count, "rows": rows, "statuses": Observation.Status.choices,
        "expected": sum(row.expected for row in all_rows),
        "seen": sum(row.observed_at is not None for row in all_rows),
        "discrepancies": sum(row.status in {"missing", "unexpected", "moved"} for row in all_rows),
        "export_query": request.GET.urlencode(),
    })


@manager_required
@require_POST
def stocktake_scan(request, pk):
    count = get_object_or_404(Stocktake, pk=pk)
    try:
        services.observe(count.pk, request.POST.get("code", ""))
    except ValidationError as error:
        messages.error(request, error.messages[0])
    else:
        messages.success(request, "مشاهده ثبت شد.")
    return redirect("count", pk=pk)


@manager_required
@require_POST
def stocktake_close(request, pk):
    count = get_object_or_404(Stocktake, pk=pk)
    services.close_stocktake(count.pk, request.user)
    messages.success(request, "شمارش بسته شد و گزارش مغایرت ذخیره شد.")
    return redirect("count", pk=pk)


def serialize_piece(piece):
    return {
        "code": piece.code, "name": piece.name, "net_weight": str(piece.net_weight) if piece.net_weight is not None else "",
        "fee_method": piece.fee_method, "fee_amount": str(piece.fee_amount) if piece.fee_amount is not None else "",
        "available": piece.available, "location": piece.location.name if piece.location else "",
        "photo": reverse("photo", kwargs={"code": piece.code, "variant": "thumb"}) if piece.photo else "",
    }


@never_cache
@require_GET
@require("use_checkout", "read_customers", legacy=True)
def checkout_piece(request):
    record = services.resolve_code(request.GET.get("code", ""))
    if not record or not record.piece:
        return JsonResponse({"error": "قطعه‌ای با این کد پیدا نشد."}, status=404)
    piece = record.piece
    if not piece.available:
        return JsonResponse({"error": f"قطعهٔ {piece.code} فروخته شده است."}, status=409)
    members = Piece.objects.filter(group_id=piece.group_id, available=True).exclude(pk=piece.pk) if piece.group_id else []
    return JsonResponse({"piece": serialize_piece(piece), "linked": [serialize_piece(member) for member in members]})


@never_cache
@require_GET
@require("use_checkout", "read_customers", legacy=True)
def buyer_lookup(request):
    national_id = digits(request.GET.get("national_id", "")).strip()
    if not re.fullmatch(r"[0-9]{10}", national_id):
        return JsonResponse({"found": False}, status=400)
    customer = Customer.objects.filter(national_id=national_id).first()
    return JsonResponse({"found": False} if not customer else {"found": True, "name": customer.full_name})


def checkout_seed(raw):
    try:
        rows = json.loads(raw)
        if not isinstance(rows, list):
            return []
    except (ValueError, TypeError):
        return []
    seeds = []
    for row in rows[:500]:
        if not isinstance(row, dict) or not isinstance(row.get("code"), str):
            continue
        if record := services.resolve_code(row["code"]):
            if record.piece:
                seeds.append({**serialize_piece(record.piece), "draft": row})
                continue
        seeds.append({"code": row["code"], "available": False, "draft": row})
    return seeds


@manager_required
@never_cache
@require_http_methods(["GET", "POST"])
@require("use_checkout", "read_customers", legacy=True)
@audited("sale")
def checkout(request):
    now = timezone.now()
    seed = []
    if request.method == "POST":
        try:
            request_key = uuid.UUID(request.POST.get("request_key", ""))
        except ValueError:
            request_key = None
        if request_key:
            existing = Receipt.objects.filter(request_key=request_key, seller=request.user).first()
            if existing:
                return redirect("receipt", pk=existing.pk)
        form = CheckoutForm(request.POST)
        if form.is_valid():
            try:
                receipt = services.confirm_sale(form.cleaned_data, request.user)
            except ValidationError as error:
                form.add_error(None, error)
            else:
                messages.success(request, "فروش ثبت شد.")
                return redirect("receipt", pk=receipt.pk)
        seed = checkout_seed(request.POST.get("selection", "[]"))
    else:
        form = CheckoutForm(initial={
            "request_key": uuid.uuid4(), "selection": "[]",
            "purchase_date": jalali_date(now), "purchase_time": local_minute(now),
        })
    return render(request, "shop/checkout.html", {
        "form": form, "seed": seed, "initial_code": request.GET.get("code", "")[:40],
    })


@require_GET
def counter_sale(request):
    url = reverse("accounting:entry", args=["sale"])
    return redirect(f"{url}?{request.GET.urlencode()}" if request.GET else url)


@never_cache
@require_GET
def customers(request):
    if not can_read_customer_club(request.user):
        raise PermissionDenied
    can_manage = can_manage_customer_club(request.user)
    archived = can_manage and request.GET.get("club") == "archived"
    term = request.GET.get("q", "").strip()[:100]
    documents = Document.objects.filter(customer_id=OuterRef("pk"), reversal__isnull=True, supersession__isnull=True)
    receipts = Receipt.objects.filter(customer_id=OuterRef("pk"), counter_document__isnull=True, return_event__isnull=True)

    def count_for_customer(query):
        counts = query.order_by().values("customer_id").annotate(n=Count("pk"))
        return Coalesce(Subquery(counts.values("n")), 0)

    rows = Customer.objects.filter(deleted_at__isnull=True, archived_at__isnull=not archived).annotate(
        trade_count=count_for_customer(documents) + count_for_customer(receipts),
        bought=Exists(documents.filter(direction="sale")) | Exists(receipts),
        sold=Exists(documents.filter(direction="buy")),
    )
    activities = {"bought": "خرید از ما", "sold": "فروش به ما"}
    if manager(request.user):
        deposits = VaultEvent.objects.current().filter(account__customer_id=OuterRef("pk"), kind="deposit")
        rows = rows.annotate(deposited=Exists(deposits))
        activities["deposited"] = "واریز به صندوق"
    activity = request.GET.get("activity")
    if activity in activities:
        rows = rows.filter(**{activity: True})
    sorts = {
        "newest": ("جدیدترین مشتری", "-pk"),
        "oldest": ("قدیمی‌ترین مشتری", "pk"),
        "name": ("نام مشتری", "full_name", "pk"),
        "trades": ("بیشترین معامله", "-trade_count", "-pk"),
        "debt": ("بیشترین بدهی", "-debt_toman", "-pk"),
    }
    sort = request.GET.get("sort")
    if sort not in sorts:
        sort = "newest"
    if term:
        rows = rows.filter(Q(full_name__icontains=term) | Q(national_id__contains=digits(term))
                           | Q(mobile__contains=mobile_key(term) or digits(term)))
    debt_only = not archived and request.GET.get("debt") == "open"
    rows = debts.totals_by_customer(rows).order_by(*sorts[sort][1:])
    if debt_only:
        rows = rows.filter(debt_toman__gt=0)
    return render(request, "shop/customers.html", {
        "page": page_for(request, rows), "term": term, "debt_only": debt_only, "archived": archived,
        "sorts": sorts, "sort": sort, "activity": activity, "activities": activities,
        "can_manage": can_manage, "debt_totals": debts.customer_balances(),
    })


@never_cache
@require_http_methods(["GET", "POST"])
def customer_create(request):
    if not can_manage_customer_club(request.user):
        raise PermissionDenied
    form = ClubCustomerForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            customer = services.create_club_customer(form.cleaned_data, request.user)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "مشتری به باشگاه اضافه شد.")
            return redirect("customer", public_id=customer.public_id)
    return render(request, "shop/customer_create.html", {"form": form})


@never_cache
@require_http_methods(["GET", "POST"])
def customer_archive(request, public_id):
    if not can_manage_customer_club(request.user):
        raise PermissionDenied
    customer = get_object_or_404(Customer, public_id=public_id, deleted_at__isnull=True)
    if request.method == "POST":
        action = request.POST.get("action")
        if action not in ("archive", "restore"):
            raise Http404
        archived = action == "archive"
        try:
            services.set_customer_archived(customer.pk, request.user, archived=archived)
        except ValidationError as error:
            messages.error(request, " ".join(error.messages))
        else:
            if archived:
                messages.success(request, "مشتری بایگانی شد.")
                return redirect("customers")
            messages.success(request, "مشتری به باشگاه بازگشت.")
            return redirect("customer", public_id=public_id)
    return render(request, "shop/customer_archive.html", {
        "customer": customer, "balance": debts.customer_balances(customer),
    })


class CustomerRemovalForm(forms.Form):
    reason = forms.CharField(label="دلیل حذف", max_length=300, widget=forms.Textarea(attrs={"rows": 3}))


@never_cache
@require_http_methods(["GET", "POST"])
def customer_delete(request, public_id):
    if not can_manage_customer_club(request.user):
        raise PermissionDenied
    customer = get_object_or_404(Customer, public_id=public_id, deleted_at__isnull=True)
    form = CustomerRemovalForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            event = customer_audit.remove_customer(customer.pk, request.user, form.cleaned_data["reason"])
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "مشتری حذف شد و سابقه در تاریخچهٔ تغییرات ثبت شد.")
            return redirect("customer-removal-detail", pk=event.pk)
    return render(request, "shop/customer_delete.html", {
        "customer": customer, "form": form, "blocker": customer_audit.removal_blocker(customer),
    })


@never_cache
@require_GET
def customer_removal_detail(request, pk):
    if not can_manage_customer_club(request.user):
        raise PermissionDenied
    removal = get_object_or_404(CustomerRemoval, pk=pk)
    timeline = [{**item, "at": parse_datetime(item["at"])} for item in removal.history]
    return render(request, "shop/customer_removal.html", {
        "removal": removal, "page": page_for(request, timeline),
    })


def _customer_history_page(request, sources):
    fields = ("event_time", "pk", "event_source")
    queries = [
        rows.order_by().annotate(event_time=F(timestamp), event_source=Value(source)).values_list(*fields)
        for source, (rows, timestamp) in sources.items()
    ]
    first, *rest = queries
    timeline = first.union(*rest, all=True).order_by("-event_time", "-pk", "event_source")
    page = page_for(request, timeline)
    entries = list(page)
    loaded = {
        source: rows.in_bulk(pk for _, pk, kind in entries if kind == source)
        for source, (rows, _) in sources.items()
    }
    page.object_list = []
    for timestamp, pk, source in entries:
        event = loaded[source].get(pk)
        if event is not None:
            event.timeline_at, event.timeline_kind = timestamp, source
            page.object_list.append(event)
    return page


@never_cache
@require_http_methods(["GET", "POST"])
def customer_detail(request, public_id):
    if not can_read_customer_club(request.user):
        raise PermissionDenied
    customer = get_object_or_404(Customer, public_id=public_id, deleted_at__isnull=True)
    can_manage = can_manage_customer_club(request.user)
    can_edit = can_manage and not customer.archived_at
    if request.method == "POST" and not can_edit:
        raise PermissionDenied
    form = ClubCustomerForm(request.POST if request.method == "POST" else None, initial={
        "national_id": customer.national_id, "full_name": customer.full_name,
        "mobile": customer.mobile, "birthday": jalali_birthday(customer.birthday),
    })
    if request.method == "POST" and form.is_valid():
        try:
            services.update_customer(customer.pk, form.cleaned_data)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            audit("customer_updated", request.user, customer=customer.pk)
            messages.success(request, "اطلاعات مشتری ذخیره شد.")
            return redirect("customer", public_id=customer.public_id)
    documents = customer.documents.filter(reversal__isnull=True, supersession__isnull=True).select_related("revision")
    historical = customer.receipts.filter(counter_document__isnull=True)
    payments = customer.debt_settlements.all()
    manual = debts.manual_debts(customer.manual_debts.all())
    totals = documents.aggregate(
        sales=Sum(F("amount") - F("debt_amount"), filter=Q(direction="sale"), default=0),
        purchases=Sum("amount", filter=Q(direction="buy"), default=0),
    )
    totals["sales"] += historical.filter(return_event__isnull=True).aggregate(
        total=Sum("final_amount", default=0),
    )["total"]
    totals["sales"] += payments.aggregate(total=Sum("amount", default=0))["total"]
    balance = debts.customer_balances(customer)
    account = VaultAccount.objects.filter(customer=customer).first() if manager(request.user) else None
    vault_totals = {}
    if account:
        events = account.events.current()
        vault_totals = events.aggregate(
            deposits=Sum("grams", filter=Q(kind="deposit"), default=0),
            withdrawals=Sum("grams", filter=Q(kind="withdraw"), default=0),
        )
        vault_totals["balance"] = events.values_list("balance", flat=True).first() or 0
        vault_totals["archived"] = not VaultAccount.objects.active().filter(pk=account.pk).exists()
    history_filter = request.GET.get("history", "")
    if history_filter not in ("sale", "buy", "debt", "open", "direct", "settlements", "vault") or (
        history_filter == "vault" and not account
    ):
        history_filter = ""
    if history_filter in ("sale", "buy"):
        documents = documents.filter(direction=history_filter)
    documents = debts.sale_debts(documents)
    if history_filter in ("debt", "open"):
        documents = documents.filter(debt_amount__gt=0)
    if history_filter == "open":
        documents, manual = documents.filter(remaining_toman__gt=0), manual.filter(remaining_toman__gt=0)
    sources = {}
    if account and history_filter in ("", "vault"):
        sources["vault"] = events.select_related("external_fund"), "effective_at"
        sources["change"] = account.changes.all(), "created_at"
    if not history_filter:
        inactive = customer.documents.filter(Q(reversal__isnull=False) | Q(supersession__isnull=False))
        sources["inactive"] = inactive.select_related("revision", "reversal", "supersession"), "traded_at"
    if history_filter not in ("settlements", "direct", "vault"):
        sources["document"] = documents, "traded_at"
    if history_filter in ("", "debt", "open", "direct"):
        sources["direct"] = manual, "created_at"
    if history_filter in ("", "settlements"):
        sources["payment"] = payments, "created_at"
    if history_filter in ("", "sale") and allowed(request.user, "read_customers", legacy=True):
        sources["receipt"] = historical.select_related("return_event"), "purchased_at"
    page = _customer_history_page(request, sources)
    return render(request, "shop/customer.html", {
        "customer": customer, "form": form, "balance": balance, "history_filter": history_filter, "page": page,
        "account": account, "vault_totals": vault_totals,
        "totals": totals, "can_manage": can_manage, "can_edit": can_edit,
        "can_settle": debts.can_settle(request.user) and not customer.archived_at,
    })


@never_cache
@require_GET
@require("read_customers", legacy=True)
def sales(request):
    matches = receipt_queryset(request.GET).order_by().values("pk")
    sales = (
        Receipt.objects.filter(pk__in=matches).exclude(counter_document__log_exclusion__isnull=False)
        .select_related("return_event").annotate(line_count=Count("lines")).order_by("-purchased_at", "-pk")
    )
    return render(request, "shop/sales.html", {
        "page": page_for(request, sales), "export_query": request.GET.urlencode(),
    })


@never_cache
@require_GET
@require("read_customers", legacy=True)
def receipt_detail(request, pk):
    receipt = get_object_or_404(Receipt.objects.select_related("customer", "return_event__location", "ledger_trade"), pk=pk)
    if hasattr(receipt, "counter_document"):
        return redirect("accounting:document-receipt", pk=receipt.counter_document.pk)
    return render(request, "shop/receipt.html", {"receipt": receipt, "lines": receipt.lines.select_related("piece"), "can_return": is_owner(request.user) if owner_id() else manager(request.user)})


@manager_required
@require_http_methods(["GET", "POST"])
@audited("return")
def receipt_reverse(request, pk):
    if not (is_owner(request.user) if owner_id() else manager(request.user)):
        raise PermissionDenied
    receipt = get_object_or_404(Receipt, pk=pk)
    if hasattr(receipt, "counter_document"):
        return redirect("accounting:reversal", pk=receipt.counter_document.pk)
    if receipt.reversed_at:
        return redirect("receipt", pk=pk)
    form = ReverseForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            services.reverse_receipt(pk, form.cleaned_data["location"], form.cleaned_data["reason"], request.user)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "فروش برگشت خورد و قطعه‌ها به موجودی بازگشتند.")
            return redirect("receipt", pk=pk)
    return form_page(request, form, "برگشت فروش", "تأیید برگشت", object_code=pk)


@require_GET
def photo(request, code, variant):
    target = by_code(code)
    if variant.startswith("set-"):
        if not isinstance(target, Piece) or not target.set_photo:
            raise Http404
        target.photo = target.set_photo.name
        variant = variant.removeprefix("set-")
    if not target.photo or variant not in {"thumb", "preview", "labeled", "stamp", "original"}:
        raise Http404
    # Each uploaded original has a new UUID. Validate access and resolve the current
    # original before allowing the browser to reuse an unstamped derivative.
    etag = None
    if variant in ("thumb", "preview"):
        version = sha256(f"v1:{variant}:{target.photo.name}".encode()).hexdigest()
        etag = f'"{version}"'
        conditional = get_conditional_response(request, etag=etag)
        if conditional is not None:
            conditional["ETag"] = etag
            conditional["Cache-Control"] = "private, no-cache"
            return conditional
    try:
        if variant == "original":
            data = download_raw(target)
        else:
            data = render_photo(target, stamped=variant in {"labeled", "stamp"}, large=variant == "preview")

    except OSError as error:
        raise Http404 from error
    response = FileResponse(
        data, content_type="image/jpeg", as_attachment=variant in {"stamp", "original"}, filename=f"{target.code}.jpeg",
    )
    if etag:
        response["ETag"] = etag
    response["Cache-Control"] = "private, no-cache"
    return response


@require_GET
def label(request, code):
    target = by_code(code)
    return render(request, "shop/label.html", {"target": target})


@require_GET
def qr(request, code):
    target = by_code(code)
    data = io.BytesIO()
    qrcode.make(target.code, box_size=5, border=4).save(data, format="PNG")
    data.seek(0)
    return FileResponse(data, content_type="image/png")


def get_collection(code):
    items = list(Piece.objects.filter(
        set_code__iexact=key(code), intake_batch__is_set=True,
    ).select_related("intake_batch", "set_revision", "location", "category", "component_category").order_by("pk"))
    if not items:
        raise Http404
    return SetCard(items[0].set_code, items)


@require_GET
def set_detail(request, code):
    return render(request, "shop/set.html", {"collection": get_collection(code)})


@manager_required
@require_http_methods(["GET", "POST"])
@audited("intake")
def component_add(request, code):
    return component_form(request, code)


def component_form(request, code, piece=None, *, back=""):
    collection = get_collection(code)
    if piece and not piece.available:
        messages.error(request, "برای ویرایش جزء فروخته‌شده ابتدا برگشت فروش را ثبت کنید.")
        return redirect("set-detail", code=collection.code)
    if piece:
        initial = {name: getattr(piece, name) for name in (
            "net_weight", "non_gold_weight", "fee_method", "fee_amount", "location", "component_category",
        )}
        initial.update(name=piece.component_name, version=services.component_version(piece))
        if not piece.component_category_id:
            # Existing free-text labels can use a matching category without a data rewrite.
            initial["component_category"] = next((
                category for category in Category.objects.filter(allows_parts=False)
                if piece.component_name == category.name or piece.component_name.startswith(category.name + " ")
            ), None)
        if piece.photo and piece.photo.name != getattr(piece.set_photo, "name", ""):
            initial["photo"] = piece.photo
    else:
        initial = {"location": collection.locations[0] if len(collection.locations) == 1 else None}
    form = ComponentForm(request.POST if request.method == "POST" else None, request.FILES or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            saved = services.save_component(collection.code, form.cleaned_data, request.user,
                                            piece_id=piece.pk if piece else None)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, f"جزء {saved.code} ذخیره شد.")
            return redirect(back) if back else redirect("set-detail", code=collection.code)
    return render(request, "shop/component_form.html", {
        "collection": collection, "form": form, "piece": piece, "return_to_draft": back,
    })


@manager_required
@never_cache
@require_http_methods(["GET", "POST"])
def set_edit(request, code):
    collection = get_collection(code)
    first = collection.members[0]
    form = CollectionForm(
        request.POST if request.method == "POST" else None, request.FILES or None, collection=collection,
        initial={"name": collection.title, "category": first.category, "photo": first.set_photo,
                 "version": services.set_version(collection.members)},
    )
    if request.method == "POST" and form.is_valid():
        try:
            services.edit_collection(collection.code, form.cleaned_data, request.user)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "تغییرات مجموعه ذخیره شد.")
            return redirect("set-detail", code=collection.code)
    return render(request, "shop/set_edit.html", {"collection": collection, "form": form})
