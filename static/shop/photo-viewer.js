(() => {
  const viewer = document.querySelector("[data-photo-viewer]");
  if (!viewer || typeof viewer.showModal !== "function") return;

  const title = viewer.querySelector("#photo-viewer-title");
  const code = viewer.querySelector("[data-viewer-code]");
  const close = viewer.querySelector("[data-viewer-close]");
  const modes = [...viewer.querySelectorAll("[data-viewer-mode]")];
  const image = viewer.querySelector("[data-viewer-image]");
  const stage = viewer.querySelector("[data-viewer-stage]");
  const status = viewer.querySelector("[data-viewer-status]");
  const retry = viewer.querySelector("[data-viewer-retry]");
  const zoom = viewer.querySelector("[data-viewer-zoom]");
  const download = viewer.querySelector("[data-viewer-download]");
  let opener;
  let mode;
  let zoomed;

  function layoutImage() {
    stage.classList.toggle("zoomed", zoomed);
    stage.tabIndex = zoomed ? 0 : -1;
    zoom.textContent = zoomed ? "نمای کامل" : "بزرگ‌نمایی";
    zoom.setAttribute("aria-pressed", String(zoomed));
    if (zoomed) {
      const scale = 2 * Math.min(stage.clientWidth / image.naturalWidth, stage.clientHeight / image.naturalHeight);
      image.style.width = `${Math.round(image.naturalWidth * scale)}px`;
      image.style.height = `${Math.round(image.naturalHeight * scale)}px`;
      stage.scrollTo((stage.scrollWidth - stage.clientWidth) / 2, (stage.scrollHeight - stage.clientHeight) / 2);
    } else {
      image.style.removeProperty("width");
      image.style.removeProperty("height");
      stage.scrollTo(0, 0);
    }
  }

  function show(version) {
    mode = version;
    const labeled = mode === "labeled";
    const location = opener.hasAttribute("data-photo-location");
    const alt = labeled ? (location ? "عکس با کد محل" : "عکس با مشخصات") : "عکس خام";
    zoomed = false;
    layoutImage();
    zoom.disabled = true;
    modes[1].textContent = location ? "عکس با کد" : "عکس با مشخصات";
    for (const button of modes) button.setAttribute("aria-pressed", String(button.dataset.viewerMode === mode));
    image.hidden = true;
    retry.hidden = true;
    status.hidden = false;
    status.textContent = "در حال بارگذاری عکس…";
    image.alt = `${alt} · ${title.textContent}`;
    download.href = labeled ? opener.dataset.photoStamp : opener.dataset.photoOriginal;
    download.querySelector("span").textContent = `دانلود ${alt}`;
    image.src = labeled ? opener.dataset.photoLabel : opener.dataset.photoRaw;
  }

  image.addEventListener("load", () => {
    image.hidden = false;
    status.hidden = true;
    zoom.disabled = false;
  });
  image.addEventListener("error", () => {
    status.textContent = "عکس باز نشد. دوباره تلاش کنید.";
    retry.hidden = false;
  });
  retry.addEventListener("click", () => show(mode));
  close.addEventListener("click", () => viewer.close());
  for (const button of modes) button.addEventListener("click", () => {
    if (button.dataset.viewerMode !== mode) show(button.dataset.viewerMode);
  });
  zoom.addEventListener("click", () => {
    zoomed = !zoomed;
    layoutImage();
  });
  window.addEventListener("resize", () => {
    if (viewer.open && zoomed) layoutImage();
  });
  viewer.addEventListener("close", () => {
    if (opener?.isConnected) opener.focus({ preventScroll: true });
  });

  document.addEventListener("click", event => {
    const link = event.target.closest("[data-photo-preview]");
    if (!link || event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    opener = link;
    title.textContent = link.dataset.photoTitle;
    code.textContent = link.dataset.photoCode;
    viewer.showModal();
    show(link.dataset.photoMode || "raw");
  });
})();
