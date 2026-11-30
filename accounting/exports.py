from decimal import Decimal

from django.urls import reverse
from openpyxl import Workbook

from shop.exports import attachment
from shop.presentation import jalali_date, local_minute
from .models import Gold
from .reports import cash, customers, overview, trades


def fill(sheet, headings, rows):
    sheet.sheet_view.rightToLeft = True
    sheet.freeze_panes = "B2"
    sheet.append(headings)
    for row in rows:
        sheet.append(row)
        for cell, value in zip(sheet[sheet.max_row], row):
            if isinstance(value, str):
                cell.data_type = "s"
    sheet.auto_filter.ref = sheet.dimensions
    for column in sheet.columns:
        sheet.column_dimensions[column[0].column_letter].width = 28


def app_status(trade):
    if trade.returned:
        return "برگشت خورده"
    return {
        "matched": "تکمیل آب‌شده",
        "mixed": "تکمیل با اختلاف نقدی",
    }.get(trade.result_kind, "در انتظار تکمیل آب‌شده")


def generate(request, data, start, end):
    wb = Workbook()
    trade_sheet = wb.active
    trade_sheet.title = "معامله‌ها"
    fill(trade_sheet, [
        "کد", "تاریخ", "ساعت تهران", "مشتری", "تلفن", "نوع معامله", "وزن (گرم)", "وزن (سوت)",
        "برآورد (تومان)", "توافق (تومان)", "مانده (تومان)", "وضعیت آب‌شده", "کاربر",
    ], [
        (
            row.code, jalali_date(row.event_at), local_minute(row.event_at), row.customer_name,
            row.customer_phone, row.get_direction_display(), Decimal(row.current_weight) / 1000,
            row.current_weight, row.current_quote, row.current_agreed, row.balance, app_status(row), row.actor_name,
        ) for row in trades(data, start, end)
    ])
    for cell in trade_sheet["A"][1:]:
        cell.hyperlink = request.build_absolute_uri(reverse("accounting:trade", args=[cell.value]))
        cell.style = "Hyperlink"

    sheet = wb.create_sheet("مشتریان")
    fill(sheet, ["نام", "تلفن", "ماندهٔ ابتدای دوره (تومان)", "ماندهٔ پایان دوره (تومان)"], [
        (row.full_name, row.mobile, row.opening_balance, row.balance) for row in customers(start, end)
    ])
    sheet = wb.create_sheet("دریافت و پرداخت")
    fill(sheet, ["تاریخ", "ساعت تهران", "مشتری", "معامله", "روش", "دریافت (تومان)", "پرداخت (تومان)", "کاربر"], [
        (
            jalali_date(row.event_at), local_minute(row.event_at), row.customer.full_name,
            row.trade.code if row.trade else "", row.get_method_display(),
            max(0, -row.tomans), max(0, row.tomans), row.actor_name,
        ) for row in cash(start, end)
    ])
    for cell in sheet["D"][1:]:
        if cell.value:
            cell.hyperlink = request.build_absolute_uri(reverse("accounting:trade", args=[cell.value]))
            cell.style = "Hyperlink"
    sheet = wb.create_sheet("سود و موجودی")
    summary = overview(start, end)
    fill(sheet, ["ردیف", "مقدار", "واحد"], [
        *[
            (f"{account.label} · {label}", summary["stock"][account][field], "سوت")
            for account in Gold.Account for field, label in [
                ("opening", "ابتدای دوره"), ("movement", "گردش دوره"), ("closing", "پایان دوره"),
            ]
        ],
        ("کل موجودی طلا", summary["gold_total"], "سوت"),
        ("سود طلای تطبیق‌یافته", summary["matched"], "سوت"),
        ("نتیجهٔ طلای معاملات مختلط", summary["mixed"], "سوت"),
        ("اختلاف نقدی معاملات مختلط", summary["residual"], "تومان"),
        ("نرخ پایان دوره", summary["rate"].tomans if summary["rate"] else "قیمت ثبت نشده", "تومان بر گرم"),
        ("ارزش پایان دوره", summary["valuation"], "تومان"),
        ("دریافتنی", summary["receivables"], "تومان"),
        ("پرداختنی", summary["payables"], "تومان"),
    ])
    return attachment("accounting.xlsx", wb.save)
