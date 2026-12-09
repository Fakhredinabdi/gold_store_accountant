(() => {
  let timer;
  let pending;
  const formSelector = "[data-auto-filter]";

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
      main.replaceWith(next);
      window.htmx?.process(next);
      if (push && url.href !== location.href) history.pushState({ filtered: true }, "", url);
      if (focus?.kindFilter) {
        next.querySelector('[data-kind-filter][aria-current="page"]')?.focus({ preventScroll: true });
      } else if (focus?.name) {
        const control = next.querySelector(formSelector).elements.namedItem(focus.name);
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
    if (control.form?.matches(formSelector) && control.matches("input:not([type=checkbox],[type=radio]), textarea")) {
      update(control.form, control, 420);
    }
  });
  document.addEventListener("change", event => {
    const control = event.target;
    if (control.form?.matches(formSelector) && control.matches("select, input[type=checkbox], input[type=radio]")) {
      update(control.form, control);
    }
  });
  document.addEventListener("submit", event => {
    if (!event.target.matches(formSelector)) return;
    event.preventDefault();
    update(event.target, document.activeElement);
  });
  document.addEventListener("click", event => {
    const link = event.target.closest("[data-filter-link]");
    if (!link || event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    apply(new URL(link.href), { keepDrawer: false, focus: { kindFilter: link.hasAttribute("data-kind-filter") } });
  });
  window.addEventListener("popstate", () => {
    if (document.querySelector(formSelector)) apply(new URL(location.href), { push: false });
  });
})();

document.addEventListener("click", event => {
  const button = event.target.closest("[data-select-page-coins]");
  if (!button) return;
  const coins = [...button.closest("section").querySelectorAll("[data-coin-checkbox]")];
  const checked = coins.some(coin => !coin.checked);
  for (const coin of coins) coin.checked = checked;
  button.textContent = checked ? "برداشتن انتخاب‌های این صفحه" : "انتخاب همهٔ سکه‌های موجود این صفحه";
});
