#!/usr/bin/env python
"""Exercise accounting through the restricted runtime on an isolated fresh demo."""

import argparse
import io
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import load_workbook
from PIL import Image
from playwright.sync_api import expect, sync_playwright

from browser_check import login, navigate


def verify(browser, base):
    with TemporaryDirectory() as directory:
        photo = Path(directory) / "evidence.png"
        Image.new("RGB", (1000, 800), "#976f34").save(photo)
        for width, height in ((390, 844), (820, 1024), (1440, 900)):
            context = browser.new_context(viewport={"width": width, "height": height}, ignore_https_errors=True)
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            login(page, base)
            navigate(page, base + "/accounting/")
            if width == 390:
                visible_targets = page.locator(".nav > a:visible, .nav > details > summary:visible")
                expect(visible_targets).to_have_count(5)
                page.locator(".nav-more summary").click()
                expect(page.locator(".nav-more").get_by_role("link", name="دفتر طلا")).to_be_visible()
                page.locator(".nav-more summary").click()
                page.get_by_role("link", name="ثبت موجودی اول دوره").click()
                page.locator("#id_physical").fill("۸۷٫۴۵۰")
                page.locator("#id_rate").fill("۶٬۸۰۰٬۰۰۰")
                page.get_by_role("button", name="ثبت", exact=True).click()
                expect(page.get_by_text("۵۹۴٬۶۶۰٬۰۰۰ تومان", exact=False)).to_be_visible()
            page.get_by_role("link", name="ثبت معامله").click()
            page.locator("#id_full_name").fill("مشتری آزمون")
            if width == 390:
                page.locator("#id_phone").fill("۰۹۱۲۰۰۰۰۰۰۰")
            else:
                page.locator("[data-contact-results] button").first.click()
                expect(page.locator("#id_phone")).to_have_value("09120000000")
            sale = width != 820
            page.get_by_label("فروش به مشتری" if sale else "خرید از مشتری", exact=True).check()
            page.locator("#id_weight").fill("۱۰" if sale else "۱۴")
            page.locator("#id_agreed").fill("۲۶۰٬۰۰۰٬۰۰۰" if sale else "۱۳٬۹۰۰٬۰۰۰")
            page.locator("#id_app_weight").fill("۱۰٫۲۰۰" if sale else "۱۳٫۹۰۰")
            if sale:
                page.locator("#id_paid").check()
            expect(page.locator("[data-profit]")).to_contain_text("۲۰۰ سوت" if sale else "۱۰۰ سوت")
            page.locator("[data-upload-input]").set_input_files([str(photo), str(photo)])
            expect(page.locator("[data-upload-list] li")).to_have_count(2)
            page.get_by_role("button", name="بررسی معامله").click()
            page.get_by_role("button", name="تأیید و ثبت معامله").click()
            page.wait_for_url("**/trades/TR-*/")
            expect(page.locator(".ledger-summary dd").filter(has_text="۲۰۰ سوت" if sale else "۱۰۰ سوت")).to_be_visible()
            if not sale:
                page.get_by_role("link", name="تأیید پرداخت به مشتری").click()
                page.get_by_role("button", name="تأیید پرداخت به مشتری").click()
                expect(page.get_by_text("به مشتری پرداخت شد", exact=True)).to_be_visible()
            expect(page.locator(".ledger-photos img")).to_have_count(2)
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            detail = page.url
            page.locator(".ledger-photos a").first.click()
            image = page.locator("[data-zoom] img")
            expect(image).to_be_visible()
            page.get_by_role("button", name="نمایش در اندازهٔ واقعی").click()
            assert image.evaluate("(image) => image.naturalWidth === 1000 && image.clientWidth === 1000")
            if width == 1440:
                navigate(page, base + "/accounting/reports/trades/")
                with page.expect_download() as downloaded:
                    page.get_by_role("link", name="دریافت اکسل").click()
                book = load_workbook(io.BytesIO(downloaded.value.path().read_bytes()))
                assert book["معامله‌ها"]["A2"].hyperlink.target == detail
                assert book["معامله‌ها"]["E2"].value == "09120000000"
                assert book["معامله‌ها"]["G2"].value == 10
                assert book["مشتریان"].max_row == 2
                assert book["دریافت و پرداخت"].max_row == 4
                totals = {metric: value for metric, value, _ in list(book["سود و موجودی"].values)[1:]}
                assert totals["کل موجودی طلا"] == 87950 and totals["سود طلا در بازه"] == 500
                navigate(page, base + "/accounting/reports/profit/")
                expect(page.get_by_text("۸۷٫۹۵۰ گرم", exact=False)).to_be_visible()
            assert not errors, errors
            context.close()
            print(f"Accounting and originals verified at {width}×{height}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(args=["--no-proxy-server"])
        verify(browser, args.base.rstrip("/"))
