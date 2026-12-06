// Client for the AI intelligence layer. VITE_USE_MOCK_AI=true -> built-in mock data;
// false -> the real backend endpoints (/api/ai/status, /api/ai/analyze, /api/ai/chat).
import { mockAnalyze, mockChat, mockStatus } from "../mock/ai.js";

const env = import.meta.env;
const API = (env.VITE_API_BASE_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
export const USE_MOCK = String(env.VITE_USE_MOCK_AI ?? "true").toLowerCase() === "true";

function errText(detail, fallback) {
  if (Array.isArray(detail)) return detail.map((d) => `${(d.loc || []).slice(1).join(".")}: ${d.msg}`).join("; ");
  return typeof detail === "string" ? detail : fallback;
}
async function call(path, body) {
  let r;
  try {
    r = await fetch(API + path, body === undefined ? {} : {
      method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
    });
  } catch {
    const e = new Error("Backend unreachable.");
    e.status = 0;
    throw e;
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const e = new Error(errText(data.detail, r.statusText));
    e.status = r.status;
    throw e;
  }
  return data;
}

/** -> {enabled, model, reason, mock?} */
export const aiStatus = () => (USE_MOCK ? mockStatus() : call("/api/ai/status"));

/** scan = current scan (only used by the mock to reference the ids in the table) */
export const aiAnalyze = (topN, scan) => (USE_MOCK ? mockAnalyze(topN, scan) : call("/api/ai/analyze", { top_n: topN ?? null }));

/** messages = [{role, content}] full client-side history */
export const aiChat = (messages, scan) => (USE_MOCK ? mockChat(messages, scan) : call("/api/ai/chat", { messages }));

/** Friendly text for errors (503 = AI off/unavailable, 400 = no scan yet). */
export function friendlyError(e) {
  if (e.status === 503) return `AI is unavailable: ${e.message}. The scanner keeps working without it.`;
  if (e.status === 400) return e.message || "Run a scan first.";
  if (e.status === 0) return "Backend unreachable. Is the API running?";
  return `AI error: ${e.message}`;
}
