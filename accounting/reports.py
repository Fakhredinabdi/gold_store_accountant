from datetime import timedelta
from decimal import Decimal

import jdatetime
from django.db.models import BigIntegerField, DecimalField, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from shop.presentation import digits
from .models import Activation, AppExecution, Correction, Customer, CustomerEntry, Direction, Gold, Rate, Result, Trade
from .services import business_day, midnight, quote_for, sots, total


MONEY = DecimalField(max_digits=30, decimal_places=0)


def in_range(rows, start, end):
    rows = rows.filter(event_at__lt=end)
    return rows.filter(event_at__gte=start) if start else rows


def date_window(data, default="all"):
    today = business_day(timezone.now())
    week = today - timedelta(days=(today.weekday() - 5) % 7)
    jalali = jdatetime.date.fromgregorian(date=today)
    month = jalali.replace(day=1).togregorian()
    period = data.get("period") or ("custom" if data.get("start") or data.get("end") else default)
    previous_month = jdatetime.date.fromgregorian(date=month - timedelta(days=1)).replace(day=1).togregorian()
    days = {
        "today": (today, today),
        "yesterday": (today - timedelta(days=1), today - timedelta(days=1)),
        "week": (week, today),
        "last-week": (week - timedelta(days=7), week - timedelta(days=1)),
        "month": (month, today),
        "last-month": (previous_month, month - timedelta(days=1)),
        "year": (jalali.replace(month=1, day=1).togregorian(), today),
        "all": (None, today),
        "custom": (data.get("start"), data.get("end") or today),
    }
    start, end = days[period]
    return midnight(start) if start else None, midnight(end + timedelta(days=1))


def sum_subquery(rows, group, field):
    grouped = rows.order_by().values(group).annotate(total=Sum(field)).values("total")
    return Coalesce(Subquery(grouped, output_field=MONEY), Value(0, output_field=MONEY))


def trades(data, start, end):
    corrections = Correction.objects.filter(trade=OuterRef("pk"), event_at__lt=end).order_by("-event_at", "-pk")
    results = Result.objects.filter(trade=OuterRef("pk"), event_at__lt=end, reverses__isnull=True).filter(
        Q(reversal__isnull=True) | Q(reversal__event_at__gte=end),
    )
    entries = CustomerEntry.objects.filter(trade=OuterRef("pk"), event_at__lt=end)
    executions = AppExecution.objects.filter(trade=OuterRef("pk"), event_at__lt=end)
    rows = in_range(Trade.objects.all(), start, end).annotate(
        app_weight=sum_subquery(executions, "trade", "weight"),
        current_weight=Coalesce(Subquery(corrections.values("weight")[:1]), "weight", output_field=BigIntegerField()),
        current_agreed=Coalesce(Subquery(corrections.values("agreed")[:1]), "agreed"),
        current_quote=Coalesce(Subquery(corrections.values("quote")[:1]), "quote"),
        returned=Coalesce(Subquery(corrections.values("is_return")[:1]), Value(False)),
        result_kind=Subquery(results.values("kind")[:1]),
        result_sots=Subquery(results.values("sots")[:1]),
        result_residual=Subquery(results.values("residual")[:1]),
        balance=sum_subquery(entries, "trade", "tomans"),
        cash_total=sum_subquery(entries.filter(kind=CustomerEntry.Kind.CASH), "trade", "tomans"),
    ).order_by("-event_at", "-pk")
    if query := data.get("q"):
        phone = digits(query).replace(" ", "").replace("-", "")
        criteria = (
            Q(code__icontains=digits(query)) | Q(customer_name__icontains=query)
            | Q(pk__in=Correction.objects.filter(code__icontains=digits(query), event_at__lt=end).values("trade_id"))
        )
        if phone:
            criteria |= Q(customer_phone__contains=phone)
        rows = rows.filter(criteria)
    for field in ("direction", "actor"):
        if value := data.get(field):
            rows = rows.filter(**{"direction" if field == "direction" else "actor_name__icontains": value})
    if data.get("amount") is not None:
        rows = rows.filter(current_agreed=data["amount"])
    if data.get("weight") is not None:
        rows = rows.filter(current_weight=sots(data["weight"]))
    status = data.get("status")
    if status == "pending":
        rows = rows.filter(result_kind__isnull=True, returned=False)
    elif status in Result.Kind.values:
        rows = rows.filter(result_kind=status, returned=False)
    elif status == "returned":
        rows = rows.filter(returned=True)
    elif status == "paid":
        rows = rows.filter(balance=0)
    elif status == "due":
        rows = rows.exclude(balance=0)
    elif status == "receivable":
        rows = rows.filter(balance__gt=0)
    elif status == "payable":
        rows = rows.filter(balance__lt=0)
    elif status == "partial":
        rows = rows.exclude(balance=0).exclude(cash_total=0).filter(returned=False)
    return rows


def customers(start, end):
    entries = CustomerEntry.objects.filter(customer=OuterRef("pk"), event_at__lt=end)
    rows = Customer.objects.filter(Q(created_at__lt=end) | Q(pk__in=CustomerEntry.objects.filter(event_at__lt=end).values("customer_id")))
    return rows.annotate(
        balance=sum_subquery(entries, "customer", "tomans"),
        opening_balance=sum_subquery(entries.filter(event_at__lt=start), "customer", "tomans") if start else Value(0),
    )


def cash(start, end):
    return in_range(CustomerEntry.objects.filter(Q(kind=CustomerEntry.Kind.CASH) | Q(reverses__kind=CustomerEntry.Kind.CASH)), start, end).select_related(
        "customer", "trade", "reverses", "correction",
    ).order_by("-event_at", "-pk")


def overview(start, end):
    active = Activation.objects.filter(event_at__lt=end).exists()
    gold = Gold.objects.filter(event_at__lt=end)
    rates = Rate.objects.filter(event_at__lt=end).order_by("-event_at", "-pk")
    rate = rates.first()
    result = in_range(Result.objects.all(), start, end)
    open_accounts = customers(start, end)
    paid = cash(start, end)
    period_trades = trades({}, start, end)
    stock = {}
    for account in Gold.Account:
        rows = gold.filter(account=account)
        opening = Q(trade__isnull=True)
        if start:
            opening |= Q(event_at__lt=start)
        stock[account] = {
            "opening": total(rows.filter(opening), "sots"),
            "movement": total(rows.exclude(opening), "sots"),
            "closing": total(rows, "sots"),
        }
    gold_total = sum(row["closing"] for row in stock.values())
    mixed = result.filter(kind=Result.Kind.MIXED)
    balances = CustomerEntry.objects.filter(event_at__lt=end).order_by().values("customer").annotate(
        net=Sum("tomans"),
    )
    payables = sum(-amount for amount in balances.filter(net__lt=0).values_list("net", flat=True))
    receivables = sum(balances.filter(net__gt=0).values_list("net", flat=True))
    received = Q(kind=CustomerEntry.Kind.CASH, tomans__lt=0) | Q(reverses__kind=CustomerEntry.Kind.CASH, reverses__tomans__lt=0)
    return {
        "active": active, "stock": stock, "gold_total": gold_total, "rate": rate,
        "valuation": quote_for(gold_total, rate.tomans) if rate else None,
        "matched": total(result.filter(kind=Result.Kind.MATCHED), "sots"),
        "mixed": total(mixed, "sots"), "residual": total(mixed, "residual"),
        "receivables": receivables, "payables": payables,
        "inflow": -total(paid.filter(received), "tomans"),
        "outflow": total(paid.exclude(received), "tomans"),
        "purchase_count": period_trades.filter(returned=False, direction=Direction.PURCHASE).count(),
        "sale_count": period_trades.filter(returned=False, direction=Direction.SALE).count(),
        "sales_total": total(period_trades.filter(direction=Direction.SALE), "current_agreed"),
        "purchases_total": total(period_trades.filter(direction=Direction.PURCHASE), "current_agreed"),
        "pending": trades({"status": "pending"}, None, end).count(),
        "rates": in_range(rates, start, end), "accounts": open_accounts,
    }
