import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import App from "./App";
import { API_KEY_STORAGE } from "./api/client";
import type { DashboardPayload } from "./api/types";
import { fakeApi } from "./test/fakeApi";

const overview: DashboardPayload = {
  status: "ok",
  portfolio: {
    cash: 75_000,
    positions: { "RELIANCE.NS": 10 },
    last_prices: { "RELIANCE.NS": 2_500 },
    realized_pnl: 1_200,
    net_pnl: -300,
    total_value: 100_000,
    exposure: 25_000,
  },
  performance: { total_return: 0.0123, realized_pnl: 1_200, unrealized_pnl: -1_500, final_equity: 100_000, win_rate: 0.5, profit_factor: 1.25 },
  execution: { open_orders: 2, filled_orders: 5, stale_orders: 1, recent_fills: [] },
  risk: {
    status: "blocked",
    new_exposure_allowed: false,
    daily_pnl: -2_100,
    daily_pnl_basis: "realized",
    daily_loss_fraction: 0.021,
    max_daily_loss_fraction: 0.02,
    drawdown_fraction: 0.05,
    max_drawdown_fraction: 0.15,
    exposure: 25_000,
    exposure_fraction: 0.25,
    max_portfolio_exposure_fraction: 0.8,
    pending_buy_cost: 0,
    open_positions: 1,
    pending_buy_positions: 0,
    max_open_positions: 10,
    reasons: ["daily loss limit reached"],
  },
};

const monitoring = { status: "ok", alerts: ["feature drift: rsi_14"], model: { status: "warning", model_version: "lr-v3", observation_count: 40, labeled_count: 30, accuracy: 0.6 } };

describe("App", () => {
  it("shows the account, risk and monitoring overviews from the API", async () => {
    fakeApi({ "/api/dashboard/overview": { body: overview }, "/api/monitoring/overview": { body: monitoring } });
    render(<App />);

    const summary = screen.getByRole("region", { name: "Account summary" });
    expect(await within(summary).findByText("₹1,00,000.00")).toBeInTheDocument();
    expect(within(summary).getByText("-₹300.00")).toHaveClass("negative-text");
    expect(screen.getByText("RELIANCE.NS")).toBeInTheDocument();
    expect(screen.getByText("₹25,000.00", { selector: "td" })).toBeInTheDocument();
    expect(screen.getByText("New exposure is blocked")).toBeInTheDocument();
    expect(screen.getByText("daily loss limit reached")).toBeInTheDocument();
    expect(screen.getByText("1.23%")).toHaveClass("positive-text");
    expect(await screen.findByText("lr-v3")).toBeInTheDocument();
    expect(screen.getByText("feature drift: rsi_14")).toBeInTheDocument();
    expect(screen.getByText(/^Updated .* IST$/)).toBeInTheDocument();
  });

  it("explains when the API cannot be reached", async () => {
    fakeApi({ "/api/": { status: 503 } });
    render(<App />);

    const notice = (await screen.findByText("Dashboard data unavailable")).closest("[role=alert]");
    expect(notice).toHaveTextContent("API returned 503");
    expect(await screen.findByText("Automation data unavailable: API returned 503")).toBeInTheDocument();
    expect(screen.getByText("Monitoring data unavailable: API returned 503")).toBeInTheDocument();
  });

  it("asks for an API key on 401, then retries with the key and can forget it", async () => {
    const user = userEvent.setup();
    const fetchMock = fakeApi({
      "/api/dashboard/overview": ({ headers }) => (headers.get("X-API-Key") === "the-right-key" ? { body: overview } : { status: 401 }),
      "/api/monitoring/overview": ({ headers }) => (headers.get("X-API-Key") === "the-right-key" ? { body: monitoring } : { status: 401 }),
    });
    render(<App />);

    expect(await screen.findByText("API key required")).toBeInTheDocument();
    expect(screen.queryByText("Dashboard data unavailable")).not.toBeInTheDocument();
    const useKey = screen.getByRole("button", { name: "Use key" });
    expect(useKey).toBeDisabled();

    await user.type(screen.getByLabelText("API key"), "  the-right-key ");
    await user.click(useKey);

    expect(await screen.findByText("lr-v3")).toBeInTheDocument();
    expect(screen.queryByText("API key required")).not.toBeInTheDocument();
    expect(window.sessionStorage.getItem(API_KEY_STORAGE)).toBe("the-right-key");
    const lastCall = fetchMock.mock.calls[fetchMock.mock.calls.length - 1];
    expect(new Headers(lastCall[1]?.headers).get("X-API-Key")).toBe("the-right-key");

    await user.click(screen.getByRole("button", { name: "Forget API key" }));
    expect(window.sessionStorage.getItem(API_KEY_STORAGE)).toBeNull();
    expect(await screen.findByText("API key required")).toBeInTheDocument();
  });

  it("links every dashboard section from the sidebar", () => {
    fakeApi({});
    render(<App />);
    const nav = screen.getByRole("navigation", { name: "Main navigation" });
    const targets = within(nav).getAllByRole("link").map((link) => link.getAttribute("href"));
    expect(targets).toEqual(["#overview", "#portfolio", "#execution", "#automation", "#backtesting", "#research"]);
    for (const target of targets) expect(document.querySelector(target!)).not.toBeNull();
  });
});
