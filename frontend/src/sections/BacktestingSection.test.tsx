import { render, screen } from "@testing-library/react";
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
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("switches to walk-forward settings and drops strategies it cannot evaluate", async () => {
    const user = userEvent.setup();
    render(<Harness initial={{ ...DEFAULT_BACKTEST_FORM, strategy: "buy_and_hold" }} />);

    await user.selectOptions(screen.getByLabelText("Evaluation"), "walk_forward");

    expect(screen.getByLabelText("Strategy")).toHaveValue("moving_average");
    expect(screen.getByLabelText("Training bars")).toBeInTheDocument();
    expect(screen.queryByLabelText("Commission rate")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Run walk-forward evaluation" })).toBeEnabled();
  });
});
