"use strict";

const persianNumber = new Intl.NumberFormat("fa-IR");
const ascii = value => String(value)
    .replace(/[۰-۹]/g, digit => String(digit.charCodeAt(0) - 1776))
    .replace(/[٠-٩]/g, digit => String(digit.charCodeAt(0) - 1632))
    .replace(/٬/g, ",").replace(/٫/g, ".");

function exactNumber(value, places = 0) {
    const raw = ascii(value).trim();
    if (!/^(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?$/.test(raw)) return null;
    const [integer, fractional = ""] = raw.replace(/,/g, "").split(".");
    if (fractional.length > places) return null;
    return BigInt(integer + fractional.padEnd(places, "0"));
}

for (const box of document.querySelectorAll("[data-evidence]")) {
    const form = box.closest("form");
    const input = box.querySelector("[data-upload-input]");
    const status = box.querySelector("[data-upload-status]");
    const list = box.querySelector("[data-upload-list]");
    const ids = box.querySelector("[name=uploads]");
    const staged = new Map(ids.value.split(/\s+/).filter(Boolean).map(id => [id, "عکس آمادهٔ ثبت"]));
    let uploading = false;

    function display() {
        ids.value = [...staged.keys()].join(" ");
        list.replaceChildren();
        for (const [id, name] of staged) {
            const row = document.createElement("li");
            const remove = document.createElement("button");
            remove.type = "button";
            remove.className = "text-link";
            remove.textContent = "حذف از معامله";
            remove.addEventListener("click", () => { staged.delete(id); display(); });
            row.append(document.createTextNode(name + " · "), remove);
            list.append(row);
        }
    }

    display();
    form.addEventListener("submit", event => {
        if (uploading) {
            event.preventDefault();
            event.stopImmediatePropagation();
            status.textContent = "صبر کنید تا بارگذاری عکس‌ها تمام شود.";
        }
    }, true);
    input.addEventListener("change", async () => {
        const files = [...input.files];
        if (!files.length) return;
        input.disabled = uploading = true;
        const errors = [];
        for (const file of files) {
            if (staged.size >= 40) {
                errors.push("حداکثر ۴۰ عکس در هر معامله.");
                break;
            }
            if (file.size > 15 * 1024 * 1024) {
                errors.push(file.name + " · حجم عکس باید حداکثر ۱۵ مگابایت باشد.");
                continue;
            }
            status.textContent = "در حال بارگذاری " + file.name;
            const data = new FormData();
            data.append("photo", file);
            data.append("csrfmiddlewaretoken", form.elements.csrfmiddlewaretoken.value);
            try {
                const response = await fetch(box.dataset.uploadUrl, {method: "POST", body: data});
                const payload = await response.json();
                if (!response.ok || !payload.id) throw new Error(payload.error || "");
                staged.set(payload.id, payload.name);
                display();
            } catch (error) {
                errors.push(file.name + " · " + (error.message || "بارگذاری انجام نشد."));
            }
        }
        input.value = "";
        input.disabled = uploading = false;
        status.textContent = errors.length ? errors.join(" · ") : "عکس‌ها آمادهٔ ثبت هستند.";
    });
}

for (const box of document.querySelectorAll("[data-customer-search], [data-opening]")) {
    const form = box.closest("form");
    const input = box.querySelector("[data-customer-query]");
    const results = box.querySelector("[data-customer-results]");
    const chosen = box.querySelector("[data-customer-selected]");
    const balances = box.querySelector("[data-opening-balances]");
    let timer;
    let request;

    function addBalance(id, name, value = "") {
        if (balances.querySelector('[data-id="' + id + '"]')) return;
        const row = document.createElement("div");
        row.dataset.id = id;
        const label = document.createElement("label");
        const amount = document.createElement("input");
        amount.inputMode = "numeric";
        amount.dir = "ltr";
        amount.value = value;
        label.append(document.createTextNode(name + " · مانده (تومان)"), amount);
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "text-link";
        remove.textContent = "حذف";
        remove.addEventListener("click", () => { row.remove(); syncBalances(); });
        amount.addEventListener("input", syncBalances);
        row.append(label, remove);
        balances.append(row);
    }

    function syncBalances() {
        form.elements.balances.value = [...balances.children]
            .map(row => row.dataset.id + " " + row.querySelector("input").value.trim())
            .join("\n");
    }

    if (balances) {
        for (const line of form.elements.balances.value.split("\n")) {
            const [id, value] = line.trim().split(/\s+/);
            if (/^[0-9a-f-]{36}$/i.test(id)) addBalance(id, id, value);
        }
        form.addEventListener("submit", syncBalances);
    }

    input.addEventListener("input", () => {
        if (chosen) {
            chosen.textContent = "";
            form.elements.customer.value = "";
        }
        request?.abort();
        clearTimeout(timer);
        results.replaceChildren();
        if (input.value.trim().length < 2) return;
        timer = setTimeout(async () => {
            request = new AbortController();
            try {
                const response = await fetch(box.dataset.lookup + "?" + new URLSearchParams({q: input.value.trim()}),
                    {signal: request.signal});
                const payload = await response.json();
                if (!response.ok) throw new Error();
                if (!payload.customers.length) results.textContent = "مشتری‌ای پیدا نشد.";
                for (const customer of payload.customers) {
                    const button = document.createElement("button");
                    button.type = "button";
                    button.className = "button secondary";
                    button.textContent = customer.name + (customer.phone ? " · " + customer.phone : "");
                    button.addEventListener("click", () => {
                        if (balances) {
                            addBalance(customer.id, customer.name);
                            input.value = "";
                            balances.querySelector('[data-id="' + customer.id + '"] input').focus();
                        } else {
                            form.elements.customer.value = customer.id;
                            chosen.textContent = button.textContent;
                            input.value = customer.name;
                            input.focus();
                        }
                        results.replaceChildren();
                    });
                    results.append(button);
                }
            } catch (error) {
                if (error.name !== "AbortError") results.textContent = "جست‌وجو در دسترس نیست.";
            }
        }, 220);
    });
}

const entry = document.querySelector("[data-trade-entry]");
if (entry) {
    const contacts = entry.querySelector("[data-contact]");
    const matches = contacts.querySelector("[data-contact-results]");
    let timer, controller;
    entry.elements.full_name.addEventListener("input", () => {
        controller?.abort();
        clearTimeout(timer);
        matches.replaceChildren();
        const q = entry.elements.full_name.value.trim();
        if (q.length < 2) return;
        timer = setTimeout(async () => {
            controller = new AbortController();
            try {
                const response = await fetch(contacts.dataset.lookup + "?" + new URLSearchParams({q}), {signal: controller.signal});
                const {customers} = await response.json();
                for (const customer of customers) {
                    const button = document.createElement("button");
                    button.type = "button";
                    button.className = "button secondary";
                    button.textContent = customer.name + " · " + customer.phone;
                    button.onclick = () => {
                        entry.elements.full_name.value = customer.name;
                        entry.elements.phone.value = customer.phone;
                        matches.replaceChildren();
                    };
                    matches.append(button);
                }
            } catch (error) {
                if (error.name !== "AbortError") matches.replaceChildren();
            }
        }, 220);
    });
    function refresh() {
        const sale = entry.elements.direction.value === "sale";
        const weight = exactNumber(entry.elements.weight.value, 3);
        const app = exactNumber(entry.elements.app_weight.value, 3);
        entry.querySelector("[data-app-label]").textContent = sale ? "وزن خرید در اپ آب‌شده (گرم)" : "وزن فروش در اپ آب‌شده (گرم)";
        entry.querySelector("[data-paid-label]").textContent = sale ? "پول را از مشتری گرفتم" : "پول را به مشتری دادم";
        entry.querySelector("[data-profit]").textContent = weight === null || app === null ? "—" :
            persianNumber.format(sale ? app - weight : weight - app) + " سوت";
    }
    entry.addEventListener("input", refresh);
    refresh();
}

for (const form of document.querySelectorAll("[data-report-filter]")) {
    const options = form.querySelector("[data-report-options]");
    form.elements.period.addEventListener("change", () => {
        if (options && form.elements.period.value === "custom") options.open = true;
    });
    for (const name of ["start", "end"]) {
        form.elements[name].addEventListener("input", () => { form.elements.period.value = "custom"; });
    }
}

const zoomButton = document.querySelector("[data-zoom-toggle]");
if (zoomButton) {
    zoomButton.addEventListener("click", () => {
        const expanded = document.querySelector("[data-zoom]").classList.toggle("expanded");
        zoomButton.setAttribute("aria-pressed", String(expanded));
        zoomButton.textContent = expanded ? "نمایش متناسب با صفحه" : "نمایش در اندازهٔ واقعی";
    });
}
