import { lineChart } from "./charts.js";
import { aiAnalyze, aiChat, aiStatus, friendlyError, USE_MOCK } from "./api/ai.js";
import { analysis, bars, breakEvenPlot, dexChips, dexColor, dexLegend, DEX_ORDER, donut, miniRoute, networkGraph, pathHtml, tradeFlow } from "./viz.js";
import { closePanels, endTour, openPanel, startTour, tourAdvance, withLoading } from "./ui.js";

// ---- configuration from frontend/.env (Vite exposes VITE_* vars) ----
const env = import.meta.env;
const API = (env.VITE_API_BASE_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
const REFRESH_MS = Number(env.VITE_REFRESH_MS || 12000);
const TITLE = env.VITE_APP_TITLE || "Arbitrage Scanner";

const $ = (s) => document.querySelector(s);
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();

document.title = TITLE;
$("#app-title").textContent = TITLE;
$("#source").value = env.VITE_DEFAULT_SOURCE || "cache";
$("#solver").value = env.VITE_DEFAULT_SOLVER || "pruned";
$("#max-hops").value = env.VITE_DEFAULT_MAX_HOPS || 4;
$("#n-pools").value = env.VITE_DEFAULT_POOLS || 1000;
$("#fee-mult").value = env.VITE_DEFAULT_FEE_MULTIPLIER ?? 1;

let lastScan = null;
let liveTimer = null;
let aiById = {};          // opportunity_id -> analysis (from /api/ai/analyze)
let chatHistory = [];     // [{role, content}] sent with every chat call
let cfg = {};             // non-secret backend settings (/api/config)
let scanGwei = null;      // gas price used by the latest scan
let graph = null;         // token graph handle (highlight a cycle)
const esc = (t) => String(t ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// ---- formatting ----
const fmt = (v, d = 4) => {
  if (v == null || Number.isNaN(v)) return "—";
  const a = Math.abs(v);
  if (a !== 0 && (a < 1e-4 || a >= 1e7)) return v.toExponential(2);
  return v.toLocaleString(undefined, { maximumFractionDigits: d });
};
const ms = (v) => (v == null ? "—" : v < 1 ? v.toFixed(3) + " ms" : v < 1000 ? v.toFixed(1) + " ms" : (v / 1000).toFixed(2) + " s");

function errText(detail, fallback) {
  if (Array.isArray(detail)) return detail.map((d) => `${(d.loc || []).slice(1).join(".")}: ${d.msg}`).join("; ");
  return typeof detail === "string" ? detail : fallback;
}
async function api(path, body) {
  const r = await fetch(API + path, body === undefined ? {} : {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(`${r.status}: ${errText(data.detail, r.statusText)}`);
  return data;
}

function msg(text, err = false) {
  const m = $("#msg");
  m.textContent = text;
  m.classList.toggle("err", err);
}

async function busy(btn, fn) {
  btn.disabled = true;
  try { await fn(); } catch (e) { msg(e.message, true); } finally { btn.disabled = false; }
}

// ---- tabs ----
document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === b));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("hidden", p.id !== "tab-" + b.dataset.tab));
  if (b.dataset.tab === "pools") loadPools();
  if (b.dataset.tab === "bench") loadBenchLatest();
}));

const togglePools = () => $("#pools-wrap").classList.toggle("hidden", $("#source").value !== "synthetic");
$("#source").addEventListener("change", togglePools);
togglePools();

// ---- health ----
async function health() {
  const s = $("#api-status");
  try {
    const h = await api("/api/health");
    s.className = "pill ok";
    s.textContent = `API · ${h.pools_loaded} pools loaded`;
  } catch {
    s.className = "pill bad";
    s.textContent = "API offline";
  }
}

// ---- discovery ----
$("#btn-discover").addEventListener("click", (e) => busy(e.target, () => withLoading(
  "Fetching pools…", { onchain: "Reading Ethereum mainnet through Multicall3 (a few seconds)", cache: "Loading the cached on-chain snapshot", synthetic: "Generating a synthetic pool graph" }[$("#source").value], async () => {
  tourAdvance("#btn-discover");
  const src = $("#source").value;
  msg(src === "onchain" ? "Reading Ethereum mainnet via Multicall3…" : "Loading pools…");
  const body = { source: src };
  if (src === "synthetic") body.n_pools = Number($("#n-pools").value);
  if ($("#min-tvl").value !== "") body.min_tvl_eth = Number($("#min-tvl").value);
  const d = await api("/api/discover", body);
  const extra = d.meta?.raw_pools ? ` (${d.meta.raw_pools} found, ${d.pools} after TVL filter, ${d.meta.rpc_requests} RPC requests)` : "";
  msg(`Loaded ${d.pools} pools / ${d.tokens} tokens from ${d.source}${d.block ? " @ block " + d.block : ""}${extra} in ${ms(d.elapsed_ms)}.`);
  health();
  await runScan();
})));

// ---- scan ----
async function runScan() {
  const body = { solver: $("#solver").value };
  if ($("#max-hops").value !== "") body.max_hops = Number($("#max-hops").value);
  if ($("#fee-mult").value !== "") body.fee_multiplier = Number($("#fee-mult").value);
  if ($("#gas").value !== "") body.gas_price_gwei = Number($("#gas").value);
  msg("Scanning…");
  const d = await withLoading("Scanning for arbitrage cycles…", "Graph → pruned search → closed-form sizing → exact validation", () => api("/api/scan", body));
  scanGwei = body.gas_price_gwei ?? cfg.gas_price_gwei ?? null;
  aiById = {};                       // a new scan invalidates earlier AI analyses
  $("#ai-summary").classList.add("hidden");
  render(d);
  msg(`Scan done with "${d.stats.solver}" solver.`);
}
$("#btn-scan").addEventListener("click", (e) => busy(e.target, () => { tourAdvance("#btn-scan"); return runScan(); }));

async function refresh() {
  const d = await api("/api/refresh", {});
  render(d);
  msg(`Incremental refresh: ${d.stats.changed_pools} pools changed → ${d.stats.cycles_reevaluated} / ${d.stats.cycles_total} cycles re-evaluated.`);
}
$("#btn-refresh").addEventListener("click", (e) => busy(e.target, () => withLoading("Refreshing reserves…", "Re-scoring only the cycles that touch changed pools", refresh)));
$("#live").addEventListener("change", (e) => {
  clearInterval(liveTimer);
  if (e.target.checked) liveTimer = setInterval(() => refresh().catch((er) => msg(er.message, true)), REFRESH_MS);
});
$("#only-net").addEventListener("change", () => lastScan && renderTable(lastScan.opportunities));

function render(d) {
  lastScan = d;
  const s = d.summary, st = d.stats;
  const cards = [
    ["Pools", s.pools], ["Tokens", s.tokens], ["Directed edges", s.edges],
    ["Cycles considered", st.cycles_considered ?? st.cycles_total],
    ["Profitable cycles", st.profitable_cycles ?? d.opportunities.length],
    ["Search time", ms(st.search_ms)], ["Total time", ms(st.total_ms)],
    ["Source", s.source + (s.block ? " #" + s.block : "")],
  ];
  if (st.pruned != null) cards.splice(4, 0, ["Branches pruned", st.pruned]);
  if (st.cycles_reevaluated != null) cards.splice(4, 0, ["Re-evaluated", st.cycles_reevaluated]);
  $("#stats").innerHTML = cards.map(([k, v], i) =>
    `<div class="stat" style="animation-delay:${i * 0.04}s"><div class="k">${k}</div><div class="v"${typeof v === "number" ? ` data-n="${v}"` : ""}>${typeof v === "number" ? v.toLocaleString() : v}</div></div>`).join("");
  countUp();
  renderTable(d.opportunities);
  renderInsights(d);
}

function countUp() {
  const els = [...document.querySelectorAll("#stats .v[data-n]")];
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const t0 = performance.now(), dur = 700;
  const tick = (t) => {
    const k = Math.min(1, (t - t0) / dur), e = 1 - (1 - k) ** 3;
    els.forEach((n) => (n.textContent = Math.round(Number(n.dataset.n) * e).toLocaleString()));
    if (k < 1) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}

// ---- visual insights ----
function renderInsights(d) {
  const opps = d.opportunities || [];
  const box = $("#insights");
  box.classList.toggle("hidden", !opps.length);
  if (!opps.length) return;
  const gwei = scanGwei ?? cfg.gas_price_gwei;
  const best = opps.reduce((b, o) => (o.net_profit_eth > b.net_profit_eth ? o : b), opps[0]);
  $("#flow-meta").innerHTML = `· ${best.hops} hops · ${dexChips(best)}`;
  tradeFlow($("#best-flow"), best);
  dexLegend($("#net-legend"), opps);
  graph = networkGraph($("#net-graph"), opps, { bases: d.summary.bases || [] });
  $("#analysis-list").innerHTML = analysis(d, gwei).map((t) => `<li>${t}</li>`).join("");
  const dexCount = {};
  opps.forEach((o) => o.dexes.forEach((x) => (dexCount[x] = (dexCount[x] || 0) + 1)));
  const order = [...DEX_ORDER, ...Object.keys(dexCount).filter((x) => !DEX_ORDER.includes(x))];
  const slices = order.filter((x) => dexCount[x]).map((x) => ({ label: x, value: dexCount[x], color: dexColor(x) }));
  donut($("#dex-donut"), slices, { center: Object.values(dexCount).reduce((a, b) => a + b, 0).toLocaleString(), sub: "hops" });
  const byHops = {};
  opps.forEach((o) => (byHops[o.hops] = (byHops[o.hops] || 0) + 1));
  bars($("#hop-bars"), Object.keys(byHops).sort((a, b) => a - b).map((h) => ({ label: `${h} hops`, value: byHops[h] })),
       { color: css("--series-1"), xLabel: "number of profitable-before-gas cycles" });
  breakEvenPlot($("#be-plot"), opps, gwei, { onPick: (o) => openDetail(o.id) });
}

const BADGE = {
  priority: { high: ["good", "▲", "High"], medium: ["warn", "◆", "Medium"], low: ["crit", "▼", "Low"] },
  risk: { low: ["good", "●", "Low"], medium: ["warn", "▲", "Medium"], high: ["crit", "■", "High"] },
};
function badge(kind, value) {
  const b = BADGE[kind][value];
  return b ? `<span class="badge ${b[0]}"><span class="ic">${b[1]}</span>${b[2]}</span>` : `<span class="dash">—</span>`;
}

function renderTable(opps) {
  let rows = $("#only-net").checked ? opps.filter((o) => o.net_profit_eth > 0) : opps;
  const pf = $("#ai-filter").value;
  if (pf !== "all") rows = rows.filter((o) => aiById[o.id]?.priority === pf);
  const tb = $("#opps tbody");
  tb.innerHTML = rows.length ? rows.map((o, i) => `
    <tr data-id="${o.id}">
      <td>${i + 1}</td>
      <td class="path">${pathHtml(o)}</td>
      <td>${dexChips(o)}</td>
      <td>${o.hops}</td>
      <td class="num">${fmt(o.amount_in, 6)} ${o.start_token}</td>
      <td class="num">${fmt(o.profit, 8)} ${o.start_token}</td>
      <td class="num">${fmt(o.profit_eth, 8)}</td>
      <td class="num">${fmt(o.gas_eth, 5)}</td>
      <td class="num ${o.net_profit_eth > 0 ? "pos" : "neg"}">${fmt(o.net_profit_eth, 6)}</td>
      <td class="num">${fmt(o.roi_pct, 4)}</td>
      <td>${badge("priority", aiById[o.id]?.priority)}</td>
      <td>${badge("risk", aiById[o.id]?.risk_level)}</td>
    </tr>`).join("") : `<tr><td colspan="12" class="muted">${pf !== "all" ? "No opportunities with this AI priority." : "No opportunities. Try fee multiplier 0–0.5 or a synthetic graph."}</td></tr>`;
  const byId = Object.fromEntries(opps.map((o) => [o.id, o]));
  tb.querySelectorAll("tr[data-id]").forEach((tr) => {
    tr.addEventListener("click", () => { tourAdvance("#opps tbody tr[data-id]"); openDetail(tr.dataset.id); });
    tr.addEventListener("mouseenter", () => graph?.highlight(byId[tr.dataset.id]));
  });
  $("#opps tbody").onmouseleave = () => graph?.highlight(null);
}

// ---- detail drawer ----
async function openDetail(id) {
  let o;
  try { o = await withLoading("Loading route…", "Exact simulation and profit curve", () => api("/api/opportunities/" + id)); }
  catch (e) { msg(e.message, true); return; }
  const hops = o.hop_details.map((h, i) => `
    <tr><td>${i + 1}</td><td>${h.token_in} → ${h.token_out}</td><td>${h.dex}</td>
    <td class="num">${fmt(h.amount_in, 8)}</td><td class="num">${fmt(h.amount_out, 8)}</td>
    <td class="num">${(h.price_impact * 100).toFixed(4)}%</td></tr>`).join("");
  $("#drawer-body").innerHTML = `
    <h2 class="path">${pathHtml(o)}</h2>
    <h3 class="sec">Trade flow <span class="muted">· follow these pools → this outcome</span></h3>
    <div id="detail-flow" class="chart"></div>
    <div class="kv">
      <div>Optimal input</div><div>${fmt(o.amount_in, 8)} ${o.start_token}</div>
      <div>Output</div><div>${fmt(o.amount_out, 8)} ${o.start_token}</div>
      <div>Gross profit</div><div>${fmt(o.profit, 8)} ${o.start_token} (${fmt(o.profit_eth, 8)} ETH)</div>
      <div>Gas estimate</div><div>${fmt(o.gas_eth, 6)} ETH</div>
      <div>Net after gas</div><div class="${o.net_profit_eth > 0 ? "pos" : "neg"}">${fmt(o.net_profit_eth, 8)} ETH</div>
      <div>Marginal gain</div><div>${fmt(o.marginal_gain_pct, 6)} % (infinitesimal trade)</div>
      <div>ROI at optimum</div><div>${fmt(o.roi_pct, 6)} %</div>
    </div>
    ${aiSection(aiById[id])}
    <h2>Hops (exact integer simulation)</h2>
    <div class="table-wrap"><table><thead><tr><th>#</th><th>Swap</th><th>DEX</th><th class="num">In</th><th class="num">Out</th><th class="num">Price impact</th></tr></thead><tbody>${hops}</tbody></table></div>
    <h2 style="margin-top:16px">Profit vs trade size <span class="muted">(slippage curve, ${o.start_token})</span></h2>
    <div id="curve" class="chart"></div>
    <h2>Pools</h2>
    ${o.pools.map((p, i) => `<div class="addr"><span class="dex-chip" style="--c:${dexColor(o.dexes[i])}">${o.dexes[i]}</span> ${p}</div>`).join("")}`;
  openPanel("#drawer");
  tradeFlow($("#detail-flow"), o);
  const best = o.curve.reduce((b, p) => (p.profit > b.profit ? p : b), o.curve[0]);
  lineChart($("#curve"), {
    series: [{ name: "Profit", color: css("--series-1"), points: o.curve.map((p) => ({ x: p.amount_in, y: p.profit })) }],
    xLabel: `input (${o.start_token})`, yLabel: `profit (${o.start_token})`, fmtX: (v) => fmt(v, 4), fmtY: (v) => fmt(v, 6),
    height: 260, marker: { x: best.amount_in, y: best.profit, label: `optimum ${fmt(best.amount_in, 4)}` },
  });
}
$("#drawer-close").addEventListener("click", closePanels);

function aiSection(a) {
  if (!a) return `<div class="ai-section"><h3>AI analysis</h3><p class="muted">Not analysed yet. Use "✦ AI analysis" on the opportunities table.</p></div>`;
  const v = a.validation || {};
  const li = (xs) => (xs || []).map((x) => `<li>${esc(x)}</li>`).join("") || "<li class='muted'>none</li>";
  return `<div class="ai-section">
    <h2>✦ AI analysis</h2>
    <div>${badge("priority", a.priority)} priority &nbsp; ${badge("risk", a.risk_level)} risk</div>
    <h3>Reasoning</h3><ul>${li(a.reasoning)}</ul>
    <h3>Concerns</h3><ul>${li(a.concerns)}</ul>
    <h3>Recommendation</h3><p>${esc(a.recommendation)}</p>
    <div class="validation">
      <h3 style="margin-top:0">Python validation</h3>
      <div class="kv">
        <div>Still profitable</div><div class="${v.still_profitable ? "pos" : "neg"}">${v.still_profitable ? "yes" : "no"}</div>
        <div>Exact profit</div><div>${fmt(v.exact_profit_eth, 10)} ETH</div>
        <div>Net after gas</div><div class="${v.net_profit_eth > 0 ? "pos" : "neg"}">${fmt(v.net_profit_eth, 8)} ETH</div>
        <div>Checked at block</div><div>${v.checked_block ?? "—"}</div>
      </div>
      <p class="note">Numbers are computed by Python. The AI only adds the qualitative assessment.</p>
    </div>
  </div>`;
}

// ---- AI intelligence layer ----
async function initAiStatus() {
  const pill = $("#ai-status");
  try {
    const st = await aiStatus();
    $("#chat-model").textContent = st.model ? `· ${st.model}${USE_MOCK ? " (mock)" : ""}` : "";
    if (USE_MOCK) { pill.className = "pill mock"; pill.textContent = "AI (mock)"; }
    else if (st.enabled) { pill.className = "pill ok"; pill.textContent = `AI · ${st.model}`; }
    else { pill.className = "pill bad"; pill.textContent = "AI off"; pill.title = st.reason || ""; }
  } catch {
    pill.className = "pill bad"; pill.textContent = "AI off";
  }
}

async function runAiAnalysis() {
  if (!lastScan) { msg("Run a scan first.", true); return; }
  msg("✦ AI is reviewing the top opportunities…");
  try {
    const r = await withLoading("✦ AI is analysing the top 10…", USE_MOCK ? "Mock data" : "Local models can take 20–60 s. Python re-checks every number afterwards.", () => aiAnalyze(10, lastScan));
    const known = new Set(lastScan.opportunities.map((o) => o.id));
    aiById = {};
    for (const a of r.analyses || []) if (known.has(a.opportunity_id)) aiById[a.opportunity_id] = a;  // ignore unknown ids
    $("#ai-summary-text").textContent = r.summary || "";
    $("#ai-summary-meta").textContent = `· ${r.model}${USE_MOCK ? " (mock)" : ""} · ${Object.keys(aiById).length} analysed${r.block ? " · block " + r.block : ""} · ${ms(r.elapsed_ms)}`;
    $("#ai-summary").classList.remove("hidden");
    renderTable(lastScan.opportunities);
    msg(`AI analysis done for ${Object.keys(aiById).length} opportunities.`);
  } catch (e) {
    msg(friendlyError(e), true);
  }
}
$("#btn-ai-analyze").addEventListener("click", (e) => busy(e.target, () => { tourAdvance("#btn-ai-analyze"); return runAiAnalysis(); }));
$("#ai-filter").addEventListener("change", () => lastScan && renderTable(lastScan.opportunities));
$("#ai-summary-close").addEventListener("click", () => $("#ai-summary").classList.add("hidden"));

// chat
/** Minimal, safe Markdown for model replies: escape first, then **bold**, `code`, headings and "- " lists. */
function md(text) {
  const lines = esc(text).split("\n");
  let html = "", inList = false;
  for (const raw of lines) {
    let l = raw.replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/`([^`]+)`/g, "<code>$1</code>");
    const h = l.match(/^#{1,4}\s+(.*)/), li = l.match(/^\s*[-*•]\s+(.*)/);
    if (li) { if (!inList) { html += "<ul>"; inList = true; } html += `<li>${li[1]}</li>`; continue; }
    if (inList) { html += "</ul>"; inList = false; }
    html += h ? `<div class="md-h">${h[1]}</div>` : l.trim() ? `<div>${l}</div>` : `<div class="md-gap"></div>`;
  }
  return html + (inList ? "</ul>" : "");
}
function bubble(role, html) {
  const d = document.createElement("div");
  d.className = "bubble " + role;
  d.innerHTML = html;
  $("#chat-log").appendChild(d);
  $("#chat-log").scrollTop = $("#chat-log").scrollHeight;
  return d;
}
const TOOL_INFO = {
  list_opportunities: ["☰", "listed opportunities"], get_opportunity: ["⌖", "opened a route"],
  what_if_gas: ["⛽", "re-priced gas"], get_pool: ["◎", "read a pool"],
  scan_stats: ["▦", "read scan stats"], explain_pruning: ["✂", "explained pruning"],
};
function toolChips(calls, reply = "") {
  const opps = Object.fromEntries((lastScan?.opportunities || []).map((o) => [o.id, o]));
  const ids = new Set();
  for (const c of calls || []) { const id = c.input?.opportunity_id || c.input?.id; if (id && opps[id]) ids.add(id); }
  for (const m of String(reply).matchAll(/\b[0-9a-f]{12}\b/g)) if (opps[m[0]]) ids.add(m[0]);
  const routes = [...ids].slice(0, 3).map((id) => miniRoute(opps[id])).join("");
  const pools = (calls || []).filter((c) => c.name === "get_pool" && c.input?.address).map((c) => {
    const h = (lastScan?.opportunities || []).flatMap((o) => o.hop_details).find((x) => x.pool_address.toLowerCase() === String(c.input.address).toLowerCase());
    return `<span class="pool-pill" style="--c:${h ? dexColor(h.dex) : "var(--text-secondary)"}"><i></i><i></i>${esc(h ? `${h.dex} ${h.token_in}/${h.token_out}` : c.input.address)}</span>`;
  }).join("");
  const cards = (calls || []).map((c) => {
    const [ic, verb] = TOOL_INFO[c.name] || ["⚙", "used a tool"];
    const args = Object.entries(c.input || {}).map(([k, v]) => `${k}=${typeof v === "string" && v.length > 14 ? v.slice(0, 12) + "…" : v}`).join(", ");
    return `<details class="tool-card"><summary><span class="tool-ic">${ic}</span><b>${esc(c.name)}</b><span class="muted">${esc(verb)}${args ? " · " + esc(args) : ""}</span></summary>
      <div class="muted">${esc(c.result_preview)}</div></details>`;
  }).join("");
  if (!cards && !routes && !pools) return "";
  return `<div class="tools">${cards ? `<div class="tools-h">Tools used</div>${cards}` : ""}
    ${pools ? `<div class="tools-h">Pools checked</div><div class="pool-row">${pools}</div>` : ""}
    ${routes ? `<div class="tools-h">Suggested route${ids.size > 1 ? "s" : ""}</div>${routes}` : ""}</div>`;
}
async function sendChat(text) {
  text = text.trim();
  if (!text) return;
  $("#chat-input").value = "";
  chatHistory.push({ role: "user", content: text });
  bubble("user", esc(text));
  const wait = bubble("assistant typing", "✦ thinking…");
  try {
    const r = await aiChat(chatHistory, lastScan);
    wait.remove();
    if ((r.reply || "").trim()) chatHistory.push({ role: "assistant", content: r.reply });
    const b = bubble("assistant md", md(r.reply) + toolChips(r.tool_calls, r.reply));
    b.querySelectorAll(".mini-route").forEach((m) => m.addEventListener("click", () => openDetail(m.dataset.id)));
  } catch (e) {
    wait.remove();
    chatHistory.pop();   // let the user retry the same question
    bubble("error", esc(friendlyError(e)));
  }
}
function openChat() {
  openPanel("#chat");
  setTimeout(() => $("#chat-input").focus(), 300);
}
$("#chat-fab").addEventListener("click", () => { tourAdvance("#chat-fab"); openChat(); });
$("#chat-close").addEventListener("click", closePanels);
$("#chat-form").addEventListener("submit", (e) => { e.preventDefault(); sendChat($("#chat-input").value); });
document.querySelectorAll("#chat-suggest .chip").forEach((c) => c.addEventListener("click", () => sendChat(c.textContent)));

// ---- pools tab ----
async function loadPools() {
  try {
    const d = await api("/api/pools?limit=1000");
    $("#pool-count").textContent = `(${d.total} total, top ${d.rows.length} by TVL)`;
    $("#pools tbody").innerHTML = d.rows.map((p) => `
      <tr><td>${p.dex}</td><td>${p.symbol0} / ${p.symbol1}</td><td class="num">${p.fee_pct}</td>
      <td class="num">${fmt(p.tvl_eth, 2)}</td><td class="addr">${p.address}</td></tr>`).join("");
  } catch (e) { msg(e.message, true); }
}

// ---- benchmark tab ----
const SERIES = [
  ["naive_ms", "Naive"], ["pruned_ms", "Pruned DFS"], ["vector_eval_ms", "Vector re-scan"], ["incremental_ms", "Incremental (1% pools)"],
];
function renderBench(rows) {
  if (!rows.length) { $("#bench-chart").innerHTML = "<p class='muted'>Run the benchmark to see results.</p>"; $("#bench-table").innerHTML = ""; return; }
  const colors = ["--series-1", "--series-2", "--series-3", "--series-4"].map(css);
  lineChart($("#bench-chart"), {
    series: SERIES.map(([k, name], i) => ({ name, color: colors[i], points: rows.map((r) => ({ x: r.pools, y: r[k] })) })),
    logX: true, logY: true, dots: true, xLabel: "pools", yLabel: "time (ms)", fmtX: (v) => v.toLocaleString(), fmtY: ms,
    xTicks: rows.map((r) => r.pools),
  });
  const cols = [
    ["pools", "Pools"], ["tokens", "Tokens"], ["edges", "Edges"], ["naive_cycles", "Cycles (all)"],
    ["naive_ms", "Naive"], ["pruned_expanded", "Pruned: edges expanded"], ["pruned_ms", "Pruned"],
    ["watchlist_cycles", "Watch-list cycles"], ["watchlist_build_ms", "Watch-list build"], ["vector_eval_ms", "Vector eval"],
    ["incremental_rows", "Incr. rows"], ["incremental_ms", "Incremental"], ["pruned_found", "Profitable"],
  ];
  const isMs = (k) => k.endsWith("_ms");
  $("#bench-table").innerHTML = `<thead><tr>${cols.map(([, h]) => `<th class="num">${h}</th>`).join("")}</tr></thead>
    <tbody>${rows.map((r) => `<tr>${cols.map(([k]) => `<td class="num">${r[k] == null ? "—" : isMs(k) ? ms(r[k]) : r[k].toLocaleString()}</td>`).join("")}</tr>`).join("")}</tbody>`;
}
async function loadBenchLatest() {
  try { renderBench((await api("/api/benchmark/latest")).rows); } catch { /* ignore */ }
}
$("#btn-bench").addEventListener("click", (e) => busy(e.target, async () => {
  const sizes = $("#bench-sizes").value.split(",").map((s) => Number(s.trim())).filter(Boolean);
  $("#bench-chart").innerHTML = "<p class='muted'>Running… (naive solver is skipped above NAIVE_MAX_POOLS)</p>";
  const d = await withLoading("Running the scaling benchmark…", "Naive vs pruned vs vector on synthetic graphs (can take a minute)",
    () => api("/api/benchmark", { sizes, max_hops: Number($("#bench-hops").value) }));
  renderBench(d.rows);
}));

// ---- boot ----
initAiStatus();
const booted = api("/api/config").then((c) => (cfg = c)).catch(() => {})
  .then(health)
  .then(() => api("/api/scan/latest").then(render).catch(() => runScan().catch(() => {})));
booted.then(() => { if (!location.hash.startsWith("#ai-") && !["#pools", "#bench"].includes(location.hash)) startTour(); });
$("#btn-guide").addEventListener("click", () => { closePanels(); endTour(false); window.scrollTo({ top: 0 }); startTour(true); });
let resizeT;
window.addEventListener("resize", () => { clearTimeout(resizeT); resizeT = setTimeout(() => lastScan && renderInsights(lastScan), 200); });

// deep link: #scan | #pools | #bench
const startTab = location.hash.replace("#", "");
if (startTab) document.querySelector(`.tab[data-tab="${startTab}"]`)?.click();

// demo deep links (for screenshots): #ai-scan (analysis), #ai-demo (+ chat), #ai-detail (+ drawer)
if (["#ai-demo", "#ai-detail", "#ai-scan"].includes(location.hash)) {
  booted.then(async () => {
    await runAiAnalysis();
    if (location.hash === "#ai-demo") { openChat(); await sendChat("Is the top opportunity profitable after gas? Which pools does it use?"); }
    else if (location.hash === "#ai-detail" && lastScan?.opportunities[0]) await openDetail(lastScan.opportunities[0].id);
  });
}
