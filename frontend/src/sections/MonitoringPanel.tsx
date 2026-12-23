import type { MonitoringPayload } from "../api/types";

export function MonitoringPanel({ monitoring, error }: { monitoring: MonitoringPayload | null; error: string | null }) {
  return (
    <section className="monitoring-panel panel" aria-live="polite">
      <div className="panel-heading"><div><p className="eyebrow">Observability</p><h3>Model monitoring & alerts</h3></div><span className={`monitoring-status ${monitoring?.model?.status ?? "unavailable"}`}>{monitoring?.model?.status ?? "unavailable"}</span></div>
      {error ? <p className="research-error">Monitoring data unavailable: {error}</p> : <>
        <div className="monitoring-metrics">
          <div><span>Model version</span><strong>{monitoring?.model?.model_version ?? "—"}</strong></div>
          <div><span>Predictions observed</span><strong>{monitoring?.model?.observation_count ?? 0}</strong></div>
          <div><span>Outcomes labeled</span><strong>{monitoring?.model?.labeled_count ?? 0}</strong></div>
          <div><span>Observed accuracy</span><strong>{monitoring?.model?.accuracy == null ? "—" : `${(monitoring.model.accuracy * 100).toFixed(1)}%`}</strong></div>
        </div>
        <p className="research-muted">{monitoring?.model?.reason ?? "Metrics use recorded prediction outcomes; collection status reflects available observations."}</p>
        <h4>Active alerts</h4>
        {monitoring?.alerts.length ? <ul>{monitoring.alerts.map((alert) => <li key={alert}>{alert}</li>)}</ul> : <p className="research-muted">No monitoring response yet.</p>}
      </>}
    </section>
  );
}
