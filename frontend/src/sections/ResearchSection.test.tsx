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

    expect(sentBody(fetchMock, "/api/ai/research")).toMatchObject({ news: ["Reliance wins a retail contract."] });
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
});
