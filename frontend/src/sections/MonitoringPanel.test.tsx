import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { MonitoringPayload } from "../api/types";
import { MonitoringPanel } from "./MonitoringPanel";

const base: MonitoringPayload = { status: "ok", alerts: ["No active monitoring alerts."], model: { status: "collecting" } };

describe("MonitoringPanel watchlist", () => {
  it("shows each watchlist symbol's freshness and last refresh", () => {
    render(
      <MonitoringPanel
        error={null}
        monitoring={{
          ...base,
          alerts: ["Market data for INFY.NS is 2 sessions behind (last bar 2026-12-18)."],
          market_data: {
            status: "warning",
            watchlist: ["TCS.NS", "INFY.NS"],
            due_session: "2026-12-22",
            last_refresh: { session: "2026-12-22", attempted_session: "2026-12-22", attempted_at: "2026-12-22T11:30:00+00:00", succeeded: true, error: null },
            symbols: [
              { symbol: "TCS.NS", stored: true, last_bar_date: "2026-12-22", sessions_behind: 0, stale: false, refresh_status: "synced", refresh_error: null },
              { symbol: "INFY.NS", stored: true, last_bar_date: "2026-12-18", sessions_behind: 2, stale: true, refresh_status: "unavailable", refresh_error: "Yahoo kept failing" },
            ],
          },
        }}
      />,
    );

    expect(screen.getByText("Market data watchlist")).toBeInTheDocument();
    expect(screen.getByText(/Last refreshed for the 22 Dec 2026 session/)).toBeInTheDocument();
    const infy = screen.getByRole("row", { name: /INFY.NS/ });
    expect(within(infy).getByText("2")).toHaveClass("stale-text");
    expect(within(infy).getByText("unavailable")).toHaveAttribute("title", "Yahoo kept failing");
    expect(screen.getByText(/INFY.NS is 2 sessions behind/)).toBeInTheDocument();
  });

  it("says how to turn the refresh on when it is disabled", () => {
    render(<MonitoringPanel error={null} monitoring={{ ...base, market_data: { status: "disabled", watchlist: [], due_session: null, last_refresh: null, symbols: [] } }} />);

    expect(screen.getByText(/set MARKET_DATA_WATCHLIST/)).toBeInTheDocument();
    expect(screen.queryByText("Market data watchlist")).not.toBeInTheDocument();
  });
});
