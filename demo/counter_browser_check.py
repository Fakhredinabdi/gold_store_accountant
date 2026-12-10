"""Exercise the counter flow on an isolated demo with eight unused stock codes."""
import argparse
import os
from pathlib import Path
from urllib.parse import urljoin

from playwright.sync_api import expect, sync_playwright


def launch(playwright, engine):
    binary = os.environ.get("KAMAND_WEBKIT_BINARY")
    if engine != "webkit" or not binary:
        return getattr(playwright, engine).launch()
    runtime = Path(binary).parent.parent
    env = dict(os.environ, WEBKIT_EXEC_PATH=str(runtime / "bin"),
               WEBKIT_INJECTED_BUNDLE_PATH=str(runtime / "lib"),
               WEBKIT_INSPECTOR_RESOURCES_PATH=str(runtime / "share"))
    env["LD_LIBRARY_PATH"] = ":".join(map(str, (
        runtime / "lib", runtime / "sys/lib", os.environ.get("KAMAND_WEBKIT_LIBRARIES", ""),
    )))
    return playwright.webkit.launch(executable_path=binary, env=env)


def assert_width(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), page.url


def exercise(page, base, code, name, screen, *, complete_piece):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    response = page.goto(urljoin(base, "/"))
    assert response.ok
    page.fill("#id_username", "manager")
    page.fill("#id_password", "DemoGanjineh2026!")
    page.get_by_role("button", name="ورود").click()
    expect(page.get_by_role("heading", name="انتخاب بخش")).to_be_visible()
    assert_width(page)
    page.locator("main").get_by_role("link", name="موجودی", exact=True).click()
    expect(page.locator(".inventory-result-totals")).to_contain_text("مجموع وزن خالص نتایج")
    assert_width(page)
    page.goto(urljoin(base, "/accounting/"))
    page.locator("main").get_by_role("link", name="ثبت فروش", exact=True).click()
    expect(page.get_by_role("heading", name="فروش به مشتری")).to_be_visible()
    page.fill("#id_mobile", "۰۰۹۸۹۱۲۳۴۵۶۷۸۹")
    page.fill("#id_full_name", name)
    page.locator('[data-field="birthday"] summary').click()
    calendar = page.locator('[data-field="birthday"] [data-jalali-picker]')
    expect(calendar.locator('[data-date-part="year"]')).to_have_count(0)
    calendar.locator('[data-date-part="month"]').select_option("2")
    calendar.locator('[data-date-part="day"]').select_option("7")
    calendar.get_by_role("button", name="انتخاب", exact=True).click()
    expect(page.locator("#id_birthday")).to_have_value("۰۲/۰۷")
    page.fill("#id_gram_rate", "۱۰٬۰۰۰٬۰۰۰")
    expect(page.locator("#id_mesghal_rate")).to_have_value("۴۳٬۳۱۸٬۰۰۰")
    page.fill("#id_adjustment", "۵۰۰٬۰۰۰")
    page.locator('input[name="panel"][value="pending"]').check()
    search = page.locator("[data-piece-search]")
    search.fill(code)
    search.press("Enter")
    if complete_piece:
        page.get_by_role("button", name="تکمیل قطعه در موجودی").click()
        expect(page.get_by_role("heading", name="ویرایش قطعه")).to_be_visible()
        page.fill("#id_net_weight", "۱۰")
        page.select_option("#id_fee_method", "percent")
        page.fill("#id_fee_amount", "۵")
        page.get_by_role("button", name="ذخیره", exact=True).click()
        expect(page.locator("#id_adjustment")).to_have_value("۵۰۰٬۰۰۰")
        expect(page.locator("#id_full_name")).to_have_value(name)
    else:
        expect(page.locator("[data-row-title]")).to_contain_text(code)
    page.locator('[name="rows-0-sale_price"]').fill("۱۱۰٬۰۰۰٬۰۰۰")
    expect(page.locator("[data-preview-amount]")).to_contain_text("۱۰۹٬۵۰۰٬۰۰۰", timeout=6000)
    expect(page.locator("[data-preview-sold-grams]")).to_contain_text("۱۰٫۹۵۰ گرم")
    assert_width(page)
    page.screenshot(path=str(screen / "sale.png"), full_page=True)
    page.locator('[name="rows-0-sale_price"]').fill("")
    page.get_by_role("button", name="بازبینی سند").click()
    expect(page.locator('[data-field="sale_price"] .errorlist')).to_be_visible()
    expect(page.locator("#id_full_name")).to_have_value(name)
    page.locator('[name="rows-0-sale_price"]').fill("۱۱۰٬۰۰۰٬۰۰۰")
    page.get_by_role("button", name="بازبینی سند").click()
    expect(page.get_by_role("heading", name="بازبینی فروش")).to_be_visible()
    expect(page.locator(".counter-commit")).to_contain_text("۱۰۹٬۵۰۰٬۰۰۰")
    assert_width(page)
    page.screenshot(path=str(screen / "review.png"), full_page=True)
    page.get_by_role("button", name="تأیید و ثبت فروش").click()
    expect(page.get_by_role("link", name="تعیین تکلیف پنل")).to_be_visible()
    doc_url = page.url
    page.get_by_role("link", name="رسید مشتری").click()
    expect(page.locator(".counter-receipt")).to_contain_text("۱۰۹٬۵۰۰٬۰۰۰")
    expect(page.locator(".counter-receipt")).not_to_contain_text("سود")
    assert_width(page)
    page.screenshot(path=str(screen / "receipt.png"), full_page=True)
    page.goto(doc_url)
    page.get_by_role("link", name="تعیین تکلیف پنل").click()
    page.fill("#id_rate", "۱۱٬۰۰۰٬۰۰۰")
    assert_width(page)
    page.screenshot(path=str(screen / "panel.png"), full_page=True)
    page.get_by_role("button", name="ثبت وضعیت پنل").click()
    expect(page.locator("main")).to_contain_text("زیان ۶٬۰۰۰٬۰۰۰ تومان")
    expect(page.locator("main")).to_contain_text("۹٫۹۵۵ گرم")
    page.get_by_role("link", name="معاملات", exact=True).click()
    expect(page.locator("main")).to_contain_text("پنل انجام شد")
    assert_width(page)
    page.screenshot(path=str(screen / "log.png"), full_page=True)
    assert not errors, errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("codes", nargs="+")
    parser.add_argument("--screenshots", type=Path, required=True)
    parser.add_argument("--engines", nargs="+", choices=("chromium", "webkit"), default=["chromium", "webkit"])
    args = parser.parse_args()
    widths = (320, 390, 834, 1440)
    if len(args.codes) != len(widths) * len(args.engines):
        parser.error("Provide one unused gold piece code for each browser and width.")
    name = "پریسا محمدی با نام و نام خانوادگی بلند برای آزمایش خوانایی پیشخوان"
    with sync_playwright() as playwright:
        codes = iter(args.codes)
        for engine in args.engines:
            browser = launch(playwright, engine)
            for width in widths:
                shots = args.screenshots / f"{engine}-{width}"
                shots.mkdir(parents=True, exist_ok=True)
                page = browser.new_page(viewport={"width": width, "height": 844}, ignore_https_errors=True)
                exercise(page, args.base, next(codes), name, shots, complete_piece=width == 320)
                page.close()
                print(f"{engine} {width} passed", flush=True)
            browser.close()


if __name__ == "__main__":
    main()
