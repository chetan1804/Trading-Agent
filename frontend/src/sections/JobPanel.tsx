import { useEffect, useState } from "react";
import type { FormEvent } from "react";

import { apiFetch, ensureOk, errorMessage } from "../api/client";
import type { BackgroundJob } from "../api/types";
import type { BacktestForm } from "../lib/backtest";
import { researchPayload } from "../lib/research";
import type { ResearchInputs } from "../lib/research";

const POLL_INTERVAL_MS = 2000;

export function JobPanel({ researchInputs, backtestForm }: { researchInputs: ResearchInputs; backtestForm: BacktestForm }) {
  const [jobType, setJobType] = useState("ai_research");
  const [jobId, setJobId] = useState("");
  const [job, setJob] = useState<BackgroundJob | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [polling, setPolling] = useState(false);

  const submitJob = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setLoading(true);
    setError(null);
    try {
      const body =
        jobType === "ai_research"
          ? { type: jobType, ...researchPayload(researchInputs) }
          : {
              type: jobType,
              symbol: backtestForm.symbol.trim(),
              limit: Number(backtestForm.bars),
              initial_cash: Number(backtestForm.capital),
              // The worker has no database access, so backtest jobs use synthetic bars.
              synthetic: true,
            };
      const response = await apiFetch("/api/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      await ensureOk(response);
      const created = (await response.json()) as { job_id: string };
      setJobId(created.job_id);
      setJob({ id: created.job_id, status: "queued", payload: body });
    } catch (fetchError) {
      setError(errorMessage(fetchError, "Job submission failed"));
      setJob(null);
    } finally {
      setLoading(false);
    }
  };

  const refreshJob = async (showLoading = true) => {
    if (!jobId.trim()) return;
    if (showLoading) setLoading(true);
    else setPolling(true);
    setError(null);
    try {
      const response = await apiFetch(`/api/jobs/${encodeURIComponent(jobId.trim())}`);
      await ensureOk(response);
      setJob((await response.json()) as BackgroundJob);
    } catch (fetchError) {
      setError(errorMessage(fetchError, "Job status request failed"));
    } finally {
      if (showLoading) setLoading(false);
      else setPolling(false);
    }
  };

  useEffect(() => {
    if (!jobId || job?.status === "succeeded" || job?.status === "failed") return;
    const timer = window.setInterval(() => void refreshJob(false), POLL_INTERVAL_MS);
    void refreshJob(false);
    return () => window.clearInterval(timer);
  }, [jobId, job?.status]);

  const finished = job?.status === "succeeded" || job?.status === "failed";

  return (
    <article className="panel job-panel" aria-live="polite">
      <div className="panel-heading"><div><p className="eyebrow">Redis worker</p><h3>Background research job</h3></div><span className={`monitoring-status ${job?.status ?? "unavailable"}`}>{job?.status ?? "idle"}</span></div>
      <form className="job-form" onSubmit={submitJob}>
        <label>Job type<select value={jobType} onChange={(event) => setJobType(event.target.value)}><option value="ai_research">AI research summary</option><option value="backtest">Synthetic moving-average backtest</option></select></label>
        <button className="refresh-button" type="submit" disabled={loading}>Queue job</button>
      </form>
      {error && <p className="research-error" role="alert">{error}</p>}
      {job ? <>
        <div className="job-status">
          <span>Job ID</span><strong>{job.id}</strong>
          <span>State</span><strong className={`job-state-text ${job.status}`}>{job.status}</strong>
        </div>
        <div className="job-controls">
          <span className={polling ? "job-polling active" : "job-polling"}>
            {polling ? "Checking status…" : finished ? "Polling stopped" : "Auto-refresh every 2 seconds"}
          </span>
          <button className="job-refresh-button" type="button" onClick={() => void refreshJob(true)} disabled={loading || finished}>
            {loading ? "Refreshing…" : "Refresh status"}
          </button>
        </div>
        {job.error && <p className="research-error">{job.error}</p>}
        {job.result && <pre className="job-result">{JSON.stringify(job.result, null, 2)}</pre>}
      </> : <p className="research-muted">Queue a bounded research or historical simulation job.</p>}
      <p className="research-footnote">Jobs use the Redis worker in Compose and remain informational. They cannot place or approve paper/live orders.</p>
    </article>
  );
}
