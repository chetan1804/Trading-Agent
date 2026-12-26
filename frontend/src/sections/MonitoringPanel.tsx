import type { MonitoringPayload, WatchlistReport } from "../api/types";
import { istDay } from "../lib/marketData";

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
        {monitoring?.market_data && <WatchlistStatus report={monitoring.market_data} />}
        <h4>Active alerts</h4>
        {monitoring?.alerts.length ? <ul>{monitoring.alerts.map((alert) => <li key={alert}>{alert}</li>)}</ul> : <p className="research-muted">No monitoring response yet.</p>}
      </>}
    </section>
  );
}

function WatchlistStatus({ report }: { report: WatchlistReport }) {
  if (report.status === "disabled") {
    return <p className="research-muted">Daily market data refresh is off: set MARKET_DATA_WATCHLIST to refresh symbols after each session.</p>;
  }
  const refresh = report.last_refresh;
  return <>
    <div className="watchlist-heading"><h4>Market data watchlist</h4><span className={`monitoring-status ${report.status}`}>{report.status}</span></div>
    <p className="research-muted">
      {refresh?.session ? `Last refreshed for the ${istDay(refresh.session)} session.` : "Not refreshed yet."}
      {report.due_session && ` Latest completed session: ${istDay(report.due_session)}.`}
    </p>
    <div className="table-wrap"><table><thead><tr><th>Symbol</th><th>Last bar</th><th>Sessions behind</th><th>Last refresh</th></tr></thead><tbody>
      {report.symbols.map((item) => <tr key={item.symbol}>
        <td>{item.symbol}</td>
        <td>{item.last_bar_date ? istDay(item.last_bar_date) : "No stored bars"}</td>
        <td className={item.stale ? "stale-text" : ""}>{item.sessions_behind ?? "—"}</td>
        <td title={item.refresh_error ?? undefined}>{item.refresh_status?.replace(/_/g, " ") ?? "—"}</td>
      </tr>)}
    </tbody></table></div>
  </>;
}
