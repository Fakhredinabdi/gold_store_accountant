(() => {
  const numeric = text => text.replace(/[۰-۹٠-٩]/g, c => String(c.charCodeAt(0) & 15));
  const fa = new Intl.NumberFormat("fa-IR", {useGrouping: false});
  const persian = new Intl.DateTimeFormat("en-u-ca-persian-nu-latn", {
    timeZone: "Asia/Tehran", year: "numeric", month: "numeric", day: "numeric",
  });
  const today = Object.fromEntries(persian.formatToParts(new Date()).map(part => [part.type, Number(part.value)]));
  const names = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور", "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"];
  const options = (start, end, label = value => fa.format(value)) => Array.from(
    {length: end - start + 1}, (_, index) => new Option(label(start + index), start + index),
  );

  function days(year, month) {
    if (month <= 6) return 31;
    if (month <= 11) return 30;
    for (let day = 18; day <= 22; day++) {
      const parts = persian.formatToParts(new Date(Date.UTC(year + 622, 2, day, 12)));
      const matches = Object.fromEntries(parts.map(part => [part.type, Number(part.value)]));
      if (matches.year === year && matches.month === 12 && matches.day === 30) return 30;
    }
    return 29;
  }

  document.addEventListener("toggle", event => {
    const picker = event.target;
    if (!picker.matches?.("[data-jalali-picker]") || !picker.open) return;
    const input = picker.previousElementSibling;
    if (!input?.matches("[data-jalali-input]")) return;
    const [year, month, day] = ["year", "month", "day"].map(part => picker.querySelector(`[data-date-part="${part}"]`));
    const entered = numeric(input.value).match(/^(?:([0-9]{4})[/\-])?([0-9]{1,2})[/\-]([0-9]{1,2})$/);
    const initialYear = Number(entered?.[1]) || today.year;
    if (year) {
      year.replaceChildren(...options(Math.min(1280, initialYear), Math.max(today.year + 10, initialYear)).reverse());
      year.value = initialYear;
    }
    month.replaceChildren(...options(1, 12, value => names[value - 1]));
    month.value = Math.min(12, Math.max(1, Number(entered?.[2]) || today.month));
    const syncDays = requested => {
      const limit = year ? days(Number(year.value), Number(month.value)) : (Number(month.value) <= 6 ? 31 : 30);
      day.replaceChildren(...options(1, limit));
      day.value = Math.min(limit, Math.max(1, requested));
    };
    syncDays(Number(entered?.[3]) || today.day);
    month.onchange = () => syncDays(Number(day.value));
    if (year) year.onchange = month.onchange;
    picker.querySelector("[data-date-apply]").onclick = () => {
      const parts = [month.value.padStart(2, "0"), day.value.padStart(2, "0")];
      if (year) parts.unshift(year.value);
      input.value = parts.map(v => [...v].map(c => fa.format(c)).join("")).join("/");
      input.dispatchEvent(new Event("input", {bubbles: true}));
      picker.open = false;
      input.focus();
    };
  }, true);
})();
