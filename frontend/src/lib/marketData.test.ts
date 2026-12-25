import { describe, expect, it } from "vitest";

import { canSync, freshnessText, istDay, sourceLabel } from "./marketData";

const fresh = { last_bar_at: "2026-12-24T03:45:00+00:00", last_bar_date: "2026-12-24", last_completed_session: "2026-12-24", sessions_behind: 0, stale: false };

describe("market data labels", () => {
  it("names each source, including mixed ones", () => {
    expect(sourceLabel("yahoo")).toBe("Yahoo Finance");
    expect(sourceLabel("ingest+yahoo")).toBe("Uploaded bars + Yahoo Finance");
    expect(sourceLabel("synthetic")).toBe("Synthetic sample");
    expect(sourceLabel("other")).toBe("other");
  });

  it("allows syncing only NSE and BSE symbols", () => {
    expect(canSync(" reliance.ns ")).toBe(true);
    expect(canSync("M&M.BO")).toBe(true);
    expect(canSync("DEMO")).toBe(false);
    expect(canSync("TCS.XX")).toBe(false);
  });

  it("formats IST dates and how far behind the bars are", () => {
    expect(istDay("2026-12-24")).toBe("24 Dec 2026");
    expect(freshnessText(fresh)).toBe("Up to date with the last completed session.");
    expect(freshnessText({ ...fresh, sessions_behind: 1, stale: true })).toBe("1 session behind: the last completed session was 24 Dec 2026.");
    expect(freshnessText({ ...fresh, sessions_behind: 3, stale: true })).toMatch(/^3 sessions behind/);
  });
});
