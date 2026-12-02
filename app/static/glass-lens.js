/* Liquid-glass edge lens (Chromium only).
   Generates an SVG displacement map for the rim of the preview glass and
   the composer, then appends `url(#filter)` to their backdrop-filter.
   Everything degrades to the CSS glass when unsupported. */
(() => {
  "use strict";

  const supportsLens = (() => {
    try {
      return CSS.supports("backdrop-filter", "url(#glassLensProbe)") ||
        CSS.supports("-webkit-backdrop-filter", "url(#glassLensProbe)");
    } catch (_err) {
      return false;
    }
  })();
  if (!supportsLens) return;
  if (matchMedia("(prefers-reduced-transparency: reduce)").matches) return;
  if (matchMedia("(forced-colors: active)").matches) return;

  const q = (s) => document.querySelector(s);
  const targets = [
    { el: q(".composer"), id: "glassLensComposer", rim: 18 },
    { el: q(".appbar"), id: "glassLensAppbar", rim: 12 },
    { el: q(".rail"), id: "glassLensRail", rim: 18 },
    { el: q(".drawer"), id: "glassLensDrawer", rim: 22 },
    ...Array.from(document.querySelectorAll(".diff-dialog")).map((el, i) => ({
      el, id: `glassLensDialog${i}`, rim: 22,
    })),
  ].filter((t) => t.el);
  if (!targets.length) return;

  const NS = "http://www.w3.org/2000/svg";
  const XLINK = "http://www.w3.org/1999/xlink";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("width", "0");
  svg.setAttribute("height", "0");
  svg.setAttribute("aria-hidden", "true");
  svg.style.cssText = "position:absolute;width:0;height:0;overflow:hidden;pointer-events:none";
  const defs = document.createElementNS(NS, "defs");
  svg.appendChild(defs);
  document.body.appendChild(svg);

  const DISPERSION = 0.18;

  function sdRoundRect(x, y, w, h, r) {
    const qx = Math.abs(x - w / 2) - (w / 2 - r);
    const qy = Math.abs(y - h / 2) - (h / 2 - r);
    const ax = Math.max(qx, 0);
    const ay = Math.max(qy, 0);
    return Math.hypot(ax, ay) + Math.min(Math.max(qx, qy), 0) - r;
  }

  function makeMap(w, h, radius, rim) {
    const maxOffset = rim * 1.3;
    const scale = Math.min(1, 640 / Math.max(w, h));
    const mw = Math.max(2, Math.round(w * scale));
    const mh = Math.max(2, Math.round(h * scale));
    const canvas = document.createElement("canvas");
    canvas.width = mw;
    canvas.height = mh;
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    const image = ctx.createImageData(mw, mh);
    const data = image.data;
    const eps = 0.75;
    for (let j = 0; j < mh; j++) {
      const y = (j + 0.5) / scale;
      for (let i = 0; i < mw; i++) {
        const x = (i + 0.5) / scale;
        const d = -sdRoundRect(x, y, w, h, radius);
        let ox = 0;
        let oy = 0;
        if (d >= 0 && d < rim) {
          const gx = sdRoundRect(x + eps, y, w, h, radius) -
            sdRoundRect(x - eps, y, w, h, radius);
          const gy = sdRoundRect(x, y + eps, w, h, radius) -
            sdRoundRect(x, y - eps, w, h, radius);
          const len = Math.hypot(gx, gy) || 1;
          const amount = maxOffset * Math.pow(1 - d / rim, 2.6);
          // The SDF gradient points outward; the rim bends inward.
          ox = -(gx / len) * amount;
          oy = -(gy / len) * amount;
        }
        const o = (j * mw + i) * 4;
        data[o] = Math.round(128 + (ox / maxOffset) * 127);
        data[o + 1] = Math.round(128 + (oy / maxOffset) * 127);
        data[o + 2] = 128;
        data[o + 3] = 255;
      }
    }
    ctx.putImageData(image, 0, 0);
    return canvas.toDataURL("image/png");
  }

  function add(filter, tag, attrs, result) {
    const el = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    if (result) el.setAttribute("result", result);
    filter.appendChild(el);
    return el;
  }

  function buildFilter(id, w, h, dataUrl, maxOffset) {
    let filter = document.getElementById(id);
    if (!filter) {
      filter = document.createElementNS(NS, "filter");
      filter.id = id;
      filter.setAttribute("x", "0");
      filter.setAttribute("y", "0");
      filter.setAttribute("width", "100%");
      filter.setAttribute("height", "100%");
      filter.setAttribute("filterUnits", "objectBoundingBox");
      filter.setAttribute("primitiveUnits", "userSpaceOnUse");
      filter.setAttribute("color-interpolation-filters", "sRGB");
      defs.appendChild(filter);
    }
    filter.innerHTML = "";
    const scale = 2 * maxOffset;
    const image = add(filter, "feImage", {
      href: dataUrl,
      x: "0",
      y: "0",
      width: String(w),
      height: String(h),
      preserveAspectRatio: "none",
    }, "map");
    image.setAttributeNS(XLINK, "href", dataUrl);
    add(filter, "feDisplacementMap", {
      in: "SourceGraphic",
      in2: "map",
      scale: String(scale),
      xChannelSelector: "R",
      yChannelSelector: "G",
    }, "base");
    add(filter, "feDisplacementMap", {
      in: "SourceGraphic",
      in2: "map",
      scale: String(scale * (1 + DISPERSION)),
      xChannelSelector: "R",
      yChannelSelector: "G",
    }, "redDisp");
    add(filter, "feDisplacementMap", {
      in: "SourceGraphic",
      in2: "map",
      scale: String(scale * (1 - DISPERSION)),
      xChannelSelector: "R",
      yChannelSelector: "G",
    }, "blueDisp");
    add(filter, "feColorMatrix", {
      in: "redDisp",
      type: "matrix",
      values: "1 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 1 0",
    }, "red");
    add(filter, "feColorMatrix", {
      in: "base",
      type: "matrix",
      values: "0 0 0 0 0  0 1 0 0 0  0 0 0 0 0  0 0 0 1 0",
    }, "green");
    add(filter, "feColorMatrix", {
      in: "blueDisp",
      type: "matrix",
      values: "0 0 0 0 0  0 0 0 0 0  0 0 1 0 0  0 0 0 1 0",
    }, "blue");
    add(filter, "feBlend", { in: "red", in2: "green", mode: "screen" }, "rg");
    add(filter, "feBlend", { in: "rg", in2: "blue", mode: "screen" });
  }

  function baseFilter(el) {
    if (!el.dataset.glassBase) {
      const computed = getComputedStyle(el).backdropFilter;
      el.dataset.glassBase = computed && computed !== "none" ? computed : "";
    }
    return el.dataset.glassBase;
  }

  function applyLens(target) {
    const el = target.el;
    const w = el.offsetWidth;
    const h = el.offsetHeight;
    if (w < 32 || h < 32) return;
    const radius = parseFloat(getComputedStyle(el).borderTopLeftRadius) || 0;
    const rim = target.paddingDriven
      ? (parseFloat(getComputedStyle(el).paddingLeft) || target.rim || 18)
      : (target.rim || 18);
    const maxOffset = rim * 1.3;
    const base = baseFilter(el);
    if (!base) return;
    const dataUrl = makeMap(w, h, radius, rim);
    buildFilter(target.id, w, h, dataUrl, maxOffset);
    const img = new Image();
    img.onload = () => {
      el.style.webkitBackdropFilter = `${base} url(#${target.id})`;
      el.style.backdropFilter = `${base} url(#${target.id})`;
    };
    img.onerror = () => {};
    img.src = dataUrl;
  }

  const timers = new WeakMap();
  function schedule(target, delay = 140) {
    clearTimeout(timers.get(target.el));
    timers.set(target.el, setTimeout(() => applyLens(target), delay));
  }

  targets.forEach((target) => {
    new ResizeObserver(() => schedule(target)).observe(target.el);
    schedule(target, 0);
  });

  new MutationObserver(() => {
    targets.forEach((target) => {
      target.el.style.removeProperty("backdrop-filter");
      target.el.style.removeProperty("-webkit-backdrop-filter");
      delete target.el.dataset.glassBase;
      schedule(target, 0);
    });
  }).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
})();
