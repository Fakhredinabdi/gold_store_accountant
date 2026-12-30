(() => {
  let timer;
  let pending;
  const formSelector = "[data-auto-filter]";
  const removalSelector = "[data-inventory-bulk]";
  const selectionKey = user => `inventory-removal:${user}`;
  const removal = document.querySelector(removalSelector);
  const cleared = document.querySelector("[data-clear-removal-selection]");
  const selected = new Set();
  function readSelection(panel) {
    if (!panel) return;
    const stored = sessionStorage.getItem(selectionKey(panel.dataset.inventoryBulk)) || "";
    selected.clear();
    for (const id of stored.split(",")) if (id) selected.add(id);
  }
  try {
    if (cleared) sessionStorage.removeItem(selectionKey(cleared.dataset.clearRemovalSelection));
    readSelection(removal);
  } catch {
    // Keep selections in memory when session storage is disabled.
  }

  function pageBoxes(panel) {
    return [...panel.closest("section").querySelectorAll("[data-removal-checkbox]")];
  }

  function syncSelection(panel, preserveOpen = false) {
    if (!panel) return;
    if (preserveOpen || selected.size) panel.open = true;
    const boxes = pageBoxes(panel);
    for (const box of boxes) box.checked = selected.has(box.value);
    const toggle = panel.querySelector("[data-select-removal-page]");
    toggle.hidden = !boxes.length;
    toggle.textContent = boxes.length && boxes.every(box => box.checked)
      ? "برداشتن انتخاب‌های این صفحه" : "انتخاب همهٔ قطعه‌های موجود این صفحه";
    const count = panel.querySelector("[data-removal-count]");
    count.hidden = !selected.size;
    count.textContent = new Intl.NumberFormat("fa-IR").format(selected.size) + " قطعه انتخاب شده";
    panel.querySelector("[data-clear-removal]").hidden = !selected.size;
    panel.querySelector('[name="selected_ids"]').value = [...selected].join(",");
  }

  function saveSelection(panel) {
    try {
      sessionStorage.setItem(selectionKey(panel.dataset.inventoryBulk), [...selected].join(","));
    } catch {
      // The current selection still works on this page.
    }
    syncSelection(panel);
  }

  syncSelection(removal);
  window.addEventListener("pageshow", event => {
    if (!event.persisted) return;
    const panel = document.querySelector(removalSelector);
    try { readSelection(panel); } catch { /* The in-memory selection is still available. */ }
    syncSelection(panel);
  });

  function formUrl(form) {
    const url = new URL(form.action, location.href);
    url.search = "";
    const serialized = new URLSearchParams(new FormData(form));
    for (const [key, value] of serialized) if (value) url.searchParams.append(key, value);
    return url;
  }

  async function apply(url, { focus, keepDrawer = true, push = true } = {}) {
    clearTimeout(timer);
    pending?.abort();
    const request = new AbortController();
    pending = request;
    const main = document.querySelector("#main");
    const drawerOpen = keepDrawer && main.querySelector(".filter-drawer[open], [data-report-options][open]");
    main.setAttribute("aria-busy", "true");
    try {
      const response = await fetch(url, { signal: request.signal, headers: { Accept: "text/html" } });
      if (!response.ok || response.redirected) {
        location.assign(response.url || url);
        return;
      }
      const parsed = new DOMParser().parseFromString(await response.text(), "text/html");
      const next = parsed.querySelector("#main");
      if (!next?.querySelector(formSelector)) {
        location.assign(response.url || url);
        return;
      }
      if (request.signal.aborted) return;
      if (drawerOpen) {
        const drawer = next.querySelector(".filter-drawer, [data-report-options]");
        if (drawer) drawer.open = true;
      }
      syncSelection(next.querySelector(removalSelector), main.querySelector(removalSelector)?.open);
      main.replaceWith(next);
      window.htmx?.process(next);
      next.dispatchEvent(new CustomEvent("shop:content-replaced", {bubbles: true}));
      if (push && url.href !== location.href) history.pushState({ filtered: true }, "", url);
      if (focus?.kindFilter) {
        next.querySelector('[data-kind-filter][aria-current="page"]')?.focus({ preventScroll: true });
      } else if (focus?.name) {
        const control = Array.from(next.querySelectorAll(formSelector), form => form.elements.namedItem(focus.name))
          .find(field => field && field.type !== "hidden");
        control?.focus({ preventScroll: true });
        if (control?.setSelectionRange && focus.selectionStart !== null && focus.selectionStart !== undefined) {
          control.setSelectionRange(focus.selectionStart, focus.selectionEnd);
        }
      }
    } catch (error) {
      if (error.name !== "AbortError") location.assign(url);
    } finally {
      if (pending === request) {
        main.removeAttribute("aria-busy");
        pending = null;
      }
    }
  }

  function update(form, control, delay = 0) {
    clearTimeout(timer);
    pending?.abort();
    if (form.matches("[data-report-filter]")) {
      const { period, start, end } = form.elements;
      if (control?.name === "start" || control?.name === "end") period.value = "custom";
      if (period.value === "custom" && (!start.value || !end.value)) {
        const drawer = form.querySelector("[data-report-options]");
        if (drawer) drawer.open = true;
        return;
      }
    }
    const focus = control && {
      name: control.name, selectionStart: control.selectionStart, selectionEnd: control.selectionEnd,
    };
    timer = setTimeout(() => apply(formUrl(form), { focus }), delay);
  }

  document.addEventListener("input", event => {
    const control = event.target;
    if (control.form?.matches(formSelector) && !control.closest(".inventory-filter-panel") &&
        control.matches("input:not([type=checkbox],[type=radio]), textarea")) {
      update(control.form, control, 420);
    }
  });
  document.addEventListener("change", event => {
    const control = event.target;
    if (control.matches("[data-removal-checkbox]")) {
      if (control.checked) selected.add(control.value);
      else selected.delete(control.value);
      saveSelection(control.closest("section").querySelector(removalSelector));
    }
    if (control.form?.matches(formSelector) && !control.closest(".inventory-filter-panel") &&
        control.matches("select, input[type=checkbox], input[type=radio]")) {
      update(control.form, control);
    }
  });
  document.addEventListener("submit", event => {
    if (!event.target.matches(formSelector)) return;
    event.preventDefault();
    update(event.target, document.activeElement);
  });
  document.addEventListener("click", event => {
    const selectionAction = event.target.closest("[data-select-removal-page], [data-clear-removal]");
    if (selectionAction) {
      const panel = selectionAction.closest(removalSelector);
      if (selectionAction.hasAttribute("data-clear-removal")) selected.clear();
      else {
        const boxes = pageBoxes(panel);
        const check = boxes.some(box => !box.checked);
        for (const box of boxes) {
          if (check) selected.add(box.value);
          else selected.delete(box.value);
        }
      }
      saveSelection(panel);
      return;
    }
    const link = event.target.closest("[data-filter-link]");
    if (!link || !document.querySelector(formSelector) || event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    apply(new URL(link.href), { keepDrawer: false, focus: { kindFilter: link.hasAttribute("data-kind-filter") } });
  });
  window.addEventListener("popstate", () => {
    if (document.querySelector(formSelector)) apply(new URL(location.href), { push: false });
  });
})();

document.addEventListener("click", event => {
  const row = event.target.closest(".club-members tbody tr");
  if (!row || event.target.closest("a, button, details, summary") || !window.getSelection().isCollapsed) return;
  row.querySelector(".customer-name").click();
});
document.querySelector(".vault-search select")?.addEventListener("change", event => event.target.form.requestSubmit());
