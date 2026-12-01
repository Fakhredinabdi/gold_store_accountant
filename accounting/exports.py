from decimal import Decimal

from django.urls import reverse
from openpyxl import Workbook

from shop.exports import attachment
from shop.presentation import jalali_date, local_minute
from .models import Correction
from .reports import cash, customers, in_range, overview, trades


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


def payment_status(trade):
    if trade.returned:
        return "ثبت معکوس"
    if trade.balance:
        return "دریافتنی" if trade.balance > 0 else "پرداختنی"
    return "از مشتری دریافت شد" if trade.direction == "sale" else "به مشتری پرداخت شد"


def generate(request, data, start, end):
    wb = Workbook()
    trade_sheet = wb.active
    trade_sheet.title = "معامله‌ها"
    fill(trade_sheet, [
        "کد", "تاریخ", "ساعت تهران", "مشتری", "تلفن", "نوع معامله", "وزن طلا (گرم)", "وزن آب‌شده (گرم)",
        "مبلغ واقعی معامله (تومان)", "سود / زیان (سوت)", "مانده (تومان)", "وضعیت", "کاربر",
    ], [
        (
            row.code, jalali_date(row.event_at), local_minute(row.event_at), row.customer_name,
            row.customer_phone, row.get_direction_display(),
            Decimal(row.weight if row.returned else row.current_weight) / 1000,
            row.app_weight / 1000, row.agreed if row.returned else row.current_agreed,
            0 if row.returned else row.result_sots, row.balance,
            payment_status(row), row.actor_name,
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
    fill(sheet, ["تاریخ", "ساعت تهران", "مشتری", "معامله", "رویداد", "دریافت (تومان)", "پرداخت (تومان)", "کاربر"], [
        (
            jalali_date(row.event_at), local_minute(row.event_at), row.customer.full_name,
            row.trade.code if row.trade else "", "ثبت معکوس" if row.reverses_id else "تسویه",
            -row.tomans if (row.reverses or row).tomans < 0 else 0,
            row.tomans if (row.reverses or row).tomans > 0 else 0, row.actor_name,
        ) for row in cash(start, end)
    ])
    for cell in sheet["D"][1:]:
        if cell.value:
            cell.hyperlink = request.build_absolute_uri(reverse("accounting:trade", args=[cell.value]))
            cell.style = "Hyperlink"
    sheet = wb.create_sheet("سود و موجودی")
    summary = overview(start, end)
    fill(sheet, ["ردیف", "مقدار", "واحد"], [
        ("کل موجودی طلا", summary["gold_total"], "سوت"),
        ("سود طلا در بازه", summary["matched"], "سوت"),
        *([("نتیجهٔ معاملات قدیمی با اختلاف نقدی", summary["mixed"], "سوت"),
           ("اختلاف نقدی", summary["residual"], "تومان")] if summary["mixed"] or summary["residual"] else []),
        ("نرخ پایان دوره", summary["rate"].tomans if summary["rate"] else "قیمت ثبت نشده", "تومان بر گرم"),
        ("ارزش پایان دوره", summary["valuation"], "تومان"),
        ("دریافتنی", summary["receivables"], "تومان"),
        ("پرداختنی", summary["payables"], "تومان"),
    ])
    sheet.append(["قیمت دلخواه هر گرم", summary["rate"].tomans if summary["rate"] else None, "تومان بر گرم"])
    price_cell = sheet.cell(sheet.max_row, 2).coordinate
    sheet.append(["ارزش طلا با قیمت دلخواه", f'=IF(ISNUMBER({price_cell}),ROUND(B2*{price_cell}/1000,0),"")', "تومان"])
    sheet.column_dimensions["A"].width = 38
    sheet = wb.create_sheet("ثبت‌های معکوس و اصلاحات")
    fill(sheet, ["کد ثبت", "کد معامله", "تاریخ", "ساعت تهران", "مشتری", "دلیل", "ثبت‌کننده"], [
        (row.code, row.trade.code, jalali_date(row.event_at), local_minute(row.event_at),
         row.trade.customer_name, row.reason, row.actor_name)
        for row in in_range(Correction.objects.select_related("trade"), start, end).order_by("event_at", "pk")
    ])
    for cell in sheet["B"][1:]:
        cell.hyperlink = request.build_absolute_uri(reverse("accounting:trade", args=[cell.value]))
        cell.style = "Hyperlink"
    return attachment("accounting.xlsx", wb.save)
