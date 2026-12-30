(() => {
  const fa = new Intl.NumberFormat("fa-IR");
  const fractionalGrams = new Intl.NumberFormat("fa-IR", {minimumIntegerDigits: 3, useGrouping: false});
  const roundPositive = (numerator, denominator) => (2n * numerator + denominator) / (2n * denominator);
  const formatWeight = value => {
    const negative = value.startsWith("-");
    const [integer, fraction = ""] = value.replace(/^-/, "").split(".");
    const milli = BigInt(integer) * 1000n + BigInt(fraction.padEnd(3, "0").slice(0, 3))
      + (fraction.charAt(3) >= "5" ? 1n : 0n);
    return (negative && milli ? "−" : "") + fa.format(milli / 1000n) + "٫" + fractionalGrams.format(milli % 1000n);
  };
  const normalize = value => value.replace(/[۰-۹٠-٩]/g, c => String(c.charCodeAt(0) & 15));
  const localizedDigits = value => normalize(value).replace(/[0-9]/g, digit => "۰۱۲۳۴۵۶۷۸۹"[digit]);
  const mobile = value => normalize(value).replace(/[\s-]/g, "").replace(/^(?:\+98|0098)/, "0");
  const money = value => {
    const [integer, fractional = ""] = value.split(".");
    const absolute = BigInt(integer.replace("-", "")) + (fractional.charAt(0) >= "5" ? 1n : 0n);
    return fa.format(integer.startsWith("-") ? -absolute : absolute) + " تومان";
  };

  const positiveInteger = (input, limit) => {
    const value = normalize(input.value).replace(/[٬,]/g, "").trim();
    return /^[0-9]+$/.test(value) && value.length <= limit ? BigInt(value) : 0n;
  };
  const manualDebt = document.querySelector("[data-manual-debt]");
  if (manualDebt) {
    const preview = manualDebt.querySelector("[data-manual-debt-grams]");
    const syncDebt = () => {
      const amount = positiveInteger(manualDebt.elements.amount, 24);
      const rate = positiveInteger(manualDebt.elements.gram_rate, 12);
      preview.hidden = !amount || !rate;
      if (preview.hidden) return;
      const scale = 10n ** 12n;
      const units = roundPositive(amount * scale, rate);
      const fraction = String(units % scale).padStart(12, "0").replace(/0+$/, "");
      preview.querySelector("bdi").textContent = fa.format(units / scale)
        + (fraction ? "٫" + localizedDigits(fraction) : "");
    };
    manualDebt.addEventListener("input", syncDebt);
    syncDebt();
  }
  const form = document.querySelector("[data-counter-entry]");
  if (form) initEntry(form);
  document.querySelectorAll(".vault-entry").forEach(node => {
    if (!node.querySelector("[data-rate-factor]") || !node.elements.mesghal_rate) return;
    initSaleRates(node);
    const output = node.querySelector("[data-deposit-weight]");
    if (!output) return;
    function preview() {
      const amount = positiveInteger(node.elements.amount, 24);
      const rate = positiveInteger(node.elements.rate, 12);
      // Match the ledger's ROUND_DOWN to 0.0001 gram.
      const units = rate ? amount * 10000n / rate : 0n;
      output.textContent = amount && rate
        ? fa.format(units / 10000n) + "٫" + localizedDigits(String(units % 10000n).padStart(4, "0")) + " گرم"
        : "—";
    }
    node.addEventListener("input", preview);
    preview();
  });
  const report = document.querySelector("[data-report-filters]");
  if (report) {
    const dates = report.querySelector("[data-custom-period]");
    const sync = () => { dates.hidden = report.elements.period.value !== "custom"; };
    report.elements.period.addEventListener("change", sync);
    sync();
  }
  const vault = document.querySelector("[data-vault-review]");
  if (vault?.elements.penalty) {
    const gross = BigInt(vault.dataset.gross.split(".")[0]);
    const suggested = vault.dataset.suggested.split(".")[0];
    const value = input => normalize(input.trim()).replace(/[٬,\s]/g, "");
    const net = vault.querySelector("[data-vault-net]");
    const penalty = vault.querySelector("[data-vault-penalty]");
    const due = vault.querySelector("[data-vault-due]");
    const dueRow = vault.querySelector("[data-vault-due-row]");
    const original = value(vault.elements.penalty.value);
    const reason = vault.elements.penalty_reason.value;
    const sync = () => {
      const current = value(vault.elements.penalty.value);
      const raw = current || suggested;
      if (!/^\d{1,24}$/.test(raw)) return;
      const fee = BigInt(raw);
      const difference = gross - fee;
      penalty.textContent = money(String(fee));
      net.textContent = money(String(difference > 0n ? difference : 0n));
      dueRow.hidden = difference >= 0n;
      due.textContent = money(String(difference < 0n ? -difference : 0n));
    };
    vault.elements.penalty.addEventListener("input", sync);
    vault.addEventListener("submit", event => {
      if (event.submitter?.value !== "confirm") return;
      if (value(vault.elements.penalty.value) !== original || vault.elements.penalty_reason.value !== reason) {
        event.preventDefault();
        vault.requestSubmit(vault.querySelector('[value="preview"]'));
      }
    });
  }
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

  function initSaleRates(form) {
    const gram = form.elements.gram_rate || form.elements.rate;
    const mesghal = form.elements.mesghal_rate;
    const [whole, fraction] = form.querySelector("[data-rate-factor]").dataset.rateFactor.split(".");
    const numerator = BigInt(whole + fraction);
    const denominator = 10n ** BigInt(fraction.length);
    let derived;

    function update(input, output, multiply, divide) {
      const raw = normalize(input.value.trim()).replace(/٬/g, ",");
      const limit = input === gram ? 12 : 13;
      const valid = /^(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)$/.test(raw);
      const digits = raw.replaceAll(",", "");
      const converted = valid && digits.length <= limit ? roundPositive(BigInt(digits) * multiply, divide) : 0n;
      const shown = converted > 0n && (output !== gram || converted < 10n ** 12n);
      input.removeAttribute("data-derived-rate");
      output.toggleAttribute("data-derived-rate", shown);
      output.value = shown ? fa.format(converted) : "";
      derived = output;
    }

    const fromGram = () => update(gram, mesghal, numerator, denominator);
    const fromMesghal = () => update(mesghal, gram, denominator, numerator);
    gram.addEventListener("input", fromGram);
    mesghal.addEventListener("input", fromMesghal);
    form.addEventListener("formdata", event => {
      if (derived) event.formData.delete(derived.name);
    });
    if (gram.value && !mesghal.value) fromGram();
    if (mesghal.value && !gram.value) fromMesghal();
  }

  function initPiecePicker(choose, feedback) {
    const dialog = document.querySelector("[data-piece-picker]");
    if (typeof dialog?.showModal !== "function") return;
    const results = dialog.querySelector("[data-picker-results]");
    const message = dialog.querySelector("[data-picker-message]");
    const fallback = dialog.querySelector("[data-picker-fallback]");
    const scroll = dialog.querySelector(".piece-picker-scroll");
    const endpoint = new URL(dialog.dataset.pickerUrl, location.origin);
    let currentUrl = endpoint;
    let pending;
    const say = value => { message.textContent = value; message.hidden = !value; };

    async function load(url, focus, focusResults = false) {
      pending?.abort();
      const request = new AbortController();
      pending = request;
      results.inert = true;
      results.setAttribute("aria-busy", "true");
      fallback.hidden = true;
      say("در حال دریافت موجودی…");
      try {
        const response = await fetch(url, {signal: request.signal});
        if (!response.ok || response.redirected) throw new Error("Inventory unavailable");
        const content = new DOMParser().parseFromString(await response.text(), "text/html");
        const inventory = content.querySelector("[data-picker-inventory]");
        if (!inventory) throw new Error("Inventory unavailable");
        if (request.signal.aborted) return;
        const keepOpen = results.querySelector(".filter-drawer[open]") && focus?.closest(".inventory-controls");
        if (keepOpen) inventory.querySelector(".filter-drawer").open = true;
        results.replaceChildren(inventory);
        currentUrl = url;
        if (url.searchParams.has("browse")) standsUrl = url;
        say("");
        scroll.scrollTop = 0;
        results.inert = false;
        const nextFocus = focus?.name
          ? inventory.querySelector(`[name="${CSS.escape(focus.name)}"]:not([type=hidden])`)
          : focusResults ? inventory : null;
        nextFocus?.focus({preventScroll: true});
      } catch (error) {
        if (!request.signal.aborted) {
          say("موجودی در این پنجره بارگذاری نشد.");
          fallback.hidden = false;
        }
      } finally {
        if (pending === request) {
          results.inert = false;
          results.removeAttribute("aria-busy");
        }
      }
    }

    const title = dialog.querySelector("h2");
    let standsUrl;
    function openPicker(event) {
      try {
        dialog.showModal();
      } catch {
        return;
      }
      event.preventDefault();
      results.replaceChildren();
      const url = new URL(endpoint);
      title.textContent = event.currentTarget.textContent.trim();
      if (event.currentTarget.hasAttribute("data-mannequin")) url.searchParams.set("browse", "stands");
      load(url);
    }
    document.querySelector("[data-mannequin]").addEventListener("click", openPicker);
    document.querySelector("[data-open-piece-picker]").addEventListener("click", openPicker);
    dialog.addEventListener("close", () => {
      if (!dialog.open) pending?.abort();
    });
    results.addEventListener("click", event => {
      const button = event.target.closest("[data-picker-piece]");
      if (button) {
        const piece = JSON.parse(button.closest("[data-picker-payload]").dataset.pickerPayload);
        if (!choose(piece, () => dialog.close())) say(feedback.textContent);
        return;
      }
      if (event.target.closest("[data-back-stands]")) {
        event.preventDefault();
        load(standsUrl, null, true);
        return;
      }
      const link = event.target.closest("[data-filter-link]");
      if (!link) return;
      event.preventDefault();
      event.stopPropagation();
      load(scoped(new URL(link.getAttribute("href"), currentUrl)), null, true);
    });
    function scoped(url) {
      const stand = currentUrl.searchParams.get("stand");
      if (stand) url.searchParams.set("stand", stand);
      return url;
    }
    results.addEventListener("submit", event => {
      event.preventDefault();
      const url = new URL(endpoint);
      for (const [name, value] of new FormData(event.target)) if (value) url.searchParams.append(name, value);
      load(scoped(url), document.activeElement);
    });
    results.addEventListener("change", event => {
      if (event.target.name === "sort" || event.target.closest(".location-filters select")) event.target.form.requestSubmit();
    });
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
    const previewWeight = form.querySelector("[data-preview-sold-grams]");
    const previewProfitWeight = form.querySelector("[data-preview-profit-grams]");
    const previewDebt = form.querySelector("[data-preview-debt-grams]");
    const previewReceived = form.querySelector("[data-preview-received]");
    const commit = form.querySelector(".counter-commit");
    let previewTimer, previewRequest;
    let lookupTimer, lookupRequest, lookedUpCustomer;
    let searchTimer, searchRequest;
    let activeSaleRow = activeRows()[0];
    let searchKind = activeSaleRow ? (rowField(activeSaleRow, "kind").value || "gold") : "gold";
    let replaceSaleRow = false;
    const kindLabel = kind => kind === "coin" ? "سکه" : "طلا";

    function syncRow(row) {
      if (row.hidden) return;
      const title = row.querySelector("[data-row-title]");
      const meta = row.querySelector("[data-row-meta]");
      const code = rowField(row, "code");
      const piece = code && pieces[lookupKey(code.value)];
      const kindInput = rowField(row, "kind");
      const kind = kindInput.value || piece?.kind || "gold";
      kindInput.value = kind;
      const coin = kind === "coin";
      const setField = (input, shown) => {
        input.closest(".counter-field").hidden = !shown && !input.closest(".has-error");
        input.disabled = !shown;
      };
      if (sale) {
        title.textContent = [kindLabel(kind), piece?.name, piece?.code || code.value].filter(Boolean).join(" · ");
        meta.textContent = piece?.location || "";
        const photos = row.querySelector("[data-sale-photos]");
        const photoCode = piece?.code || "";
        if (photos.dataset.code !== photoCode) {
          photos.dataset.code = photoCode;
          photos.replaceChildren();
          for (const photo of piece?.photos || []) {
            const link = document.createElement("a");
            link.href = photo.preview;
            link.target = "_blank";
            link.rel = "noopener";
            const image = new Image();
            image.src = photo.thumb;
            image.alt = "";
            link.append(image, photo.label);
            photos.append(link);
          }
        }
        const weight = row.querySelector("[data-piece-weight]");
        weight.hidden = !piece;
        if (piece) weight.textContent = piece.weight ? "وزن ترازو · " + formatWeight(piece.weight) + " گرم" : "وزن ترازو ثبت نشده است.";
        const weighted = row.querySelector("[data-piece-weight-with-fee]");
        weighted.hidden = !piece?.weight_with_fee;
        weighted.textContent = weighted.hidden ? "" : "وزن ترازو با اجرت · " + formatWeight(piece.weight_with_fee) + " گرم";
        const edit = row.querySelector("[data-edit-piece]");
        edit.hidden = !piece || piece.complete;
        edit.value = piece ? "piece:" + piece.code : "";
      } else {
        setField(rowField(row, "purchase_price"), !coin);
        const output = row.querySelector("[data-weight-output]");
        output.hidden = coin;
        const amount = positiveInteger(rowField(row, "purchase_price"), 24);
        const rate = positiveInteger(form.elements.gram_rate, 12);
        const milli = amount && rate ? roundPositive(amount * 1000n, rate) : null;
        output.querySelector("output").textContent = milli === null ? "—"
          : fa.format(milli / 1000n) + "٫" + fractionalGrams.format(milli % 1000n);
        setField(rowField(row, "coin_adjustment"), coin);
        const name = rowField(row, "name").value.trim();
        title.textContent = [kindLabel(kind), name].filter(Boolean).join(" · ");
        const weight = rowField(row, "net_weight").value;
        meta.textContent = weight ? weight + " گرم" : "";
        const intake = rowField(row, "intake").checked;
        const stockFields = row.querySelector("[data-intake-fields]");
        stockFields.hidden = !intake;
        const selects = ["category", "location"].map(key => rowField(row, key));
        stockFields.querySelector("[data-intake-summary]").textContent = selects.every(el => el.value)
          ? " · " + selects.map(el => el.selectedOptions[0].textContent).join(" / ") : "";
        stockFields.querySelector("[data-save-stock]").onclick = () => {
          const missing = selects.find(el => !el.value);
          if (missing) { missing.required = true; missing.reportValidity(); return; }
          stockFields.open = false;
        };
        stockFields.querySelectorAll("select,input").forEach(select => { select.disabled = !intake; });
      }
    }

    function addRow(kind) {
      if (activeRows().length >= 40 || Number(total.value) >= 80) return null;
      const fragment = document.createElement("template");
      fragment.innerHTML = template.innerHTML.replaceAll("__prefix__", total.value);
      const row = fragment.content.firstElementChild;
      total.value = Number(total.value) + 1;
      rowField(row, "kind").value = kind;
      rows.append(row);
      if (!sale) initPhotoPicker(row.querySelector("[data-photo-pickers]"));
      row.open = true;
      return row;
    }

    function clearPreview(message = "پس از تکمیل سند") {
      previewAmount.textContent = message;
      previewProfit.hidden = true;
      for (const metric of [previewWeight, previewProfitWeight, previewDebt, previewReceived]) {
        if (metric) metric.hidden = true;
      }
    }

    function queuePreview() {
      clearTimeout(previewTimer);
      previewRequest?.abort();
      previewTimer = setTimeout(async () => {
        const request = new AbortController();
        previewRequest = request;
        const body = new FormData(form);
        for (const [key, value] of [...body]) if (value instanceof File) body.delete(key);
        body.set("operation", "preview");
        try {
          const response = await fetch(form.action, {method: "POST", body, signal: request.signal});
          if (!response.ok || response.redirected) throw new Error("Preview unavailable");
          const data = await response.json();
          if (request.signal.aborted) return;
          if (data.amount === null) {
            clearPreview();
            return;
          }
          previewAmount.textContent = money(data.amount);
          const negative = data.profit.startsWith("-");
          previewProfit.textContent = (negative ? "زیان " : "سود ") + money(data.profit.replace(/^-/, ""));
          previewProfit.hidden = false;
          if (previewWeight) {
            previewWeight.querySelector("bdi").textContent = formatWeight(data.sold_grams);
            previewWeight.hidden = false;
            previewProfitWeight.querySelector("bdi").textContent = formatWeight(data.profit_grams);
            previewProfitWeight.hidden = false;
            previewDebt.querySelector("bdi").textContent = formatWeight(data.debt_grams);
            previewReceived.querySelector("bdi").textContent = money(data.received_amount);
            const hasDebt = data.amount !== data.received_amount;
            previewDebt.hidden = !hasDebt;
            previewReceived.hidden = !hasDebt;
          }
        } catch (error) {
          if (!request.signal.aborted) clearPreview("مبلغ را در بازبینی بررسی کنید");
        }
      }, 360);
    }

    const phone = form.elements.mobile;
    const message = form.querySelector("[data-customer-message]");
    const useCustomer = form.querySelector("[data-use-customer]");
    const identityFields = ["full_name", "national_id", "birthday"].filter(key => form.elements[key]);
    function fillCustomer(customer) {
      for (const field of identityFields) {
        form.elements[field].value = field === "full_name" ? customer[field] : localizedDigits(customer[field]);
      }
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

      const selectRow = (row, reset = true, replace = false) => {
        activeSaleRow = row;
        replaceSaleRow = replace;
        searchKind = row ? rowField(row, "kind").value : "gold";
        form.querySelector("[data-search-kind]").textContent = kindLabel(searchKind);
        if (reset) {
          clearTimeout(searchTimer);
          searchRequest?.abort();
          results.replaceChildren();
          input.value = "";
          say("");
          input.focus();
        }
      };

      function choose(piece, newType = false, finish = () => {}) {
        if (activeRows().some(row => {
          const value = lookupKey(rowField(row, "code").value);
          return lookupKey(pieces[value]?.code || value) === lookupKey(piece.code);
        })) {
          say("این قطعه قبلاً انتخاب شده است.");
          return;
        }
        const isBlank = activeSaleRow && !rowField(activeSaleRow, "code").value;
        if (newType && isBlank) rowField(activeSaleRow, "kind").value = piece.kind;
        const row = activeSaleRow && !activeSaleRow.hidden && (isBlank || (!newType && replaceSaleRow))
          ? activeSaleRow : addRow(piece.kind);
        if (!row) {
          say("حداکثر ۴۰ قطعه در هر سند قابل ثبت است.");
          return;
        }
        pieces[lookupKey(piece.code)] = piece;
        selectRow(row, false);
        const code = rowField(row, "code");
        if (code.value) rowField(row, "sale_price").value = "";
        code.value = piece.code;
        row.open = true;
        syncRow(row);
        results.replaceChildren();
        input.value = "";
        say(piece.complete ? "قطعه اضافه شد." : "وزن یا اجرت خرید قطعه نیاز به تکمیل دارد.");
        finish();
        if (piece.complete) rowField(row, "sale_price").focus();
        else row.querySelector("[data-edit-piece]").focus();
        queuePreview();
        return true;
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
        url.searchParams.set("kind", searchKind);
        try {
          const response = await fetch(url, {signal: request.signal});
          if (!response.ok || response.redirected) return;
          const data = await response.json();
          if (request.signal.aborted) return;
          results.replaceChildren();
          say(data.pieces.length ? "" : "قطعهٔ موجودی پیدا نشد.");
          if (data.different_kind) {
            const other = data.different_kind;
            say("نوع قطعهٔ " + other.code + " با نوع ردیف متفاوت است.");
            const add = document.createElement("button");
            add.type = "button";
            add.className = "button secondary counter-search-result";
            add.textContent = "افزودن ردیف " + kindLabel(other.kind) + " برای " + other.code;
            add.addEventListener("click", () => choose(other, true));
            results.append(add);
          }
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
            if (piece.photos?.length) {
              const image = new Image();
              image.loading = "lazy";
              image.src = piece.photos[0].thumb;
              image.alt = "";
              item.append(image);
            }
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
      selectRow(activeSaleRow, false);
      initPiecePicker((piece, finish) => choose(piece, piece.kind !== searchKind, finish), feedback);
      form.addEventListener("click", event => {
        const rowButton = event.target.closest("[data-search-in-row]");
        if (rowButton) selectRow(rowButton.closest("[data-counter-row]"), true, true);
        const add = event.target.closest("[data-add-line]");
        if (!add) return;
        const kind = add.dataset.addLine;
        const row = activeRows().find(row => rowField(row, "kind").value === kind && !rowField(row, "code").value)
          || addRow(kind);
        if (row) {
          row.open = true;
          syncRow(row);
          selectRow(row);
        } else {
          say("حداکثر ۴۰ قطعه در هر سند قابل ثبت است.");
        }
      });
    }

    phone.addEventListener("input", queueLookup);
    useCustomer.addEventListener("click", () => lookedUpCustomer && fillCustomer(lookedUpCustomer));
    form.addEventListener("submit", () => {
      clearTimeout(lookupTimer);
      clearTimeout(previewTimer);
      clearTimeout(searchTimer);
      lookupRequest?.abort();
      previewRequest?.abort();
      searchRequest?.abort();
    });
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
      const add = event.target.closest("[data-add-line]");
      if (add && !sale) {
        const row = addRow(add.dataset.addLine);
        if (row) {
          syncRow(row);
          rowField(row, "net_weight").focus();
        }
      }
      const remove = event.target.closest("[data-remove-line]");
      if (!remove) return;
      const row = remove.closest("[data-counter-row]");
      rowField(row, "DELETE").value = "on";
      row.hidden = true;
      form.querySelector("[data-add-line]").focus();
      queuePreview();
    });
    initSaleRates(form);
    if (!sale) {
      for (const input of [form.elements.gram_rate, form.elements.mesghal_rate])
        input.addEventListener("input", () => activeRows().forEach(syncRow));
    }
    for (const row of activeRows()) syncRow(row);
    if (sale) {
      initSearch();
    }
    if (form.elements.gram_rate.value || form.elements.mesghal_rate?.value) queuePreview();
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
