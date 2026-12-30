import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { ResearchReport } from "../api/types";
import { DEFAULT_BACKTEST_FORM } from "../lib/backtest";
import { fakeApi, sentBody } from "../test/fakeApi";
import { ResearchSection } from "./ResearchSection";

const SOURCES: ResearchReport["sources"] = [
  { id: "S1", kind: "market_snapshot", text: "Market snapshot supplied by the user: latest price INR 2,950.00" },
  { id: "S2", kind: "news", text: "Reliance wins a retail contract." },
];

function report(overrides: Partial<ResearchReport> = {}): ResearchReport {
  return {
    symbol: "RELIANCE.NS",
    provider: "anthropic",
    summary: "Price held up on contract news.",
    summary_citations: ["S1", "S2"],
    highlights: [{ text: "A retail contract was announced.", citations: ["S2"] }],
    risks: [{ text: "Only one price point was supplied.", citations: [] }],
    confidence: "medium",
    sources: SOURCES,
    generation: { engine: "llm", llm_status: "ok", model: "claude-opus-5-6", detail: null, refusal_category: null },
    ...overrides,
  };
}

async function generate(body: ResearchReport) {
  const user = userEvent.setup();
  const fetchMock = fakeApi({ "/api/ai/research": { body } });
  render(<ResearchSection backtestForm={DEFAULT_BACKTEST_FORM} />);
  await user.type(screen.getByLabelText("Headlines"), "Reliance wins a retail contract.");
  await user.click(screen.getByRole("button", { name: "Generate summary" }));
  await screen.findByText("RELIANCE.NS research brief");
  return fetchMock;
}

describe("ResearchSection", () => {
  it("shows Claude's brief with citations linked to numbered sources", async () => {
    const fetchMock = await generate(report());

    expect(sentBody(fetchMock, "/api/ai/research")).toMatchObject({ news: ["Reliance wins a retail contract."], use_stored_data: true });
    expect(screen.getByText("Claude · claude-opus-5-6")).toBeInTheDocument();
    expect(screen.getByText("Confidence: medium")).toBeInTheDocument();
    const highlight = screen.getByText("A retail contract was announced.").closest("li") as HTMLElement;
    expect(within(highlight).getByRole("link", { name: "[S2]" })).toHaveAttribute("href", "#research-source-S2");
    const source = document.getElementById("research-source-S2") as HTMLElement;
    expect(source).toHaveTextContent("S2 Headline Reliance wins a retail contract.");
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("explains why Claude's answer was replaced by the rule-based brief", async () => {
    await generate(report({
      provider: "local",
      generation: { engine: "rule_based", llm_status: "invalid_output", model: "claude-opus-5-6", detail: "highlight cites unknown source ids: S9", refusal_category: null },
    }));

    expect(screen.getByText("Rule-based")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(
      "Claude's answer could not be used (highlight cites unknown source ids: S9). Showing the rule-based brief.",
    );
  });

  it("says nothing extra when the LLM is simply off", async () => {
    await generate(report({
      provider: "local",
      generation: { engine: "rule_based", llm_status: "disabled", model: null, detail: null, refusal_category: null },
    }));

    expect(screen.getByText("Rule-based")).toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("lists stored bars and stored news with their dates and freshness", async () => {
    await generate(report({
      sources: [
        { id: "S1", kind: "market_data", text: "Stored daily bars for RELIANCE.NS.", meta: { origin: "stored_bars" } },
        { id: "S2", kind: "news", text: "Refinery restarts.", meta: { origin: "stored_news", source: "wire", published_at: "2026-12-23T04:00:00+00:00" } },
      ],
      data_used: {
        stored_data: true,
        market_data: { data_source: "yahoo", delayed: true, freshness: { last_bar_date: "2026-12-24", sessions_behind: 2, stale: true } },
        stored_bars: 300,
        stored_news: 1,
        news_status: "ok",
      },
    }));

    expect(screen.getByText("300 stored bars to 2026-12-24 (yahoo, delayed, stale, 2 session(s) behind) · 1 stored headlines")).toBeInTheDocument();
    expect(document.getElementById("research-source-S1")).toHaveTextContent("S1 Stored bars Stored daily bars");
    expect(document.getElementById("research-source-S2")).toHaveTextContent("S2 Headline (stored news, wire, 2026-12-23) Refinery restarts.");
  });

  it("can leave stored data out", async () => {
    const user = userEvent.setup();
    const fetchMock = fakeApi({ "/api/ai/research": { body: report({ data_used: { stored_data: false } }) } });
    render(<ResearchSection backtestForm={DEFAULT_BACKTEST_FORM} />);

    await user.click(screen.getByLabelText("Use stored bars, indicators and news"));
    await user.click(screen.getByRole("button", { name: "Generate summary" }));
    await screen.findByText("RELIANCE.NS research brief");

    expect(sentBody(fetchMock, "/api/ai/research")).toMatchObject({ use_stored_data: false });
    expect(screen.queryByText(/stored bars to/)).not.toBeInTheDocument();
  });

  it("shows the estimated cost and explains when the daily budget is used", async () => {
    await generate(report({
      provider: "local",
      generation: { engine: "rule_based", llm_status: "over_budget", model: "claude-opus-5-6", detail: "today's LLM budget of $5.00 is used ($5.0100 spent)", refusal_category: null, cost_usd: 0 },
    }));

    expect(screen.getByText("Confidence: medium")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(
      "Claude was not asked: today's LLM budget of $5.00 is used ($5.0100 spent). Showing the rule-based brief.",
    );
  });

  it("shows what a Claude brief cost", async () => {
    await generate(report({ generation: { ...report().generation, cost_usd: 0.0142 } }));
    expect(screen.getByText("Confidence: medium · estimated cost $0.0142")).toBeInTheDocument();
  });
});
