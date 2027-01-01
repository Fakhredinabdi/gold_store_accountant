document.addEventListener("click", (event) => {
  if (event.target.closest("[data-print]")) window.print();
});

const scanner = document.querySelector("[data-scanner]");
const video = scanner.querySelector("video");
const scannerStatus = scanner.querySelector("[data-camera-message]");
const canvas = document.createElement("canvas");
const frameContext = canvas.getContext("2d", { willReadFrequently: true });
let stream;
let frame;
let scanSession = 0;
let decoder;

function loadDecoder() {
  if (window.jsQR) return Promise.resolve();
  if (!decoder) {
    decoder = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = scanner.dataset.decoder;
      script.onload = () => window.jsQR ? resolve() : reject();
      script.onerror = reject;
      document.head.append(script);
    }).catch(error => {
      decoder = null;
      throw error;
    });
  }
  return decoder;
}

function stopCamera() {
  scanSession++;
  clearTimeout(frame);
  stream?.getTracks().forEach((track) => track.stop());
  stream = null;
  video.srcObject = null;
}

scanner.addEventListener("close", stopCamera);
scanner.querySelector("[data-camera-close]").addEventListener("click", () => scanner.close());

document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-camera-for]");
  if (!button) return;
  const input = document.getElementById(button.dataset.cameraFor);
  if (!input) return;
  const session = ++scanSession;
  scannerStatus.textContent = "کد QR را روبه‌روی دوربین بگیرید.";
  scanner.showModal();

  if (!navigator.mediaDevices?.getUserMedia) {
    scannerStatus.textContent = "دسترسی به دوربین به اتصال HTTPS مورد اعتماد نیاز دارد. می‌توانید کد را تایپ کنید.";
    return;
  }

  try {
    const openedStream = await navigator.mediaDevices.getUserMedia({
      audio: false, video: { facingMode: { ideal: "environment" } },
    });
    if (scanSession !== session || !scanner.open) {
      openedStream.getTracks().forEach((track) => track.stop());
      return;
    }
    stream = openedStream;
    video.srcObject = stream;
    await video.play();
    if (scanSession !== session) return;
    try {
      await loadDecoder();
    } catch {
      if (scanSession === session) {
        stopCamera();
        scannerStatus.textContent = "بارگیری اسکنر ممکن نشد. دوباره تلاش کنید یا کد را تایپ کنید.";
      }
      return;
    }
  } catch {
    if (scanSession === session) {
      stopCamera();
      scannerStatus.textContent = "دوربین در دسترس نیست. دسترسی دوربین را بررسی کنید یا کد را تایپ کنید.";
    }
    return;
  }

  function scan() {
    if (scanSession !== session) return;
    if (video.readyState >= 2 && video.videoWidth) {
      const scale = Math.min(1, 960 / Math.max(video.videoWidth, video.videoHeight));
      const width = Math.round(video.videoWidth * scale);
      const height = Math.round(video.videoHeight * scale);
      if (canvas.width !== width || canvas.height !== height) {
        canvas.width = width;
        canvas.height = height;
      }
      frameContext.drawImage(video, 0, 0, canvas.width, canvas.height);
      const pixels = frameContext.getImageData(0, 0, canvas.width, canvas.height);
      const match = window.jsQR(pixels.data, pixels.width, pixels.height);
      if (match && /^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$/.test(match.data)) {
        scanner.close();
        input.value = match.data;
        input.focus();
        if (button.hasAttribute("data-scan-submit")) input.form.requestSubmit();
        else input.dispatchEvent(new Event("shop:scan", { bubbles: true }));
        return;
      }
    }
    frame = setTimeout(scan, 120);
  }
  scan();
});

document.querySelectorAll("[data-photo-pickers]").forEach(initPhotoPicker);
function initPhotoPicker(picker) {
  const inputs = [...picker.querySelectorAll("input[type=file]")];
  const preview = picker.querySelector("[data-local-photo]");
  const image = preview.querySelector("img");
  const filename = preview.querySelector("[data-local-filename]");
  let reader;
  function reset() {
    if (reader?.readyState === FileReader.LOADING) reader.abort();
    image.removeAttribute("src");
    image.hidden = true;
    preview.hidden = true;
  }
  image.addEventListener("load", () => { image.hidden = false; });
  image.addEventListener("error", () => { image.hidden = true; });
  preview.querySelector("button").addEventListener("click", () => {
    const selected = inputs.find(input => input.files.length);
    inputs.forEach(input => { input.value = ""; });
    reset();
    selected?.focus();
  });
  for (const input of inputs) {
    input.addEventListener("change", () => {
      if (!input.files.length) return;
      inputs.filter(other => other !== input).forEach(other => { other.value = ""; });
      const clear = picker.querySelector("input[type=checkbox]");
      if (clear) clear.checked = false;
      reset();
      filename.textContent = input.files[0].name;
      preview.hidden = false;
      reader = new FileReader();
      reader.addEventListener("load", event => { image.src = event.target.result; });
      reader.readAsDataURL(input.files[0]);
    });
  }
}

document.addEventListener("click", event => {
  for (const menu of document.querySelectorAll("[data-nav-menu][open]")) {
    if (!menu.contains(event.target)) menu.open = false;
  }
});
document.addEventListener("keydown", event => {
  const menu = event.target.closest("[data-nav-menu][open]");
  if (event.key === "Escape" && menu) {
    menu.open = false;
    menu.querySelector("summary").focus();
  }
});

const intake = document.querySelector("[data-intake-form]");
if (intake) {
  const { kind, category, name, coin_weight: coinWeight, coin_unit: coinUnit } = intake.elements;
  const groups = intake.querySelectorAll("[data-intake-kind-fields]");
  const feeLabel = intake.querySelector('label[for="id_fee_amount"]');
  const supported = JSON.parse(document.getElementById("parts-categories").textContent);
  const split = intake.elements.split;
  const list = intake.querySelector("[data-part-list]");
  const add = intake.querySelector("[data-add-part]");
  const total = intake.elements["parts-TOTAL_FORMS"];
  function renumber() {
    const count = list.children.length;
    total.value = count;
    add.disabled = count >= Number(intake.elements["parts-MAX_NUM_FORMS"].value);
    Array.from(list.children).forEach((row, i) => {
      row.querySelector("[data-number]").textContent = (i + 1).toLocaleString("fa-IR");
      row.querySelector("[data-remove-part]").hidden = count <= 2;
      for (const node of row.querySelectorAll("[name], [id], [for], [aria-describedby]")) {
        for (const attr of ["name", "id", "for", "aria-describedby"]) {
          if (node.hasAttribute(attr)) node.setAttribute(attr,
            node.getAttribute(attr).replace(/parts-(?:__prefix__|\d+)-/g, "parts-" + i + "-"));
        }
      }
    });
  }
  add.addEventListener("click", () => {
    list.append(document.getElementById("empty-part").content.cloneNode(true));
    initPhotoPicker(list.lastElementChild.querySelector("[data-photo-pickers]"));
    renumber();
    list.lastElementChild.querySelector("[data-part-category]").focus();
  });
  list.addEventListener("click", event => {
    if (event.target.closest("[data-remove-part]") && list.children.length > 2) {
      event.target.closest("[data-part]").remove();
      renumber();
    }
  });
  renumber();
  function showFields(group, visible) {
    group.hidden = !visible;
    for (const field of group.querySelectorAll("input, select")) field.disabled = !visible;
  }
  let prefix = "";
  function syncPrefix() {
    const next = category.value ? category.selectedOptions[0].textContent.trim() : "";
    if (prefix === next) return;
    let suffix = name.value.trim();
    if (prefix && (suffix === prefix || suffix.startsWith(prefix + " "))) {
      suffix = suffix.slice(prefix.length).trim();
    }
    prefix = next;
    if (next && suffix !== next && !suffix.startsWith(next + " ")) name.value = next + " " + suffix;
    else name.value = suffix;
  }
  function syncIntakeKind() {
    const coin = kind.value === "coin";
    const allowed = !coin && supported.includes(Number(category.value));
    showFields(split.closest("[data-split]"), allowed);
    const separate = allowed && split.checked;
    intake.querySelector('label[for="id_photo"]').textContent = separate ? "عکس کامل مجموعه" : "عکس قطعه";
    intake.querySelector("[data-photo-limit]").hidden = !separate;
    showFields(intake.querySelector("[data-parts]"), separate);
    for (const group of intake.querySelectorAll("[data-single]")) showFields(group, !separate);
    for (const group of groups) showFields(group, !separate && group.dataset.intakeKindFields === kind.value);
    syncPrefix();
    feeLabel.textContent = coin ? "اجرت هر سکه (تومان)" : "مقدار اجرت";
    const grams = coinUnit.value === "gram";
    coinWeight.placeholder = grams ? "۱" : "۴۰۰";
    name.placeholder = coin ? (grams ? "سکه پارسیان ۱ گرم" : "سکه پارسیان ۴۰۰ سوت")
      : (category.value ? category.selectedOptions[0].textContent.trim() : "");
  }
  intake.addEventListener("change", event => {
    if (["kind", "category", "coin_unit", "split"].includes(event.target.name)) syncIntakeKind();
  });
  intake.addEventListener("submit", event => {
    const files = Array.from(intake.querySelectorAll("input[type=file]:enabled")).flatMap(el => [...el.files]);
    const oversized = files.find(file => file.size > 15 * 1024 ** 2);
    if (oversized || files.reduce((sum, file) => sum + file.size, 0) > 90000000) {
      event.preventDefault();
      alert(oversized ? "عکس بزرگ‌تر از ۱۵ مگابایت است: " + oversized.name : "مجموع عکس‌ها بیشتر از ۹۰ مگابایت است.");
    }
  });
  syncIntakeKind();
}

if (!window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
  for (const banner of document.querySelectorAll(".hero-heading > :first-child")) {
    banner.addEventListener("pointermove", event => {
      const bounds = banner.getBoundingClientRect();
      banner.style.setProperty("--reflection", `${(event.clientX - bounds.left) / bounds.width * 100}%`);
    });
    banner.addEventListener("pointerleave", () => banner.style.removeProperty("--reflection"));
  }
}

const pieceKind = document.getElementById("id_kind");
const feeMethod = document.getElementById("id_fee_method");
if (pieceKind && feeMethod) {
  function syncFeeMethod() {
    const coin = pieceKind.value === "coin";
    if (coin) feeMethod.value = "fixed";
    for (const option of feeMethod.options) {
      option.disabled = coin && option.value !== "fixed";
    }
  }
  pieceKind.addEventListener("change", syncFeeMethod);
  syncFeeMethod();
}

// Both the initial set form and later additions use the same category prefix.
document.querySelectorAll("[data-part-category]").forEach(select => {
  select.dataset.prefix = select.value ? select.selectedOptions[0].textContent.trim() : "";
});
document.addEventListener("change", event => {
  const select = event.target;
  if (!select.matches("[data-part-category]")) return;
  const input = select.closest("[data-part]").querySelector("[data-part-name]");
  const previous = select.dataset.prefix;
  const next = select.value ? select.selectedOptions[0].textContent.trim() : "";
  let description = input.value.trim();
  if (previous && (description === previous || description.startsWith(previous + " "))) {
    description = description.slice(previous.length).trim();
  }
  input.value = next && description !== next && !description.startsWith(next + " ")
    ? next + " " + description : description;
  select.dataset.prefix = next;
});

const setEditor = document.querySelector("[data-edit-set]");
if (setEditor) {
  const { category, name } = setEditor.elements;
  let previous = category.selectedOptions[0]?.textContent.trim();
  category.addEventListener("change", () => {
    const next = category.selectedOptions[0].textContent.trim();
    if (name.value === previous || name.value.startsWith(previous + " ")) {
      name.value = next + name.value.slice(previous.length);
    }
    previous = next;
  });
}
