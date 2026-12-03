import hashlib
from io import BytesIO
from datetime import timedelta

from django import forms as django_forms
from django.contrib import messages
from django.contrib.auth import get_user_model, update_session_auth_hash
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from PIL import Image, ImageOps

from shop.photos import render_photo
from shop.presentation import digits
from . import exports, forms, reports, services
from .access import allowed, audit, is_owner, require
from .models import Activation, Customer, CustomerEntry, Evidence, Owner, Rate, Trade, Upload


def page(request, rows):
    return Paginator(rows, 25).get_page(request.GET.get("page"))


def form_page(request, form, title, *, submit="ثبت", **context):
    return render(request, "accounting/form.html", {"form": form, "title": title, "submit": submit, **context})


@require("read_ledger")
@require_GET
@never_cache
def dashboard(request):
    start, end = reports.date_window({}, "today")
    return render(request, "accounting/dashboard.html", {
        **reports.overview(start, end),
        "recent": reports.trades({}, None, end)[:8],
        "due_rows": reports.trades({"status": "due"}, None, end).order_by("event_at", "pk")[:6],
        "yesterday_at_this_time": timezone.now() - timedelta(hours=24),
    })


@require("read_ledger", "post_trade")
@require_http_methods(["GET", "POST"])
@never_cache
def new_trade(request):
    if not Activation.objects.exists():
        return redirect("accounting:dashboard")
    form = forms.TradeForm(request.POST if request.method == "POST" else None, initial={"direction": "sale"})
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        event_at = form.event_time()
        try:
            if data["waiver"] and services.business_day(event_at) >= services.business_day(timezone.now()):
                raise ValidationError("برای معاملهٔ امروز عکس جنس و فاکتور را انتخاب کنید.")
            amount = data["agreed"]
            rate = Rate.objects.filter(event_at__lte=event_at).order_by("-event_at", "-pk").first()
            trade = services.post_trade(
                actor=request.user, request_key=data["request_key"], event_at=event_at,
                direction=data["direction"], weight=services.sots(data["weight"]),
                rate=rate.tomans if rate else 0, agreed=amount, full_name=data["full_name"], phone=data["phone"],
                uploads=data["uploads"], waiver=data["waiver"],
                payment={"amount": amount, "method": CustomerEntry.Method.OTHER} if data["paid"] else None,
                execution={"amount": amount, "weight": services.sots(data["app_weight"])},
            )
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "معامله ثبت شد.")
            return redirect("accounting:trade", code=trade.code)
    return render(request, "accounting/new.html", {"form": form})



@require_GET
@never_cache
def lookup(request):
    if not allowed(request.user, "read_ledger", "post_trade"):
        raise PermissionDenied
    query = request.GET.get("q", "").strip()[:150]
    if len(query) < 2:
        return JsonResponse({"customers": []})
    phone = digits(query).replace(" ", "").replace("-", "")
    criteria = Q(full_name__icontains=query)
    if phone:
        criteria |= Q(mobile__contains=phone)
    rows = Customer.objects.filter(criteria)[:15]
    return JsonResponse({"customers": [
        {"id": row.public_id, "name": row.full_name, "phone": row.mobile} for row in rows
    ]})


@require_POST
@never_cache
def upload(request):
    from shop.presentation import manager
    if not (manager(request.user) or is_owner(request.user)):
        raise PermissionDenied
    if not allowed(request.user, "read_ledger", "post_trade"):
        raise PermissionDenied
    form = forms.UploadForm(request.POST, request.FILES)
    if not form.is_valid():
        return JsonResponse({"error": form.errors["photo"][0]}, status=400)
    photo = form.cleaned_data["photo"]
    digest = hashlib.sha256()
    for chunk in photo.chunks():
        digest.update(chunk)
    photo.seek(0)
    with Image.open(photo) as image:
        format_name = image.format
    photo.seek(0)
    row = Upload(actor=request.user, sha256=digest.hexdigest(), format=format_name)
    row.photo.save(f"upload.{format_name.lower()}", photo, save=False)
    try:
        row.save(force_insert=True)
    except Exception:
        row.photo.delete(save=False)
        raise
    return JsonResponse({"id": row.pk, "name": photo.name}, status=201)


@require("read_ledger", "read_evidence")
@require_GET
@never_cache
def photo(request, code, photo_id, variant):
    evidence = get_object_or_404(Evidence.objects.select_related("upload"), trade__code=code, upload_id=photo_id)
    upload = evidence.upload
    formats = {
        "JPEG": ("jpeg", "image/jpeg"), "PNG": ("png", "image/png"), "WEBP": ("webp", "image/webp"),
        "HEIF": ("heif", "image/heif"), "HEIC": ("heic", "image/heic"),
    }
    try:
        if variant == "zoom":
            return render(request, "accounting/zoom.html", {"evidence": evidence, "code": code})
        if variant == "thumb":
            return FileResponse(render_photo(upload), content_type="image/jpeg")
        if variant == "preview" and upload.format in {"HEIF", "HEIC"}:
            data = BytesIO()
            with upload.photo.open("rb") as source, Image.open(source) as image:
                ImageOps.exif_transpose(image).convert("RGB").save(data, format="JPEG", quality=90)
            data.seek(0)
            return FileResponse(data, content_type="image/jpeg")
        if variant == "original":
            suffix, mime = formats[upload.format]
            response = FileResponse(upload.photo.open("rb"), content_type=mime, filename=f"{code}-{photo_id}.{suffix}")
            response["X-Content-Type-Options"] = "nosniff"
            return response
    except (OSError, KeyError) as error:
        raise Http404 from error
    raise Http404


@require("read_ledger")
@require_GET
@never_cache
def trade_detail(request, code):
    start, end = reports.date_window({})
    trade = get_object_or_404(reports.trades({}, start, end).select_related("customer"), code=code.upper())
    return render(request, "accounting/trade.html", {
        "trade": trade,
        "photos": trade.evidence.select_related("upload") if allowed(request.user, "read_evidence") else [],
        "entries": trade.customer_entries.order_by("event_at", "pk"),
        "executions": trade.executions.order_by("event_at", "pk"),
        "movements": trade.gold_entries.select_related("correction").order_by("event_at", "pk"),
        "corrections": trade.corrections.order_by("event_at", "pk"),
        "results": trade.results.select_related("reverses").order_by("event_at", "pk"),
    })


@require("read_ledger")
@require_http_methods(["GET", "POST"])
@never_cache
def trade_action(request, code, action):
    trade = get_object_or_404(Trade, code=code.upper())
    balance = services.total(trade.customer_entries.all(), "tomans")
    if action == "payment":
        services.require_poster(request.user)
        form_class = forms.ConfirmForm
        title = "تأیید دریافت از مشتری" if balance > 0 else "تأیید پرداخت به مشتری"
    elif action == "reverse":
        services.require_owner(request.user)
        form_class = forms.ReverseForm
        title = "ثبت معکوس معامله"
    else:
        raise Http404
    form = form_class(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            key = form.cleaned_data["request_key"]
            if action == "payment":
                services.settle(request.user, trade, key, timezone.now(), None, CustomerEntry.Method.OTHER)
            else:
                services.correct(request.user, trade, key, timezone.now(), form.cleaned_data["reason"], returning=True)
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "ثبت شد.")
            return redirect("accounting:trade", code=trade.code)
    return form_page(request, form, title, submit=title, code=trade.code, trade=trade,
                     balance=balance if action == "payment" else None)


@require("read_ledger")
@require_GET
@never_cache
def report(request, section):
    if section not in {"trades", "customers", "open", "cash", "profit", "rates", "photos", "export"}:
        raise Http404
    if section == "photos" and not allowed(request.user, "read_evidence"):
        raise PermissionDenied
    if section == "export" and not allowed(request.user, "export_ledger"):
        raise PermissionDenied
    form = forms.ReportForm(request.GET)
    if not form.is_valid():
        return render(request, "accounting/report.html", {"form": form, "section": section}, status=400)
    data = form.cleaned_data
    start, end = reports.date_window(data)
    context = {"form": form, "section": section, "query": request.GET.urlencode()}
    if section == "export":
        response = exports.generate(request, data, start, end)
        audit("ledger_exported", request.user, start=start.isoformat() if start else None, cutoff=end.isoformat())
        return response
    if section in {"trades", "photos"}:
        rows = reports.trades(data, start, end)
        if section == "photos":
            rows = rows.filter(evidence__isnull=False).distinct().prefetch_related("evidence__upload")
        context["page"] = page(request, rows)
    if section in {"customers", "open"}:
        rows = reports.customers(start, end)
        if section == "open":
            if data.get("status") == "receivable":
                rows = rows.filter(balance__gt=0)
            elif data.get("status") == "payable":
                rows = rows.filter(balance__lt=0)
            else:
                rows = rows.exclude(balance=0)
        if data.get("q"):
            rows = rows.filter(Q(full_name__icontains=data["q"]) | Q(mobile__contains=digits(data["q"])))
        context["page"] = page(request, rows)
    if section == "cash":
        context["page"] = page(request, reports.cash(start, end))
    if section in {"profit", "rates"}:
        context.update(reports.overview(start, end))
        if section == "rates":
            context["page"] = page(request, context["rates"])
    return render(request, "accounting/report.html", context)


@require("read_ledger")
@require_http_methods(["GET", "POST"])
@never_cache
def statement(request, public_id):
    customer = get_object_or_404(Customer, public_id=public_id)
    form = forms.ReportForm(request.GET)
    if not form.is_valid():
        return render(request, "accounting/statement.html", {"form": form, "customer": customer}, status=400)
    start, end = reports.date_window(form.cleaned_data)
    entries = customer.ledger_entries.select_related("trade", "correction")
    payment = forms.PaymentForm(request.POST if request.method == "POST" else None)
    if request.method == "POST":
        services.require_poster(request.user)
        if payment.is_valid():
            data = payment.cleaned_data
            try:
                services.settle(request.user, None, data["request_key"], data["event_at"], data["amount"],
                                data["method"], customer=customer)
            except ValidationError as error:
                payment.add_error(None, error)
            else:
                messages.success(request, "تسویهٔ ماندهٔ افتتاحیه ثبت شد.")
                return redirect("accounting:statement", public_id=customer.public_id)
    return render(request, "accounting/statement.html", {
        "form": form, "customer": customer, "payment": payment,
        "balance": services.total(entries.filter(event_at__lt=end), "tomans"),
        "opening": services.total(entries.filter(event_at__lt=start), "tomans") if start else 0,
        "opening_due": services.total(entries.filter(trade__isnull=True), "tomans"),
        "page": page(request, reports.in_range(entries, start, end).order_by("-event_at", "-pk")),
    })


@require(owner=True)
@require_GET
@never_cache
def settings_page(request):
    return render(request, "accounting/settings.html", {
        "active": Activation.objects.first(),
        "accounts": get_user_model().objects.order_by("username"),
        "import_open": services.initial_import_open(Activation.objects.first(), timezone.now()),
    })


@require(owner=True)
@require_http_methods(["GET", "POST"])
@never_cache
def setting_action(request, action):
    fields = {
        "activate": (forms.ActivationForm, "ثبت افتتاحیه و فعال‌سازی"),
        "rate": (forms.RateForm, "ثبت نرخ ارزش‌گذاری"),
        "finish-import": (django_forms.Form, "پایان ورود حساب‌های قبلی"),
        "customer": (forms.ContactForm, "ثبت پروندهٔ مشتری"),
    }
    if action not in fields:
        raise Http404
    form_class, title = fields[action]
    form = form_class(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            if action == "activate":
                services.activate(
                    actor=request.user, event_at=services.midnight(data["day"] or services.business_day(timezone.now())),
                    physical=int(data["physical"] * 1000),
                    app=0, rate=data["rate"], balances=data["balances"],
                )
            elif action == "finish-import":
                services.finish_import(request.user)
            elif action == "rate":
                services.rate_entry(request.user, timezone.now(), data["rate"])
            else:
                with transaction.atomic():
                    services.lock_ledger()
                    if Customer.objects.filter(mobile=data["phone"]).exists():
                        raise ValidationError("این شماره در دفتر ثبت شده است.")
                    customer = Customer.objects.create(full_name=data["full_name"], mobile=data["phone"])
                    audit("customer_created", request.user, customer=customer.pk)
        except ValidationError as error:
            form.add_error(None, error)
        except IntegrityError:
            form.add_error(None, "شماره ملی قبلاً در پروندهٔ مشتری ثبت شده است.")
        else:
            messages.success(request, "اطلاعات ثبت شد.")
            return redirect("accounting:dashboard" if action in {"activate", "rate"} else "accounting:settings")
    return form_page(request, form, title, activation=action == "activate")


@require(owner=True)
@require_http_methods(["GET", "POST"])
@never_cache
def account_edit(request, pk=None):
    users = get_user_model().objects
    account = get_object_or_404(users, pk=pk) if pk else None
    permission_labels = dict(Owner._meta.permissions)
    permissions = Permission.objects.filter(content_type__app_label="accounting", codename__in=permission_labels)
    initial = {
        "username": account.username, "full_name": account.get_full_name(), "active": account.is_active,
        "permissions": account.user_permissions.filter(id__in=permissions).values_list("codename", flat=True),
    } if account else {"active": True}
    form = forms.AccountForm(
        request.POST if request.method == "POST" else None,
        account=account, initial=initial, permissions=permission_labels.items(),
    )
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        primary = account and account.pk == request.user.pk
        if primary and not data["active"]:
            form.add_error("active", "حساب مدیر اصلی باید فعال بماند.")
        else:
            try:
                with transaction.atomic():
                    edited = users.select_for_update().get(pk=pk) if pk else users.model()
                    edited.username = data["username"]
                    edited.first_name, edited.last_name = data["full_name"], ""
                    edited.is_active = data["active"]
                    if data["password"]:
                        edited.set_password(data["password"])
                    edited.save()
                    edited.user_permissions.remove(*permissions)
                    edited.user_permissions.add(*permissions.filter(codename__in=data["permissions"]))
                    audit("permissions_changed", request.user, user_id=edited.pk, username=edited.username,
                          active=data["active"], permissions=sorted(data["permissions"]), password_changed=bool(data["password"]))
            except IntegrityError:
                form.add_error("username", "نام کاربری قبلاً ثبت شده است.")
            else:
                if primary and data["password"]:
                    update_session_auth_hash(request, edited)
                messages.success(request, "حساب کاربری ذخیره شد.")
                return redirect("accounting:settings")
    return form_page(request, form, "ویرایش حساب" if account else "حساب کاربری جدید")
