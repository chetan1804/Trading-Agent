import { useState } from "react";
import type { FormEvent } from "react";

import { apiFetch, ensureOk, errorMessage } from "../api/client";
import type { StrategySchedule } from "../api/types";
import { useAutomation } from "../hooks/useAutomation";
import { useStrategies } from "../hooks/useStrategies";
import { DEFAULT_SCHEDULE_FORM, fractionPercent, istDateTime, runSummary, scheduleBody } from "../lib/automation";
import type { ScheduleForm } from "../lib/automation";

const KIND_LABELS = { schedules: "Strategy runs", fills: "Fills" } as const;

async function send(path: string, method: string, body?: unknown) {
  const response = await apiFetch(path, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  await ensureOk(response);
}

export function AutomationSection() {
  const { schedules, runs, error, reload } = useAutomation();
  const { strategies } = useStrategies();
  const [form, setForm] = useState<ScheduleForm>(DEFAULT_SCHEDULE_FORM);
  const [actionError, setActionError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const signalStrategies = (strategies ?? []).filter((strategy) => strategy.modes.includes("signals"));
  const tradingEnabled = schedules?.trading_enabled;

  const act = async (action: () => Promise<void>, fallback: string) => {
    setBusy(true);
    setActionError(null);
    try {
      await action();
    } catch (actionFailure) {
      setActionError(errorMessage(actionFailure, fallback));
    } finally {
      setBusy(false);
      await reload();
    }
  };

  const addSchedule = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const { body, error: formError } = scheduleBody(form);
    if (!body) {
      setActionError(formError ?? "Check the schedule");
      return;
    }
    void act(async () => {
      await send("/api/strategy-schedules", "POST", body);
      setForm({ ...DEFAULT_SCHEDULE_FORM, strategyId: form.strategyId });
    }, "Could not save the schedule");
  };

  const toggle = (schedule: StrategySchedule) =>
    void act(
      () => send(`/api/strategy-schedules/${schedule.id}`, "PATCH", { enabled: !schedule.enabled }),
      "Could not change the schedule",
    );
  const remove = (schedule: StrategySchedule) =>
    void act(() => send(`/api/strategy-schedules/${schedule.id}`, "DELETE"), "Could not remove the schedule");

  return (
    <section className="automation-section" id="automation" aria-label="Automated paper trading">
      <div className="section-heading"><div><p className="eyebrow">After each daily refresh</p><h2>Automated paper trading</h2></div><span className="readonly-tag">PAPER ONLY</span></div>

      {error && <p className="research-error" role="alert">Automation data unavailable: {error}</p>}
      {schedules && (
        <p className={`automation-status ${tradingEnabled ? "on" : "off"}`}>
          <strong>{tradingEnabled ? "Trading is on" : "Trading is off"}</strong>{" "}
          {tradingEnabled
            ? "Enabled schedules run after each daily refresh, and staged orders fill at the next session's open."
            : "ENABLE_TRADING=false: nothing runs or fills automatically. Set it in the API's environment and restart to turn automation on."}
        </p>
      )}

      <div className="automation-grid">
        <article className="panel" aria-label="Strategy schedules">
          <div className="panel-heading"><div><h3>Strategy schedules</h3><p>Each uses its strategy's default parameters.</p></div><span className="count-badge">{schedules?.count ?? 0}</span></div>
          {schedules?.schedules.length ? (
            <div className="table-wrap"><table><thead><tr><th>Symbol</th><th>Strategy</th><th>Stop-loss</th><th>Take-profit</th><th>Watchlist</th><th>State</th><th>Actions</th></tr></thead><tbody>
              {schedules.schedules.map((schedule) => (
                <tr key={schedule.id}>
                  <td className="symbol">{schedule.symbol}</td>
                  <td>{schedule.strategy_id.replace(/_/g, " ")}</td>
                  <td>{fractionPercent(schedule.stop_loss_fraction)}</td>
                  <td>{fractionPercent(schedule.take_profit_fraction)}</td>
                  <td title={schedule.note ?? undefined}>{schedule.in_watchlist ? "Yes" : "Not refreshed"}</td>
                  <td>{schedule.enabled ? "Active" : "Paused"}</td>
                  <td className="automation-actions">
                    <button type="button" onClick={() => toggle(schedule)} disabled={busy} aria-label={`${schedule.enabled ? "Pause" : "Resume"} ${schedule.strategy_id} on ${schedule.symbol}`}>{schedule.enabled ? "Pause" : "Resume"}</button>
                    <button type="button" onClick={() => remove(schedule)} disabled={busy} aria-label={`Remove ${schedule.strategy_id} on ${schedule.symbol}`}>Remove</button>
                  </td>
                </tr>
              ))}
            </tbody></table></div>
          ) : <p className="research-muted">No schedules yet. Add one below; saving places no orders.</p>}

          <form className="automation-form" onSubmit={addSchedule}>
            <label>Symbol<input value={form.symbol} placeholder="TCS.NS" onChange={(event) => setForm({ ...form, symbol: event.target.value })} /></label>
            <label>Strategy<select value={form.strategyId} onChange={(event) => setForm({ ...form, strategyId: event.target.value })}>
              <option value="">Choose…</option>
              {signalStrategies.map((strategy) => <option key={strategy.id} value={strategy.id}>{strategy.name}</option>)}
            </select></label>
            <label>Stop-loss %<input inputMode="decimal" value={form.stopLossPercent} onChange={(event) => setForm({ ...form, stopLossPercent: event.target.value })} /></label>
            <label>Take-profit %<input inputMode="decimal" value={form.takeProfitPercent} placeholder="None" onChange={(event) => setForm({ ...form, takeProfitPercent: event.target.value })} /></label>
            <button className="refresh-button" type="submit" disabled={busy}>Add schedule</button>
          </form>
          {actionError && <p className="research-error" role="alert">{actionError}</p>}
        </article>

        <article className="panel" aria-label="Recent automation runs">
          <div className="panel-heading"><div><h3>Recent runs</h3><p>Strategy runs and fills, from refreshes and by hand.</p></div></div>
          <div className="automation-run-buttons">
            <button className="refresh-button" type="button" disabled={busy} onClick={() => void act(() => send("/api/strategy-schedules/run", "POST"), "Could not run the schedules")}>Run schedules now</button>
            <button className="refresh-button" type="button" disabled={busy} onClick={() => void act(() => send("/api/paper-trading/fill-from-bars", "POST"), "Could not fill from bars")}>Fill from bars now</button>
          </div>
          {runs?.length ? (
            <div className="table-wrap"><table><thead><tr><th>Started</th><th>Kind</th><th>Trigger</th><th>Status</th><th>What happened</th></tr></thead><tbody>
              {runs.map((run) => (
                <tr key={run.id}>
                  <td>{istDateTime(run.started_at)}</td>
                  <td>{KIND_LABELS[run.kind]}</td>
                  <td>{run.trigger}</td>
                  <td><span className={`monitoring-status ${run.status}`}>{run.status}</span></td>
                  <td title={run.symbols.join(", ") || undefined}>{runSummary(run)}{run.reason ? ` (${run.reason})` : ""}</td>
                </tr>
              ))}
            </tbody></table></div>
          ) : <p className="research-muted">No runs yet. They appear after the next daily refresh, or run them now.</p>}
        </article>
      </div>
      <p className="research-footnote">Automation stages and fills paper orders only, through the same risk checks as a manual run. No live orders are placed.</p>
    </section>
  );
}
