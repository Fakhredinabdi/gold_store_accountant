(() => {
  const fa = new Intl.NumberFormat("fa-IR");
  const grams = new Intl.NumberFormat("fa-IR", {minimumFractionDigits: 3, maximumFractionDigits: 3});
  const normalize = value => value.replace(/[۰-۹٠-٩]/g, c => String(c.charCodeAt(0) & 15));
  const mobile = value => normalize(value).replace(/[\s-]/g, "").replace(/^(?:\+98|0098)/, "0");
  const money = value => {
    const [integer, fractional = ""] = value.split(".");
    const absolute = BigInt(integer.replace("-", "")) + (fractional.charAt(0) >= "5" ? 1n : 0n);
    return fa.format(integer.startsWith("-") ? -absolute : absolute) + " تومان";
  };

  const form = document.querySelector("[data-counter-entry]");
  if (form) initEntry(form);
  const panel = document.querySelector("[data-panel-action]");
  if (panel) {
    const rate = panel.querySelector('[data-field="rate"]');
    const sync = () => {
      const shown = panel.elements.status.value === "done";
      rate.hidden = !shown;
      panel.elements.rate.disabled = !shown;
    };
    panel.addEventListener("change", sync);
    sync();
  }

  function initEntry(form) {
    const rows = form.querySelector("[data-counter-rows]");
    const template = form.querySelector("[data-empty-line]");
    const total = form.elements["rows-TOTAL_FORMS"];
    const sale = form.dataset.direction === "sale";
    const pieces = JSON.parse(document.getElementById("counter-selected").textContent);
    const lookupKey = value => normalize(value).trim().toLowerCase();
    const rowField = (row, field) => row.querySelector(`[name$="-${field}"]`);
    const activeRows = () => [...rows.children].filter(row => !row.hidden);
    const previewAmount = form.querySelector("[data-preview-amount]");
    const previewProfit = form.querySelector("[data-preview-profit]");
    const commit = form.querySelector(".counter-commit");
    let previewTimer, previewRequest;
    let lookupTimer, lookupRequest, lookedUpCustomer;
    let searchTimer, searchRequest;

    function syncRow(row) {
      if (row.hidden) return;
      const title = row.querySelector("[data-row-title]");
      const meta = row.querySelector("[data-row-meta]");
      const goldInput = rowField(row, "entered_weight");
      const coinInput = rowField(row, "coin_adjustment");
      const code = rowField(row, "code");
      const piece = code && pieces[lookupKey(code.value)];
      const kind = sale ? piece?.kind : rowField(row, "kind").value;
      const coin = kind === "coin";
      const setField = (input, shown) => {
        input.closest(".counter-field").hidden = !shown && !input.closest(".has-error");
        input.disabled = !shown;
      };
      setField(goldInput, !coin);
      setField(coinInput, coin || (sale && !kind && coinInput.value !== ""));
      if (sale) {
        title.textContent = piece ? [piece.name, piece.code].filter(Boolean).join(" · ") : (code.value || "قطعهٔ فروش");
        meta.textContent = piece?.location || "";
        const weight = row.querySelector("[data-piece-weight]");
        weight.hidden = !piece;
        if (piece) weight.textContent = piece.weight ? "وزن ترازو · " + grams.format(Number(piece.weight)) + " گرم" : "وزن ترازو ثبت نشده است.";
        const edit = row.querySelector("[data-edit-piece]");
        edit.hidden = !piece || piece.complete;
        edit.value = piece ? "piece:" + piece.code : "";
      } else {
        const name = rowField(row, "name").value.trim();
        title.textContent = name || (coin ? "سکه" : "طلای کارکرده");
        const weight = rowField(row, "net_weight").value;
        meta.textContent = weight ? weight + " گرم" : "";
        const intake = rowField(row, "intake").checked;
        const stockFields = row.querySelector("[data-intake-fields]");
        stockFields.hidden = !intake;
        stockFields.querySelectorAll("select").forEach(select => { select.disabled = !intake; });
      }
    }

    function addRow() {
      if (activeRows().length >= 40 || Number(total.value) >= 80) return null;
      const fragment = document.createElement("template");
      fragment.innerHTML = template.innerHTML.replaceAll("__prefix__", total.value);
      const row = fragment.content.firstElementChild;
      total.value = Number(total.value) + 1;
      rows.append(row);
      row.open = true;
      return row;
    }

    function queuePreview() {
      clearTimeout(previewTimer);
      previewRequest?.abort();
      previewTimer = setTimeout(async () => {
        const request = new AbortController();
        previewRequest = request;
        const body = new FormData(form);
        body.set("operation", "preview");
        try {
          const response = await fetch(form.action, {method: "POST", body, signal: request.signal});
          if (!response.ok || response.redirected) return;
          const data = await response.json();
          if (request.signal.aborted) return;
          previewAmount.textContent = data.amount === null ? "پس از تکمیل سند" : money(data.amount);
          previewProfit.hidden = data.amount === null;
          if (!previewProfit.hidden) {
            const negative = data.profit.startsWith("-");
            previewProfit.textContent = (negative ? "زیان " : "سود ") + money(data.profit.replace(/^-/, ""));
          }
        } catch (error) {
          if (error.name !== "AbortError") previewAmount.textContent = "مبلغ را در بازبینی بررسی کنید";
        }
      }, 360);
    }

    const phone = form.elements.mobile;
    const message = form.querySelector("[data-customer-message]");
    const useCustomer = form.querySelector("[data-use-customer]");
    const identityFields = ["full_name", "national_id", "birthday"];
    function fillCustomer(customer) {
      for (const field of identityFields) form.elements[field].value = customer[field];
      useCustomer.hidden = true;
      message.textContent = "مشخصات از پروندهٔ مشتری بازیابی شد.";
      queuePreview();
    }

    function queueLookup() {
      clearTimeout(lookupTimer);
      lookupRequest?.abort();
      useCustomer.hidden = true;
      message.hidden = true;
      lookedUpCustomer = null;
      const number = mobile(phone.value);
      if (!/^09[0-9]{9}$/.test(number)) return;
      lookupTimer = setTimeout(async () => {
        const request = new AbortController();
        lookupRequest = request;
        const url = new URL(form.dataset.customerUrl, location.origin);
        url.searchParams.set("mobile", number);
        try {
          const response = await fetch(url, {signal: request.signal});
          if (!response.ok || response.redirected) return;
          const {customer} = await response.json();
          if (!customer || request.signal.aborted || mobile(phone.value) !== number) return;
          message.hidden = false;
          lookedUpCustomer = customer;
          const conflict = identityFields.some(field => form.elements[field].value.trim() &&
            normalize(form.elements[field].value.trim()) !== normalize(customer[field]));
          if (conflict) {
            message.textContent = "این شماره پرونده دارد. مشخصات واردشده با پرونده متفاوت است.";
            useCustomer.hidden = false;
          } else {
            fillCustomer(customer);
          }
        } catch (error) {
          if (error.name !== "AbortError") {
            message.textContent = "بازیابی پرونده ممکن نشد. دوباره شماره را بررسی کنید.";
            message.hidden = false;
          }
        }
      }, 300);
    }

    function initSearch() {
      const input = form.querySelector("[data-piece-search]");
      const results = form.querySelector("[data-piece-results]");
      const feedback = form.querySelector("[data-piece-feedback]");
      const button = form.querySelector("[data-search-button]");
      const say = value => { feedback.textContent = value; feedback.hidden = !value; };

      function choose(piece) {
        if (activeRows().some(row => {
          const value = lookupKey(rowField(row, "code").value);
          return lookupKey(pieces[value]?.code || value) === lookupKey(piece.code);
        })) {
          say("این قطعه قبلاً انتخاب شده است.");
          return;
        }
        const row = activeRows().find(row => !rowField(row, "code").value) || addRow();
        if (!row) {
          say("حداکثر ۴۰ قطعه در هر سند قابل ثبت است.");
          return;
        }
        pieces[lookupKey(piece.code)] = piece;
        rowField(row, "code").value = piece.code;
        row.open = true;
        syncRow(row);
        results.replaceChildren();
        input.value = "";
        say(piece.complete ? "قطعه اضافه شد." : "وزن یا اجرت خرید قطعه نیاز به تکمیل دارد.");
        if (piece.complete) rowField(row, piece.kind === "coin" ? "coin_adjustment" : "entered_weight").focus();
        else row.querySelector("[data-edit-piece]").focus();
        queuePreview();
      }

      async function search(selectExact = false) {
        clearTimeout(searchTimer);
        searchRequest?.abort();
        const value = input.value.trim();
        if (!value) {
          results.replaceChildren();
          say("");
          return;
        }
        const request = new AbortController();
        searchRequest = request;
        const url = new URL(form.dataset.searchUrl, location.origin);
        url.searchParams.set("q", value);
        try {
          const response = await fetch(url, {signal: request.signal});
          if (!response.ok || response.redirected) return;
          const data = await response.json();
          if (request.signal.aborted) return;
          results.replaceChildren();
          say(data.pieces.length ? "" : "قطعهٔ موجودی پیدا نشد.");
          if (selectExact && data.exact) {
            choose(data.pieces[0]);
            return;
          }
          for (const piece of data.pieces) {
            const item = document.createElement("button");
            item.type = "button";
            item.className = "button secondary counter-search-result";
            const label = document.createElement("span");
            label.textContent = piece.name || (piece.kind === "coin" ? "سکه" : "طلا");
            const code = document.createElement("bdi");
            code.className = "code";
            code.textContent = piece.code;
            const place = document.createElement("small");
            place.textContent = piece.location;
            item.append(label, code, place);
            item.addEventListener("click", () => choose(piece));
            results.append(item);
          }
        } catch (error) {
          if (error.name !== "AbortError") say("جست‌وجو انجام نشد. دوباره تلاش کنید.");
        }
      }

      input.addEventListener("input", () => {
        clearTimeout(searchTimer);
        searchRequest?.abort();
        searchTimer = setTimeout(search, 260);
      });
      input.addEventListener("keydown", event => {
        if (event.key !== "Enter") return;
        event.preventDefault();
        search(true);
      });
      input.addEventListener("shop:scan", () => search(true));
      button.addEventListener("click", () => search());
    }

    phone.addEventListener("input", queueLookup);
    useCustomer.addEventListener("click", () => lookedUpCustomer && fillCustomer(lookedUpCustomer));
    form.addEventListener("input", event => {
      if (event.target.matches("[data-piece-search]")) return;
      const row = event.target.closest("[data-counter-row]");
      if (row) syncRow(row);
      queuePreview();
    });
    form.addEventListener("change", event => {
      const row = event.target.closest("[data-counter-row]");
      if (row) syncRow(row);
      queuePreview();
    });
    form.addEventListener("click", event => {
      if (event.target.closest("[data-add-line]")) {
        const row = addRow();
        if (row) {
          syncRow(row);
          rowField(row, "kind").focus();
        }
      }
      const remove = event.target.closest("[data-remove-line]");
      if (!remove) return;
      const row = remove.closest("[data-counter-row]");
      rowField(row, "DELETE").value = "on";
      row.hidden = true;
      form.querySelector(sale ? "[data-piece-search]" : "[data-add-line]").focus();
      queuePreview();
    });
    for (const row of activeRows()) syncRow(row);
    if (sale) initSearch();
    if (form.elements.gram_rate.value) queuePreview();
    if (window.visualViewport) {
      const viewport = window.visualViewport;
      const pin = () => {
        const overlap = Math.max(0, window.innerHeight - viewport.height - viewport.offsetTop);
        commit.style.setProperty("--keyboard", overlap > 100 ? overlap + "px" : "0px");
        commit.classList.toggle("keyboard-open", overlap > 100);
      };
      viewport.addEventListener("resize", pin);
      viewport.addEventListener("scroll", pin);
    }
  }
})();
