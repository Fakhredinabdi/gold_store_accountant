import io
import json
import re
import uuid
from functools import wraps

import qrcode
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounting.access import allowed, audit, is_owner, owner_id, require

from . import services
from .forms import (
    AliasForm, CategoryForm, CheckoutForm, ClubCustomerForm, LocationForm, MoveForm,
    PieceIntakeForm, ReverseForm,
)
from .inventory_audit import audited
from .models import Category, Customer, IntakeBatch, IntakePreference, InventoryEvent, Location, Movement, Observation, Piece, Receipt, Stocktake
from .photos import download_raw, render_photo
from .presentation import digits, jalali_date, key, local_minute, manager, mobile_key
from .query import INVENTORY_SORTS, inventory_queryset, inventory_totals, location_queryset, numeric_id, receipt_queryset, weight_limit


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


def inventory_controls(request):
    params = request.GET
    selection = params.get("sort")
    invalid_weight = any(params.get(k) and weight_limit(params[k]) is None for k in ("min_weight", "max_weight"))
    low, high = (weight_limit(params.get(k, "")) for k in ("min_weight", "max_weight"))
    filters = {name: params[name] for name in (
        "sort", "kind", "category", "location", "status", "condition", "photo", "min_weight", "max_weight", "incomplete",
    ) if params.get(name)}
    kind = params.get("kind") if params.get("kind") in Piece.Kind.values else ""
    kinds = []
    for value, label in [("", "همه"), *Piece.Kind.choices]:
        query = params.copy()
        query.pop("page", None)
        query.pop("kind", None)
        if value or not query:
            query["kind"] = value
        if params.get("q"):
            query["match"] = "list"
        kinds.append((value, label, query.urlencode(), value == kind))
    chips = []
    labels = {
        "category": "دسته", "location": "محل نگهداری", "status": "وضعیت فروش", "condition": "صفر یا کارکرده", "photo": "عکس",
        "min_weight": "حداقل وزن", "max_weight": "حداکثر وزن", "incomplete": "نیاز به تکمیل",
    }
    for name in labels.keys() & filters.keys():
        query = params.copy()
        query.pop(name, None)
        query.pop("page", None)
        chips.append((labels[name], query.urlencode()))
    return {
        "params": params,
        "search_filters": filters,
        "filter_chips": sorted(chips),
        "kind": kind, "kind_options": kinds,
        "sort_options": [(key, spec[0]) for key, spec in INVENTORY_SORTS.items()],
        "selected_sort": selection if selection in INVENTORY_SORTS else "recent",
        "weight_error": invalid_weight or (low is not None and high is not None and low > high),
    }


def inventory_context(request):
    results = inventory_queryset(request.GET)
    return {
        "categories": Category.objects.all(),
        "places": Location.objects.all(),
        "page": page_for(request, results),
        "result_totals": inventory_totals(results),
        **inventory_controls(request),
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
    if term and request.GET.get("match") != "list" and (record := services.resolve_code(term)):
        kind = request.GET.get("kind")
        if kind not in Piece.Kind.values:
            return detail_redirect(record.piece or record.location)
        if record.location:
            return redirect(reverse("location", args=[record.location.code]) + f"?kind={kind}")
        if record.piece.kind == kind:
            return detail_redirect(record.piece)
    if not term:
        return inventory_redirect(request)
    return render(request, "shop/search.html", {
        **inventory_context(request), "term": term, "matching_locations": location_queryset(term)[:24],
    })


@require_GET
def search_hints(request):
    term = request.GET.get("q", "").strip()[:100]
    found = services.resolve_code(term) if term else None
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
    form = CategoryForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            services.create_category(**form.cleaned_data)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "دسته ثبت شد.")
            return inventory_redirect(request)
    return form_page(request, form, "ساخت دسته", "ساخت دسته")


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
    if request.method == "POST" and form.is_valid():
        try:
            batch, pieces = services.register_pieces(
                form.save(commit=False), request.user, remember=True, quantity=form.cleaned_data["quantity"],
                request_key=form.cleaned_data["request_key"] or uuid.uuid4(),
            )
        except ValidationError as error:
            form.add_error("location", error)
        else:
            if len(pieces) == 1 and Piece.all_objects.filter(intake_batch=batch).count() == 1:
                messages.success(request, "قطعه ثبت شد و کد آن آمادهٔ چاپ است.")
                return detail_redirect(pieces[0])
            return redirect("intake-batch", request_key=batch.request_key)
    return render(request, "shop/intake.html", {"form": form})


@manager_required
@require_GET
def intake_batch(request, request_key):
    batch = get_object_or_404(IntakeBatch, request_key=request_key)
    pieces = list(batch.pieces.select_related("location", "category").order_by("pk"))
    return render(request, "shop/intake_batch.html", {"pieces": pieces, "first": pieces[0] if pieces else None})


@require_GET
def piece_detail(request, code):
    from accounting.counter_services import can_view

    piece = by_code(code, "piece")
    return render(request, "shop/piece.html", {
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
            return inventory_redirect(request)
    return render(request, "shop/confirm_delete.html", {
        "title": "حذف قطعه از موجودی", "target_name": piece.name or piece.category.name, "code": piece.code,
        "description": "قطعه از موجودی حذف می‌شود. سوابق آن در تاریخچه و گزارش‌های قبلی باقی می‌ماند.",
        "cancel_url": reverse("piece", args=[piece.code]), "blocked": blocked,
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
    active_pieces = Q(piece__available=True, piece__deleted_at__isnull=True)
    places = location_queryset(request.GET.get("q", "").strip()[:100]).annotate(
        piece_count=Count("piece", filter=active_pieces),
        known_weight=Sum("piece__net_weight", filter=active_pieces),
    )
    return render(request, "shop/locations.html", {"places": places})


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
    stats = inventory_totals(pieces)
    grouped = Piece.objects.filter(location=location, available=True, group__isnull=False)
    groups = {}
    for piece in grouped:
        groups.setdefault(piece.group_id, []).append(piece)
    return render(request, "shop/location.html", {
        **inventory_controls(request),
        "categories": Category.objects.all(),
        "place": location, "pieces": pieces, "groups": groups.items(), "stats": stats,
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


@manager_required
@require_GET
def inventory_history(request):
    events = InventoryEvent.objects.all()
    if target := request.GET.get("target"):
        events = events.filter(target=target)
    if term := request.GET.get("q", "").strip()[:100]:
        events = events.filter(Q(code__icontains=term) | Q(actor_name__icontains=term))
    return render(request, "shop/history.html", {"page": page_for(request, events), "params": request.GET})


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
@require("read_customers", legacy=True)
def customers(request):
    term = request.GET.get("q", "").strip()[:100]
    rows = Customer.objects.filter(Q(documents__isnull=False) | Q(receipts__isnull=False)
                                   | Q(vault_account__isnull=False)).annotate(
        document_count=Count("documents", distinct=True,
                             filter=Q(documents__reversal__isnull=True, documents__supersession__isnull=True)),
        archive_count=Count("receipts", filter=Q(receipts__counter_document__isnull=True), distinct=True),
    ).order_by("full_name", "pk")
    if term:
        rows = rows.filter(Q(full_name__icontains=term) | Q(national_id__contains=digits(term))
                           | Q(mobile__contains=mobile_key(term) or digits(term)))
    return render(request, "shop/customers.html", {"page": page_for(request, rows), "term": term})


@never_cache
@require_http_methods(["GET", "POST"])
@require("read_customers", legacy=True)
def customer_detail(request, public_id):
    customer = get_object_or_404(Customer, public_id=public_id)
    form = ClubCustomerForm(request.POST if request.method == "POST" else None, initial={
        "national_id": customer.national_id, "full_name": customer.full_name,
        "mobile": customer.mobile, "birthday": jalali_date(customer.birthday) if customer.birthday else "",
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
    totals = documents.aggregate(
        sales=Sum("amount", filter=Q(direction="sale"), default=0),
        purchases=Sum("amount", filter=Q(direction="buy"), default=0),
    )
    totals["sales"] += historical.filter(return_event__isnull=True).aggregate(
        total=Sum("final_amount", default=0),
    )["total"]
    return render(request, "shop/customer.html", {
        "customer": customer, "form": form, "page": page_for(request, documents),
        "historical": historical, "totals": totals, "can_edit": manager(request.user) or is_owner(request.user),
    })


@never_cache
@require_GET
@require("read_customers", legacy=True)
def sales(request):
    matches = receipt_queryset(request.GET).order_by().values("pk")
    sales = Receipt.objects.filter(pk__in=matches).annotate(line_count=Count("lines")).order_by("-purchased_at", "-pk")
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
    if not target.photo or variant not in {"thumb", "preview", "labeled", "stamp", "original"}:
        raise Http404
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
