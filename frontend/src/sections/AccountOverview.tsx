import type { DashboardPayload } from "../api/types";
import { EmptyState, Metric } from "../components/common";
import { amountClass, formatMoney } from "../lib/format";

export function AccountOverview({ data }: { data: DashboardPayload | null }) {
  const portfolio = data?.portfolio;
  const performance = data?.performance ?? {};
  const execution = data?.execution ?? {};
  const positions = Object.entries(portfolio?.positions ?? {});
  const prices = portfolio?.last_prices ?? {};

  return (
    <>
      <section className="metric-grid" aria-label="Account summary">
        <Metric label="Total account value" value={formatMoney(portfolio?.total_value)} note="Cash and marked positions" />
        <Metric label="Available cash" value={formatMoney(portfolio?.cash)} note="Ready for paper orders" />
        <Metric label="Net P&L" value={formatMoney(portfolio?.net_pnl)} note={`${formatMoney(portfolio?.realized_pnl)} realized`} tone={(portfolio?.net_pnl ?? 0) >= 0 ? "positive" : "negative"} />
        <Metric label="Market exposure" value={formatMoney(portfolio?.exposure)} note={`${positions.length} open positions`} />
      </section>

      <div className="section-heading"><div><p className="eyebrow">Account activity</p><h2>Portfolio & execution</h2></div><span className="readonly-tag">READ ONLY</span></div>
      <section className="panel-grid">
        <article className="panel" id="portfolio">
          <div className="panel-heading"><div><h3>Open positions</h3><p>Current paper account holdings</p></div><span className="count-badge">{positions.length}</span></div>
          {positions.length ? (
            <div className="table-wrap"><table><thead><tr><th>Symbol</th><th>Quantity</th><th>Last price</th><th>Market value</th></tr></thead><tbody>
              {positions.map(([symbol, quantity]) => <tr key={symbol}><td className="symbol">{symbol}</td><td>{quantity.toLocaleString()}</td><td>{formatMoney(prices[symbol])}</td><td>{formatMoney(quantity * (prices[symbol] ?? 0))}</td></tr>)}
            </tbody></table></div>
          ) : <EmptyState>There are no open positions in this paper account.</EmptyState>}
        </article>

        <article className="panel" id="execution">
          <div className="panel-heading"><div><h3>Execution health</h3><p>Paper order lifecycle</p></div><span className="health-pill"><span className="status-dot" /> {data?.status === "ok" ? "Operational" : "Connecting"}</span></div>
          <div className="execution-stats">
            <div><span>Open orders</span><strong>{execution.open_orders ?? 0}</strong></div>
            <div><span>Filled orders</span><strong>{execution.filled_orders ?? 0}</strong></div>
            <div><span>Stale orders</span><strong className={(execution.stale_orders ?? 0) > 0 ? "negative-text" : ""}>{execution.stale_orders ?? 0}</strong></div>
          </div>
          <div className="panel-footer">Orders require explicit risk approval and a separate fill action.</div>
        </article>
      </section>

      <article className="panel recent-fills-panel">
        <div className="panel-heading"><div><h3>Recent paper fills</h3><p>Individual executions · time shown in IST</p></div><span className="count-badge">{execution.recent_fills?.length ?? 0}</span></div>
        {execution.recent_fills?.length ? <div className="table-wrap"><table><thead><tr><th>Executed</th><th>Symbol</th><th>Side</th><th>Fill qty</th><th>Fill price</th><th>Fees</th><th>Slippage</th></tr></thead><tbody>
          {execution.recent_fills.map((fill) => <tr key={fill.execution_id}><td>{new Date(fill.executed_at).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", dateStyle: "medium", timeStyle: "short" })}</td><td className="symbol">{fill.symbol}</td><td>{fill.side}</td><td>{fill.quantity.toLocaleString("en-IN")}</td><td>{formatMoney(fill.price)}</td><td>{formatMoney(fill.fees)}</td><td>{fill.slippage_bps.toFixed(1)} bps</td></tr>)}
        </tbody></table></div> : <EmptyState>No paper fills have been recorded.</EmptyState>}
      </article>

      <section className="performance-strip">
        <div><span className="eyebrow">Paper account performance</span><strong className={amountClass(performance.total_return)}>{performance.total_return == null ? "—" : `${(performance.total_return * 100).toFixed(2)}%`}</strong><small>Total return</small></div>
        <div><strong className={amountClass(performance.realized_pnl)}>{formatMoney(performance.realized_pnl)}</strong><small>Realized P&amp;L</small></div>
        <div><strong className={amountClass(performance.unrealized_pnl)}>{formatMoney(performance.unrealized_pnl)}</strong><small>Unrealized P&amp;L</small></div>
        <div><strong>{formatMoney(performance.final_equity)}</strong><small>Current equity</small></div>
        <div><strong>{performance.win_rate == null ? "—" : `${(performance.win_rate * 100).toFixed(1)}%`}</strong><small>Exit fill win rate · PF {performance.profit_factor == null ? "—" : performance.profit_factor.toFixed(2)}</small></div>
        <p>Returns use current account marks. Exit win rate uses recorded sell-fill P&amp;L; historical risk metrics require daily equity history.</p>
      </section>
    </>
  );
}
