(() => {
  const form = document.querySelector("[data-review-form]");
  const dialog = document.querySelector("[data-review-dialog]");
  if (!form || typeof dialog?.showModal !== "function") return;
  const list = dialog.querySelector("[data-review-values]");
  let confirmed = false;
  let submitter;
  const field = name => form.elements[name]?.value.trim() || "—";
  const displayed = selector => form.querySelector(selector)?.textContent.trim() || "—";
  const amount = name => field(name) === "—" ? "—" : field(name) + " تومان";
  const grams = name => field(name) === "—" ? "—" : field(name) + " گرم";

  function details() {
    if (form.dataset.reviewForm === "sale") {
      let codes = [];
      const selection = JSON.parse(field("selection") === "—" ? "[]" : field("selection"));
      if (Array.isArray(selection)) codes = selection.map(piece => piece.code).filter(Boolean);
      return [
        ["قطعه‌ها", codes.join("، ") || "—"],
        ["خریدار", field("full_name")],
        ["قیمت هر گرم", amount("gram_rate")],
        ["برآورد فروش", displayed("#sale-estimate")],
        ["مبلغ توافقی", amount("final_amount")],
      ];
    }
    const direction = form.querySelector("[name=direction]:checked");
    return [
      ["نوع معامله", direction?.labels[0]?.textContent.trim() || "—"],
      ["طرف حساب", field("full_name")],
      ["وزن طلا", grams("weight")],
      [displayed("[data-app-label]"), grams("app_weight")],
      ["مبلغ واقعی توافق", amount("agreed")],
      ["سود یا زیان معامله", displayed("[data-profit]")],
      ["تسویه", form.elements.paid.checked ? "انجام شده" : "در انتظار تسویه"],
    ];
  }

  form.addEventListener("submit", event => {
    if (confirmed) {
      confirmed = false;
      return;
    }
    event.preventDefault();
    event.stopImmediatePropagation();
    if (dialog.open) return;
    submitter = event.submitter;
    list.replaceChildren(...details().map(([label, value]) => {
      const row = document.createElement("div");
      const term = document.createElement("dt");
      const answer = document.createElement("dd");
      term.textContent = label;
      answer.textContent = value;
      row.append(term, answer);
      return row;
    }));
    dialog.showModal();
  }, true);
  dialog.querySelector("[data-review-edit]").addEventListener("click", () => dialog.close());
  dialog.querySelector("[data-review-confirm]").addEventListener("click", () => {
    confirmed = true;
    dialog.close();
    if (form.checkValidity()) form.requestSubmit(submitter || undefined);
    confirmed = false;
  });
  dialog.addEventListener("close", () => submitter?.focus({ preventScroll: true }));
})();
