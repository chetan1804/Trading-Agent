import type { StrategyInfo } from "../api/types";

export type BacktestForm = {
  mode: "single" | "walk_forward";
  symbol: string;
  strategy: string;
  /** Edited strategy parameters by name; the rest use the strategy's defaults. */
  parameters: Record<string, string>;
  bars: string;
  capital: string;
  commission: string;
  slippage: string;
  spread: string;
  stopLoss: string;
  takeProfit: string;
  modelType: string;
  modelVersion: string;
  buyThreshold: string;
  sellThreshold: string;
  trainingWindow: string;
  validationWindow: string;
  testWindow: string;
  stepSize: string;
  start: string;
  end: string;
  /** Run on illustrative synthetic bars instead of stored market data. */
  synthetic: boolean;
};

export const DEFAULT_BACKTEST_FORM: BacktestForm = {
  mode: "single",
  symbol: "RELIANCE.NS",
  strategy: "moving_average",
  parameters: {},
  bars: "120",
  capital: "100000",
  commission: "0.001",
  slippage: "5",
  spread: "2",
  stopLoss: "",
  takeProfit: "",
  modelType: "logistic_regression",
  modelVersion: "",
  buyThreshold: "0.65",
  sellThreshold: "0.35",
  trainingWindow: "60",
  validationWindow: "20",
  testWindow: "20",
  stepSize: "20",
  start: "",
  end: "",
  synthetic: false,
};

export function usesProbabilityThresholds(form: BacktestForm) {
  return (
    (form.mode === "single" && form.strategy === "registered_model") ||
    (form.mode === "walk_forward" && form.strategy === "ml_probability")
  );
}

export function thresholdsInvalid(form: BacktestForm) {
  return usesProbabilityThresholds(form) && Number(form.sellThreshold) >= Number(form.buyThreshold);
}

/** The API path and query string for a backtest run with these settings. */
export function backtestRequestPath(form: BacktestForm) {
  const params = new URLSearchParams({
    symbol: form.symbol.trim(),
    strategy_id: form.strategy,
    limit: form.bars,
    initial_cash: form.capital,
  });
  const parameters = Object.fromEntries(
    Object.entries(form.parameters)
      .filter(([, value]) => value.trim() !== "")
      .map(([name, value]) => [name, Number(value)]),
  );
  if (Object.keys(parameters).length) params.set("parameters", JSON.stringify(parameters));
  if (form.stopLoss) params.set("stop_loss_fraction", form.stopLoss);
  if (form.takeProfit) params.set("take_profit_fraction", form.takeProfit);
  if (form.synthetic) params.set("synthetic", "true");
  let endpoint = "/api/backtests/run";
  if (form.mode === "walk_forward") {
    endpoint = "/api/backtests/walk-forward";
    params.set("training_window", form.trainingWindow);
    params.set("validation_window", form.validationWindow);
    params.set("test_window", form.testWindow);
    params.set("step_size", form.stepSize);
    if (form.strategy === "ml_probability") {
      params.set("model_type", form.modelType);
      params.set("buy_threshold", form.buyThreshold);
      params.set("sell_threshold", form.sellThreshold);
    }
  } else {
    params.set("commission_rate", form.commission);
    params.set("slippage_bps", form.slippage);
    params.set("spread_bps", form.spread);
    if (form.strategy === "registered_model") {
      if (form.modelVersion.trim()) params.set("model_version", form.modelVersion.trim());
      params.set("buy_threshold", form.buyThreshold);
      params.set("sell_threshold", form.sellThreshold);
    }
    if (form.start) params.set("start_date", form.start);
    if (form.end) params.set("end_date", form.end);
  }
  return `${endpoint}?${params.toString()}`;
}

/** The strategies a backtest mode can evaluate, in the API's order. */
export function strategiesForMode(strategies: StrategyInfo[], mode: BacktestForm["mode"]) {
  return strategies.filter((strategy) => strategy.modes.includes(mode));
}

/**
 * Switch mode, keeping the strategy if the new mode can evaluate it and otherwise
 * picking the mode's first strategy. Before the list loads, fall back to moving average.
 */
export function withMode(form: BacktestForm, mode: BacktestForm["mode"], strategies: StrategyInfo[] | null): BacktestForm {
  const available = strategies ? strategiesForMode(strategies, mode) : [];
  const keep = available.some((strategy) => strategy.id === form.strategy);
  const strategy = keep ? form.strategy : (available[0]?.id ?? "moving_average");
  return withStrategy({ ...form, mode }, strategy);
}

/** Choose a strategy; a different strategy starts from its own default parameters. */
export function withStrategy(form: BacktestForm, strategy: string): BacktestForm {
  return strategy === form.strategy ? form : { ...form, strategy, parameters: {} };
}

/** "fast window 5 · slow window 15" for the parameters a run used. */
export function describeParameters(parameters: Record<string, number> | undefined) {
  return Object.entries(parameters ?? {})
    .map(([name, value]) => `${name.replace(/_/g, " ")} ${value}`)
    .join(" · ");
}
