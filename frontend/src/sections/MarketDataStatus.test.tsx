import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { fakeApi, sentBody } from "../test/fakeApi";
import { MarketDataStatusPanel } from "./MarketDataStatus";

const missing = { symbol: "TCS.NS", stored: false, bar_count: 0, first_bar_at: null, data_source: null, delayed: null, freshness: null };
const stored = {
  symbol: "TCS.NS",
  stored: true,
  bar_count: 6048,
  first_bar_at: "2002-08-12T03:45:00+00:00",
  data_source: "yahoo",
  delayed: true,
  freshness: { last_bar_at: "2026-12-24T03:45:00+00:00", last_bar_date: "2026-12-24", last_completed_session: "2026-12-24", sessions_behind: 0, stale: false },
};

describe("MarketDataStatusPanel", () => {
  it("shows the source, the delay and the last bar of stored data", async () => {
    fakeApi({ "/api/market-data/status": { body: stored } });
    render(<MarketDataStatusPanel symbol=" tcs.ns " debounceMs={0} />);

    expect(await screen.findByText("Yahoo Finance · 6,048 daily bars · last bar 24 Dec 2026")).toBeInTheDocument();
    expect(screen.getByText("Delayed · end of day")).toBeInTheDocument();
    expect(screen.getByText("Up to date with the last completed session.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Refresh from Yahoo Finance" })).toBeInTheDocument();
  });

  it("syncs a symbol with no stored bars and shows the result", async () => {
    const user = userEvent.setup();
    let synced = false;
    let polls = 0;
    const fetchMock = fakeApi({
      "/api/market-data/status": () => ({ body: synced ? stored : missing }),
      "/api/market-data/sync": { status: 202, body: { job_id: "job-1", status: "queued" } },
      "/api/jobs/job-1": () => {
        polls += 1;
        if (polls < 2) return { body: { id: "job-1", status: "running", payload: {} } };
        synced = true;
        return {
          body: {
            id: "job-1",
            status: "succeeded",
            payload: {},
            result: { symbols: [{ symbol: "TCS.NS", status: "synced", stored: 6048, first_date: "2002-08-12", last_date: "2026-12-24", error: null }] },
          },
        };
      },
    });
    render(<MarketDataStatusPanel symbol="TCS.NS" debounceMs={0} pollMs={0} />);

    expect(await screen.findByText(/No stored bars for TCS.NS/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Sync from Yahoo Finance" }));

    expect(await screen.findByText("Synced 6048 bars, 12 Aug 2002 to 24 Dec 2026.")).toBeInTheDocument();
    expect(await screen.findByText(/6,048 daily bars/)).toBeInTheDocument();
    expect(sentBody(fetchMock, "/api/market-data/sync")).toEqual({ symbols: ["TCS.NS"] });
    expect(polls).toBe(2);
  });

  it("reports a failed sync", async () => {
    const user = userEvent.setup();
    fakeApi({
      "/api/market-data/status": { body: missing },
      "/api/market-data/sync": { status: 202, body: { job_id: "job-2" } },
      "/api/jobs/job-2": { body: { id: "job-2", status: "failed", payload: {}, error: "TCS.NS: Yahoo Finance kept failing" } },
    });
    render(<MarketDataStatusPanel symbol="TCS.NS" debounceMs={0} pollMs={0} />);

    await user.click(await screen.findByRole("button", { name: "Sync from Yahoo Finance" }));

    expect(await screen.findByText("Sync failed: TCS.NS: Yahoo Finance kept failing")).toBeInTheDocument();
  });

  it("offers no sync for symbols without an exchange suffix", async () => {
    fakeApi({ "/api/market-data/status": { body: { ...missing, symbol: "DEMO" } } });
    render(<MarketDataStatusPanel symbol="DEMO" debounceMs={0} />);

    expect(await screen.findByText(/Only .NS and .BO symbols can be synced/)).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("warns when the stored bars are behind", async () => {
    fakeApi({
      "/api/market-data/status": {
        body: { ...stored, freshness: { ...stored.freshness, last_bar_date: "2026-12-21", sessions_behind: 3, stale: true } },
      },
    });
    render(<MarketDataStatusPanel symbol="TCS.NS" debounceMs={0} />);

    expect(await screen.findByText("3 sessions behind: the last completed session was 24 Dec 2026.")).toHaveClass("stale-text");
  });
});
