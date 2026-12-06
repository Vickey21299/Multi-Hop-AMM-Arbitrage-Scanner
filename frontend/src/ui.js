// UI helpers: loading overlay, sliding side panels, first-visit guide (coach marks).
const $ = (s) => document.querySelector(s);

// ---------------------------------------------------------------- loading overlay
let depth = 0, timer = null, showT = null, t0 = 0;
/** Runs fn with a centred loading card. Shown only if the call takes >180 ms (no flash on fast calls). */
export async function withLoading(title, sub, fn) {
  depth++;
  $("#loading-title").textContent = title;
  $("#loading-sub").textContent = sub || "";
  if (depth === 1) {
    t0 = performance.now();
    $("#loading-time").textContent = "0.0 s";
    clearInterval(timer);
    timer = setInterval(() => ($("#loading-time").textContent = ((performance.now() - t0) / 1000).toFixed(1) + " s"), 100);
    clearTimeout(showT);
    showT = setTimeout(() => $("#loading").classList.add("open"), 180);
  }
  try {
    return await fn();
  } finally {
    depth--;
    if (depth === 0) {
      clearTimeout(showT);
      clearInterval(timer);
      $("#loading").classList.remove("open");
    }
  }
}

// ---------------------------------------------------------------- sliding panels (drawer / chat)
export function openPanel(sel) {
  document.querySelectorAll(".drawer.open").forEach((d) => d !== $(sel) && d.classList.remove("open"));
  $(sel).classList.add("open");
  $("#backdrop").classList.add("open");
  $("#chat-fab").classList.toggle("away", sel === "#chat");
}
export function closePanels() {
  document.querySelectorAll(".drawer.open").forEach((d) => d.classList.remove("open"));
  $("#backdrop").classList.remove("open");
  $("#chat-fab").classList.remove("away");
}
$("#backdrop").addEventListener("click", closePanels);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") { closePanels(); endTour(false); } });

// ---------------------------------------------------------------- first-visit guide
const STEPS = [
  { sel: "#btn-discover", title: "Start here: fetch the data",
    text: "Click to load pools. <b>Cache</b> = instant snapshot of Ethereum, <b>On-chain</b> = live read through Multicall3, <b>Synthetic</b> = large test graphs." },
  { sel: "#btn-scan", title: "Find arbitrage cycles",
    text: "Click to run the path-finding engine with your settings: max hops, fee multiplier and gas price." },
  { sel: "#insights", title: "See what the scan found",
    text: "The best route as a flow through its pools, the token graph, DEX share and the gas price each cycle needs." },
  { sel: "#btn-ai-analyze", title: "Ask for the AI analysis",
    text: "Click to let the AI rate priority and risk for the top 10. Python re-checks every number it returns." },
  { sel: "#opps tbody tr[data-id]", title: "Inspect one route",
    text: "Click any row: a panel slides in with its trade flow, pools, hop table and profit-vs-size curve." },
  { sel: "#chat-fab", title: "Ask the AI anything",
    text: "Questions like “what if gas rises 20%?”. Answers show which tools and pools the AI used." },
];
const KEY = "arb.tour.done";
let step = -1, onMove = null;

const visible = (n) => n && n.offsetParent !== null && !n.closest(".hidden");

function place() {
  const s = STEPS[step], target = s && $(s.sel);
  if (!visible(target)) return;
  const r = target.getBoundingClientRect(), pad = 6;
  Object.assign($("#coach-ring").style, { left: r.left - pad + "px", top: r.top - pad + "px", width: r.width + 2 * pad + "px", height: Math.min(r.height, 420) + 2 * pad + "px" });
  const box = $("#coach"), bw = box.offsetWidth, bh = box.offsetHeight;
  const below = r.top + Math.min(r.height, 420) + 16, above = r.top - bh - 16;
  const top = below + bh < window.innerHeight ? below : Math.max(12, above);
  box.style.top = top + "px";
  box.style.left = Math.min(Math.max(12, r.left), window.innerWidth - bw - 12) + "px";
}

function show(i) {
  while (i < STEPS.length && !visible($(STEPS[i].sel))) i++;     // skip steps whose target is not on screen
  if (i >= STEPS.length) return endTour(true);
  step = i;
  const s = STEPS[i];
  $("#coach-step").textContent = `${i + 1} / ${STEPS.length}`;
  $("#coach-title").textContent = s.title;
  $("#coach-text").innerHTML = s.text;
  $("#coach-next").textContent = i === STEPS.length - 1 ? "Done" : "Next";
  $("#coach").classList.add("open");
  $("#coach-ring").classList.add("open");
  $(s.sel).scrollIntoView({ block: "center", behavior: "smooth" });
  setTimeout(place, 350);
  place();
}

export function startTour(force = false) {
  if (!force && localStorage.getItem(KEY)) return;
  if (!onMove) {
    onMove = () => step >= 0 && place();
    window.addEventListener("resize", onMove);
    window.addEventListener("scroll", onMove, true);
  }
  show(0);
}
export function endTour(done = true) {
  if (step < 0) return;
  step = -1;
  $("#coach").classList.remove("open");
  $("#coach-ring").classList.remove("open");
  if (done) localStorage.setItem(KEY, "1");
}
/** Call when the user performs a step's action: the guide moves on to the next hint. */
export function tourAdvance(sel) {
  if (step >= 0 && STEPS[step].sel === sel) show(step + 1);
}
$("#coach-next").addEventListener("click", () => show(step + 1));
$("#coach-skip").addEventListener("click", () => endTour(true));
