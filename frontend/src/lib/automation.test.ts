import { describe, expect, it } from "vitest";

import type { AutomationRun } from "../api/types";
import { DEFAULT_SCHEDULE_FORM, fractionPercent, runSummary, scheduleBody } from "./automation";

const run = (fields: Partial<AutomationRun>): AutomationRun => ({
  id: "r1",
  kind: "schedules",
  trigger: "refresh",
  status: "ran",
  reason: null,
  started_at: "2027-01-02T10:00:00+00:00",
  finished_at: "2027-01-02T10:00:01+00:00",
  symbols: [],
  summary: {},
  ...fields,
});

describe("scheduleBody", () => {
  const form = { ...DEFAULT_SCHEDULE_FORM, symbol: " tcs.ns ", strategyId: "momentum" };

  it("turns percentages into fractions and leaves out an empty take-profit", () => {
    expect(scheduleBody(form)).toEqual({ body: { symbol: "TCS.NS", strategy_id: "momentum", stop_loss_fraction: 0.02 } });
    expect(scheduleBody({ ...form, takeProfitPercent: "5" }).body?.take_profit_fraction).toBe(0.05);
  });

  it.each([
    [{ symbol: "  " }, "Enter a symbol"],
    [{ strategyId: "" }, "Choose a strategy"],
    [{ stopLossPercent: "" }, "Stop-loss"],
    [{ stopLossPercent: "0" }, "Stop-loss"],
    [{ stopLossPercent: "100" }, "Stop-loss"],
    [{ takeProfitPercent: "0" }, "Take-profit"],
    [{ takeProfitPercent: "101" }, "Take-profit"],
    [{ takeProfitPercent: "abc" }, "Take-profit"],
  ])("refuses %o", (change, message) => {
    const result = scheduleBody({ ...form, ...change });
    expect(result.body).toBeUndefined();
    expect(result.error).toContain(message);
  });
});

describe("runSummary", () => {
  it("says what a strategy run and a fill pass did", () => {
    expect(runSummary(run({ summary: { schedules: 2, orders_staged: 1, errors: 0 } }))).toBe("2 schedules · 1 order staged");
    expect(runSummary(run({ kind: "fills", summary: { bars: 3, fills: 1, cancelled: 0, errors: 1 } }))).toBe("3 bars · 1 fill · 0 cancelled · 1 error");
    expect(runSummary(run({ status: "skipped" }))).toBe("Nothing ran");
  });
});

describe("fractionPercent", () => {
  it("shows a fraction as a percentage, or a dash for none", () => {
    expect(fractionPercent(0.025)).toBe("2.5%");
    expect(fractionPercent(null)).toBe("—");
  });
});
