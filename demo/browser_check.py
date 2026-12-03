#!/usr/bin/env python
"""Exercise a fresh demo from desktop and mobile Chromium over HTTPS."""

import argparse
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import qrcode
from PIL import Image
from playwright.sync_api import Error, expect, sync_playwright


def camera_fixture(path, code):
    # Chromium accepts an I420 YUV4MPEG file as a test camera stream.
    width, height = 640, 480
    qr = qrcode.make(code, box_size=10, border=4).get_image().convert("L")
    frame = Image.new("L", (width, height), 255)
    frame.paste(qr, ((width - qr.width) // 2, (height - qr.height) // 2))
    y = frame.tobytes()
    uv = bytes([128]) * (width * height // 2)
    with path.open("wb") as file:
        file.write(b"YUV4MPEG2 W640 H480 F30:1 Ip A1:1 C420\n")
        for _ in range(30):
            file.write(b"FRAME\n" + y + uv)


def navigate(page, url):
    for attempt in range(3):
        try:
            page.goto(url)
            return
        except Error as error:
            if "ERR_NETWORK_CHANGED" not in str(error) or attempt == 2:
                raise


def login(page, base):
    navigate(page, base + "/login/")
    page.locator("#id_username").fill("manager")
    page.locator("#id_password").fill("DemoGanjineh2026!")
    page.get_by_role("button", name="ورود").click()
    expect(page.get_by_role("heading", name="موجودی فروشگاه")).to_be_visible()


def screenshot(page, output, filename):
    if output:
        page.evaluate("""async () => {
            await document.fonts.ready;
            await Promise.all([...document.images].map(async (image) => {
                image.loading = "eager";
                await image.decode().catch(() => {});
            }));
        }""")
        page.screenshot(path=output / filename, animations="disabled")


def verify_stocktake(phone, output):
    resume = phone.get_by_role("link", name="ادامهٔ شمارش")
    if resume.count():
        resume.click()
    else:
        phone.get_by_role("button", name="شروع شمارش").click()
    expect(phone.get_by_role("heading", name="شمارش قطعه‌ها")).to_be_visible()
    count_url = phone.url
    for _ in range(2):
        with phone.expect_response(
            lambda response: response.url == count_url + "scan/" and response.request.method == "POST",
            timeout=15000,
        ) as submitted:
            phone.get_by_role("button", name="اسکن کد").click()
        assert "code=zj0003" in (submitted.value.request.post_data or "")
        assert submitted.value.status == 302
        navigate(phone, count_url)
        expect(phone.locator(".count-row .badge")).to_have_text("تأیید شده")
    expect(phone.locator(".count-row")).to_have_count(1)
    expect(phone.locator(".count-metrics .metric").nth(1).locator("strong")).to_have_text("۱")
    screenshot(phone, output, "mobile-stocktake.png")
    phone.get_by_text("پایان شمارش", exact=True).click()
    phone.get_by_role("button", name="بستن و ذخیرهٔ گزارش").click()
    expect(phone.get_by_role("heading", name="گزارش شمارش")).to_be_visible()


def perform_demo(browser, base, output, both, mobile_device):
    desktop = browser.new_context(viewport={"width": 1440, "height": 1000}, ignore_https_errors=True)
    mobile = browser.new_context(**mobile_device, ignore_https_errors=True, permissions=["camera"])
    external_requests = []
    external_url = re.compile(r"^https?://(?!" + re.escape(urlsplit(base).netloc) + r"(?:/|$))")

    def block_external(route):
        external_requests.append(route.request.url)
        route.abort()

    for context in (desktop, mobile):
        context.route(external_url, block_external)

    desktop_page = desktop.new_page()
    login(desktop_page, base)
    screenshot(desktop_page, output, "desktop-inventory.png")
    desktop_page.locator("#inventory-search").fill("sabzjack01l")
    desktop_page.locator("#inventory-search").press("Enter")
    expect(desktop_page.get_by_role("heading", name="مانکن سبز چپ")).to_be_visible()
    expect(desktop_page.get_by_role("img", name="عکس مانکن سبز چپ")).to_be_visible()
    expect(desktop_page.locator(".connection-group")).to_contain_text("NimS0012")
    expect(desktop_page.locator(".connection-group")).to_contain_text("zj0003")
    screenshot(desktop_page, output, "desktop-mannequin.png")
    navigate(desktop_page, base + "/locations/")
    expect(desktop_page.get_by_role("link", name="مانکن سبز راست", exact=False)).to_be_visible()
    expect(desktop_page.get_by_role("link", name="گاوصندوق اصلی", exact=False)).to_be_visible()
    navigate(desktop_page, base + "/search/?q=sabzjackl01")
    expect(desktop_page.get_by_role("heading", name="مانکن سبز چپ")).to_be_visible()

    phone = mobile.new_page()
    errors = []
    phone.on("pageerror", lambda error: errors.append(str(error)))
    login(phone, base)
    navigate(phone, base + "/checkout/")
    assert phone.evaluate("window.isSecureContext")
    phone.locator("#sale-code").fill("NimS0012")
    phone.locator("#sale-code").press("Enter")
    linked = phone.get_by_role("button", name="افزودن zj0003", exact=False)
    expect(linked).to_be_visible()
    if both:
        linked.click()
    phone.locator("#id_national_id").fill("۰۰۰۱۲۳۴۵۶۷")
    expect(phone.locator("#buyer-feedback")).to_contain_text("خریدار جدید")
    phone.locator("#id_full_name").fill("عرفان عبدی")
    phone.locator("#id_purchase_time").fill("۱۱:۲۰")
    phone.locator("#id_gram_rate").fill("۸٬۰۰۰٬۰۰۰")
    phone.locator("#id_final_amount").fill("۲۰٬۵۰۰٬۰۰۰")
    expected_total = "۲۹٬۸۳۶٬۸۷۵" if both else "۲۰٬۶۴۰٬۰۰۰"
    expect(phone.locator("#sale-estimate")).to_contain_text(expected_total)
    phone.evaluate("window.scrollTo(0, 0)")
    expect(phone.locator("#confirm-sale")).to_be_in_viewport()
    assert phone.evaluate("document.documentElement.scrollWidth === innerWidth")
    screenshot(phone, output, "mobile-checkout.png")
    phone.locator("#confirm-sale").click()
    phone.get_by_role("button", name="تأیید و ثبت فروش").click()
    expect(phone.locator(".receipt")).to_contain_text("۱۱:۲۰")
    expect(phone.locator(".receipt")).to_contain_text("۲۰٬۵۰۰٬۰۰۰")
    expect(phone.locator(".receipt tbody tr")).to_have_count(2 if both else 1)
    receipt_url = phone.url
    screenshot(phone, output, "mobile-receipt.png")

    navigate(desktop_page, base + "/customers/")
    expect(desktop_page.get_by_role("link", name="عرفان عبدی")).to_have_count(1)
    desktop_page.get_by_role("link", name="عرفان عبدی").click()
    expect(desktop_page.get_by_role("link", name="رسید ۱")).to_have_attribute("href", urlsplit(receipt_url).path)

    navigate(phone, base + "/?status=available")
    phone.locator("#inventory-search").fill("nims۰۰۱۲")
    phone.get_by_role("button", name="جست‌وجو", exact=True).click()
    expect(phone).to_have_url(base + "/items/NimS0012/")
    expect(phone.locator(f'a[href="{urlsplit(receipt_url).path}"]')).to_be_visible()

    navigate(phone, base + "/locations/Sabzjack01L/")
    if not both:
        expect(phone.locator(".piece-table")).to_contain_text("zj0003")
        verify_stocktake(phone, output)
    else:
        expect(phone.get_by_role("heading", name="قطعه‌ای پیدا نشد")).to_be_visible()

    assert not external_requests, external_requests
    assert not errors, errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="Fresh demo origin, such as https://localhost:8443")
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--browser-bin", help="Use an installed Chromium executable.")
    parser.add_argument("--both", action="store_true", help="Sell both linked pieces.")
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    expect.set_options(timeout=12000)
    with TemporaryDirectory() as temp, sync_playwright() as playwright:
        camera = Path(temp) / "chain.y4m"
        camera_fixture(camera, "zj0003")
        browser = playwright.chromium.launch(executable_path=args.browser_bin, args=[
            "--no-proxy-server", "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
            f"--use-file-for-fake-video-capture={camera}",
        ])
        perform_demo(browser, args.base.rstrip("/"), args.screenshots, args.both, playwright.devices["iPhone 13"])
        browser.close()
    print("Desktop and LAN-only mobile demo passed.")


if __name__ == "__main__":
    main()
