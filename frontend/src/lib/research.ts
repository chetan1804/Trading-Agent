import type { ResearchDataUsed, ResearchGeneration, ResearchSource } from "../api/types";

export type ResearchInputs = {
  symbol: string;
  price: string;
  change: string;
  volume: string;
  news: string;
  documents: string;
};

export const DEFAULT_RESEARCH_INPUTS: ResearchInputs = {
  symbol: "RELIANCE.NS",
  price: "",
  change: "",
  volume: "",
  news: "",
  documents: "",
};

function lines(text: string) {
  return text
    .split("\n")
    .map((item) => item.trim())
    .filter(Boolean);
}

/** The shared request body for research summaries, the research agent and research jobs. */
export function researchPayload(inputs: ResearchInputs) {
  return {
    symbol: inputs.symbol.trim(),
    market_snapshot: {
      ...(inputs.price ? { price: Number(inputs.price) } : {}),
      ...(inputs.change ? { change_pct: Number(inputs.change) } : {}),
      ...(inputs.volume ? { volume: Number(inputs.volume) } : {}),
    },
    news: lines(inputs.news),
    documents: lines(inputs.documents),
  };
}

const SOURCE_KINDS: Record<ResearchSource["kind"], string> = {
  market_data: "Stored bars",
  indicators: "Indicators",
  market_snapshot: "Your snapshot",
  news: "Headline",
  document: "Document",
};

export function sourceKindLabel(kind: ResearchSource["kind"]) {
  return SOURCE_KINDS[kind] ?? kind;
}

/** Who wrote the brief, for the badge. */
export function engineLabel(generation: ResearchGeneration) {
  return generation.engine === "llm" ? `Claude · ${generation.model ?? "unknown model"}` : "Rule-based";
}

/** Why Claude's answer was not used, or null when there is nothing to explain. */
export function fallbackReason(generation: ResearchGeneration) {
  if (generation.engine === "llm" || generation.llm_status === "disabled") return null;
  if (generation.llm_status === "skipped") return "No sources were supplied, so Claude was not asked.";
  if (generation.llm_status === "refused") return "Claude declined this request.";
  if (generation.llm_status === "over_budget") return `Claude was not asked: ${generation.detail ?? "today's LLM budget is used"}.`;
  return `Claude's answer could not be used (${generation.detail ?? generation.llm_status}).`;
}

/** Where a source came from beyond its kind: stored news source and date. */
export function sourceDetail(source: ResearchSource) {
  const meta = source.meta ?? {};
  if (meta.origin !== "stored_news") return null;
  const date = meta.published_at ? meta.published_at.slice(0, 10) : null;
  return ["stored news", meta.source, date].filter(Boolean).join(", ");
}

/** One line on the stored data behind the brief, or null when it was not used. */
export function storedDataLine(dataUsed: ResearchDataUsed | undefined) {
  if (!dataUsed?.stored_data) return null;
  const parts: string[] = [];
  const market = dataUsed.market_data;
  if (!market) parts.push("No stored bars for this symbol");
  else if (!market.freshness) parts.push(`${dataUsed.stored_bars ?? 0} stored bars (${market.data_source})`);
  else {
    const fresh = market.freshness;
    const age = fresh.stale ? `stale, ${fresh.sessions_behind} session(s) behind` : "up to date";
    parts.push(`${dataUsed.stored_bars ?? 0} stored bars to ${fresh.last_bar_date} (${market.data_source}, delayed, ${age})`);
  }
  parts.push(dataUsed.news_status === "unavailable" ? "stored news unavailable" : `${dataUsed.stored_news ?? 0} stored headlines`);
  return parts.join(" · ");
}

/** The brief's confidence, plus its estimated LLM cost when Claude was called. */
export function briefMeta(confidence: string, generation: ResearchGeneration) {
  const cost = generation.cost_usd;
  return cost ? `Confidence: ${confidence} · estimated cost $${cost.toFixed(4)}` : `Confidence: ${confidence}`;
}
