// Tiny dependency-free SVG line chart with crosshair + tooltip.
// series: [{ name, color, points: [{x, y}] }]  (y = null -> gap)
const NS = "http://www.w3.org/2000/svg";
const el = (tag, attrs = {}, parent) => {
  const n = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  if (parent) parent.appendChild(n);
  return n;
};

function ticks(lo, hi, log) {
  if (log) {
    const out = [];
    for (let e = Math.floor(Math.log10(lo)); e <= Math.ceil(Math.log10(hi)); e++) out.push(10 ** e);
    return out;
  }
  const step = 10 ** Math.floor(Math.log10((hi - lo) / 4 || 1));
  const nice = [1, 2, 5, 10].map((m) => m * step).find((s) => (hi - lo) / s <= 6) || step * 10;
  const out = [];
  for (let v = Math.ceil(lo / nice) * nice; v <= hi + 1e-12; v += nice) out.push(+v.toPrecision(12));
  return out;
}

export function lineChart(container, opts) {
  const { series, logX = false, logY = false, xLabel = "", yLabel = "", fmtX = String, fmtY = String,
          height = 320, marker = null, directLabels = true } = opts;
  container.innerHTML = "";
  if (series.length > 1) {
    const lg = document.createElement("div");
    lg.className = "legend";
    for (const s of series) {
      const sp = document.createElement("span");
      sp.style.setProperty("--c", s.color);
      sp.textContent = s.name;
      lg.appendChild(sp);
    }
    container.appendChild(lg);
  }
  const W = Math.max(container.clientWidth || 800, 400), H = height;
  const m = { l: 64, r: directLabels && series.length > 1 ? 160 : 20, t: 10, b: 40 };
  const pts = series.flatMap((s) => s.points.filter((p) => p.y != null && (!logY || p.y > 0)));
  if (!pts.length) { container.insertAdjacentHTML("beforeend", "<p class='muted'>No data.</p>"); return; }
  let [x0, x1] = [Math.min(...pts.map((p) => p.x)), Math.max(...pts.map((p) => p.x))];
  let [y0, y1] = [Math.min(...pts.map((p) => p.y)), Math.max(...pts.map((p) => p.y))];
  if (!logY) { y0 = Math.min(0, y0); y1 = y1 + (y1 - y0) * 0.08 || 1; }
  else { y0 = 10 ** Math.floor(Math.log10(y0)); y1 = 10 ** Math.ceil(Math.log10(y1)); }
  if (x0 === x1) x1 = x0 + 1;
  const tx = (v) => logX ? Math.log10(v) : v, ty = (v) => logY ? Math.log10(v) : v;
  const sx = (v) => m.l + (tx(v) - tx(x0)) / (tx(x1) - tx(x0)) * (W - m.l - m.r);
  const sy = (v) => H - m.b - (ty(v) - ty(y0)) / (ty(y1) - ty(y0)) * (H - m.t - m.b);

  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": opts.title || yLabel });
  const grid = el("g", { class: "grid" }, svg);
  for (const v of ticks(y0, y1, logY)) {
    if (v < y0 || v > y1) continue;
    el("line", { x1: m.l, x2: W - m.r, y1: sy(v), y2: sy(v) }, grid);
    el("text", { x: m.l - 8, y: sy(v) + 4, "text-anchor": "end" }, svg).textContent = fmtY(v);
  }
  const xt = logX ? ticks(x0, x1, true).filter((v) => v >= x0 && v <= x1) : ticks(x0, x1, false);
  for (const v of (opts.xTicks || xt)) {
    el("text", { x: sx(v), y: H - m.b + 18, "text-anchor": "middle" }, svg).textContent = fmtX(v);
  }
  el("line", { x1: m.l, x2: W - m.r, y1: H - m.b, y2: H - m.b, stroke: "#444" }, svg);
  el("text", { x: (m.l + W - m.r) / 2, y: H - 4, "text-anchor": "middle" }, svg).textContent = xLabel;
  el("text", { x: 12, y: (m.t + H - m.b) / 2, transform: `rotate(-90 12 ${(m.t + H - m.b) / 2})`, "text-anchor": "middle" }, svg).textContent = yLabel;
  if (!logY && y0 < 0) el("line", { x1: m.l, x2: W - m.r, y1: sy(0), y2: sy(0), stroke: "#666", "stroke-dasharray": "3 3" }, svg);

  for (const s of series) {
    const ok = s.points.filter((p) => p.y != null && (!logY || p.y > 0));
    if (!ok.length) continue;
    el("path", { d: ok.map((p, i) => `${i ? "L" : "M"}${sx(p.x)},${sy(p.y)}`).join(""), fill: "none",
                 stroke: s.color, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }, svg);
    if (opts.dots) for (const p of ok) el("circle", { cx: sx(p.x), cy: sy(p.y), r: 4, fill: s.color, stroke: "var(--surface-1)", "stroke-width": 2 }, svg);
    if (directLabels && series.length > 1) {
      const last = ok[ok.length - 1];
      el("text", { x: sx(last.x) + 8, y: sy(last.y) + 4, style: "fill: var(--text-primary)" }, svg).textContent = s.name;
    }
  }
  if (marker) {
    el("line", { x1: sx(marker.x), x2: sx(marker.x), y1: m.t, y2: H - m.b, stroke: "#777", "stroke-dasharray": "4 4" }, svg);
    el("circle", { cx: sx(marker.x), cy: sy(marker.y), r: 5, fill: series[0].color, stroke: "var(--surface-1)", "stroke-width": 2 }, svg);
    el("text", { x: sx(marker.x) + 8, y: m.t + 12, style: "fill: var(--text-primary)" }, svg).textContent = marker.label;
  }

  // hover layer: crosshair snaps to nearest x
  const xs = [...new Set(pts.map((p) => p.x))].sort((a, b) => a - b);
  const cross = el("line", { y1: m.t, y2: H - m.b, stroke: "#888", visibility: "hidden" }, svg);
  const hit = el("rect", { x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b, fill: "transparent" }, svg);
  const tip = document.getElementById("tooltip");
  hit.addEventListener("mousemove", (ev) => {
    const r = svg.getBoundingClientRect();
    const px = (ev.clientX - r.left) * (W / r.width);
    const xv = xs.reduce((b, v) => Math.abs(sx(v) - px) < Math.abs(sx(b) - px) ? v : b, xs[0]);
    cross.setAttribute("x1", sx(xv)); cross.setAttribute("x2", sx(xv)); cross.setAttribute("visibility", "visible");
    const rows = series.map((s) => {
      const p = s.points.find((q) => q.x === xv);
      return `<div><span style="color:${s.color}">■</span> ${s.name}: <b>${p && p.y != null ? fmtY(p.y) : "—"}</b></div>`;
    }).join("");
    tip.innerHTML = `<div class="muted">${xLabel}: ${fmtX(xv)}</div>${rows}`;
    tip.style.left = ev.clientX + 14 + "px"; tip.style.top = ev.clientY + 14 + "px";
    tip.classList.remove("hidden");
  });
  hit.addEventListener("mouseleave", () => { cross.setAttribute("visibility", "hidden"); tip.classList.add("hidden"); });
  container.appendChild(svg);
}
