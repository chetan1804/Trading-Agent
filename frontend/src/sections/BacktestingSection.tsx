import { useState } from "react";
import type { ChangeEvent, FormEvent } from "react";

import { apiFetch, ensureOk, errorMessage } from "../api/client";
import type { BacktestPayload, SingleBacktestPayload, StrategyInfo, WalkForwardBacktestPayload } from "../api/types";
import { BacktestMetric, EmptyState } from "../components/common";
import { useStrategies } from "../hooks/useStrategies";
import { backtestRequestPath, describeParameters, strategiesForMode, thresholdsInvalid, withMode, withStrategy } from "../lib/backtest";
import type { BacktestForm } from "../lib/backtest";
import { equityPolyline, formatMoney, istDate, percent } from "../lib/format";
import { freshnessText, istDay, sourceLabel } from "../lib/marketData";
import { MarketDataStatusPanel } from "./MarketDataStatus";

const THRESHOLD_ERROR = "Sell probability must be lower than buy probability.";

export function BacktestingSection({ form, onChange }: { form: BacktestForm; onChange: (form: BacktestForm) => void }) {
  const [backtest, setBacktest] = useState<BacktestPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const { strategies, error: strategiesError } = useStrategies();
  const invalidThresholds = thresholdsInvalid(form);
  // Until the list loads, offer only the current strategy so the form stays usable.
  const strategyOptions = strategies
    ? strategiesForMode(strategies, form.mode).map((strategy) => ({ id: strategy.id, name: strategy.name }))
    : [{ id: form.strategy, name: form.strategy.replace(/_/g, " ") }];
  const selectedStrategy = strategies?.find((strategy) => strategy.id === form.strategy);
  const field = (key: keyof BacktestForm) => (event: ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
    onChange({ ...form, [key]: event.target.value });

  const runBacktest = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (invalidThresholds) {
      setError(THRESHOLD_ERROR);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const response = await apiFetch(backtestRequestPath(form));
      await ensureOk(response);
      setBacktest((await response.json()) as BacktestPayload);
    } catch (fetchError) {
      setError(errorMessage(fetchError, "Backtest request failed"));
      setBacktest(null);
    } finally {
      setLoading(false);
    }
  };

  const thresholdInputs = <>
    <div className="backtest-dates"><label>Buy probability<input type="number" min="0.01" max="1" step="0.01" required value={form.buyThreshold} onChange={field("buyThreshold")} /></label><label>Sell probability<input type="number" min="0" max="0.99" step="0.01" required value={form.sellThreshold} onChange={field("sellThreshold")} /></label></div>
    {invalidThresholds && <p className="research-error" role="alert">{THRESHOLD_ERROR}</p>}
  </>;

  return (
    <section className="backtesting-section" id="backtesting">
      <div className="section-heading"><div><p className="eyebrow">Historical simulation</p><h2>Backtesting</h2></div><span className="readonly-tag">RESEARCH ONLY</span></div>
      <div className="backtest-layout">
        <form className="panel backtest-form" onSubmit={runBacktest}>
          <div className="backtest-form-heading"><p className="eyebrow">Simulation setup</p><h3>Configure run</h3></div>
          <MarketDataStatusPanel symbol={form.symbol} />
          <fieldset className="backtest-fieldset">
            <legend>Strategy and window</legend>
            <div className="backtest-core-fields">
              <label>Symbol<input required value={form.symbol} onChange={field("symbol")} /></label>
              <label>Evaluation<select value={form.mode} onChange={(event) => onChange(withMode(form, event.target.value as BacktestForm["mode"], strategies))}><option value="single">Single historical window</option><option value="walk_forward">Chronological walk-forward</option></select></label>
              <label>Strategy<select value={form.strategy} onChange={(event) => onChange(withStrategy(form, event.target.value))}>{strategyOptions.map((strategy) => <option key={strategy.id} value={strategy.id}>{strategy.name}</option>)}</select></label>
              <label>Bars to include<input type="number" min={form.mode === "single" ? 20 : 3} max={form.mode === "single" ? 300 : 10000} required value={form.bars} onChange={field("bars")} /></label>
            </div>
            <label className="checkbox-label"><input type="checkbox" checked={form.synthetic} onChange={(event) => onChange({ ...form, synthetic: event.target.checked })} />Use synthetic sample data instead of stored market data</label>
            {selectedStrategy && <p className="research-muted">{selectedStrategy.description}</p>}
            {selectedStrategy && selectedStrategy.parameters.length > 0 && <StrategyParameters strategy={selectedStrategy} form={form} onChange={onChange} />}
            {strategiesError && <p className="research-error">Strategy list unavailable: {strategiesError}</p>}
            {form.mode === "single" && form.strategy === "registered_model" && <>
              <label>Model version (optional)<input value={form.modelVersion} onChange={field("modelVersion")} placeholder="Leave blank for active model" /></label>
              {thresholdInputs}
            </>}
            {form.mode === "single" ? <div className="backtest-dates"><label>Start date<input type="date" value={form.start} onChange={field("start")} /></label><label>End date<input type="date" value={form.end} onChange={field("end")} /></label></div> : <div className="walk-forward-windows"><label>Training bars<input type="number" min="2" required value={form.trainingWindow} onChange={field("trainingWindow")} /></label><label>Validation bars<input type="number" min="1" required value={form.validationWindow} onChange={field("validationWindow")} /></label><label>Test bars<input type="number" min="1" required value={form.testWindow} onChange={field("testWindow")} /></label><label>Step bars<input type="number" min="1" required value={form.stepSize} onChange={field("stepSize")} /></label></div>}
            {form.mode === "walk_forward" && form.strategy === "ml_probability" && <>
              <label>Classifier<select value={form.modelType} onChange={field("modelType")}><option value="logistic_regression">Logistic Regression</option><option value="random_forest">Random Forest</option></select></label>
              {thresholdInputs}
              <p className="research-muted">The model is refit on each training window and scored only on its later test window.</p>
            </>}
          </fieldset>
          <fieldset className="backtest-fieldset">
            <legend>Account and costs</legend>
            <label>Initial capital (INR)<input type="number" min="1" step="any" required value={form.capital} onChange={field("capital")} /></label>
            <div className="backtest-dates"><label>Stop loss fraction (optional)<input type="number" min="0.001" max="1" step="0.001" value={form.stopLoss} onChange={field("stopLoss")} placeholder="Disabled" /></label><label>Take profit fraction (optional)<input type="number" min="0.001" max="1" step="0.001" value={form.takeProfit} onChange={field("takeProfit")} placeholder="Disabled" /></label></div>
            {form.mode === "single" && <div className="backtest-costs"><label>Commission rate<input type="number" min="0" max="0.999999" step="any" value={form.commission} onChange={field("commission")} /></label><label>Slippage (bps)<input type="number" min="0" step="any" value={form.slippage} onChange={field("slippage")} /></label><label>Spread (bps)<input type="number" min="0" step="any" value={form.spread} onChange={field("spread")} /></label></div>}
          </fieldset>
          {error && <p className="research-error" role="alert">Backtest unavailable: {error}</p>}
          <button className="refresh-button research-submit" type="submit" disabled={loading || invalidThresholds}>{loading ? "Running backtest…" : form.mode === "walk_forward" ? "Run walk-forward evaluation" : "Run backtest"}</button>
        </form>
        <article className="panel backtest-output" aria-live="polite">
          <div className="panel-heading"><div><h3>{backtest ? `${backtest.symbol} results` : "Backtest results"}</h3><p>{backtest ? `${backtest.strategy_id.replace(/_/g, " ")}${backtest.parameters && Object.keys(backtest.parameters).length ? ` (${describeParameters(backtest.parameters)})` : ""} · ${sourceLabel(backtest.data_source)} data${backtest.delayed ? " · delayed, end of day" : ""}` : "Configure a run to see performance"}</p></div>{backtest && <span className="count-badge">{"folds" in backtest ? `${backtest.fold_count} folds` : `${backtest.trade_count} trades`}</span>}</div>
          {backtest ? <>
            {backtest.data_source === "synthetic" && <p className="research-disclaimer">Synthetic sample data is illustrative and does not represent actual market performance.</p>}
            {backtest.freshness && <p className={backtest.freshness.stale ? "stale-text" : "research-muted"}>Bars through {istDay(backtest.freshness.last_bar_date)}. {freshnessText(backtest.freshness)}</p>}
            {"folds" in backtest ? <WalkForwardResults backtest={backtest} /> : <SingleWindowResults backtest={backtest} />}
          </> : <EmptyState>Run a historical simulation to see metrics, equity, and trade history.</EmptyState>}
          <p className="research-footnote">Backtest fills use next-bar opens and include transaction-cost assumptions. Historical results do not predict future returns.</p>
        </article>
      </div>
    </section>
  );
}

function StrategyParameters({ strategy, form, onChange }: { strategy: StrategyInfo; form: BacktestForm; onChange: (form: BacktestForm) => void }) {
  const edited = Object.keys(form.parameters).length > 0;
  const setParameter = (name: string, value: string) => onChange({ ...form, parameters: { ...form.parameters, [name]: value } });
  return <div className="strategy-parameters" role="group" aria-label="Strategy parameters">
    {strategy.parameters.map((parameter) => <label key={parameter.name} title={parameter.description}>{parameter.label}<input type="number" required min={parameter.minimum} max={parameter.maximum} step={parameter.kind === "int" ? 1 : "any"} value={form.parameters[parameter.name] ?? String(parameter.default)} onChange={(event) => setParameter(parameter.name, event.target.value)} /></label>)}
    {edited && <button type="button" className="link-button" onClick={() => onChange({ ...form, parameters: {} })}>Reset to defaults</button>}
    <p className="research-muted">Results are compared with moving average and buy-and-hold at their default settings.</p>
  </div>;
}

function WalkForwardResults({ backtest }: { backtest: WalkForwardBacktestPayload }) {
  // Moving average appears as a comparison unless it is the selected strategy at its defaults.
  const showMovingAverage = backtest.folds.some((fold) => fold.comparison.moving_average);
  return <>
    <p className="research-muted">Each row reports performance on that fold’s held-out test window. Costs use the walk-forward endpoint defaults.</p>
    {backtest.fold_count > 0 && <div className="table-wrap"><table><thead><tr><th>Strategy</th><th>Mean return</th><th>Median return</th><th>Profitable folds</th><th>Worst drawdown</th><th>Mean Sharpe</th></tr></thead><tbody>{Object.entries(backtest.summary).map(([strategy, stats]) => <tr key={strategy}><td>{strategy.replace(/_/g, " ")}</td><td>{percent(stats.mean_return)}</td><td>{percent(stats.median_return)}</td><td>{stats.profitable_folds}/{stats.folds} ({percent(stats.profitable_fold_rate, 0)})</td><td>{percent(stats.worst_drawdown)}</td><td>{stats.mean_sharpe_ratio.toFixed(2)}</td></tr>)}</tbody></table><p className="research-muted">Return summaries are arithmetic averages across separate test folds; they are not compounded.</p></div>}
    {backtest.folds.length ? <div className="table-wrap"><table><thead><tr><th>Fold</th><th>Test window</th><th>Selected return</th>{showMovingAverage && <th>Moving average</th>}<th>Buy &amp; hold</th><th>Sharpe</th><th>Max drawdown</th><th>Trades</th></tr></thead><tbody>{backtest.folds.map((fold) => <tr key={fold.fold}><td>{fold.fold}</td><td>{istDate(fold.test_start)} – {istDate(fold.test_end)}</td><td>{percent(fold.metrics.total_return ?? 0)}</td>{showMovingAverage && <td>{percent(fold.comparison.moving_average?.total_return ?? 0)}</td>}<td>{percent(fold.comparison.buy_and_hold?.total_return ?? 0)}</td><td>{(fold.metrics.sharpe_ratio ?? 0).toFixed(2)}</td><td>{percent(fold.metrics.max_drawdown ?? 0)}</td><td>{fold.metrics.trade_count ?? 0}</td></tr>)}</tbody></table></div> : <p className="research-muted">The selected history is too short to create a complete fold.</p>}
  </>;
}

function SingleWindowResults({ backtest }: { backtest: SingleBacktestPayload }) {
  return <>
    <div className="backtest-metrics"><BacktestMetric label="Total return" value={percent(backtest.metrics.total_return ?? 0)} /><BacktestMetric label="Sharpe ratio" value={(backtest.metrics.sharpe_ratio ?? 0).toFixed(2)} /><BacktestMetric label="Max drawdown" value={percent(backtest.metrics.max_drawdown ?? 0)} /><BacktestMetric label="Ending equity" value={formatMoney(backtest.ending_equity)} /></div>
    <div className="backtest-comparison"><span>Strategy comparison using the same window and costs</span><strong>Moving average {percent(backtest.comparison.moving_average?.total_return ?? 0)}</strong><strong>Buy &amp; hold {percent(backtest.comparison.buy_and_hold?.total_return ?? 0)}</strong></div>
    <div className="equity-chart"><svg viewBox="0 0 760 180" role="img" aria-label="Backtest equity curve"><polyline points={equityPolyline(backtest.equity_curve)} fill="none" stroke="#62d6a0" strokeWidth="2.5" vectorEffect="non-scaling-stroke" /></svg><div><span>Equity curve</span><span>{backtest.equity_curve.length} observations</span></div></div>
    <h4>Closed trades</h4>
    {backtest.trades.length ? (
      <div className="table-wrap">
        <table>
          <thead><tr><th>Entry</th><th>Exit</th><th>Exit reason</th><th>Qty</th><th>Entry price</th><th>Exit price</th><th>P&amp;L</th></tr></thead>
          <tbody>
            {backtest.trades.slice().reverse().slice(0, 20).map((trade) => (
              <tr key={`${trade.entry_time}-${trade.exit_time}`}>
                <td>{istDate(trade.entry_time)}</td>
                <td>{istDate(trade.exit_time)}</td>
                <td>{trade.exit_reason.replace(/_/g, " ")}</td>
                <td>{trade.quantity.toLocaleString("en-IN", { maximumFractionDigits: 3 })}</td>
                <td>{formatMoney(trade.entry_price)}</td>
                <td>{formatMoney(trade.exit_price)}</td>
                <td className={trade.pnl >= 0 ? "positive-text" : "negative-text"}>{formatMoney(trade.pnl)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    ) : <p className="research-muted">No closed trades in this window.</p>}
  </>;
}
