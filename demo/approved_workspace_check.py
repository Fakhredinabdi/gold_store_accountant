"""Run the approved Kamand flows against an isolated, seeded demo."""
import argparse
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from zoneinfo import ZoneInfo

import jdatetime
from playwright.sync_api import expect, sync_playwright

from counter_browser_check import assert_width, launch

WIDTHS = (320, 390, 834, 1440)
TEHRAN = ZoneInfo("Asia/Tehran")


def national_id(index):
    prefix = f"{index:09d}"
    checksum = sum(int(digit) * (10 - place) for place, digit in enumerate(prefix)) % 11
    return prefix + str(checksum if checksum < 2 else 11 - checksum)


def field(page, name, value):
    page.locator(f'[name="{name}"]').fill(str(value))


def link(page, label):
    return page.locator("main").get_by_role("link", name=label, exact=True)


def button(page, label):
    return page.locator("main").get_by_role("button", name=label, exact=True)


def screenshot(page, path, title):
    assert_width(page)
    page.screenshot(path=str(path / (title + ".png")))


def buy_stock(page, base, mobile, name, identity):
    page.goto(urljoin(base, "/accounting/entry/buy/"))
    with page.expect_response(lambda response: "/accounting/club/lookup/" in response.url and response.ok):
        field(page, "mobile", mobile)
    for name_key, value in (("full_name", name), ("national_id", identity), ("gram_rate", 10000000)):
        field(page, name_key, value)
    field(page, "rows-0-net_weight", 10)
    field(page, "rows-0-entered_weight", 9)
    button(page, "افزودن سکه").click()
    field(page, "rows-1-net_weight", 1)
    for index in (0, 1):
        for field_name in ("category", "location"):
            select = page.locator(f'[name="rows-{index}-{field_name}"]')
            select.select_option(index=1)
    page.locator('input[name="panel"][value="skipped"]').check()
    button(page, "بازبینی سند").click()
    expect(page.get_by_role("heading", name="بازبینی خرید")).to_be_visible()
    button(page, "تأیید و ثبت خرید").click()
    lines = page.locator(".counter-read-lines summary bdi.code")
    expect(lines).to_have_count(2)
    return lines.all_text_contents()


def mixed_sale_and_edit(page, base, gold, coin, mobile, shots):
    page.goto(urljoin(base, "/checkout/?" + urlencode({"code": coin})))
    expect(page.locator("[data-search-kind]")).to_have_text("سکه")
    page.goto(urljoin(base, "/checkout/?" + urlencode({"code": gold})))
    field(page, "mobile", mobile)
    expect(page.locator("#id_full_name")).not_to_have_value("")
    field(page, "gram_rate", 10000000)
    field(page, "rows-0-entered_weight", 11)
    page.locator('input[name="panel"][value="pending"]').check()
    lookup = page.locator("[data-piece-search]")
    lookup.fill(coin)
    lookup.dispatch_event("shop:scan")
    suggestion = button(page, f"افزودن ردیف سکه برای {coin}")
    expect(suggestion).to_be_visible()
    suggestion.focus()
    page.keyboard.press("Enter")
    field(page, "rows-1-coin_adjustment", 500000)
    expect(page.locator("[data-preview-amount]")).to_contain_text("۱۲۰٬۵۰۰٬۰۰۰")
    screenshot(page, shots, "mixed-sale")
    button(page, "بازبینی سند").click()
    expect(page.get_by_role("heading", name="بازبینی فروش")).to_be_visible()
    button(page, "تأیید و ثبت فروش").click()
    doc_url = urlsplit(page.url).path
    old_receipt = link(page, "رسید مشتری").get_attribute("href")
    page.goto(urljoin(base, "/accounting/reports/?period=last7&tab=store"))
    screenshot(page, shots, "store-report")
    report_url = page.url
    page.locator(".counter-metrics > div").first.get_by_role("link").click()
    criteria = page.locator("summary").filter(has_text="فیلترهای بیشتر")
    criteria.focus()
    page.keyboard.press("Enter")
    page.locator("#id_kind").select_option("coin")
    button(page, "اعمال فیلترها").click()
    screenshot(page, shots, "transaction-log")
    current = page.locator("tr").filter(has=page.locator(f'a[href^="{doc_url}?"]')).first
    amount = page.locator('tbody tr:visible td[data-label="مبلغ سند"]').first
    assert amount.evaluate("(cell) => cell.getBoundingClientRect().bottom < innerHeight - 60"), page.url
    current.get_by_role("link", name="ویرایش", exact=True).click()
    expect(page.locator("#id_gram_rate")).not_to_have_value("")
    field(page, "adjustment", 500000)
    field(page, "reason", "اصلاح تخفیف فروش")
    button(page, "بازبینی سند").click()
    expect(page.get_by_role("heading", name="تغییرات سند", exact=False)).to_be_visible()
    link(page, "بازگشت به فرم").click()
    expect(page.locator("#id_reason")).to_have_value("اصلاح تخفیف فروش")
    button(page, "بازبینی سند").click()
    button(page, "تأیید و ثبت اصلاح").click()
    expect(page.locator("main")).to_contain_text("۱۲۰٬۰۰۰٬۰۰۰")
    link(page, "بازگشت به فهرست یا گزارش").click()
    assert parse_qs(urlsplit(page.url).query) == parse_qs(urlsplit(report_url).query)
    with page.expect_download() as downloaded:
        link(page, "خروجی اکسل").click()
    assert downloaded.value.suggested_filename == "kamand-store-report.xlsx"
    page.goto(urljoin(base, old_receipt))
    expect(page.locator(".counter-receipt")).to_contain_text("۱۲۰٬۵۰۰٬۰۰۰")


def deposit(page, day, grams):
    link(page, "واریز").click()
    field(page, "effective_date", jdatetime.date.fromgregorian(date=day).strftime("%Y/%m/%d"))
    field(page, "effective_time", "00:00")
    field(page, "rate", 10000000)
    field(page, "amount", grams * 10000000)
    button(page, "بازبینی واریز").click()
    button(page, "تأیید و ثبت واریز").click()
    expect(page.get_by_role("heading", name="رسید واریز", exact=False)).to_be_visible()
    link(page, "بازگشت به حساب").click()


def vault_flow(page, base, mobile, name, identity, shots):
    page.goto(urljoin(base, "/sections/vault/"))
    link(page, "تنظیمات صندوق").click()
    field(page, "duration", 2)
    page.locator("#id_unit").select_option("months")
    field(page, "penalty_rate", 2000000)
    button(page, "ثبت قانون صندوق").click()
    link(page, "صندوق طلا").click()
    link(page, "ثبت‌نام").click()
    field(page, "mobile", mobile)
    button(page, "جست‌وجوی باشگاه").click()
    expect(page.locator("#id_full_name")).to_have_value(name)
    expect(page.locator("#id_national_id")).to_have_value(identity)
    button(page, "تأیید و ایجاد حساب").click()
    today = datetime.now(TEHRAN).date()
    deposit(page, today - timedelta(days=95), 30)
    deposit(page, today - timedelta(days=32), 50)
    screenshot(page, shots, "vault-account")
    link(page, "برداشت").click()
    field(page, "grams", 60)
    field(page, "rate", 10000000)
    button(page, "بازبینی برداشت").click()
    expect(page.locator("[data-vault-net]")).to_contain_text("۵۴۰٬۰۰۰٬۰۰۰")
    field(page, "penalty", 6000000)
    expect(page.locator("[data-vault-net]")).to_contain_text("۵۹۴٬۰۰۰٬۰۰۰")
    field(page, "penalty_reason", "تصمیم مدیر فروشگاه")
    button(page, "بازبینی جریمه").click()
    screenshot(page, shots, "withdrawal-review")
    button(page, "تأیید و ثبت برداشت").click()
    expect(page.locator("main")).to_contain_text("۵۹۴٬۰۰۰٬۰۰۰")
    expect(page.locator("main")).to_contain_text("۲۰٫۰۰۰ گرم")
    page.goto(urljoin(base, "/accounting/reports/?tab=vault"))
    screenshot(page, shots, "vault-report")
    page.locator(".counter-metrics > div").nth(3).get_by_role("link").click()
    expect(page.get_by_role("heading", name="ریز رویدادهای صندوق")).to_be_visible()
    link(page, "بازگشت به گزارش").click()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("--screenshots", required=True, type=Path)
    parser.add_argument("--engines", nargs="+", choices=("chromium", "webkit"), default=["chromium", "webkit"])
    parser.add_argument("--widths", nargs="+", type=int, choices=WIDTHS, default=WIDTHS)
    parser.add_argument("--seed", type=int, default=100, help="Change for a repeat on the same demo database.")
    args = parser.parse_args()
    with sync_playwright() as playwright:
        for engine in args.engines:
            browser = launch(playwright, engine)
            for width in args.widths:
                index = args.seed + WIDTHS.index(width) + (4 if engine == "webkit" else 0)
                shots = args.screenshots / f"{engine}-{width}"
                shots.mkdir(parents=True, exist_ok=True)
                page = browser.new_page(viewport={"width": width, "height": 844}, ignore_https_errors=True)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(urljoin(args.base, "/login/"))
                field(page, "username", "manager")
                field(page, "password", "DemoGanjineh2026!")
                page.get_by_role("button", name="ورود").click()
                expect(page.get_by_role("heading", name="انتخاب بخش")).to_be_visible()
                name, mobile, identity = f"سارا احمدی {index}", f"0912{index:07d}", national_id(index)
                gold, coin = buy_stock(page, args.base, mobile, name, identity)
                mixed_sale_and_edit(page, args.base, gold, coin, mobile, shots)
                vault_flow(page, args.base, mobile, name, identity, shots)
                assert not errors, errors
                page.close()
                print(f"{engine} {width}: passed", flush=True)
            browser.close()


if __name__ == "__main__":
    main()
