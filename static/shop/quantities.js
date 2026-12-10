(() => {
  const selector = 'input[data-group-digits]:not([type="hidden"])';
  const separators = /[٬,]/g;
  const valid = /^[0-9۰-۹٠-٩]*([.٫][0-9۰-۹٠-٩]*)?$/;

  function group(input) {
    const raw = input.value.replace(separators, "");
    if (!valid.test(raw)) return;
    const formatted = raw.replace(/^[0-9۰-۹٠-٩]+/, whole =>
      whole.replace(/(.)(?=(?:[0-9۰-۹٠-٩]{3})+$)/g, "$1٬"));
    if (formatted === input.value) return;
    const offset = input.value.slice(0, input.selectionStart).replace(separators, "").length;
    input.value = formatted;
    if (input === document.activeElement) {
      let cursor = 0;
      let digits = 0;
      while (digits < offset && cursor < formatted.length) {
        if (formatted[cursor++] !== "٬") digits++;
      }
      input.setSelectionRange(cursor, cursor);
    }
  }

  function initialize(root) {
    root.querySelectorAll(selector).forEach(group);
  }

  initialize(document);
  document.addEventListener("input", event => {
    if (event.target.matches(selector) && !event.isComposing) group(event.target);
  }, true);
  document.addEventListener("compositionend", event => {
    if (event.target.matches(selector)) group(event.target);
  });
  document.addEventListener("focusin", event => {
    if (event.target.matches(selector)) group(event.target);
  });
  document.addEventListener("htmx:afterSwap", event => initialize(event.detail.target));
})();
