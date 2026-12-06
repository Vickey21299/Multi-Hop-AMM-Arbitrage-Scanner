// Visualisations for the scanner (dependency-free SVG): trade flow, token graph, donut, bars,
// break-even dot plot, route strips and the computed scan analysis.
// Every number shown comes from the backend scan (Python); nothing here re-prices trades.
const NS = "http://www.w3.org/2000/svg";
const el = (tag, attrs = {}, parent) => {
  const n = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  if (parent) parent.appendChild(n);
  return n;
};
const cssVar = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const esc = (t) => String(t ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const reduceMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

export const num = (v, d = 4) => {
  if (v == null || Number.isNaN(v)) return "—";
  const a = Math.abs(v);
  if (a !== 0 && (a < 1e-4 || a >= 1e7)) return v.toExponential(2);
  return v.toLocaleString(undefined, { maximumFractionDigits: d });
};

// ---------------------------------------------------------------- tooltip
function showTip(ev, html) {
  const t = document.getElementById("tooltip");
  t.innerHTML = html;
  t.style.left = Math.min(ev.clientX + 14, window.innerWidth - 280) + "px";
  t.style.top = ev.clientY + 14 + "px";
  t.classList.remove("hidden");
}
const hideTip = () => document.getElementById("tooltip").classList.add("hidden");
function hover(node, html) {
  node.addEventListener("mousemove", (ev) => showTip(ev, typeof html === "function" ? html() : html));
  node.addEventListener("mouseleave", hideTip);
}

// ---------------------------------------------------------------- DEX identity (fixed order, never cycled)
export const DEX_ORDER = ["UniswapV2", "SushiSwap", "PancakeV2", "ShibaSwap"];
const DEX_SHORT = { UniswapV2: "Uni V2", SushiSwap: "Sushi", PancakeV2: "Cake V2", ShibaSwap: "Shiba" };
export const dexColor = (d) => {
  const i = DEX_ORDER.indexOf(d);
  return i >= 0 ? cssVar(`--series-${i + 1}`) : cssVar("--text-secondary");
};
export const dexShort = (d) => DEX_SHORT[d] || String(d).slice(0, 8);
export const shortAddr = (a) => (a && a.length > 14 ? `${a.slice(0, 6)}…${a.slice(-4)}` : a || "");
const sym = (s, n = 7) => (s.length > n ? s.slice(0, n - 1) + "…" : s);

/** Path with arrows coloured by the DEX of each hop (table cells, chat). */
export function pathHtml(o) {
  return o.path.map((t, i) => {
    if (i === 0) return `<span title="${esc(t)}">${esc(sym(t, 10))}</span>`;
    const d = o.dexes[i - 1];
    return `<span class="hop-arrow" style="--c:${dexColor(d)}" title="${esc(d)}">→</span><span title="${esc(t)}">${esc(sym(t, 10))}</span>`;
  }).join("");
}
export const dexChips = (o) => o.dexes.map((d) => `<span class="dex-chip" style="--c:${dexColor(d)}">${esc(dexShort(d))}</span>`).join("");

/** Compact route strip: TOKEN [pool chip] TOKEN ... (chat suggestions). */
export function miniRoute(o) {
  const parts = [`<span class="tok">${esc(sym(o.path[0], 9))}</span>`];
  o.hop_details.forEach((h) => {
    parts.push(`<span class="pool-pill" style="--c:${dexColor(h.dex)}" title="${esc(h.dex)} pool ${esc(h.pool_address)}"><i></i><i></i>${esc(dexShort(h.dex))}</span>`);
    parts.push(`<span class="tok">${esc(sym(h.token_out, 9))}</span>`);
  });
  const cls = o.net_profit_eth > 0 ? "pos" : "neg";
  return `<div class="mini-route" data-id="${o.id}" title="Open details">${parts.join("")}
    <span class="mini-net ${cls}">net ${num(o.net_profit_eth, 6)} ETH</span></div>`;
}

// ---------------------------------------------------------------- trade flow ("follow this route -> this outcome")
let flowSeq = 0;
export function tradeFlow(container, o) {
  container.innerHTML = "";
  const uid = `${o.id}-${++flowSeq}`;
  const hops = o.hop_details;
  const n = hops.length + 1;
  const W = Math.max(container.clientWidth || 600, 360), H = 168;
  const cy = 74, r = 24, gap = Math.min((W - 88) / (n - 1), 230), mx = (W - gap * (n - 1)) / 2;
  const xs = Array.from({ length: n }, (_, i) => mx + i * gap);
  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, class: "flow", role: "img", "aria-label": "Trade flow " + o.path.join(" to ") });
  const defs = el("defs", {}, svg);
  const mk = el("marker", { id: "arw-" + uid, viewBox: "0 0 10 10", refX: 8, refY: 5, markerWidth: 7, markerHeight: 7, orient: "auto-start-reverse" }, defs);
  el("path", { d: "M0,0 L10,5 L0,10 z", fill: cssVar("--text-secondary") }, mk);
  const glow = el("filter", { id: "glow-" + uid, x: "-50%", y: "-50%", width: "200%", height: "200%" }, defs);
  el("feGaussianBlur", { stdDeviation: 3, result: "b" }, glow);
  const fm = el("feMerge", {}, glow); el("feMergeNode", { in: "b" }, fm); el("feMergeNode", { in: "SourceGraphic" }, fm);

  hops.forEach((h, i) => {
    const c = dexColor(h.dex), mid = (xs[i] + xs[i + 1]) / 2;
    const g = el("g", { class: "flow-link", style: `animation-delay:${0.15 + i * 0.25}s` }, svg);
    el("line", { x1: xs[i] + r + 3, y1: cy, x2: xs[i + 1] - r - 5, y2: cy, stroke: c, "stroke-width": 2.5,
                 "marker-end": `url(#arw-${uid})`, class: "draw", pathLength: 100, style: `animation-delay:${0.15 + i * 0.25}s` }, g);
    const cw = Math.max(54, Math.min(gap - 10, 88));
    const chip = el("g", { transform: `translate(${mid - cw / 2}, ${cy - 52})` }, g);
    el("rect", { width: cw, height: 22, rx: 11, fill: cssVar("--surface-2"), stroke: c, "stroke-width": 1.5 }, chip);
    el("circle", { cx: 11, cy: 11, r: 4.5, fill: c }, chip);           // pool glyph: two overlapping tokens
    el("circle", { cx: 17, cy: 11, r: 4.5, fill: c, "fill-opacity": 0.45 }, chip);
    el("text", { x: 26, y: 15, class: "chip-t" }, chip).textContent = dexShort(h.dex);
    el("text", { x: mid, y: cy + 17, "text-anchor": "middle", class: "sub" }, g).textContent = `impact ${(h.price_impact * 100).toFixed(3)}%`;
    el("text", { x: mid, y: cy + 30, "text-anchor": "middle", class: "sub mono" }, g).textContent = shortAddr(h.pool_address);
    const hit = el("rect", { x: xs[i] + r, y: cy - 56, width: Math.max(4, gap - 2 * r), height: 92, fill: "transparent" }, g);
    hover(hit, `<b>Hop ${i + 1}</b> · ${esc(h.dex)}<br>${esc(h.token_in)} → ${esc(h.token_out)}<br>
      in ${num(h.amount_in, 8)} → out ${num(h.amount_out, 8)}<br>price impact ${(h.price_impact * 100).toFixed(4)}%<br>
      <span class="muted">${esc(h.pool_address)}</span>`);
  });

  const net = o.net_profit_eth > 0;
  for (let i = 0; i < n; i++) {
    const tok = i === 0 ? o.path[0] : hops[i - 1].token_out;
    const amt = i === 0 ? hops[0].amount_in : hops[i - 1].amount_out;
    const last = i === n - 1;
    const g = el("g", { class: "flow-node", style: `animation-delay:${i * 0.25}s` }, svg);
    el("circle", { cx: xs[i], cy, r, fill: cssVar("--surface-2"),
                   stroke: last ? cssVar(net ? "--good" : "--critical") : i === 0 ? cssVar("--accent") : cssVar("--border"), "stroke-width": last || i === 0 ? 2.5 : 1.5 }, g);
    el("text", { x: xs[i], y: cy + 4, "text-anchor": "middle", class: "node-t" }, g).textContent = sym(tok, 6);
    el("text", { x: xs[i], y: cy + r + 30, "text-anchor": "middle", class: "amt" }, g).textContent = num(amt, 6);
    el("text", { x: xs[i], y: cy + r + 43, "text-anchor": "middle", class: "sub" }, g).textContent = i === 0 ? "you put in" : last ? "you get back" : sym(tok, 9);
    hover(g, `<b>${esc(tok)}</b><br>${num(amt, 10)}`);
  }
  // a particle travels along the route
  if (!reduceMotion()) {
    const route = el("path", { d: `M${xs[0]},${cy} L${xs[n - 1]},${cy}`, fill: "none", stroke: "none" }, svg);
    route.id = "route-" + uid;
    const p = el("circle", { r: 5, fill: cssVar("--accent"), filter: `url(#glow-${uid})` }, svg);
    const am = el("animateMotion", { dur: `${1.1 * (n - 1)}s`, repeatCount: "indefinite" }, p);
    el("mpath", { href: "#route-" + uid }, am);
  }
  container.appendChild(svg);

  const o2 = document.createElement("div");
  o2.className = "outcome";
  o2.innerHTML = `
    <div><span class="k">You put in</span><b>${num(o.amount_in, 8)} ${esc(o.start_token)}</b></div>
    <div class="arrow">→</div>
    <div><span class="k">You get back</span><b>${num(o.amount_out, 8)} ${esc(o.start_token)}</b></div>
    <div><span class="k">Gross profit</span><b>${num(o.profit_eth, 8)} ETH</b></div>
    <div><span class="k">Gas</span><b>${num(o.gas_eth, 6)} ETH</b></div>
    <div class="net ${net ? "good" : "crit"}"><span class="k">Net after gas</span><b><span class="ic">${net ? "▲" : "▼"}</span> ${num(o.net_profit_eth, 8)} ETH</b>
      <span class="verdict">${net ? "Profitable at current gas" : "Not profitable at current gas"}</span></div>`;
  container.appendChild(o2);
}

// ---------------------------------------------------------------- token graph of the top cycles
export function networkGraph(container, opps, { bases = [], maxCycles = 15 } = {}) {
  container.innerHTML = "";
  const top = opps.slice(0, maxCycles);
  if (!top.length) { container.innerHTML = "<p class='muted'>No cycles to draw.</p>"; return { highlight() {} }; }
  const nodes = new Map(), edges = new Map();
  for (const o of top) {
    const seen = new Set();
    for (const h of o.hop_details) {
      for (const t of [h.token_in, h.token_out]) {
        if (!nodes.has(t)) nodes.set(t, { t, count: 0, base: bases.includes(t) });
        if (!seen.has(t)) { nodes.get(t).count++; seen.add(t); }
      }
      if (!edges.has(h.pool)) edges.set(h.pool, { pool: h.pool, a: h.token_in, b: h.token_out, dex: h.dex, addr: h.pool_address, count: 0 });
      edges.get(h.pool).count++;
    }
  }
  const W = Math.max(container.clientWidth || 700, 360), H = 380, cx = W / 2, cy = H / 2;
  const R = Math.min(W, H);
  const inner = [...nodes.values()].filter((n) => n.base).sort((a, b) => b.count - a.count);
  const outer = [...nodes.values()].filter((n) => !n.base);
  inner.forEach((nd, i) => {
    const a = (i / Math.max(inner.length, 1)) * 2 * Math.PI - Math.PI / 2;
    const rr = inner.length === 1 ? 0 : R * 0.16;
    Object.assign(nd, { x: cx + rr * Math.cos(a), y: cy + rr * Math.sin(a), ang: a });
  });
  // order the outer ring by the angle of connected base tokens -> fewer crossings
  const nb = (t) => [...edges.values()].flatMap((e) => (e.a === t ? [e.b] : e.b === t ? [e.a] : []));
  for (const nd of outer) {
    const angs = nb(nd.t).map((t) => nodes.get(t)).filter((m) => m.base && m.ang != null).map((m) => m.ang);
    nd.key = angs.length ? Math.atan2(angs.reduce((s, a) => s + Math.sin(a), 0), angs.reduce((s, a) => s + Math.cos(a), 0)) : 0;
  }
  outer.sort((a, b) => a.key - b.key).forEach((nd, i) => {
    const a = (i / Math.max(outer.length, 1)) * 2 * Math.PI - Math.PI / 2;
    Object.assign(nd, { x: cx + R * 0.42 * Math.cos(a) * (W > H ? 1.35 : 1), y: cy + R * 0.42 * Math.sin(a) });
  });

  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, class: "netgraph", role: "img", "aria-label": "Token graph of the top cycles" });
  const groups = new Map();
  for (const e of edges.values()) {
    const k = [e.a, e.b].sort().join("|");
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(e);
  }
  for (const list of groups.values()) list.forEach((e, k) => {
    const A = nodes.get(e.a), B = nodes.get(e.b);
    const [P, Q] = e.a < e.b ? [A, B] : [B, A];               // canonical direction for a stable offset
    const mx = (P.x + Q.x) / 2, my = (P.y + Q.y) / 2, dx = Q.x - P.x, dy = Q.y - P.y, L = Math.hypot(dx, dy) || 1;
    const off = (k - (list.length - 1) / 2) * 26;
    e.ctrl = { x: mx - (dy / L) * off, y: my + (dx / L) * off };
  });
  const gE = el("g", {}, svg), gH = el("g", {}, svg), gN = el("g", {}, svg);
  const edgeEls = new Map();
  for (const e of edges.values()) {
    const A = nodes.get(e.a), B = nodes.get(e.b);
    const path = el("path", { d: `M${A.x},${A.y} Q${e.ctrl.x},${e.ctrl.y} ${B.x},${B.y}`, fill: "none", stroke: dexColor(e.dex),
                              "stroke-width": 1.5 + Math.log2(e.count + 1), "stroke-opacity": 0.5, class: "net-edge" }, gE);
    hover(path, `<b>${esc(e.dex)}</b> pool · ${esc(e.a)} / ${esc(e.b)}<br><span class="muted">${esc(e.addr)}</span><br>used by ${e.count} of the top ${top.length} cycles`);
    edgeEls.set(e.pool, path);
  }
  const maxC = Math.max(...[...nodes.values()].map((n) => n.count));
  [...nodes.values()].forEach((nd, i) => {
    const g = el("g", { class: "net-node", style: `animation-delay:${i * 0.03}s` }, gN);
    const rr = 7 + 9 * Math.sqrt(nd.count / maxC);
    el("circle", { cx: nd.x, cy: nd.y, r: rr, fill: cssVar("--surface-2"), stroke: nd.base ? cssVar("--accent") : cssVar("--text-secondary"), "stroke-width": nd.base ? 2.5 : 1.2 }, g);
    el("text", { x: nd.x, y: nd.y + rr + 13, "text-anchor": "middle", class: nd.base ? "node-t" : "sub" }, g).textContent = sym(nd.t, 8);
    hover(g, `<b>${esc(nd.t)}</b>${nd.base ? " · base token" : ""}<br>in ${nd.count} of the top ${top.length} cycles`);
  });

  function highlight(o) {
    gH.innerHTML = "";
    edgeEls.forEach((p) => p.setAttribute("stroke-opacity", o ? 0.18 : 0.5));
    if (!o) return;
    let d = "";
    o.hop_details.forEach((h, i) => {
      const e = edges.get(h.pool);
      const A = nodes.get(h.token_in), B = nodes.get(h.token_out);
      if (!e || !A || !B) return;
      d += `${i ? "" : `M${A.x},${A.y} `}Q${e.ctrl.x},${e.ctrl.y} ${B.x},${B.y} `;
      el("path", { d: `M${A.x},${A.y} Q${e.ctrl.x},${e.ctrl.y} ${B.x},${B.y}`, fill: "none", stroke: dexColor(h.dex), "stroke-width": 4,
                   "stroke-linecap": "round", class: "net-flow" }, gH);
    });
    if (d && !reduceMotion()) {
      const route = el("path", { d, fill: "none", stroke: "none", id: "net-route" }, gH);
      const p = el("circle", { r: 5, fill: cssVar("--text-primary") }, gH);
      const am = el("animateMotion", { dur: `${1.2 * o.hops}s`, repeatCount: "indefinite" }, p);
      el("mpath", { href: "#net-route" }, am);
      route.id = "net-route";
    }
  }
  container.appendChild(svg);
  highlight(top[0]);
  return { highlight: (o) => highlight(o || top[0]) };
}

export function dexLegend(container, opps) {
  const used = new Set(opps.flatMap((o) => o.dexes));
  container.innerHTML = DEX_ORDER.filter((d) => used.has(d)).map((d) => `<span style="--c:${dexColor(d)}">${esc(d)}</span>`).join("")
    + `<span class="ring">base token</span>`;
}

// ---------------------------------------------------------------- donut (part-to-whole, <= 4 slices)
export function donut(container, slices, { center = "", sub = "" } = {}) {
  container.innerHTML = "";
  const total = slices.reduce((s, x) => s + x.value, 0);
  if (!total) { container.innerHTML = "<p class='muted'>No data.</p>"; return; }
  const wrap = document.createElement("div");
  wrap.className = "donut-wrap";
  const S = 170, r = 64, sw = 22, C = 2 * Math.PI * r;
  const svg = el("svg", { viewBox: `0 0 ${S} ${S}`, width: S, height: S, role: "img", "aria-label": sub });
  const g = el("g", { transform: `rotate(-90 ${S / 2} ${S / 2})` }, svg);
  let acc = 0;
  const arcs = slices.map((s) => {
    const len = (s.value / total) * C;
    const c = el("circle", { cx: S / 2, cy: S / 2, r, fill: "none", stroke: s.color, "stroke-width": sw,
                             "stroke-dasharray": `0 ${C}`, "stroke-dashoffset": -acc, class: "donut-arc" }, g);
    hover(c, `<span style="color:${s.color}">■</span> <b>${esc(s.label)}</b><br>${s.value.toLocaleString()} (${((100 * s.value) / total).toFixed(1)}%)`);
    acc += len;
    return [c, Math.max(len - 2, 0.5)];                         // 2px surface gap between slices
  });
  el("text", { x: S / 2, y: S / 2 + 2, "text-anchor": "middle", class: "donut-c" }, svg).textContent = center;
  el("text", { x: S / 2, y: S / 2 + 20, "text-anchor": "middle", class: "sub" }, svg).textContent = sub;
  wrap.appendChild(svg);
  const lg = document.createElement("div");
  lg.className = "donut-legend";
  lg.innerHTML = slices.map((s) => `<div><span class="sw" style="background:${s.color}"></span>${esc(s.label)}
      <b>${((100 * s.value) / total).toFixed(0)}%</b><span class="muted">${s.value.toLocaleString()}</span></div>`).join("");
  wrap.appendChild(lg);
  container.appendChild(wrap);
  requestAnimationFrame(() => requestAnimationFrame(() => arcs.forEach(([c, len]) => c.setAttribute("stroke-dasharray", `${len} ${C - len}`))));
}

// ---------------------------------------------------------------- vertical bars (few categories)
export function bars(container, rows, { color, xLabel = "", fmtV = (v) => v.toLocaleString() } = {}) {
  container.innerHTML = "";
  if (!rows.length) { container.innerHTML = "<p class='muted'>No data.</p>"; return; }
  const W = Math.max(container.clientWidth || 300, 240), H = 190, m = { l: 12, r: 12, t: 22, b: 34 };
  const max = Math.max(...rows.map((r) => r.value)) || 1;
  const bw = Math.min(56, ((W - m.l - m.r) / rows.length) * 0.6), step = (W - m.l - m.r) / rows.length;
  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": xLabel });
  el("line", { x1: m.l, x2: W - m.r, y1: H - m.b, y2: H - m.b, stroke: cssVar("--grid") }, svg);
  rows.forEach((r, i) => {
    const h = ((H - m.t - m.b) * r.value) / max, x = m.l + step * i + (step - bw) / 2, y = H - m.b - h, rad = Math.min(4, h);
    const p = el("path", { d: `M${x},${y + h} V${y + rad} Q${x},${y} ${x + rad},${y} H${x + bw - rad} Q${x + bw},${y} ${x + bw},${y + rad} V${y + h} Z`,
                           fill: color, class: "bar", style: `animation-delay:${i * 0.08}s` }, svg);
    hover(p, `<b>${esc(r.label)}</b><br>${fmtV(r.value)}`);
    el("text", { x: x + bw / 2, y: y - 6, "text-anchor": "middle", class: "val" }, svg).textContent = fmtV(r.value);
    el("text", { x: x + bw / 2, y: H - m.b + 16, "text-anchor": "middle" }, svg).textContent = r.label;
  });
  el("text", { x: W / 2, y: H - 4, "text-anchor": "middle", class: "sub" }, svg).textContent = xLabel;
  container.appendChild(svg);
}

// ---------------------------------------------------------------- break-even gas (dot plot, log x)
export function breakEvenPlot(container, opps, gwei, { onPick } = {}) {
  container.innerHTML = "";
  const rows = opps.filter((o) => o.gas_eth > 0 && o.profit_eth > 0).slice(0, 10)
    .map((o) => ({ o, be: (o.profit_eth * gwei) / o.gas_eth }));
  if (!rows.length || !gwei) { container.innerHTML = "<p class='muted'>Needs a gas price and at least one cycle.</p>"; return; }
  const lg = document.createElement("div");
  lg.className = "legend";
  lg.innerHTML = `<span style="--c:${cssVar("--good")}">▲ profitable at current gas</span><span style="--c:${cssVar("--critical")}">▼ needs cheaper gas</span>`;
  container.appendChild(lg);
  const W = Math.max(container.clientWidth || 320, 260), rowH = 19, m = { l: 122, r: 14, t: 18, b: 30 };
  const H = m.t + m.b + rows.length * rowH;
  const vals = rows.map((r) => r.be).concat(gwei);
  const lo = 10 ** Math.floor(Math.log10(Math.min(...vals))), hi = 10 ** Math.ceil(Math.log10(Math.max(...vals)));
  const sx = (v) => m.l + ((Math.log10(v) - Math.log10(lo)) / (Math.log10(hi) - Math.log10(lo) || 1)) * (W - m.l - m.r);
  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Break-even gas price per cycle" });
  for (let e = Math.log10(lo); e <= Math.log10(hi); e++) {
    el("line", { x1: sx(10 ** e), x2: sx(10 ** e), y1: m.t - 4, y2: H - m.b, stroke: cssVar("--grid") }, svg);
    el("text", { x: sx(10 ** e), y: H - m.b + 14, "text-anchor": "middle" }, svg).textContent = num(10 ** e, 6);
  }
  el("text", { x: (m.l + W - m.r) / 2, y: H - 3, "text-anchor": "middle", class: "sub" }, svg).textContent = "break-even gas price (gwei)";
  rows.forEach((r, i) => {
    const y = m.t + i * rowH + rowH / 2, ok = r.be >= gwei, c = cssVar(ok ? "--good" : "--critical");
    el("text", { x: m.l - 8, y: y + 4, "text-anchor": "end" }, svg).textContent = `#${i + 1} ${sym(r.o.path.slice(1, -1).join("·"), 15)}`;
    el("line", { x1: m.l, x2: sx(r.be), y1: y, y2: y, stroke: cssVar("--border"), "stroke-width": 1.5 }, svg);
    const dot = el("circle", { cx: sx(r.be), cy: y, r: 5, fill: c, stroke: cssVar("--surface-1"), "stroke-width": 2, class: "dot" }, svg);
    const hit = el("rect", { x: 0, y: y - rowH / 2, width: W, height: rowH, fill: "transparent", style: "cursor:pointer" }, svg);
    hover(hit, `<b>${esc(r.o.path.join(" → "))}</b><br>breaks even below <b>${num(r.be, 6)} gwei</b> (now ${num(gwei, 4)})<br>
      net now ${num(r.o.net_profit_eth, 8)} ETH · ${ok ? "▲ profitable" : "▼ needs cheaper gas"}`);
    if (onPick) hit.addEventListener("click", () => onPick(r.o));
    dot.style.animationDelay = `${i * 0.05}s`;
  });
  const xg = sx(gwei);
  el("line", { x1: xg, x2: xg, y1: m.t - 10, y2: H - m.b, stroke: cssVar("--text-primary"), "stroke-dasharray": "4 3" }, svg);
  el("text", { x: Math.min(xg + 4, W - 70), y: m.t - 6, style: `fill:${cssVar("--text-primary")}` }, svg).textContent = `now ${num(gwei, 4)} gwei`;
  container.appendChild(svg);
}

// ---------------------------------------------------------------- computed analysis (plain facts)
export function analysis(scan, gwei) {
  const opps = scan.opportunities || [];
  if (!opps.length) return ["No profitable cycles before gas. Try a lower fee multiplier or a synthetic graph."];
  const out = [];
  const best = opps.reduce((b, o) => (o.net_profit_eth > b.net_profit_eth ? o : b), opps[0]);
  const pos = opps.filter((o) => o.net_profit_eth > 0).length;
  out.push(`<b>${opps.length.toLocaleString()}</b> cycles make money before gas; <b class="${pos ? "pos" : "neg"}">${pos}</b> stay profitable after gas${gwei ? ` at ${num(gwei, 4)} gwei` : ""}.`);
  out.push(`Best net route: <span class="path">${pathHtml(best)}</span>. Gross ${num(best.profit_eth, 8)} ETH − gas ${num(best.gas_eth, 6)} = <b class="${best.net_profit_eth > 0 ? "pos" : "neg"}">${num(best.net_profit_eth, 8)} ETH</b>.`);
  if (gwei && best.net_profit_eth <= 0 && best.gas_eth > 0) out.push(`It breaks even only if gas falls below <b>${num((best.profit_eth * gwei) / best.gas_eth, 6)} gwei</b>.`);
  const dexCount = {}, tokCount = {}, poolUse = {};
  let impacts = [];
  for (const o of opps) {
    o.dexes.forEach((d) => (dexCount[d] = (dexCount[d] || 0) + 1));
    new Set(o.path.slice(1, -1)).forEach((t) => (tokCount[t] = (tokCount[t] || 0) + 1));
    o.hop_details.forEach((h) => { poolUse[h.pool_address] = poolUse[h.pool_address] || { n: 0, dex: h.dex, pair: `${h.token_in}/${h.token_out}` }; poolUse[h.pool_address].n++; });
  }
  for (const o of opps.slice(0, 10)) for (const h of o.hop_details) impacts.push({ v: h.price_impact, h });
  const hopsTotal = Object.values(dexCount).reduce((a, b) => a + b, 0);
  const [topDex, nDex] = Object.entries(dexCount).sort((a, b) => b[1] - a[1])[0];
  out.push(`<span class="dex-chip" style="--c:${dexColor(topDex)}">${esc(dexShort(topDex))}</span> carries <b>${((100 * nDex) / hopsTotal).toFixed(0)}%</b> of all hops, so its prices disagree most with the other DEXes.`);
  const tk = Object.entries(tokCount).sort((a, b) => b[1] - a[1])[0];
  if (tk) out.push(`Most frequent intermediate token: <b>${esc(sym(tk[0], 14))}</b> (in ${tk[1]} cycles).`);
  const [pAddr, pu] = Object.entries(poolUse).sort((a, b) => b[1].n - a[1].n)[0];
  out.push(`Busiest pool: ${esc(pu.dex)} ${esc(pu.pair)} <span class="addr">${shortAddr(pAddr)}</span>, used by ${pu.n} cycles; if it moves, all of them change.`);
  if (impacts.length) {
    const w = impacts.sort((a, b) => b.v - a.v)[0];
    out.push(`Worst slippage in the top 10: <b>${(w.v * 100).toFixed(3)}%</b> on ${esc(w.h.dex)} ${esc(w.h.token_in)}→${esc(w.h.token_out)}.`);
  }
  const hopsAvg = opps.reduce((s, o) => s + o.hops, 0) / opps.length;
  out.push(`Average route length ${hopsAvg.toFixed(1)} hops; each extra hop adds gas and one more pool that can move before inclusion.`);
  return out;
}
