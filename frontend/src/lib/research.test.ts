import { describe, expect, it } from "vitest";

import { DEFAULT_RESEARCH_INPUTS, researchPayload } from "./research";

describe("researchPayload", () => {
  it("trims the symbol, splits sources by line and drops blank lines", () => {
    const payload = researchPayload({
      ...DEFAULT_RESEARCH_INPUTS,
      symbol: "  INFY.NS ",
      news: " Results beat estimates \n\n  Guidance raised",
      documents: "Excerpt one\n   \n",
    });
    expect(payload).toEqual({
      symbol: "INFY.NS",
      market_snapshot: {},
      news: ["Results beat estimates", "Guidance raised"],
      documents: ["Excerpt one"],
    });
  });

  it("sends only the market numbers that were filled in, as numbers", () => {
    const payload = researchPayload({ ...DEFAULT_RESEARCH_INPUTS, price: "2850.5", change: "-1.2" });
    expect(payload.market_snapshot).toEqual({ price: 2850.5, change_pct: -1.2 });
  });
});
