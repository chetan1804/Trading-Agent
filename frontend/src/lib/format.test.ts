import { describe, expect, it } from "vitest";

import { amountClass, clampedPercent, equityPolyline, formatMoney, riskMeterTone } from "./format";

describe("formatMoney", () => {
  it("formats rupees with Indian digit grouping", () => {
    expect(formatMoney(1234567.891)).toBe("₹12,34,567.89");
  });

  it("shows a dash for missing values", () => {
    expect(formatMoney(undefined)).toBe("—");
    expect(formatMoney(null)).toBe("—");
  });
});

describe("amountClass", () => {
  it("colours gains and losses but not zero or missing values", () => {
    expect(amountClass(5)).toBe("positive-text");
    expect(amountClass(-5)).toBe("negative-text");
    expect(amountClass(0)).toBe("");
    expect(amountClass(undefined)).toBe("");
  });
});

describe("risk meters", () => {
  it("clamps utilization to 0-100% and ignores invalid limits", () => {
    expect(clampedPercent(0.01, 0.02)).toBe(50);
    expect(clampedPercent(0.05, 0.02)).toBe(100);
    expect(clampedPercent(-1, 0.02)).toBe(0);
    expect(clampedPercent(1, 0)).toBe(0);
    expect(clampedPercent(Number.NaN, 1)).toBe(0);
  });

  it("warns from 80% of a limit and blocks at the limit", () => {
    expect(riskMeterTone(0.79, 1)).toBe("clear");
    expect(riskMeterTone(0.8, 1)).toBe("warning");
    expect(riskMeterTone(1, 1)).toBe("blocked");
  });
});

describe("equityPolyline", () => {
  it("needs at least two points", () => {
    expect(equityPolyline([{ timestamp: "t", equity: 1, drawdown: 0 }])).toBe("");
  });

  it("scales equity into the chart box, lowest at the bottom", () => {
    const points = [100, 150, 200].map((equity, index) => ({ timestamp: String(index), equity, drawdown: 0 }));
    expect(equityPolyline(points)).toBe("10.0,160.0 380.0,90.0 750.0,20.0");
  });

  it("draws a flat line when equity never changes", () => {
    const points = [100, 100].map((equity, index) => ({ timestamp: String(index), equity, drawdown: 0 }));
    expect(equityPolyline(points)).toBe("10.0,160.0 750.0,160.0");
  });
});
