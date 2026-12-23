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
