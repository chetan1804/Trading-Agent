import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";

import { DEFAULT_BACKTEST_FORM } from "../lib/backtest";
import type { BacktestForm } from "../lib/backtest";
import { fakeApi } from "../test/fakeApi";
import { BacktestingSection } from "./BacktestingSection";

function Harness({ initial = DEFAULT_BACKTEST_FORM }: { initial?: BacktestForm }) {
  const [form, setForm] = useState(initial);
  return <BacktestingSection form={form} onChange={setForm} />;
}

const strategies = {
  strategies: [
    {
      id: "moving_average", name: "Moving average crossover", description: "Crossover of two averages.", kind: "rule", modes: ["signals", "single", "walk_forward"],
      parameters: [
        { name: "fast_window", label: "Fast window (bars)", kind: "int", default: 20, minimum: 2, maximum: 200, description: "Bars in the fast average." },
        { name: "slow_window", label: "Slow window (bars)", kind: "int", default: 50, minimum: 3, maximum: 400, description: "Bars in the slow average." },
      ],
    },
    { id: "buy_and_hold", name: "Buy and hold", description: "The passive baseline.", kind: "rule", modes: ["single"], parameters: [] },
    { id: "rsi_reversion", name: "RSI mean reversion", description: "A strategy only the API knows about.", kind: "rule", modes: ["single"], parameters: [] },
    { id: "ml_probability", name: "ML probability", description: "Refit per fold.", kind: "model", modes: ["walk_forward"], parameters: [] },
  ],
};

const result = {
  symbol: "RELIANCE.NS",
  strategy_id: "moving_average",
  data_source: "synthetic",
  initial_cash: 100_000,
  ending_equity: 104_500,
  trade_count: 1,
  metrics: { total_return: 0.045, sharpe_ratio: 1.234, max_drawdown: -0.021 },
  comparison: { moving_average: { total_return: 0.045 }, buy_and_hold: { total_return: 0.03 } },
  equity_curve: [
    { timestamp: "2024-01-01T00:00:00Z", equity: 100_000, drawdown: 0 },
    { timestamp: "2024-01-02T00:00:00Z", equity: 104_500, drawdown: 0 },
  ],
  trades: [{ entry_time: "2024-01-01T00:00:00Z", exit_time: "2024-01-02T00:00:00Z", quantity: 10, entry_price: 2_400, exit_price: 2_850, pnl: 4_500, holding_bars: 1, exit_reason: "take_profit" }],
};

describe("BacktestingSection", () => {
  it("runs a backtest and shows its metrics, comparison and trades", async () => {
    const user = userEvent.setup();
    const fetchMock = fakeApi({ "/api/backtests/run": { body: result } });
    render(<Harness />);

    await user.click(screen.getByRole("button", { name: "Run backtest" }));

    expect(await screen.findByText("RELIANCE.NS results")).toBeInTheDocument();
    expect(screen.getByText("4.50%")).toBeInTheDocument();
    expect(screen.getByText("1.23")).toBeInTheDocument();
    expect(screen.getByText("Buy & hold 3.00%")).toBeInTheDocument();
    expect(screen.getByText("take profit")).toBeInTheDocument();
    expect(screen.getByText(/Synthetic sample data is illustrative/)).toBeInTheDocument();
    const backtestCall = fetchMock.mock.calls.find(([input]) => String(input).startsWith("/api/backtests/run"));
    expect(String(backtestCall?.[0])).toContain("symbol=RELIANCE.NS");
    expect(String(backtestCall?.[0])).not.toContain("synthetic");
  });

  it("labels stored bars as delayed and warns when they are stale", async () => {
    const user = userEvent.setup();
    fakeApi({
      "/api/backtests/run": {
        body: {
          ...result,
          data_source: "yahoo",
          delayed: true,
          freshness: { last_bar_at: "2026-12-21T03:45:00+00:00", last_bar_date: "2026-12-21", last_completed_session: "2026-12-24", sessions_behind: 3, stale: true },
        },
      },
    });
    render(<Harness />);

    await user.click(screen.getByRole("button", { name: "Run backtest" }));

    expect(await screen.findByText(/Yahoo Finance data · delayed, end of day/)).toBeInTheDocument();
    expect(screen.getByText(/3 sessions behind/)).toBeInTheDocument();
    expect(screen.queryByText(/Synthetic sample data is illustrative/)).not.toBeInTheDocument();
  });

  it("sends synthetic=true when synthetic sample data is ticked", async () => {
    const user = userEvent.setup();
    const fetchMock = fakeApi({ "/api/backtests/run": { body: result } });
    render(<Harness />);

    await user.click(screen.getByLabelText("Use synthetic sample data instead of stored market data"));
    await user.click(screen.getByRole("button", { name: "Run backtest" }));

    await screen.findByText("RELIANCE.NS results");
    const backtestCall = fetchMock.mock.calls.find(([input]) => String(input).startsWith("/api/backtests/run"));
    expect(String(backtestCall?.[0])).toContain("synthetic=true");
  });

  it("shows the API's reason when a backtest is refused", async () => {
    const user = userEvent.setup();
    fakeApi({ "/api/backtests/run": { status: 404, body: { detail: "no active registered model" } } });
    render(<Harness />);

    await user.click(screen.getByRole("button", { name: "Run backtest" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Backtest unavailable: no active registered model");
  });

  it("blocks a run when the sell probability is not below the buy probability", async () => {
    const user = userEvent.setup();
    const fetchMock = fakeApi({});
    render(<Harness initial={{ ...DEFAULT_BACKTEST_FORM, strategy: "registered_model" }} />);

    const sell = screen.getByLabelText("Sell probability");
    await user.clear(sell);
    await user.type(sell, "0.7");

    expect(screen.getByRole("alert")).toHaveTextContent("Sell probability must be lower than buy probability.");
    expect(screen.getByRole("button", { name: "Run backtest" })).toBeDisabled();
    expect(fetchMock.mock.calls.filter(([input]) => String(input).startsWith("/api/backtests"))).toEqual([]);
  });

  it("offers the strategies the API lists for each mode", async () => {
    const user = userEvent.setup();
    fakeApi({ "/api/strategies": { body: strategies } });
    render(<Harness />);

    const select = screen.getByLabelText("Strategy");
    expect(await within(select).findByRole("option", { name: "RSI mean reversion" })).toBeInTheDocument();
    expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual(["Moving average crossover", "Buy and hold", "RSI mean reversion"]);
    expect(screen.getByText("Crossover of two averages.")).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Evaluation"), "walk_forward");
    expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual(["Moving average crossover", "ML probability"]);
  });

  it("says when the strategy list cannot be loaded and keeps the current strategy", async () => {
    fakeApi({ "/api/strategies": { status: 503, body: { detail: "service starting" } } });
    render(<Harness />);

    expect(await screen.findByText("Strategy list unavailable: service starting")).toBeInTheDocument();
    expect(screen.getByLabelText("Strategy")).toHaveValue("moving_average");
  });

  it("edits a strategy's parameters, sends them, and labels the result with them", async () => {
    const user = userEvent.setup();
    const fetchMock = fakeApi({
      "/api/strategies": { body: strategies },
      "/api/backtests/run": { body: { ...result, parameters: { fast_window: 5, slow_window: 50 } } },
    });
    render(<Harness />);

    const fast = await screen.findByLabelText("Fast window (bars)");
    expect(fast).toHaveValue(20);
    expect(screen.getByLabelText("Slow window (bars)")).toHaveAttribute("max", "400");
    expect(screen.queryByRole("button", { name: "Reset to defaults" })).not.toBeInTheDocument();
    await user.clear(fast);
    await user.type(fast, "5");
    await user.click(screen.getByRole("button", { name: "Run backtest" }));

    expect(await screen.findByText(/moving average \(fast window 5 · slow window 50\)/)).toBeInTheDocument();
    const backtestCall = fetchMock.mock.calls.find(([input]) => String(input).startsWith("/api/backtests/run"));
    const sent = new URLSearchParams(String(backtestCall?.[0]).split("?")[1]);
    expect(JSON.parse(sent.get("parameters") ?? "{}")).toEqual({ fast_window: 5 });

    await user.click(screen.getByRole("button", { name: "Reset to defaults" }));
    expect(screen.getByLabelText("Fast window (bars)")).toHaveValue(20);
  });

  it("drops edited parameters when another strategy is chosen", async () => {
    const user = userEvent.setup();
    fakeApi({ "/api/strategies": { body: strategies } });
    render(<Harness initial={{ ...DEFAULT_BACKTEST_FORM, parameters: { fast_window: "5" } }} />);
    expect(await screen.findByLabelText("Fast window (bars)")).toHaveValue(5);

    await user.selectOptions(screen.getByLabelText("Strategy"), "buy_and_hold");
    expect(screen.queryByRole("group", { name: "Strategy parameters" })).not.toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Strategy"), "moving_average");
    expect(screen.getByLabelText("Fast window (bars)")).toHaveValue(20);
  });

  it("shows the default moving average beside a customised one in walk-forward folds", async () => {
    const user = userEvent.setup();
    const fold = { fold: 1, test_start: "2024-03-01T00:00:00Z", test_end: "2024-03-20T00:00:00Z", metrics: { total_return: 0.05 } };
    const walkForward = (comparison: object) => ({
      symbol: "RELIANCE.NS", strategy_id: "moving_average", data_source: "synthetic", fold_count: 1, summary: {},
      folds: [{ ...fold, comparison }],
    });
    fakeApi({ "/api/backtests/walk-forward": { body: walkForward({ moving_average: { total_return: 0.01 }, buy_and_hold: { total_return: 0.02 } }) } });
    render(<Harness initial={{ ...DEFAULT_BACKTEST_FORM, mode: "walk_forward" }} />);

    await user.click(screen.getByRole("button", { name: "Run walk-forward evaluation" }));

    expect(await screen.findByRole("columnheader", { name: "Moving average" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "1.00%" })).toBeInTheDocument();
  });

  it("switches to walk-forward settings and drops strategies it cannot evaluate", async () => {
    const user = userEvent.setup();
    fakeApi({ "/api/strategies": { body: strategies } });
    render(<Harness initial={{ ...DEFAULT_BACKTEST_FORM, strategy: "buy_and_hold" }} />);
    await screen.findByRole("option", { name: "Buy and hold" });

    await user.selectOptions(screen.getByLabelText("Evaluation"), "walk_forward");

    expect(screen.getByLabelText("Strategy")).toHaveValue("moving_average");
    expect(screen.getByLabelText("Training bars")).toBeInTheDocument();
    expect(screen.queryByLabelText("Commission rate")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Run walk-forward evaluation" })).toBeEnabled();
  });
});
