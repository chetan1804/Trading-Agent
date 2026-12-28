import { describe, expect, it } from "vitest";

import type { StrategyInfo } from "../api/types";
import { DEFAULT_BACKTEST_FORM, backtestRequestPath, describeParameters, strategiesForMode, thresholdsInvalid, withMode, withStrategy } from "./backtest";

const info = (id: string, modes: StrategyInfo["modes"]): StrategyInfo => ({ id, name: id, description: "", kind: "rule", modes, parameters: [] });
const STRATEGIES = [info("moving_average", ["single", "walk_forward", "signals"]), info("buy_and_hold", ["single"]), info("registered_model", ["single"]), info("ml_probability", ["walk_forward"])];

function query(path: string) {
  const [endpoint, search] = path.split("?");
  return { endpoint, params: Object.fromEntries(new URLSearchParams(search)) };
}

describe("backtestRequestPath", () => {
  it("asks for synthetic bars only when the form says so", () => {
    expect(query(backtestRequestPath(DEFAULT_BACKTEST_FORM)).params.synthetic).toBeUndefined();
    const single = query(backtestRequestPath({ ...DEFAULT_BACKTEST_FORM, synthetic: true }));
    const walkForward = query(backtestRequestPath({ ...DEFAULT_BACKTEST_FORM, mode: "walk_forward", synthetic: true }));
    expect(single.params.synthetic).toBe("true");
    expect(walkForward.params.synthetic).toBe("true");
  });

  it("sends costs, and no optional fields, for a default single-window run", () => {
    const { endpoint, params } = query(backtestRequestPath({ ...DEFAULT_BACKTEST_FORM, symbol: " TCS.NS " }));
    expect(endpoint).toBe("/api/backtests/run");
    expect(params).toEqual({
      symbol: "TCS.NS",
      strategy_id: "moving_average",
      limit: "120",
      initial_cash: "100000",
      commission_rate: "0.001",
      slippage_bps: "5",
      spread_bps: "2",
    });
  });

  it("adds protective exits, dates and model settings when given", () => {
    const { params } = query(
      backtestRequestPath({
        ...DEFAULT_BACKTEST_FORM,
        strategy: "registered_model",
        modelVersion: " v7 ",
        stopLoss: "0.05",
        takeProfit: "0.1",
        start: "2024-01-01",
        end: "2024-06-30",
      }),
    );
    expect(params).toMatchObject({
      stop_loss_fraction: "0.05",
      take_profit_fraction: "0.1",
      model_version: "v7",
      buy_threshold: "0.65",
      sell_threshold: "0.35",
      start_date: "2024-01-01",
      end_date: "2024-06-30",
    });
  });

  it("uses the walk-forward endpoint with windows and no single-window costs", () => {
    const form = { ...withMode(DEFAULT_BACKTEST_FORM, "walk_forward", STRATEGIES), strategy: "ml_probability", modelType: "random_forest" };
    const { endpoint, params } = query(backtestRequestPath(form));
    expect(endpoint).toBe("/api/backtests/walk-forward");
    expect(params).toMatchObject({
      training_window: "60",
      validation_window: "20",
      test_window: "20",
      step_size: "20",
      model_type: "random_forest",
      buy_threshold: "0.65",
      sell_threshold: "0.35",
    });
    expect(params).not.toHaveProperty("commission_rate");
    expect(params).not.toHaveProperty("start_date");
  });
});

describe("strategy parameters", () => {
  it("sends edited parameters as one JSON object and leaves blank ones to their defaults", () => {
    expect(query(backtestRequestPath(DEFAULT_BACKTEST_FORM)).params.parameters).toBeUndefined();
    const form = { ...DEFAULT_BACKTEST_FORM, parameters: { fast_window: "5", slow_window: " " } };
    expect(JSON.parse(query(backtestRequestPath(form)).params.parameters)).toEqual({ fast_window: 5 });
    const walkForward = { ...form, mode: "walk_forward" as const, parameters: { oversold: "27.5" } };
    expect(JSON.parse(query(backtestRequestPath(walkForward)).params.parameters)).toEqual({ oversold: 27.5 });
  });

  it("starts a newly chosen strategy from its defaults", () => {
    const form = { ...DEFAULT_BACKTEST_FORM, parameters: { fast_window: "5" } };
    expect(withStrategy(form, "moving_average")).toBe(form);
    expect(withStrategy(form, "rsi_reversion")).toEqual({ ...form, strategy: "rsi_reversion", parameters: {} });
    expect(withMode(form, "walk_forward", STRATEGIES).parameters).toEqual({ fast_window: "5" });
    expect(withMode({ ...form, strategy: "buy_and_hold" }, "walk_forward", STRATEGIES).parameters).toEqual({});
  });

  it("describes the parameters a run used", () => {
    expect(describeParameters({ fast_window: 5, slow_window: 15 })).toBe("fast window 5 · slow window 15");
    expect(describeParameters(undefined)).toBe("");
  });
});

describe("withMode", () => {
  it("keeps a strategy the new mode supports and otherwise picks the mode's first", () => {
    const form = { ...DEFAULT_BACKTEST_FORM, strategy: "buy_and_hold" };
    expect(withMode(form, "walk_forward", STRATEGIES).strategy).toBe("moving_average");
    expect(withMode(form, "single", STRATEGIES).strategy).toBe("buy_and_hold");
    const ml = { ...DEFAULT_BACKTEST_FORM, mode: "walk_forward" as const, strategy: "ml_probability" };
    expect(withMode(ml, "walk_forward", STRATEGIES).strategy).toBe("ml_probability");
    expect(withMode(ml, "single", [info("buy_and_hold", ["single"])]).strategy).toBe("buy_and_hold");
  });

  it("falls back to moving average before the strategy list has loaded", () => {
    expect(withMode({ ...DEFAULT_BACKTEST_FORM, strategy: "buy_and_hold" }, "walk_forward", null).strategy).toBe("moving_average");
  });
});

describe("strategiesForMode", () => {
  it("lists only the strategies a mode can evaluate, in the API's order", () => {
    expect(strategiesForMode(STRATEGIES, "walk_forward").map((strategy) => strategy.id)).toEqual(["moving_average", "ml_probability"]);
  });
});

describe("thresholdsInvalid", () => {
  it("rejects a sell probability at or above the buy probability for model strategies", () => {
    const model = { ...DEFAULT_BACKTEST_FORM, strategy: "registered_model" };
    expect(thresholdsInvalid({ ...model, buyThreshold: "0.6", sellThreshold: "0.6" })).toBe(true);
    expect(thresholdsInvalid({ ...model, buyThreshold: "0.6", sellThreshold: "0.4" })).toBe(false);
  });

  it("ignores thresholds for strategies that do not use them", () => {
    expect(thresholdsInvalid({ ...DEFAULT_BACKTEST_FORM, buyThreshold: "0.1", sellThreshold: "0.9" })).toBe(false);
  });
});
