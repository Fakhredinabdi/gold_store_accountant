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
      canvas.width = Math.round(video.videoWidth * scale);
      canvas.height = Math.round(video.videoHeight * scale);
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

for (const picker of document.querySelectorAll("[data-photo-pickers]")) {
  const inputs = [...picker.querySelectorAll("input[type=file]")];
  for (const input of inputs) {
    input.addEventListener("change", () => {
      if (!input.files.length) return;
      inputs.filter((other) => other !== input).forEach((other) => { other.value = ""; });
      const clear = picker.querySelector("input[type=checkbox]");
      if (clear) clear.checked = false;
    });
  }
}

for (const menu of document.querySelectorAll("[data-nav-menu]")) {
    document.addEventListener("click", event => {
        if (menu.open && !menu.contains(event.target)) menu.open = false;
    });
    menu.addEventListener("keydown", event => {
        if (event.key === "Escape" && menu.open) {
            menu.open = false;
            menu.querySelector("summary").focus();
        }
    });
}
