const checkout = document.getElementById("checkout");
const piecesPanel = document.getElementById("sale-pieces");
const linkedPanel = document.getElementById("linked-pieces");
const selection = document.getElementById("id_selection");
const codeInput = document.getElementById("sale-code");
const feedback = document.getElementById("piece-feedback");
const rate = document.getElementById("id_gram_rate");
const finalAmount = document.getElementById("id_final_amount");
const nationalId = document.getElementById("id_national_id");
const buyerName = document.getElementById("id_full_name");
const buyerConfirm = document.getElementById("id_buyer_confirmed");
const confirmSale = document.getElementById("confirm-sale");
const useEstimate = document.getElementById("use-estimate");
const choices = [
  ["percent", "درصد ارزش طلا"],
  ["per_gram", "تومان برای هر گرم"],
  ["fixed", "تومان برای قطعه"],
];
const items = new Map();
const suggestions = new Map();
const format = new Intl.NumberFormat("fa-IR");
let existingBuyer = null;
let confirmedBuyerId = null;
let buyerTimer;
let buyerVersion = 0;
let currentEstimate = null;

function digits(value) {
  return String(value ?? "").replace(/[۰-۹٠-٩]/g, (char) => String(char.charCodeAt(0) & 15));
}

function decimal(value, places, maxDigits) {
  let text = digits(value).trim().replaceAll("٫", ".").replaceAll("٬", ",");
  if (text.includes(",")) {
    if (!/^\d{1,3}(,\d{3})+(\.\d+)?$/.test(text)) return null;
    text = text.replaceAll(",", "");
  }
  if (!/^\d+(\.\d+)?$/.test(text)) return null;
  const [whole, fraction = ""] = text.split(".");
  if (fraction.length > places || whole.replace(/^0+/, "").length > maxDigits - places) return null;
  return BigInt(whole + fraction.padEnd(places, "0"));
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(text, className, callback) {
  const node = element("button", className, text);
  node.type = "button";
  node.addEventListener("click", callback);
  return node;
}

function field(label, node) {
  const wrapper = element("label", "");
  wrapper.append(element("span", "", label), node);
  return wrapper;
}

function decimalInput(value, handler) {
  const node = element("input");
  node.dir = "ltr";
  node.inputMode = "decimal";
  node.value = value || "";
  node.addEventListener("input", () => handler(node.value));
  return node;
}

const amountDenominator = 100000000n;

function rowSubtotal(item, gramRate) {
  if (!item.available || gramRate === null || gramRate <= 0n) return null;
  const weight = decimal(item.net_weight || item.draft.net_weight, 3, 10);
  const method = item.fee_method || item.draft.fee_method;
  const fee = decimal(item.fee_amount || item.draft.fee_amount, 3, 12);
  if (weight === null || weight <= 0n || fee === null || !choices.some(([key]) => key === method)) return null;

  // Every amount uses the same denominator, including percentage fees.
  const metal = weight * gramRate * 100000n;
  let workmanship;
  switch (method) {
    case "percent": workmanship = weight * gramRate * fee; break;
    case "per_gram": workmanship = weight * fee * 100n; break;
    case "fixed": workmanship = fee * 100000n; break;
  }
  return metal + workmanship;
}

function roundAmount(value) {
  return value === null ? null : (value + amountDenominator / 2n) / amountDenominator;
}

function money(value) {
  return value === null ? "—" : format.format(value) + " تومان";
}

function refreshTotals() {
  selection.value = JSON.stringify([...items.values()].map((item) => ({
    code: item.code,
    net_weight: item.draft.net_weight || "",
    fee_method: item.draft.fee_method || "",
    fee_amount: item.draft.fee_amount || "",
  })));
  const gramRate = decimal(rate.value, 0, 12);
  let total = 0n;
  let complete = items.size > 0;
  items.forEach((item) => {
    const subtotal = rowSubtotal(item, gramRate);
    if (subtotal === null) complete = false;
    else total += subtotal;
    if (item.lineTotal) item.lineTotal.textContent = money(roundAmount(subtotal));
  });
  currentEstimate = complete ? roundAmount(total) : null;
  const final = decimal(finalAmount.value, 0, 15);
  document.getElementById("sale-estimate").textContent = money(currentEstimate);
  document.getElementById("sale-total").textContent = money(final);
  document.getElementById("sale-difference").textContent = money(final === null || currentEstimate === null ? null : final - currentEstimate);
  useEstimate.disabled = currentEstimate === null || currentEstimate >= 1000000000000000n;
  confirmSale.disabled = !complete || final === null || (existingBuyer !== null && !buyerConfirm.checked);
}

function renderPieces() {
  piecesPanel.replaceChildren();
  linkedPanel.replaceChildren();
  for (const item of items.values()) {
    const card = element("div", "sale-piece");
    const row = element("div", "sale-piece-row");
    if (item.photo) {
      const image = element("img", "thumb");
      image.alt = "";
      image.src = item.photo;
      row.append(image);
    }
    const details = element("div", "count-piece");
    details.append(element("bdi", "code", item.code), element("strong", "", item.name || "قطعه"));
    if (item.location) details.append(element("small", "", item.location));
    row.append(details);
    item.lineTotal = element("strong", "line-total");
    row.append(item.lineTotal, button("حذف", "button quiet", () => {
      items.delete(item.code);
      renderPieces();
    }));
    card.append(row);
    if (!item.available) {
      card.append(element("p", "notice error", "این قطعه برای فروش موجود نیست. آن را از پیش‌نویس حذف کنید."));
    } else {
      const fields = element("div", "field-grid sale-extra");
      if (!item.net_weight) {
        fields.append(field("وزن خالص (گرم)", decimalInput(item.draft.net_weight, (value) => {
          item.draft.net_weight = value;
          refreshTotals();
        })));
      } else {
        const weightText = item.net_weight.replace(".", "٫").replace(/\d/g, (digit) => "۰۱۲۳۴۵۶۷۸۹"[digit]);
        fields.append(element("small", "", "وزن خالص " + weightText + " گرم"));
      }
      if (!item.fee_method || !item.fee_amount) {
        const select = element("select");
        select.append(new Option("انتخاب روش", ""), ...choices.map(([value, label]) => new Option(label, value)));
        select.value = item.draft.fee_method || "";
        select.addEventListener("change", () => {
          item.draft.fee_method = select.value;
          refreshTotals();
        });
        fields.append(field("روش اجرت", select), field("مقدار اجرت", decimalInput(item.draft.fee_amount, (value) => {
          item.draft.fee_amount = value;
          refreshTotals();
        })));
      } else {
        const label = choices.find(([value]) => value === item.fee_method)?.[1];
        const amountText = format.format(Number(item.fee_amount));
        fields.append(element("small", "", "اجرت " + amountText + " · " + label));
      }
      card.append(fields);
    }
    piecesPanel.append(card);
  }
  if (!items.size) piecesPanel.append(element("p", "muted sale-empty", "هنوز قطعه‌ای به فروش اضافه نشده است."));
  const unselected = [...suggestions.values()].filter((piece) => !items.has(piece.code));
  if (unselected.length && items.size) {
    const box = element("div", "linked-options");
    box.append(element("strong", "", "قطعه‌های پیوندخورده"));
    for (const piece of unselected) {
      box.append(button("افزودن " + piece.code + " · " + (piece.name || "قطعه"), "button secondary", () => {
        items.set(piece.code, { ...piece, draft: {} });
        renderPieces();
      }));
    }
    linkedPanel.append(box);
  }
  refreshTotals();
}

async function lookupPiece() {
  const code = codeInput.value.trim();
  if (!code) return;
  feedback.textContent = "";
  try {
    const response = await fetch(checkout.dataset.pieceUrl + "?" + new URLSearchParams({ code }));
    if (response.redirected) throw new Error();
    const data = await response.json();
    if (!response.ok) {
      feedback.textContent = data.error;
      return;
    }
    if (!items.has(data.piece.code)) items.set(data.piece.code, { ...data.piece, draft: {} });
    data.linked.forEach((member) => suggestions.set(member.code, member));
    if (codeInput.value.trim() === code) codeInput.value = "";
    renderPieces();
  } catch {
    feedback.textContent = "اتصال به فروشگاه برقرار نشد. دوباره تلاش کنید.";
  }
}

async function lookupBuyer() {
  const value = digits(nationalId.value).trim();
  const version = ++buyerVersion;
  const status = document.getElementById("buyer-feedback");
  const row = document.getElementById("buyer-confirm-row");
  if (!/^\d{10}$/.test(value)) {
    status.textContent = "";
    existingBuyer = null;
    row.hidden = true;
    buyerName.readOnly = false;
    refreshTotals();
    return;
  }
  try {
    const response = await fetch(checkout.dataset.buyerUrl + "?" + new URLSearchParams({ national_id: value }));
    if (!response.ok || response.redirected) throw new Error();
    const data = await response.json();
    if (version !== buyerVersion) return;
    if (data.found) {
      if (confirmedBuyerId !== value || buyerName.value !== data.name) buyerConfirm.checked = false;
      confirmedBuyerId = value;
      existingBuyer = data.name;
      buyerName.value = data.name;
      buyerName.readOnly = true;
      status.textContent = "خریدار موجود پیدا شد. هویت او را تأیید کنید.";
    } else {
      if (existingBuyer && buyerName.value === existingBuyer) buyerName.value = "";
      existingBuyer = null;
      confirmedBuyerId = null;
      buyerName.readOnly = false;
      status.textContent = "خریدار جدید با ثبت فروش ذخیره می‌شود.";
    }
    row.hidden = !data.found;
    refreshTotals();
  } catch {
    if (version === buyerVersion) status.textContent = "بازیابی خریدار ممکن نشد. دوباره تلاش کنید.";
  }
}

document.getElementById("add-piece").addEventListener("click", lookupPiece);
codeInput.addEventListener("shop:scan", lookupPiece);
codeInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    lookupPiece();
  }
});
[rate, finalAmount, buyerConfirm].forEach((input) => input.addEventListener("input", refreshTotals));
useEstimate.addEventListener("click", () => {
  if (currentEstimate !== null) finalAmount.value = String(currentEstimate);
  refreshTotals();
});
nationalId.addEventListener("input", () => {
  buyerVersion++;
  clearTimeout(buyerTimer);
  buyerTimer = setTimeout(lookupBuyer, 280);
});
nationalId.addEventListener("blur", () => {
  clearTimeout(buyerTimer);
  lookupBuyer();
});
checkout.addEventListener("submit", (event) => {
  refreshTotals();
  if (confirmSale.disabled) event.preventDefault();
  else confirmSale.disabled = true;
});

JSON.parse(document.getElementById("sale-seed").textContent).forEach((item) => items.set(item.code, item));
if (buyerConfirm.checked) confirmedBuyerId = digits(nationalId.value);
renderPieces();
if (nationalId.value) lookupBuyer();
if (checkout.dataset.initialCode && !items.size) {
  codeInput.value = checkout.dataset.initialCode;
  lookupPiece();
}
