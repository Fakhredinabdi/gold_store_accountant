"""Accounting and vault reports with linked drilldowns and Excel sheets."""
from django import forms
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from shop.exports import attachment, write_workbook_sheets
from shop.forms import JalaliDateField
from shop.presentation import jalali_date, local_minute, manager

from . import counter_reports as reports
from .access import allowed
from .counter_services import can_view
from .documents import PanelStatus
from .vault_models import VaultEvent
from .vault_views import chart_points


class ReportFilters(forms.Form):
    period = forms.ChoiceField(label="بازه", choices=[
        ("today", "امروز"), ("yesterday", "دیروز"), ("last7", "۷ روز اخیر"),
        ("month", "ماه شمسی"), ("custom", "بازهٔ دلخواه"),
    ], required=False)
    start = JalaliDateField(label="از تاریخ شمسی", required=False)
    end = JalaliDateField(label="تا تاریخ شمسی", required=False)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("period") == "custom":
            if not cleaned.get("start") or not cleaned.get("end"):
                raise forms.ValidationError("برای بازهٔ دلخواه، تاریخ شروع و پایان را وارد کنید.")
            if cleaned["start"] > cleaned["end"]:
                self.add_error("end", "تاریخ پایان باید بعد از تاریخ شروع یا برابر آن باشد.")
        return cleaned


def export_allowed(user, *, vault=False):
    return manager(user) if vault else allowed(user, "read_ledger", "export_ledger") or (
        manager(user) and can_view(user)
    )


STORE_HEADINGS = ("سند", "تاریخ و ساعت", "عملیات", "مشتری", "مبلغ سند (تومان)", "وضعیت پنل",
                  "سود یا زیان قطعی (تومان)", "برآورد (تومان)", "وضعیت سند")
VAULT_HEADINGS = ("رسید", "تاریخ و ساعت", "مشتری", "عملیات", "وزن (گرم)", "مانده (گرم)",
                  "مبلغ ناخالص (تومان)", "جریمهٔ پیشنهادی (تومان)", "جریمهٔ نهایی (تومان)", "مبلغ خالص (تومان)",
                  "مبلغ قابل دریافت (تومان)", "وجه برگشتی (تومان)")


def document_rows(rows):
    for doc in rows.iterator():
        active = not (hasattr(doc, "reversal") or hasattr(doc, "supersession"))
        estimated = doc.panel_status in reports.ESTIMATED
        yield (
            doc.code, f"{jalali_date(doc.traded_at)} {local_minute(doc.traded_at)}", doc.get_direction_display(),
            doc.customer_name, doc.amount, PanelStatus(doc.panel_status).label,
            doc.profit if active and not estimated else None, doc.profit if active and estimated else None,
            "ابطال شده" if hasattr(doc, "reversal") else "نسخهٔ قبلی" if hasattr(doc, "supersession") else "فعال",
        )


def event_rows(rows):
    return (
        (row.code, f"{jalali_date(row.effective_at)} {local_minute(row.effective_at)}", row.account.customer.full_name,
         row.get_kind_display(), row.grams, row.balance, row.gross, row.suggested_penalty,
         row.penalty, row.net, row.receivable, row.change)
        for row in rows.iterator()
    )


@never_cache
@require_GET
def report(request):
    store_allowed = can_view(request.user)
    vault_allowed = manager(request.user)
    tab = request.GET.get("tab", "store" if store_allowed else "vault")
    if (tab == "store" and not store_allowed) or (tab == "vault" and not vault_allowed) or tab not in ("store", "vault"):
        raise PermissionDenied
    vault = tab == "vault"
    can_export = export_allowed(request.user, vault=vault)
    if request.GET.get("export") == "xlsx" and not can_export:
        raise PermissionDenied
    form = ReportFilters(request.GET if request.GET else {"period": "today"})
    context = {"form": form, "tab": tab, "store_allowed": store_allowed, "vault_allowed": vault_allowed}
    if not form.is_valid():
        return render(request, "counter/reports.html", context)
    start, end = reports.date_window(form.cleaned_data)
    context.update(start=start, end=end)
    params = request.GET.copy()
    for name in ("export", "detail", "scope", "kind", "page"):
        params.pop(name, None)
    params["tab"] = tab
    report_return = reverse("accounting:reports") + "?" + params.urlencode()
    context["report_return"] = report_return
    context["store_url"] = reports.query_url("accounting:reports", **{**params.dict(), "tab": "store"})
    context["vault_url"] = reports.query_url("accounting:reports", **{**params.dict(), "tab": "vault"})
    if vault:
        scope = request.GET.get("scope", "")
        kind = request.GET.get("kind", "")
        kind = kind if kind in VaultEvent.Kind.values else ""
        rows = reports.vault_events(start, end, scope=scope, kind=kind)
        if request.GET.get("detail"):
            if request.GET.get("export") == "xlsx":
                return attachment("kamand-vault-events.xlsx", lambda stream: write_workbook_sheets(
                    stream, [("رویدادها", VAULT_HEADINGS, event_rows(rows))],
                ))
            context["page"] = Paginator(rows, 25).get_page(request.GET.get("page"))
            context["details"] = True
            context["back"] = reports.workspace_return(request.GET.get("next"))
            return render(request, "counter/reports.html", context)
        daily, totals = reports.vault_daily(start, end)
        metrics = reports.VAULT_METRICS
        title, headers, records = "رویدادهای صندوق", VAULT_HEADINGS, event_rows(rows)
    else:
        rows = reports.documents(dict(start=start, end=end))
        totals, daily = reports.store_totals(rows), reports.store_daily(rows, start, end)
        metrics = reports.STORE_METRICS
        title, headers, records = "اسناد فروشگاه", STORE_HEADINGS, document_rows(rows)
    metric_headings = tuple(f"{label} ({unit})" if unit else label for _, label, unit, _ in metrics)
    keys = [key for key, _, _, _ in metrics]
    if request.GET.get("export") == "xlsx":
        return attachment(f"kamand-{tab}-report.xlsx", lambda stream: write_workbook_sheets(stream, [
            ("خلاصه", ("از", "تا", *metric_headings),
             [(jalali_date(start), jalali_date(end), *(totals[key] for key in keys))]),
            ("روزانه", ("تاریخ", *metric_headings),
             ((jalali_date(item["day"]), *(item[key] for key in keys)) for item in daily)),
            (title, headers, records),
        ]))

    def drilldown(first, last, **options):
        dates = reports.detail_query(first, last, **options)
        if vault:
            return reports.query_url("accounting:reports", tab="vault", period="custom", detail="1",
                                     next=report_return, **dates)
        return reports.query_url("accounting:log", next=report_return, **dates)

    sales = [item["sales"] for item in daily] if not vault else []
    purchases = [item["purchases"] for item in daily] if not vault else []
    peak = max(sales + purchases, default=None)
    context.update(
        metrics=[(label, totals[key], unit, drilldown(start, end, **options)) for key, label, unit, options in metrics],
        headings=metric_headings,
        daily=[(item["day"], [(label, item[key], unit, drilldown(item["day"], item["day"], **options))
                              for key, label, unit, options in metrics], drilldown(item["day"], item["day"])) for item in daily],
        points=chart_points([item["closing"] for item in daily], step=True) if vault else chart_points(sales, ceiling=peak),
        secondary_points="" if vault else chart_points(purchases, ceiling=peak),
        chart_label="ماندهٔ پایان روز (گرم)" if vault else "مبلغ اسناد فروش و خرید (تومان)",
        export_url=reports.query_url("accounting:reports", **params.dict(), export="xlsx") if can_export else "",
    )
    return render(request, "counter/reports.html", context)
