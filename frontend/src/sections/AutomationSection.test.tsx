import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { AutomationRun, StrategySchedule } from "../api/types";
import { fakeApi, sentBody } from "../test/fakeApi";
import { AutomationSection } from "./AutomationSection";

const strategies = {
  strategies: [
    { id: "momentum", name: "Momentum", description: "", kind: "rule", modes: ["single", "signals"], parameters: [] },
    { id: "ml", name: "ML model", description: "", kind: "model", modes: ["walk_forward"], parameters: [] },
  ],
};

const tcs: StrategySchedule = {
  id: "s1",
  symbol: "TCS.NS",
  strategy_id: "momentum",
  parameters: {},
  stop_loss_fraction: 0.02,
  take_profit_fraction: 0.05,
  enabled: true,
  created_at: "2027-01-01T00:00:00+00:00",
  updated_at: "2027-01-01T00:00:00+00:00",
  in_watchlist: false,
  note: "This symbol is not in MARKET_DATA_WATCHLIST",
};

const fillRun: AutomationRun = {
  id: "r2",
  kind: "fills",
  trigger: "refresh",
  status: "ran",
  reason: null,
  started_at: "2027-01-02T10:00:00+00:00",
  finished_at: "2027-01-02T10:00:01+00:00",
  symbols: ["TCS.NS"],
  summary: { symbols: 1, bars: 1, fills: 1, cancelled: 0, errors: 0 },
};

/** A fake API whose schedules and runs change as the section acts on them. */
function automationApi({ tradingEnabled = true, schedules = [tcs], runs = [fillRun] } = {}) {
  const state = { schedules: [...schedules], runs: [...runs] };
  const fetchMock = fakeApi({
    "/api/strategies": { body: strategies },
    "/api/automation-runs": () => ({ body: { count: state.runs.length, runs: state.runs } }),
    "/api/strategy-schedules/run": () => {
      state.runs = [{ ...fillRun, id: "r3", kind: "schedules", trigger: "manual", summary: { schedules: 1, orders_staged: 1, errors: 0 } }, ...state.runs];
      return { body: {} };
    },
    "/api/paper-trading/fill-from-bars": { body: {} },
    "/api/strategy-schedules/": ({ path, init }) => {
      const id = path.split("/").pop();
      if (init.method === "DELETE") state.schedules = state.schedules.filter((s) => s.id !== id);
      else state.schedules = state.schedules.map((s) => (s.id === id ? { ...s, ...JSON.parse(String(init.body)) } : s));
      return { status: init.method === "DELETE" ? 204 : 200, body: {} };
    },
    "/api/strategy-schedules": ({ init }) => {
      if (init.method === "POST") {
        const body = JSON.parse(String(init.body));
        if (state.schedules.some((s) => s.symbol === body.symbol && s.strategy_id === body.strategy_id)) {
          return { status: 409, body: { detail: `${body.symbol} already has a ${body.strategy_id} schedule; change that one` } };
        }
        state.schedules.push({ ...tcs, id: "s2", take_profit_fraction: null, in_watchlist: true, note: null, ...body });
        return { status: 201, body: {} };
      }
      return { body: { count: state.schedules.length, schedules: state.schedules, trading_enabled: tradingEnabled } };
    },
  });
  return fetchMock;
}

const scheduleTable = () => within(screen.getByRole("article", { name: "Strategy schedules" }));

describe("AutomationSection", () => {
  it("shows the schedules, that trading is on, and the recent runs", async () => {
    automationApi();
    render(<AutomationSection />);

    expect(await screen.findByText("Trading is on")).toBeInTheDocument();
    const row = (await scheduleTable().findByText("TCS.NS")).closest("tr")!;
    expect(within(row).getByText("2%")).toBeInTheDocument();
    expect(within(row).getByText("5%")).toBeInTheDocument();
    expect(within(row).getByText("Not refreshed")).toHaveAttribute("title", "This symbol is not in MARKET_DATA_WATCHLIST");
    expect(within(row).getByText("Active")).toBeInTheDocument();
    const runs = within(screen.getByRole("article", { name: "Recent automation runs" }));
    expect(runs.getByText("Fills")).toBeInTheDocument();
    expect(runs.getByText("1 bar · 1 fill · 0 cancelled")).toBeInTheDocument();
    // Only strategies that produce signals can be scheduled.
    const options = within(screen.getByLabelText("Strategy")).getAllByRole("option").map((o) => o.textContent);
    expect(options).toEqual(["Choose…", "Momentum"]);
  });

  it("says nothing runs while trading is off", async () => {
    automationApi({ tradingEnabled: false, schedules: [], runs: [] });
    render(<AutomationSection />);

    expect(await screen.findByText("Trading is off")).toBeInTheDocument();
    expect(screen.getByText(/ENABLE_TRADING=false: nothing runs or fills automatically/)).toBeInTheDocument();
    expect(screen.getByText(/No schedules yet/)).toBeInTheDocument();
    expect(screen.getByText(/No runs yet/)).toBeInTheDocument();
  });

  it("adds a schedule with percentages sent as fractions", async () => {
    const user = userEvent.setup();
    const fetchMock = automationApi();
    render(<AutomationSection />);
    await screen.findByRole("option", { name: "Momentum" });

    await user.type(screen.getByLabelText("Symbol"), "infy.ns");
    await user.selectOptions(screen.getByLabelText("Strategy"), "momentum");
    await user.clear(screen.getByLabelText("Stop-loss %"));
    await user.type(screen.getByLabelText("Stop-loss %"), "3");
    await user.type(screen.getByLabelText("Take-profit %"), "8");
    await user.click(screen.getByRole("button", { name: "Add schedule" }));

    expect(await scheduleTable().findByText("INFY.NS")).toBeInTheDocument();
    const posts = fetchMock.mock.calls.filter(([input, init]) => String(input) === "/api/strategy-schedules" && init?.method === "POST");
    expect(posts).toHaveLength(1);
    expect(JSON.parse(String(posts[0][1]?.body))).toEqual({
      symbol: "INFY.NS",
      strategy_id: "momentum",
      stop_loss_fraction: 0.03,
      take_profit_fraction: 0.08,
    });
    expect(screen.getByLabelText("Symbol")).toHaveValue("");
  });

  it("explains a form mistake without sending it, and shows the API's refusal", async () => {
    const user = userEvent.setup();
    const fetchMock = automationApi();
    render(<AutomationSection />);
    await screen.findByRole("option", { name: "Momentum" });

    await user.click(screen.getByRole("button", { name: "Add schedule" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Enter a symbol");
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);

    await user.type(screen.getByLabelText("Symbol"), "TCS.NS");
    await user.selectOptions(screen.getByLabelText("Strategy"), "momentum");
    await user.click(screen.getByRole("button", { name: "Add schedule" }));
    expect(await screen.findByText("TCS.NS already has a momentum schedule; change that one")).toBeInTheDocument();
  });

  it("pauses, resumes and removes a schedule", async () => {
    const user = userEvent.setup();
    const fetchMock = automationApi();
    render(<AutomationSection />);

    await user.click(await screen.findByRole("button", { name: "Pause momentum on TCS.NS" }));
    expect(await scheduleTable().findByText("Paused")).toBeInTheDocument();
    expect(sentBody(fetchMock, "/api/strategy-schedules/s1")).toEqual({ enabled: false });

    await user.click(screen.getByRole("button", { name: "Resume momentum on TCS.NS" }));
    expect(await scheduleTable().findByText("Active")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Remove momentum on TCS.NS" }));
    expect(await screen.findByText(/No schedules yet/)).toBeInTheDocument();
    const deletes = fetchMock.mock.calls.filter(([, init]) => init?.method === "DELETE").map(([input]) => String(input));
    expect(deletes).toEqual(["/api/strategy-schedules/s1"]);
  });

  it("runs the schedules and fills on request, then shows the new run", async () => {
    const user = userEvent.setup();
    const fetchMock = automationApi();
    render(<AutomationSection />);
    await screen.findByText("Trading is on");

    await user.click(screen.getByRole("button", { name: "Run schedules now" }));
    expect(await screen.findByText("1 schedule · 1 order staged")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Fill from bars now" }));

    const posts = fetchMock.mock.calls.filter(([, init]) => init?.method === "POST").map(([input]) => String(input));
    expect(posts).toEqual(["/api/strategy-schedules/run", "/api/paper-trading/fill-from-bars"]);
  });
});
