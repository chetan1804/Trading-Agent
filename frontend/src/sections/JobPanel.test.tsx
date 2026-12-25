import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { DEFAULT_BACKTEST_FORM } from "../lib/backtest";
import { DEFAULT_RESEARCH_INPUTS } from "../lib/research";
import { fakeApi, sentBody } from "../test/fakeApi";
import { JobPanel } from "./JobPanel";

describe("JobPanel", () => {
  it("queues a research job with the research inputs and shows the finished result", async () => {
    const user = userEvent.setup();
    const fetchMock = fakeApi({
      "/api/jobs/job-1": { body: { id: "job-1", status: "succeeded", payload: {}, result: { summary: "done" } } },
      "/api/jobs": { body: { job_id: "job-1" } },
    });
    render(<JobPanel researchInputs={{ ...DEFAULT_RESEARCH_INPUTS, symbol: "TCS.NS", news: "Order win" }} backtestForm={DEFAULT_BACKTEST_FORM} />);

    await user.click(screen.getByRole("button", { name: "Queue job" }));

    expect(await screen.findByText("Polling stopped")).toBeInTheDocument();
    expect(screen.getByText(/"summary": "done"/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Refresh status" })).toBeDisabled();
    expect(sentBody(fetchMock, "/api/jobs")).toEqual({
      type: "ai_research",
      symbol: "TCS.NS",
      market_snapshot: {},
      news: ["Order win"],
      documents: [],
    });
  });

  it("queues a backtest job with the backtest form's symbol, bars and capital", async () => {
    const user = userEvent.setup();
    const fetchMock = fakeApi({
      "/api/jobs/job-2": { body: { id: "job-2", status: "failed", payload: {}, error: "worker unavailable" } },
      "/api/jobs": { body: { job_id: "job-2" } },
    });
    render(<JobPanel researchInputs={DEFAULT_RESEARCH_INPUTS} backtestForm={{ ...DEFAULT_BACKTEST_FORM, symbol: "INFY.NS", bars: "200", capital: "50000" }} />);

    await user.selectOptions(screen.getByLabelText("Job type"), "backtest");
    await user.click(screen.getByRole("button", { name: "Queue job" }));

    expect(await screen.findByText("worker unavailable")).toBeInTheDocument();
    expect(sentBody(fetchMock, "/api/jobs")).toEqual({ type: "backtest", symbol: "INFY.NS", limit: 200, initial_cash: 50000, synthetic: true });
  });
});
