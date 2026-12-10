(() => {
  const brand = document.querySelector(".brand-switch");
  const picker = brand?.querySelector("details");
  if (picker) {
    const toggle = picker.querySelector("summary");
    let leaveTimer;
    let hoverOnly = false;
    brand.addEventListener("pointerenter", event => {
      clearTimeout(leaveTimer);
      if (event.pointerType === "mouse" && !picker.open) {
        hoverOnly = true;
        picker.open = true;
      }
    });
    toggle.addEventListener("click", event => {
      if (hoverOnly && picker.open) event.preventDefault();
      hoverOnly = false;
    });
    brand.addEventListener("pointerleave", event => {
      if (event.pointerType === "mouse" && hoverOnly) leaveTimer = setTimeout(() => {
        if (!brand.contains(document.activeElement) || !document.activeElement.matches(":focus-visible")) picker.open = false;
      }, 180);
    });
    brand.addEventListener("keydown", event => {
      if (event.key === "ArrowDown" && !event.target.closest(".app-list")) {
        event.preventDefault();
        picker.open = true;
        picker.querySelector(".app-list a").focus();
      }
      if (event.key === "Escape" && picker.open) {
        picker.open = false;
        toggle.focus();
      }
    });
    brand.addEventListener("focusout", event => {
      if (event.relatedTarget && !brand.contains(event.relatedTarget)) picker.open = false;
    });
    document.addEventListener("pointerdown", event => {
      if (!brand.contains(event.target)) picker.open = false;
    });
  }

  const surfaces = document.querySelectorAll(".liquid");
  if (!surfaces.length || !window.ResizeObserver) return;
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.classList.add("glass-defs");
  svg.setAttribute("aria-hidden", "true");
  const defs = document.createElementNS(ns, "defs");
  svg.append(defs);
  document.body.append(svg);
  const finePointer = matchMedia("(hover: hover) and (pointer: fine) and (prefers-reduced-motion: no-preference)");

  // Encode the surface normal of a rounded bevel in the red/green channels.
  // The neutral middle of the image leaves the central backdrop undistorted.
  function bevelMap(width, height, radius) {
    const map = document.createElement("canvas");
    const scale = Math.min(1, 360 / Math.max(width, height));
    map.width = Math.max(2, Math.round(width * scale));
    map.height = Math.max(2, Math.round(height * scale));
    const ctx = map.getContext("2d");
    const cols = map.width, rows = map.height;
    const image = ctx.createImageData(cols, rows);
    const pixels = image.data;
    const rim = Math.min(15, Math.min(width, height) / 4);
    for (let y = 0; y < rows; y++) {
      const dy = (y + .5) * height / rows - height / 2;
      const qy = Math.abs(dy) - height / 2 + radius;
      const ay = Math.max(qy, 0);
      for (let x = 0; x < cols; x++) {
        const dx = (x + .5) * width / cols - width / 2;
        const qx = Math.abs(dx) - width / 2 + radius;
        const ax = Math.max(qx, 0);
        const length = Math.sqrt(ax * ax + ay * ay);
        const depth = radius - length - Math.min(Math.max(qx, qy), 0);
        const bend = Math.max(0, 1 - Math.abs(depth) / rim) ** 2;
        const nx = length ? ax / length : Number(qx >= qy);
        const ny = length ? ay / length : Number(qy > qx);
        const offset = (y * cols + x) * 4;
        pixels[offset] = 128 - 125 * Math.sign(dx) * nx * bend;
        pixels[offset + 1] = 128 - 125 * Math.sign(dy) * ny * bend;
        pixels[offset + 3] = 255;
      }
    }
    ctx.putImageData(image, 0, 0);
    return map.toDataURL();
  }

  const materials = new WeakMap();
  const pending = new Set();
  const onMap = Boolean(document.getElementById("star-stage"));
  let scheduled = false;
  function updateTextures() {
    scheduled = false;
    for (const target of pending) {
      if (!target.isConnected) continue;
      const width = target.offsetWidth, height = target.offsetHeight;
      if (!width || !height) continue;
      const {texture, id} = materials.get(target);
      const value = getComputedStyle(target).borderTopLeftRadius;
      const half = Math.min(width, height) / 2;
      const radius = value.endsWith("%") ? half : Math.min(half, parseFloat(value) || 0);
      texture.setAttribute("href", bevelMap(width, height, radius));
      target.style.setProperty("--lens", "url(#" + id + ")");
      target.classList.add("lens-ready");
    }
    pending.clear();
  }
  const resize = new ResizeObserver(entries => {
    for (const {target} of entries) pending.add(target);
    if (!onMap) return updateTextures();
    if (scheduled) return;
    scheduled = true;
    // Let the hit targets paint with the CSS glass fallback first.
    requestAnimationFrame(() => setTimeout(updateTextures, 0));
  });
  let nextId = 0;
  function attachLens(surface) {
    const id = "glass-lens-" + nextId++;
    const filter = document.createElementNS(ns, "filter");
    filter.id = id;
    for (const [key, value] of Object.entries({x:"0%", y:"0%", width:"100%", height:"100%", "color-interpolation-filters":"sRGB"})) filter.setAttribute(key, value);
    const texture = document.createElementNS(ns, "feImage");
    texture.setAttribute("preserveAspectRatio", "none");
    texture.setAttribute("result", "bevel");
    const bend = document.createElementNS(ns, "feDisplacementMap");
    for (const [key, value] of Object.entries({in:"SourceGraphic", in2:"bevel", scale:"22", xChannelSelector:"R", yChannelSelector:"G"})) bend.setAttribute(key, value);
    filter.append(texture, bend);
    defs.append(filter);
    materials.set(surface, {texture, id, filter});
    resize.observe(surface);
    surface.addEventListener("pointermove", event => {
      if (!finePointer.matches) return;
      const rect = surface.getBoundingClientRect();
      surface.style.setProperty("--gleam-x", (event.clientX - rect.left) + "px");
      surface.style.setProperty("--gleam-y", (event.clientY - rect.top) + "px");
    });
    surface.addEventListener("pointerleave", () => {
      surface.style.removeProperty("--gleam-x");
      surface.style.removeProperty("--gleam-y");
    });
  }
  surfaces.forEach(attachLens);
  const results = document.getElementById("project-results");
  if (results) {
    new MutationObserver(changes => {
      for (const {addedNodes, removedNodes} of changes) {
        for (const node of removedNodes) {
          node.querySelectorAll?.(".liquid").forEach(surface => {
            resize.unobserve(surface);
            materials.get(surface)?.filter.remove();
          });
        }
        for (const node of addedNodes) node.querySelectorAll?.(".liquid").forEach(attachLens);
      }
    }).observe(results, {childList: true});
  }
})();
