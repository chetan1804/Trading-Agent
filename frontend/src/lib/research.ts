import type { ResearchGeneration, ResearchSource } from "../api/types";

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
  market_snapshot: "Snapshot",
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
  return `Claude's answer could not be used (${generation.detail ?? generation.llm_status}).`;
}
