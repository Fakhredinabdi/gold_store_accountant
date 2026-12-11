(() => {
  const selector = 'input:not([type="hidden"],[type="number"]):is([data-group-digits],[data-jalali-input],[inputmode="numeric"],[inputmode="decimal"],[inputmode="tel"],[type="tel"])';
  const separators = /[٬,]/g;
  const valid = /^[۰-۹]*(٫[۰-۹]*)?$/;
  const persian = value => value.replace(/[0-9٠-٩]/g, digit => "۰۱۲۳۴۵۶۷۸۹"[digit.charCodeAt(0) & 15]);

  function format(input) {
    const grouped = input.hasAttribute("data-group-digits");
    const localized = persian(input.value);
    const raw = grouped ? localized.replace(separators, "").replace(".", "٫") : localized;
    const regroup = grouped && valid.test(raw);
    const formatted = regroup ? raw.replace(/^[۰-۹]+/, whole =>
      whole.replace(/(.)(?=(?:[۰-۹]{3})+$)/g, "$1٬")) : localized;
    if (formatted === input.value) return;
    const start = input.selectionStart;
    const end = input.selectionEnd;
    const cursor = offset => {
      if (!regroup) return offset;
      const length = input.value.slice(0, offset).replace(separators, "").length;
      let position = 0;
      let copied = 0;
      while (copied < length && position < formatted.length) {
        if (formatted[position++] !== "٬") copied++;
      }
      return position;
    };
    const selection = start === null ? null : [cursor(start), cursor(end)];
    input.value = formatted;
    if (selection && input === document.activeElement) input.setSelectionRange(...selection);
  }

  function initialize(root) {
    root.querySelectorAll(selector).forEach(format);
  }

  initialize(document);
  const update = event => {
    if (event.target.matches?.(selector) && !event.isComposing) format(event.target);
  };
  document.addEventListener("input", update, true);
  document.addEventListener("compositionend", update);
  document.addEventListener("focusin", update);
  document.addEventListener("shop:content-replaced", event => initialize(event.target));
  document.addEventListener("htmx:afterSwap", event => initialize(event.detail.target));
})();
