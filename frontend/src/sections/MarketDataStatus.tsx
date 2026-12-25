import { useEffect, useState } from "react";

import { apiFetch, ensureOk, errorMessage } from "../api/client";
import type { BackgroundJob, MarketDataStatus } from "../api/types";
import { canSync, freshnessText, istDay, sourceLabel } from "../lib/marketData";

type SyncedSymbol = {
  status: string;
  stored: number;
  first_date: string | null;
  last_date: string | null;
  error: string | null;
};

async function fetchStatus(symbol: string) {
  const response = await apiFetch(`/api/market-data/status?symbol=${encodeURIComponent(symbol)}`);
  await ensureOk(response);
  return (await response.json()) as MarketDataStatus;
}

async function waitForJob(jobId: string, pollMs: number) {
  for (;;) {
    const response = await apiFetch(`/api/jobs/${encodeURIComponent(jobId)}`);
    await ensureOk(response);
    const job = (await response.json()) as BackgroundJob;
    if (job.status === "succeeded" || job.status === "failed") return job;
    await new Promise((resolve) => window.setTimeout(resolve, pollMs));
  }
}

function syncSummary(job: BackgroundJob) {
  if (job.status === "failed") return `Sync failed: ${job.error ?? "unknown error"}`;
  const [result] = ((job.result?.symbols as SyncedSymbol[] | undefined) ?? []);
  if (!result) return "Sync finished.";
  if (result.status !== "synced") return `Sync ${result.status.replace(/_/g, " ")}: ${result.error ?? ""}`;
  if (!result.stored || !result.first_date || !result.last_date) return "Sync finished: no completed sessions to store.";
  return `Synced ${result.stored} bars, ${istDay(result.first_date)} to ${istDay(result.last_date)}.`;
}

/** Where the symbol's stored bars come from and how fresh they are, with a Yahoo Finance sync. */
export function MarketDataStatusPanel({ symbol, debounceMs = 400, pollMs = 2000 }: { symbol: string; debounceMs?: number; pollMs?: number }) {
  const ticker = symbol.trim().toUpperCase();
  const [status, setStatus] = useState<MarketDataStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [syncing, setSyncing] = useState(false);
  const [syncMessage, setSyncMessage] = useState<string | null>(null);
  const [reloads, setReloads] = useState(0);

  useEffect(() => {
    setStatus(null);
    setError(null);
    setSyncMessage(null);
  }, [ticker]);

  useEffect(() => {
    if (!ticker) return;
    let current = true;
    const timer = window.setTimeout(() => {
      fetchStatus(ticker)
        .then((loaded) => {
          if (!current) return;
          setStatus(loaded);
          setError(null);
        })
        .catch((fetchError) => {
          if (current) setError(errorMessage(fetchError, "Market data status unavailable"));
        });
    }, reloads ? 0 : debounceMs);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [ticker, reloads, debounceMs]);

  const sync = async () => {
    setSyncing(true);
    setSyncMessage(null);
    setError(null);
    try {
      const response = await apiFetch("/api/market-data/sync", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ symbols: [ticker] }),
      });
      await ensureOk(response);
      const { job_id: jobId } = (await response.json()) as { job_id: string };
      setSyncMessage(syncSummary(await waitForJob(jobId, pollMs)));
      setReloads((count) => count + 1);
    } catch (syncError) {
      setError(errorMessage(syncError, "Sync failed"));
    } finally {
      setSyncing(false);
    }
  };

  if (!ticker) return null;
  const freshness = status?.freshness;
  return (
    <div className="market-data-status" aria-live="polite">
      <div className="market-data-status-heading">
        <span className="eyebrow">Market data · {ticker}</span>
        {status?.stored && status.delayed && <span className="delayed-tag">Delayed · end of day</span>}
      </div>
      {status?.stored && freshness ? <>
        <p>{sourceLabel(status.data_source ?? "")} · {status.bar_count.toLocaleString("en-IN")} daily bars · last bar {istDay(freshness.last_bar_date)}</p>
        <p className={freshness.stale ? "stale-text" : "research-muted"}>{freshnessText(freshness)}</p>
      </> : status && <p className="research-muted">
        No stored bars for {ticker}. {canSync(ticker) ? "Sync them from Yahoo Finance, or tick synthetic sample data below." : "Only .NS and .BO symbols can be synced; ingest bars or tick synthetic sample data below."}
      </p>}
      {canSync(ticker) && <button className="job-refresh-button" type="button" onClick={() => void sync()} disabled={syncing}>
        {syncing ? "Syncing…" : status?.stored ? "Refresh from Yahoo Finance" : "Sync from Yahoo Finance"}
      </button>}
      {syncMessage && <p className="research-muted">{syncMessage}</p>}
      {error && <p className="research-error">{error}</p>}
    </div>
  );
}
