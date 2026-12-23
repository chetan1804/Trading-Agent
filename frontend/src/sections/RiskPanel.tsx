import type { DashboardPayload } from "../api/types";
import { clampedPercent, formatMoney, riskMeterTone } from "../lib/format";

type Risk = NonNullable<DashboardPayload["risk"]>;

function RiskMeter({ label, value, maximum, reading }: { label: string; value: number; maximum: number; reading: string }) {
  return (
    <div>
      <div className="risk-utilization-label"><span>{label}</span><strong>{reading}</strong></div>
      <div className="risk-meter"><span className={riskMeterTone(value, maximum)} style={{ width: `${clampedPercent(value, maximum)}%` }} /></div>
    </div>
  );
}

const pct = (fraction: number) => `${(fraction * 100).toFixed(1)}%`;

export function RiskPanel({ risk }: { risk?: Risk }) {
  return (
    <section className="risk-panel panel" aria-live="polite">
      <div className="panel-heading"><div><p className="eyebrow">Exposure controls</p><h3>Risk status</h3></div><span className={`monitoring-status ${risk?.status ?? "unavailable"}`}>{risk?.status ?? "unavailable"}</span></div>
      {risk ? <>
        <div className="risk-summary-line"><strong><span className={`risk-state-dot ${risk.new_exposure_allowed ? "enabled" : "blocked"}`} />{risk.new_exposure_allowed ? "New exposure is enabled" : "New exposure is blocked"}</strong><span>{risk.new_exposure_allowed ? "All reported checks are within limits" : risk.status === "disabled" ? "Trading kill switch is off" : "One or more risk limits are reached"}</span></div>
        <div className="monitoring-metrics">
          <div><span>Daily realized P&amp;L</span><strong className={risk.daily_pnl >= 0 ? "positive-text" : "negative-text"}>{formatMoney(risk.daily_pnl)}</strong></div>
          <div><span>Daily loss limit used</span><strong>{pct(risk.daily_loss_fraction)} / {pct(risk.max_daily_loss_fraction)}</strong></div>
          <div><span>Drawdown</span><strong>{pct(risk.drawdown_fraction)} / {pct(risk.max_drawdown_fraction)}</strong></div>
          <div><span>Exposure</span><strong>{formatMoney(risk.exposure)} · {pct(risk.exposure_fraction)} / {pct(risk.max_portfolio_exposure_fraction)}</strong></div>
          <div><span>Open positions</span><strong>{risk.open_positions} / {risk.max_open_positions}</strong></div>
          <div><span>Reserved by pending buys</span><strong>{formatMoney(risk.pending_buy_cost)} · {risk.pending_buy_positions} {risk.pending_buy_positions === 1 ? "position" : "positions"}</strong></div>
        </div>
        <div className="risk-utilization" aria-label="Risk limit utilization">
          <RiskMeter label="Daily loss" value={risk.daily_loss_fraction} maximum={risk.max_daily_loss_fraction} reading={pct(risk.daily_loss_fraction)} />
          <RiskMeter label="Drawdown" value={risk.drawdown_fraction} maximum={risk.max_drawdown_fraction} reading={pct(risk.drawdown_fraction)} />
          <RiskMeter label="Portfolio exposure" value={risk.exposure_fraction} maximum={risk.max_portfolio_exposure_fraction} reading={pct(risk.exposure_fraction)} />
          <RiskMeter label="Open positions" value={risk.open_positions} maximum={risk.max_open_positions} reading={`${risk.open_positions} / ${risk.max_open_positions}`} />
        </div>
        {risk.reasons.length > 0 && <ul className="risk-reasons">{risk.reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul>}
        <p className="research-muted">Daily loss uses realized P&amp;L recorded by the paper broker. This panel reports configured pre-trade limits; it does not predict portfolio losses.</p>
      </> : <p className="research-muted">Risk status is unavailable.</p>}
    </section>
  );
}
