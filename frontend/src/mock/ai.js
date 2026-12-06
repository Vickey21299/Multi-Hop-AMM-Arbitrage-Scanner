// Mock responses for the AI intelligence layer. Shapes follow the backend contract exactly
// (GET /api/ai/status, POST /api/ai/analyze, POST /api/ai/chat), so switching to the real
// API is only a matter of VITE_USE_MOCK_AI=false.

const MODEL = "claude-opus-5-5";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const delay = () => sleep(400 + Math.random() * 800);
const f = (v, d = 6) => (v == null ? "—" : Math.abs(v) < 1e-4 && v !== 0 ? v.toExponential(2) : v.toFixed(d));

const maxImpact = (o) => Math.max(0, ...(o.hop_details || []).map((h) => h.price_impact || 0));

export async function mockStatus() {
  await sleep(150);
  return { enabled: true, model: MODEL, reason: null, mock: true };
}

export async function mockAnalyze(topN, scan) {
  await delay();
  const opps = (scan?.opportunities || []).slice(0, topN || 10);
  if (!opps.length) {
    const e = new Error("No scan yet: run a scan before asking for an AI analysis.");
    e.status = 400;
    throw e;
  }
  const block = scan?.summary?.block ?? null;
  const analyses = opps.map((o, i) => {
    const impact = maxImpact(o);
    const shallow = o.dexes.some((d) => d === "ShibaSwap" || d === "PancakeV2");
    const priority = o.net_profit_eth > 0 ? "high" : i < 3 ? "medium" : "low";
    const risk = o.hops >= 4 || impact > 0.01 || shallow ? "high" : o.hops === 3 ? "medium" : "low";
    const reasoning = [
      `Gross profit ${f(o.profit_eth, 8)} ETH at an optimal input of ${f(o.amount_in, 6)} ${o.start_token}`,
      o.net_profit_eth > 0 ? "Remains profitable after the gas estimate" : `Gas (${f(o.gas_eth, 4)} ETH) exceeds the gross profit`,
      `Largest single-hop price impact ${(impact * 100).toFixed(3)} %`,
    ];
    const concerns = [];
    if (o.hops >= 3) concerns.push(`${o.hops}-hop route: more exposure to reserves changing before execution`);
    if (shallow) concerns.push("Routes through a low-liquidity DEX; reserves may be stale");
    if (impact > 0.005) concerns.push("Price impact is material; profit is sensitive to trade size");
    if (!concerns.length) concerns.push("Opportunity may already be captured by competing searchers");
    return {
      opportunity_id: o.id,
      priority,
      risk_level: risk,
      reasoning,
      concerns,
      recommendation: o.net_profit_eth > 0
        ? "Prioritise for further validation and execution simulation"
        : "Monitor only: not worth executing at the current gas price",
      validation: {
        still_profitable: o.profit_eth > 0,
        exact_profit_eth: o.profit_eth,
        net_profit_eth: o.net_profit_eth,
        checked_block: block,
      },
    };
  });
  // an entry the UI must ignore gracefully (unknown id)
  analyses.push({
    opportunity_id: "deadbeef0000", priority: "high", risk_level: "low", reasoning: ["(stale entry)"],
    concerns: [], recommendation: "-", validation: { still_profitable: false, exact_profit_eth: 0, net_profit_eth: 0, checked_block: block },
  });
  const netPos = opps.filter((o) => o.net_profit_eth > 0).length;
  return {
    enabled: true,
    model: MODEL,
    block,
    elapsed_ms: 900 + Math.random() * 800,
    summary: netPos
      ? `${netPos} of the top ${opps.length} cycles stay profitable after gas. Prioritise the short, deep-liquidity routes and re-validate on the next block before acting.`
      : `None of the top ${opps.length} cycles cover gas at the current price. The gaps sit mostly in small, stale pools (${[...new Set(opps.flatMap((o) => o.dexes))].join(", ")}). This looks like residual dust that searchers ignore rather than real opportunity.`,
    analyses,
  };
}

export async function mockChat(messages, scan) {
  await delay();
  const q = (messages[messages.length - 1]?.content || "").toLowerCase();
  const opps = scan?.opportunities || [];
  const top = opps[0];
  if (!top) {
    const e = new Error("No scan yet: run a scan first so I have opportunities to discuss.");
    e.status = 400;
    throw e;
  }
  const path = (o) => o.path.join(" → ");
  let reply, tool_calls;
  if (q.includes("gas")) {
    const g = top.gas_eth * 1.2;
    reply = `At +20 % gas the top cycle (${path(top)}) costs ${f(g, 5)} ETH in gas against ${f(top.profit_eth, 8)} ETH gross, so the net is ${f(top.profit_eth - g, 6)} ETH. ${top.profit_eth - g > 0 ? "It stays profitable." : "It stays unprofitable: gas, not price, is the binding constraint."}`;
    tool_calls = [{ name: "recompute_with_gas", input: { gas_multiplier: 1.2 }, result_preview: `top net_profit_eth=${f(top.profit_eth - g, 6)}` }];
  } else if (q.includes("compare")) {
    const t5 = opps.slice(0, 5);
    reply = "Top 5 compared:\n" + t5.map((o, i) => `${i + 1}. ${path(o)}: ${o.hops} hops, gross ${f(o.profit_eth, 8)} ETH, net ${f(o.net_profit_eth, 5)} ETH`).join("\n")
      + "\nShorter routes have lower gas and less execution risk; the 4-hop routes earn barely more gross profit.";
    tool_calls = [{ name: "list_opportunities", input: { limit: 5 }, result_preview: `${t5.length} opportunities` }];
  } else if (q.includes("slippage") || q.includes("impact")) {
    let worst = null;
    for (const o of opps) for (const h of o.hop_details || []) if (!worst || h.price_impact > worst.h.price_impact) worst = { o, h };
    reply = worst
      ? `The largest price impact is ${(worst.h.price_impact * 100).toFixed(3)} % on ${worst.h.token_in} → ${worst.h.token_out} (${worst.h.dex}, ${worst.h.pool_address.slice(0, 10)}…) inside ${path(worst.o)}. That pool is shallow, so it caps the optimal trade size.`
      : "No hop details are available.";
    tool_calls = [{ name: "list_opportunities", input: { limit: 50 }, result_preview: `${opps.length} opportunities` },
                  { name: "get_pool_info", input: { address: worst?.h.pool_address }, result_preview: `${worst?.h.dex} pool` }];
  } else if (q.includes("why")) {
    reply = `${path(top)} is profitable before costs because the pools disagree on price: the product of the exchange rates after fees is ${(1 + top.marginal_gain_pct / 100).toFixed(6)} (>1). Python's closed-form optimum is ${f(top.amount_in, 6)} ${top.start_token}, which earns ${f(top.profit, 8)} ${top.start_token}. Gas of ${f(top.gas_eth, 4)} ETH makes the net ${f(top.net_profit_eth, 6)} ETH.`;
    tool_calls = [{ name: "get_opportunity", input: { id: top.id }, result_preview: `${path(top)} roi=${f(top.roi_pct, 4)}%` }];
  } else {
    reply = `I can explain opportunities, compare them, check slippage or rerun the numbers at a different gas price. The current best cycle is ${path(top)} with ${f(top.profit_eth, 8)} ETH gross.`;
    tool_calls = [{ name: "scan_summary", input: {}, result_preview: `${opps.length} opportunities` }];
  }
  return { reply, tool_calls, elapsed_ms: 700 + Math.random() * 900 };
}
