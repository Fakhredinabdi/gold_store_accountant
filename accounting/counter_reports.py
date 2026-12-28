"""Shared date, ledger selection and aggregation for the counter workspace."""
import re
from datetime import datetime, time, timedelta
from decimal import Decimal
from urllib.parse import urlencode, urlsplit

import jdatetime
from django.db.models import Case, CharField, Count, DecimalField, Exists, ExpressionWrapper, F, OuterRef, Q, Subquery, Sum, Value, When
from django.db.models.functions import Coalesce, TruncDate
from django.urls import reverse
from django.utils import timezone

from shop.models import Code
from shop.presentation import TEHRAN, digits, jalali_date, key, mobile_key

from .documents import Document, DocumentLine, PanelEvent, PanelStatus
from .vault_models import VaultAccount, VaultEvent

ZERO = Decimal(0)
ESTIMATED = (PanelStatus.PENDING, PanelStatus.MATCH)
STORE_METRICS = (
    ("sales", "مبلغ اسناد فروش", "تومان", {"direction": "sale"}),
    ("purchases", "مبلغ اسناد خرید", "تومان", {"direction": "buy"}),
    ("fixed", "سود یا زیان قطعی", "تومان", {"result": "fixed"}),
    ("estimated", "برآورد اسناد در انتظار پنل یا تطبیق", "تومان", {"result": "estimated"}),
    ("count", "تعداد اسناد فعال", "", {}),
)
VAULT_METRICS = (
    ("opening", "گرم اول بازه", "گرم", {"scope": "opening"}),
    ("closing", "گرم پایان بازه", "گرم", {"scope": "closing"}),
    ("deposited", "گرم واریز", "گرم", {"kind": "deposit"}),
    ("withdrawn", "گرم برداشت", "گرم", {"kind": "withdraw"}),
    ("gross", "مبلغ ناخالص فروش", "تومان", {"kind": "withdraw"}),
    ("penalty", "جریمهٔ نهایی", "تومان", {"kind": "withdraw"}),
    ("net", "پرداخت خالص", "تومان", {"kind": "withdraw"}),
)


def midnight(day):
    return datetime.combine(day, time.min, TEHRAN)


def bounded(rows, field, start=None, end=None):
    if start:
        rows = rows.filter(**{field + "__gte": midnight(start)})
    if end:
        rows = rows.filter(**{field + "__lt": midnight(end + timedelta(days=1))})
    return rows


def date_window(data):
    today = timezone.localdate(timezone=TEHRAN)
    jalali = jdatetime.date.fromgregorian(date=today)
    period = data.get("period") or "today"
    if period == "custom":
        return data.get("start") or today, data.get("end") or today
    if period == "yesterday":
        yesterday = today - timedelta(days=1)
        return yesterday, yesterday
    if period == "last7":
        return today - timedelta(days=6), today
    if period == "month":
        return jalali.replace(day=1).togregorian(), today
    return today, today


def include_panel(queryset):
    latest = PanelEvent.objects.filter(document_id=OuterRef("pk")).order_by("-pk")
    return queryset.annotate(
        panel_status=Case(
            When(reversal__panel_for_reconciliation__isnull=False,
                 reversal__created_at__gte=Subquery(latest.values("created_at")[:1]), then=Value(PanelStatus.MATCH)),
            default=Subquery(latest.values("status")[:1]), output_field=CharField(),
        ),
        profit=Subquery(latest.values("profit")[:1]),
        result_rate=Coalesce(Subquery(latest.values("rate")[:1]), "gram_rate"),
    ).annotate(
        profit_grams=ExpressionWrapper(F("profit") / F("result_rate"), output_field=DecimalField()),
    )


def piece_match(value):
    aliases = Code.objects.filter(key__contains=key(value), piece__isnull=False).values("piece_id")
    return Exists(DocumentLine.objects.filter(document_id=OuterRef("pk")).filter(
        Q(code__icontains=digits(value)) | Q(piece_id__in=Subquery(aliases)),
    ))


def customer_match(value):
    return Q(customer_name__icontains=value) | Q(customer_mobile__contains=mobile_key(value) or digits(value))


def documents(filters, source=None):
    if source is None:
        source = Document.objects.filter(log_exclusion__isnull=True)
    history = filters.get("history")
    if history == "void":
        source = source.filter(reversal__isnull=False)
    elif history == "previous":
        source = source.filter(supersession__isnull=False)
    elif history == "queue":
        source = source.filter(supersession__isnull=True)
    elif history != "all":
        source = source.filter(reversal__isnull=True, supersession__isnull=True)
    rows = include_panel(source.select_related("reversal", "supersession", "revision"))
    rows = bounded(rows, "traded_at", filters.get("start"), filters.get("end"))
    if value := filters.get("q", "").strip():
        match = customer_match(value) | Q(piece_match(value))
        if code := re.fullmatch(r"(?:[Kk][- ]?)?0*(\d{1,15})", digits(value)):
            number = int(code.group(1))
            match |= Q(pk=number, revision__isnull=True) | Q(revision__root_id=number)
        rows = rows.filter(match)
    if value := filters.get("customer"):
        rows = rows.filter(customer_match(value))
    if value := filters.get("code"):
        rows = rows.filter(piece_match(value))
    if value := filters.get("direction"):
        rows = rows.filter(direction=value)
    if value := filters.get("kind"):
        rows = rows.filter(Exists(DocumentLine.objects.filter(document_id=OuterRef("pk"), kind=value)))
    if value := filters.get("status"):
        rows = rows.filter(panel_status=value)
    if filters.get("result") == "fixed":
        rows = rows.exclude(panel_status__in=ESTIMATED)
    elif filters.get("result") == "estimated":
        rows = rows.filter(panel_status__in=ESTIMATED)
    return rows


def store_fields():
    estimated = Q(panel_status__in=ESTIMATED)
    return {
        "sales": Sum("amount", filter=Q(direction=Document.Direction.SALE), default=ZERO),
        "purchases": Sum("amount", filter=Q(direction=Document.Direction.BUY), default=ZERO),
        "fixed": Sum("profit", filter=~estimated, default=ZERO),
        "estimated": Sum("profit", filter=estimated, default=ZERO),
        "count": Count("pk"),
    }


def store_totals(rows):
    return rows.filter(reversal__isnull=True, supersession__isnull=True).aggregate(**store_fields())


def store_daily(rows, start, end):
    grouped = {record["day"]: record for record in rows.order_by().annotate(
        day=TruncDate("traded_at", tzinfo=TEHRAN)).values("day").annotate(**store_fields())}
    return [grouped.get(day, {"day": day, **dict.fromkeys((m[0] for m in STORE_METRICS), ZERO)})
            for day in days(start, end)]


def days(start, end):
    return (start + timedelta(days=index) for index in range((end - start).days + 1))


def vault_fields():
    deposit = Q(kind=VaultEvent.Kind.DEPOSIT)
    return {
        "deposited": Sum("grams", filter=deposit, default=ZERO),
        "withdrawn": Sum("grams", filter=~deposit, default=ZERO),
        "gross": Sum("gross", filter=~deposit, default=ZERO),
        "penalty": Sum("penalty", filter=~deposit, default=ZERO),
        "net": Sum("net", filter=~deposit, default=ZERO),
    }


def vault_events(start, end, *, scope="", kind=""):
    rows = VaultEvent.objects.current().filter(account__in=VaultAccount.objects.active()).select_related(
        "account__customer", "external_fund",
    )
    if scope == "opening":
        rows = rows.filter(effective_at__lt=midnight(start))
    elif scope == "closing":
        rows = bounded(rows, "effective_at", end=end)
    else:
        rows = bounded(rows, "effective_at", start, end)
    return rows.filter(kind=kind) if kind else rows


def vault_daily(start, end):
    opening = vault_events(start, end, scope="opening").aggregate(**vault_fields())
    balance = opening["deposited"] - opening["withdrawn"]
    grouped = {record["day"]: record for record in vault_events(start, end).order_by().annotate(
        day=TruncDate("effective_at", tzinfo=TEHRAN)).values("day").annotate(**vault_fields())}
    daily = []
    for day in days(start, end):
        record = grouped.get(day, {"day": day, **dict.fromkeys(vault_fields(), ZERO)})
        record["opening"] = balance
        balance += record["deposited"] - record["withdrawn"]
        record["closing"] = balance
        daily.append(record)
    totals = {key: sum(record[key] for record in daily) for key in vault_fields()}
    totals.update(opening=daily[0]["opening"], closing=balance)
    return daily, totals


def query_url(name, **params):
    return reverse(name) + "?" + urlencode(params)


def workspace_return(value):
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return ""
    parsed = urlsplit(value)
    if parsed.path in (reverse("vault-reports"), reverse("accounting:log"), reverse("accounting:reports"), reverse("accounting:dashboard")):
        return value
    return ""


def detail_query(start, end, **params):
    return dict(start=jalali_date(start), end=jalali_date(end), **params)
