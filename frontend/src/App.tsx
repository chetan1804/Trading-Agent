import { useCallback, useEffect, useState } from "react";
import type { FormEvent, ReactNode } from "react";

type DashboardPayload = {
  status: string;
  portfolio?: {
    cash?: number;
    positions?: Record<string, number>;
    last_prices?: Record<string, number>;
    realized_pnl?: number;
    unrealized_pnl?: number;
    net_pnl?: number;
    total_value?: number;
    exposure?: number;
  };
  performance?: {
    total_return?: number;
    realized_pnl?: number;
    unrealized_pnl?: number;
    final_equity?: number;
    win_rate?: number | null;
    profit_factor?: number | null;
  };
  execution?: {
    open_orders?: number;
    filled_orders?: number;
    stale_orders?: number;
    avg_fill_slippage_bps?: Record<string, number>;
    recent_fills?: {
      execution_id: string;
      order_id: string;
      symbol: string;
      side: string;
      quantity: number;
      price: number;
      fees: number;
      slippage_bps: number;
      executed_at: string;
    }[];
  };
  risk?: {
    status: string;
    new_exposure_allowed: boolean;
    daily_pnl: number;
    daily_pnl_basis: string;
    daily_loss_fraction: number;
    max_daily_loss_fraction: number;
    drawdown_fraction: number;
    max_drawdown_fraction: number;
    exposure: number;
    exposure_fraction: number;
    max_portfolio_exposure_fraction: number;
    pending_buy_cost: number;
    open_positions: number;
    pending_buy_positions: number;
    max_open_positions: number;
    reasons: string[];
  };
};

type ResearchReport = {
  symbol: string;
  provider: string;
  summary: string;
  risks: string[];
  highlights: string[];
};

type AgentReport = {
  symbol: string;
  status: string;
  objective: string;
  plan: string[];
  actions: string[];
  sentiment: { sentiment: string; score: number; headline_count: number };
  research_context: { answer: string; citations: string[]; sources: { source_id: string; excerpt: string; relevance_score: number }[] };
  risks_and_uncertainties: string[];
};

type MonitoringPayload = {
  status: string;
  alerts: string[];
  model?: {
    status?: string;
    reason?: string;
    model_version?: string;
    observation_count?: number;
    labeled_count?: number;
    accuracy?: number | null;
    feature_drift?: Record<string, number> | null;
  };
};

type SingleBacktestPayload = {
  symbol: string;
  strategy_id: string;
  data_source: string;
  initial_cash: number;
  ending_equity: number;
  trade_count: number;
  metrics: Record<string, number | null>;
  comparison: Record<string, Record<string, number | null>>;
  equity_curve: { timestamp: string; equity: number; drawdown: number }[];
  trades: { entry_time: string; exit_time: string; quantity: number; entry_price: number; exit_price: number; pnl: number; holding_bars: number; exit_reason: string }[];
};

type WalkForwardBacktestPayload = {
  symbol: string;
  strategy_id: string;
  model_type: string | null;
  data_source: string;
  fold_count: number;
  summary: Record<string, {
    folds: number;
    mean_return: number;
    median_return: number;
    profitable_folds: number;
    profitable_fold_rate: number;
    worst_drawdown: number;
    mean_sharpe_ratio: number;
  }>;
  folds: {
    fold: number;
    training_start: string;
    training_end: string;
    validation_start: string;
    validation_end: string;
    test_start: string;
    test_end: string;
    metrics: Record<string, number | null>;
    comparison: Record<string, Record<string, number | null>>;
  }[];
};

type BacktestPayload = SingleBacktestPayload | WalkForwardBacktestPayload;

type BackgroundJob = {
  id: string;
  status: "queued" | "running" | "succeeded" | "failed";
  payload: Record<string, unknown>;
  result?: Record<string, unknown>;
  error?: string;
};

const API_ORIGIN = (import.meta.env.VITE_API_URL as string | undefined)?.trim() || "";
// The key is typed in by the user and kept for this browser tab only. It is never
// built into the bundle, where anyone who can load the page could read it.
const API_KEY_STORAGE = "trading-agent.api-key";
const API_KEY_REQUIRED_EVENT = "trading-agent:api-key-required";

function storedApiKey() {
  try {
    return window.sessionStorage.getItem(API_KEY_STORAGE) ?? "";
  } catch {
    return "";
  }
}

function saveApiKey(key: string | null) {
  try {
    if (key) window.sessionStorage.setItem(API_KEY_STORAGE, key);
    else window.sessionStorage.removeItem(API_KEY_STORAGE);
  } catch {
    // Storage can be blocked; the key then lasts until the page reloads.
  }
}

async function apiFetch(path: string, init: RequestInit = {}) {
  const headers = new Headers(init.headers);
  const key = storedApiKey();
  if (key) headers.set("X-API-Key", key);
  const response = await fetch(`${API_ORIGIN}${path}`, { ...init, headers });
  if (response.status === 401) {
    window.dispatchEvent(new Event(API_KEY_REQUIRED_EVENT));
    throw new Error(key ? "The saved API key was rejected" : "An API key is required");
  }
  return response;
}
const money = new Intl.NumberFormat("en-IN", {
  style: "currency",
  currency: "INR",
  maximumFractionDigits: 2,
});

function formatMoney(value?: number | null) {
  return value == null ? "—" : money.format(value);
}

function amountTone(value?: number): "positive" | "negative" | "neutral" {
  if (value == null || value === 0) return "neutral";
  return value > 0 ? "positive" : "negative";
}

function clampedPercent(value: number, maximum: number) {
  if (!Number.isFinite(value) || !Number.isFinite(maximum) || maximum <= 0) return 0;
  return Math.max(0, Math.min(100, (value / maximum) * 100));
}

function riskMeterTone(value: number, maximum: number) {
  const utilization = clampedPercent(value, maximum);
  if (utilization >= 100) return "blocked";
  if (utilization >= 80) return "warning";
  return "clear";
}

function App() {
  const [activeSection, setActiveSection] = useState("overview");
  const [data, setData] = useState<DashboardPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const [loading, setLoading] = useState(true);
  const [apiKeyNeeded, setApiKeyNeeded] = useState(false);
  const [apiKeyDraft, setApiKeyDraft] = useState("");
  const [hasApiKey, setHasApiKey] = useState(() => Boolean(storedApiKey()));
  const [researchSymbol, setResearchSymbol] = useState("RELIANCE.NS");
  const [researchPrice, setResearchPrice] = useState("");
  const [researchChange, setResearchChange] = useState("");
  const [researchVolume, setResearchVolume] = useState("");
  const [researchNews, setResearchNews] = useState("");
  const [researchDocuments, setResearchDocuments] = useState("");
  const [research, setResearch] = useState<ResearchReport | null>(null);
  const [researchError, setResearchError] = useState<string | null>(null);
  const [researchLoading, setResearchLoading] = useState(false);
  const [agentObjective, setAgentObjective] = useState("Assess the recent market context and summarize key risks.");
  const [agentReport, setAgentReport] = useState<AgentReport | null>(null);
  const [agentError, setAgentError] = useState<string | null>(null);
  const [agentLoading, setAgentLoading] = useState(false);
  const [jobType, setJobType] = useState("ai_research");
  const [jobId, setJobId] = useState("");
  const [job, setJob] = useState<BackgroundJob | null>(null);
  const [jobError, setJobError] = useState<string | null>(null);
  const [jobLoading, setJobLoading] = useState(false);
  const [jobPolling, setJobPolling] = useState(false);
  const [monitoring, setMonitoring] = useState<MonitoringPayload | null>(null);
  const [monitoringError, setMonitoringError] = useState<string | null>(null);
  const [backtestMode, setBacktestMode] = useState("single");
  const [backtestSymbol, setBacktestSymbol] = useState("RELIANCE.NS");
  const [backtestStrategy, setBacktestStrategy] = useState("moving_average");
  const [backtestBars, setBacktestBars] = useState("120");
  const [backtestCapital, setBacktestCapital] = useState("100000");
  const [backtestCommission, setBacktestCommission] = useState("0.001");
  const [backtestSlippage, setBacktestSlippage] = useState("5");
  const [backtestSpread, setBacktestSpread] = useState("2");
  const [backtestStopLoss, setBacktestStopLoss] = useState("");
  const [backtestTakeProfit, setBacktestTakeProfit] = useState("");
  const [backtestModelType, setBacktestModelType] = useState("logistic_regression");
  const [backtestModelVersion, setBacktestModelVersion] = useState("");
  const [backtestBuyThreshold, setBacktestBuyThreshold] = useState("0.65");
  const [backtestSellThreshold, setBacktestSellThreshold] = useState("0.35");
  const [backtestTrainingWindow, setBacktestTrainingWindow] = useState("60");
  const [backtestValidationWindow, setBacktestValidationWindow] = useState("20");
  const [backtestTestWindow, setBacktestTestWindow] = useState("20");
  const [backtestStepSize, setBacktestStepSize] = useState("20");
  const [backtestStart, setBacktestStart] = useState("");
  const [backtestEnd, setBacktestEnd] = useState("");
  const [backtest, setBacktest] = useState<BacktestPayload | null>(null);
  const [backtestError, setBacktestError] = useState<string | null>(null);
  const [backtestLoading, setBacktestLoading] = useState(false);
  const backtestUsesProbabilityThreshold =
    (backtestMode === "single" && backtestStrategy === "registered_model") ||
    (backtestMode === "walk_forward" && backtestStrategy === "ml_probability");
  const backtestThresholdInvalid =
    backtestUsesProbabilityThreshold &&
    Number(backtestSellThreshold) >= Number(backtestBuyThreshold);

  const runBacktest = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (backtestThresholdInvalid) {
      setBacktestError("Sell probability must be lower than buy probability.");
      return;
    }
    setBacktestLoading(true);
    setBacktestError(null);
    const params = new URLSearchParams({
      symbol: backtestSymbol.trim(),
      strategy_id: backtestStrategy,
      limit: backtestBars,
      initial_cash: backtestCapital,
    });
    if (backtestStopLoss) params.set("stop_loss_fraction", backtestStopLoss);
    if (backtestTakeProfit) params.set("take_profit_fraction", backtestTakeProfit);
    let endpoint = "/api/backtests/run";
    if (backtestMode === "walk_forward") {
      endpoint = "/api/backtests/walk-forward";
      params.set("training_window", backtestTrainingWindow);
      params.set("validation_window", backtestValidationWindow);
      params.set("test_window", backtestTestWindow);
      params.set("step_size", backtestStepSize);
      if (backtestStrategy === "ml_probability") {
        params.set("model_type", backtestModelType);
        params.set("buy_threshold", backtestBuyThreshold);
        params.set("sell_threshold", backtestSellThreshold);
      }
    } else {
      params.set("commission_rate", backtestCommission);
      params.set("slippage_bps", backtestSlippage);
      params.set("spread_bps", backtestSpread);
      if (backtestStrategy === "registered_model") {
        if (backtestModelVersion.trim()) params.set("model_version", backtestModelVersion.trim());
        params.set("buy_threshold", backtestBuyThreshold);
        params.set("sell_threshold", backtestSellThreshold);
      }
      if (backtestStart) params.set("start_date", backtestStart);
      if (backtestEnd) params.set("end_date", backtestEnd);
    }
    try {
      const response = await apiFetch(`${endpoint}?${params.toString()}`);
      if (!response.ok) {
        const detail = (await response.json().catch(() => ({}))) as { detail?: string };
        throw new Error(detail.detail ?? `API returned ${response.status}`);
      }
      setBacktest((await response.json()) as BacktestPayload);
    } catch (fetchError) {
      setBacktestError(fetchError instanceof Error ? fetchError.message : "Backtest request failed");
      setBacktest(null);
    } finally {
      setBacktestLoading(false);
    }
  };

  const agentPayload = () => ({
    symbol: researchSymbol.trim(),
    objective: agentObjective.trim(),
    market_snapshot: {
      ...(researchPrice ? { price: Number(researchPrice) } : {}),
      ...(researchChange ? { change_pct: Number(researchChange) } : {}),
      ...(researchVolume ? { volume: Number(researchVolume) } : {}),
    },
    news: researchNews.split("\n").map((item) => item.trim()).filter(Boolean),
    documents: researchDocuments.split("\n").map((item) => item.trim()).filter(Boolean),
  });

  const runAgent = async () => {
    setAgentLoading(true);
    setAgentError(null);
    try {
      const response = await apiFetch("/api/agents/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(agentPayload()),
      });
      if (!response.ok) throw new Error(`API returned ${response.status}`);
      setAgentReport((await response.json()) as AgentReport);
    } catch (fetchError) {
      setAgentError(fetchError instanceof Error ? fetchError.message : "Agent request failed");
      setAgentReport(null);
    } finally {
      setAgentLoading(false);
    }
  };

  const runResearch = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setResearchLoading(true);
    setResearchError(null);
    try {
      const response = await apiFetch("/api/ai/research", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          symbol: researchSymbol.trim(),
          market_snapshot: {
            ...(researchPrice ? { price: Number(researchPrice) } : {}),
            ...(researchChange ? { change_pct: Number(researchChange) } : {}),
            ...(researchVolume ? { volume: Number(researchVolume) } : {}),
          },
          news: researchNews.split("\n").map((item) => item.trim()).filter(Boolean),
          documents: researchDocuments.split("\n").map((item) => item.trim()).filter(Boolean),
        }),
      });
      if (!response.ok) throw new Error(`API returned ${response.status}`);
      setResearch((await response.json()) as ResearchReport);
    } catch (fetchError) {
      setResearchError(fetchError instanceof Error ? fetchError.message : "Research request failed");
      setResearch(null);
    } finally {
      setResearchLoading(false);
    }
  };

  const submitJob = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setJobLoading(true);
    setJobError(null);
    try {
      const body =
        jobType === "ai_research"
          ? {
              type: jobType,
              symbol: researchSymbol.trim(),
              market_snapshot: {
                ...(researchPrice ? { price: Number(researchPrice) } : {}),
                ...(researchChange ? { change_pct: Number(researchChange) } : {}),
                ...(researchVolume ? { volume: Number(researchVolume) } : {}),
              },
              news: researchNews.split("\n").map((item) => item.trim()).filter(Boolean),
              documents: researchDocuments.split("\n").map((item) => item.trim()).filter(Boolean),
            }
          : {
              type: jobType,
              symbol: backtestSymbol.trim(),
              limit: Number(backtestBars),
              initial_cash: Number(backtestCapital),
            };
      const response = await apiFetch("/api/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!response.ok) {
        const detail = (await response.json().catch(() => ({}))) as { detail?: string };
        throw new Error(detail.detail ?? `API returned ${response.status}`);
      }
      const created = (await response.json()) as { job_id: string };
      setJobId(created.job_id);
      setJob({
        id: created.job_id,
        status: "queued",
        payload: body,
      });
    } catch (fetchError) {
      setJobError(fetchError instanceof Error ? fetchError.message : "Job submission failed");
      setJob(null);
    } finally {
      setJobLoading(false);
    }
  };

  const refreshJob = async (showLoading = true) => {
    if (!jobId.trim()) return;
    if (showLoading) setJobLoading(true);
    else setJobPolling(true);
    setJobError(null);
    try {
      const response = await apiFetch(`/api/jobs/${encodeURIComponent(jobId.trim())}`);
      if (!response.ok) {
        const detail = (await response.json().catch(() => ({}))) as { detail?: string };
        throw new Error(detail.detail ?? `API returned ${response.status}`);
      }
      setJob((await response.json()) as BackgroundJob);
    } catch (fetchError) {
      setJobError(fetchError instanceof Error ? fetchError.message : "Job status request failed");
    } finally {
      if (showLoading) setJobLoading(false);
      else setJobPolling(false);
    }
  };

  useEffect(() => {
    if (!jobId || job?.status === "succeeded" || job?.status === "failed") return;
    const timer = window.setInterval(() => void refreshJob(false), 2000);
    void refreshJob(false);
    return () => window.clearInterval(timer);
  }, [jobId, job?.status]);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const response = await apiFetch("/api/dashboard/overview");
      if (!response.ok) throw new Error(`API returned ${response.status}`);
      setData((await response.json()) as DashboardPayload);
      setError(null);
      setUpdatedAt(new Date());
    } catch (fetchError) {
      setError(fetchError instanceof Error ? fetchError.message : "Request failed");
    } finally {
      setLoading(false);
    }
    try {
      const response = await apiFetch("/api/monitoring/overview");
      if (!response.ok) throw new Error(`API returned ${response.status}`);
      setMonitoring((await response.json()) as MonitoringPayload);
      setMonitoringError(null);
    } catch (fetchError) {
      setMonitoringError(fetchError instanceof Error ? fetchError.message : "Request failed");
    }
  }, []);

  useEffect(() => {
    const requireKey = () => setApiKeyNeeded(true);
    window.addEventListener(API_KEY_REQUIRED_EVENT, requireKey);
    return () => window.removeEventListener(API_KEY_REQUIRED_EVENT, requireKey);
  }, []);

  const submitApiKey = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const key = apiKeyDraft.trim();
    if (!key) return;
    saveApiKey(key);
    setHasApiKey(true);
    setApiKeyDraft("");
    setApiKeyNeeded(false);
    void refresh();
  };

  const forgetApiKey = () => {
    saveApiKey(null);
    setHasApiKey(false);
    void refresh();
  };

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), 30_000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  useEffect(() => {
    const sectionIds = ["overview", "portfolio", "execution", "backtesting", "research"];
    const updateActiveSection = () => {
      const marker = window.innerHeight * 0.3;
      const visibleSections = sectionIds.filter((sectionId) => {
        const section = document.getElementById(sectionId);
        return section && section.getBoundingClientRect().top <= marker;
      });
      let currentSection = visibleSections[visibleSections.length - 1] ?? "overview";
      const hashSection = window.location.hash.slice(1);
      if (hashSection === "portfolio" || hashSection === "execution") {
        const hashTarget = document.getElementById(hashSection);
        const currentTarget = document.getElementById(currentSection);
        if (
          hashTarget &&
          currentTarget &&
          Math.abs(hashTarget.getBoundingClientRect().top - currentTarget.getBoundingClientRect().top) < 1
        ) {
          currentSection = hashSection;
        }
      }
      setActiveSection(currentSection);
    };

    updateActiveSection();
    window.addEventListener("scroll", updateActiveSection, { passive: true });
    window.addEventListener("hashchange", updateActiveSection);
    return () => {
      window.removeEventListener("scroll", updateActiveSection);
      window.removeEventListener("hashchange", updateActiveSection);
    };
  }, []);

  const portfolio = data?.portfolio;
  const performance = data?.performance ?? {};
  const execution = data?.execution ?? {};
  const risk = data?.risk;
  const positions = Object.entries(portfolio?.positions ?? {});
  const prices = portfolio?.last_prices ?? {};

  return (
    <main className="shell">
      <a className="skip-link" href="#overview">Skip to main content</a>
      <aside className="sidebar">
        <a className="brand" href="#overview" aria-label="Trading platform home">
          <span className="brand-mark">T</span>
          <span>Northstar<span className="brand-subtitle">Trading systems</span></span>
        </a>
        <nav aria-label="Main navigation">
          <a className={`nav-link${activeSection === "overview" ? " active" : ""}`} href="#overview" aria-current={activeSection === "overview" ? "location" : undefined}><span>◫</span> Overview</a>
          <a className={`nav-link${activeSection === "portfolio" ? " active" : ""}`} href="#portfolio" aria-current={activeSection === "portfolio" ? "location" : undefined}><span>▤</span> Portfolio</a>
          <a className={`nav-link${activeSection === "execution" ? " active" : ""}`} href="#execution" aria-current={activeSection === "execution" ? "location" : undefined}><span>⇄</span> Execution</a>
          <a className={`nav-link${activeSection === "backtesting" ? " active" : ""}`} href="#backtesting" aria-current={activeSection === "backtesting" ? "location" : undefined}><span>⌁</span> Backtesting</a>
          <a className={`nav-link${activeSection === "research" ? " active" : ""}`} href="#research" aria-current={activeSection === "research" ? "location" : undefined}><span>⌕</span> AI Research</a>
        </nav>
        <div className="sidebar-note">
          <span className="status-dot" /> Paper environment
          <small>Live trading disabled</small>
        </div>
      </aside>

      <section className="content" id="overview" tabIndex={-1}>
        <header className="topbar">
          <div>
            <p className="eyebrow">Indian markets / Overview</p>
            <h1>Operations</h1>
          </div>
          <div className="topbar-actions">
            <span className="environment"><span className="status-dot" /> PAPER</span>
            {hasApiKey && <button className="refresh-button" onClick={forgetApiKey}>Forget API key</button>}
            <button className="refresh-button" onClick={() => void refresh()} disabled={loading}>
              <span aria-hidden="true">↻</span> {loading ? "Updating" : "Refresh"}
            </button>
          </div>
        </header>

        <div className="snapshot-line">
          <span>Account snapshot</span>
          <span>{updatedAt ? `Updated ${updatedAt.toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata" })} IST` : "Waiting for API"}</span>
        </div>

        {apiKeyNeeded && (
          <section className="notice" role="alert">
            <div><strong>API key required</strong><p>{hasApiKey ? "The saved key was rejected. " : ""}Enter the API key configured on the server. It is kept only for this browser tab.</p></div>
            <form className="api-key-form" onSubmit={submitApiKey}>
              <input type="password" aria-label="API key" autoComplete="off" value={apiKeyDraft} onChange={(event) => setApiKeyDraft(event.target.value)} placeholder="X-API-Key" />
              <button type="submit" disabled={!apiKeyDraft.trim()}>Use key</button>
            </form>
          </section>
        )}

        {error && !apiKeyNeeded && (
          <section className="notice" role="alert">
            <div><strong>Dashboard data unavailable</strong><p>{error}. Check that the API is running{API_ORIGIN ? ` at ${API_ORIGIN}` : ""}.</p></div>
            <button onClick={() => void refresh()}>Retry</button>
          </section>
        )}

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
          <div><span className="eyebrow">Paper account performance</span><strong className={performance.total_return == null ? "" : amountTone(performance.total_return) === "positive" ? "positive-text" : amountTone(performance.total_return) === "negative" ? "negative-text" : ""}>{performance.total_return == null ? "—" : `${(performance.total_return * 100).toFixed(2)}%`}</strong><small>Total return</small></div>
          <div><strong className={amountTone(performance.realized_pnl) === "positive" ? "positive-text" : amountTone(performance.realized_pnl) === "negative" ? "negative-text" : ""}>{formatMoney(performance.realized_pnl)}</strong><small>Realized P&amp;L</small></div>
          <div><strong className={amountTone(performance.unrealized_pnl) === "positive" ? "positive-text" : amountTone(performance.unrealized_pnl) === "negative" ? "negative-text" : ""}>{formatMoney(performance.unrealized_pnl)}</strong><small>Unrealized P&amp;L</small></div>
          <div><strong>{formatMoney(performance.final_equity)}</strong><small>Current equity</small></div>
          <div><strong>{performance.win_rate == null ? "—" : `${(performance.win_rate * 100).toFixed(1)}%`}</strong><small>Exit fill win rate · PF {performance.profit_factor == null ? "—" : performance.profit_factor.toFixed(2)}</small></div>
          <p>Returns use current account marks. Exit win rate uses recorded sell-fill P&amp;L; historical risk metrics require daily equity history.</p>
        </section>
        <section className="risk-panel panel" aria-live="polite">
          <div className="panel-heading"><div><p className="eyebrow">Exposure controls</p><h3>Risk status</h3></div><span className={`monitoring-status ${risk?.status ?? "unavailable"}`}>{risk?.status ?? "unavailable"}</span></div>
          {risk ? <>
            <div className="risk-summary-line"><strong><span className={`risk-state-dot ${risk.new_exposure_allowed ? "enabled" : "blocked"}`} />{risk.new_exposure_allowed ? "New exposure is enabled" : "New exposure is blocked"}</strong><span>{risk.new_exposure_allowed ? "All reported checks are within limits" : risk.status === "disabled" ? "Trading kill switch is off" : "One or more risk limits are reached"}</span></div>
            <div className="monitoring-metrics">
              <div><span>Daily realized P&amp;L</span><strong className={risk.daily_pnl >= 0 ? "positive-text" : "negative-text"}>{formatMoney(risk.daily_pnl)}</strong></div>
              <div><span>Daily loss limit used</span><strong>{(risk.daily_loss_fraction * 100).toFixed(1)}% / {(risk.max_daily_loss_fraction * 100).toFixed(1)}%</strong></div>
              <div><span>Drawdown</span><strong>{(risk.drawdown_fraction * 100).toFixed(1)}% / {(risk.max_drawdown_fraction * 100).toFixed(1)}%</strong></div>
              <div><span>Exposure</span><strong>{formatMoney(risk.exposure)} · {(risk.exposure_fraction * 100).toFixed(1)}% / {(risk.max_portfolio_exposure_fraction * 100).toFixed(1)}%</strong></div>
              <div><span>Open positions</span><strong>{risk.open_positions} / {risk.max_open_positions}</strong></div>
              <div><span>Reserved by pending buys</span><strong>{formatMoney(risk.pending_buy_cost)} · {risk.pending_buy_positions} {risk.pending_buy_positions === 1 ? "position" : "positions"}</strong></div>
            </div>
            <div className="risk-utilization" aria-label="Risk limit utilization">
              <div>
                <div className="risk-utilization-label"><span>Daily loss</span><strong>{(risk.daily_loss_fraction * 100).toFixed(1)}%</strong></div>
                <div className="risk-meter"><span className={riskMeterTone(risk.daily_loss_fraction, risk.max_daily_loss_fraction)} style={{ width: `${clampedPercent(risk.daily_loss_fraction, risk.max_daily_loss_fraction)}%` }} /></div>
              </div>
              <div>
                <div className="risk-utilization-label"><span>Drawdown</span><strong>{(risk.drawdown_fraction * 100).toFixed(1)}%</strong></div>
                <div className="risk-meter"><span className={riskMeterTone(risk.drawdown_fraction, risk.max_drawdown_fraction)} style={{ width: `${clampedPercent(risk.drawdown_fraction, risk.max_drawdown_fraction)}%` }} /></div>
              </div>
              <div>
                <div className="risk-utilization-label"><span>Portfolio exposure</span><strong>{(risk.exposure_fraction * 100).toFixed(1)}%</strong></div>
                <div className="risk-meter"><span className={riskMeterTone(risk.exposure_fraction, risk.max_portfolio_exposure_fraction)} style={{ width: `${clampedPercent(risk.exposure_fraction, risk.max_portfolio_exposure_fraction)}%` }} /></div>
              </div>
              <div>
                <div className="risk-utilization-label"><span>Open positions</span><strong>{risk.open_positions} / {risk.max_open_positions}</strong></div>
                <div className="risk-meter"><span className={riskMeterTone(risk.open_positions, risk.max_open_positions)} style={{ width: `${clampedPercent(risk.open_positions, risk.max_open_positions)}%` }} /></div>
              </div>
            </div>
            {risk.reasons.length > 0 && <ul className="risk-reasons">{risk.reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul>}
            <p className="research-muted">Daily loss uses realized P&amp;L recorded by the paper broker. This panel reports configured pre-trade limits; it does not predict portfolio losses.</p>
          </> : <p className="research-muted">Risk status is unavailable.</p>}
        </section>
        <section className="monitoring-panel panel" aria-live="polite">
          <div className="panel-heading"><div><p className="eyebrow">Observability</p><h3>Model monitoring & alerts</h3></div><span className={`monitoring-status ${monitoring?.model?.status ?? "unavailable"}`}>{monitoring?.model?.status ?? "unavailable"}</span></div>
          {monitoringError ? <p className="research-error">Monitoring data unavailable: {monitoringError}</p> : <>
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
        <section className="backtesting-section" id="backtesting">
          <div className="section-heading"><div><p className="eyebrow">Historical simulation</p><h2>Backtesting</h2></div><span className="readonly-tag">RESEARCH ONLY</span></div>
          <div className="backtest-layout">
            <form className="panel backtest-form" onSubmit={runBacktest}>
              <div className="backtest-form-heading"><p className="eyebrow">Simulation setup</p><h3>Configure run</h3></div>
              <fieldset className="backtest-fieldset">
                <legend>Strategy and window</legend>
                <div className="backtest-core-fields">
                  <label>Symbol<input required value={backtestSymbol} onChange={(event) => setBacktestSymbol(event.target.value)} /></label>
                  <label>Evaluation<select value={backtestMode} onChange={(event) => { const mode = event.target.value; setBacktestMode(mode); if (mode === "walk_forward" && backtestStrategy !== "moving_average" && backtestStrategy !== "ml_probability") setBacktestStrategy("moving_average"); }}><option value="single">Single historical window</option><option value="walk_forward">Chronological walk-forward</option></select></label>
                  <label>Strategy<select value={backtestStrategy} onChange={(event) => setBacktestStrategy(event.target.value)}><option value="moving_average">Moving average crossover</option>{backtestMode === "single" ? <><option value="buy_and_hold">Buy and hold</option><option value="registered_model">Registered ML model</option></> : <option value="ml_probability">ML probability</option>}</select></label>
                  <label>Bars to include<input type="number" min={backtestMode === "single" ? 20 : 3} max={backtestMode === "single" ? 300 : 10000} required value={backtestBars} onChange={(event) => setBacktestBars(event.target.value)} /></label>
                </div>
                {backtestMode === "single" && backtestStrategy === "registered_model" && <>
                  <label>Model version (optional)<input value={backtestModelVersion} onChange={(event) => setBacktestModelVersion(event.target.value)} placeholder="Leave blank for active model" /></label>
                  <div className="backtest-dates"><label>Buy probability<input type="number" min="0.01" max="1" step="0.01" required value={backtestBuyThreshold} onChange={(event) => setBacktestBuyThreshold(event.target.value)} /></label><label>Sell probability<input type="number" min="0" max="0.99" step="0.01" required value={backtestSellThreshold} onChange={(event) => setBacktestSellThreshold(event.target.value)} /></label></div>
                  {backtestThresholdInvalid && <p className="research-error" role="alert">Sell probability must be lower than buy probability.</p>}
                </>}
                {backtestMode === "single" ? <div className="backtest-dates"><label>Start date<input type="date" value={backtestStart} onChange={(event) => setBacktestStart(event.target.value)} /></label><label>End date<input type="date" value={backtestEnd} onChange={(event) => setBacktestEnd(event.target.value)} /></label></div> : <div className="walk-forward-windows"><label>Training bars<input type="number" min="2" required value={backtestTrainingWindow} onChange={(event) => setBacktestTrainingWindow(event.target.value)} /></label><label>Validation bars<input type="number" min="1" required value={backtestValidationWindow} onChange={(event) => setBacktestValidationWindow(event.target.value)} /></label><label>Test bars<input type="number" min="1" required value={backtestTestWindow} onChange={(event) => setBacktestTestWindow(event.target.value)} /></label><label>Step bars<input type="number" min="1" required value={backtestStepSize} onChange={(event) => setBacktestStepSize(event.target.value)} /></label></div>}
                {backtestMode === "walk_forward" && backtestStrategy === "ml_probability" && <>
                  <label>Classifier<select value={backtestModelType} onChange={(event) => setBacktestModelType(event.target.value)}><option value="logistic_regression">Logistic Regression</option><option value="random_forest">Random Forest</option></select></label>
                  <div className="backtest-dates"><label>Buy probability<input type="number" min="0.01" max="1" step="0.01" required value={backtestBuyThreshold} onChange={(event) => setBacktestBuyThreshold(event.target.value)} /></label><label>Sell probability<input type="number" min="0" max="0.99" step="0.01" required value={backtestSellThreshold} onChange={(event) => setBacktestSellThreshold(event.target.value)} /></label></div>
                  {backtestThresholdInvalid && <p className="research-error" role="alert">Sell probability must be lower than buy probability.</p>}
                  <p className="research-muted">The model is refit on each training window and scored only on its later test window.</p>
                </>}
              </fieldset>
              <fieldset className="backtest-fieldset">
                <legend>Account and costs</legend>
                <label>Initial capital (INR)<input type="number" min="1" step="any" required value={backtestCapital} onChange={(event) => setBacktestCapital(event.target.value)} /></label>
                <div className="backtest-dates"><label>Stop loss fraction (optional)<input type="number" min="0.001" max="1" step="0.001" value={backtestStopLoss} onChange={(event) => setBacktestStopLoss(event.target.value)} placeholder="Disabled" /></label><label>Take profit fraction (optional)<input type="number" min="0.001" max="1" step="0.001" value={backtestTakeProfit} onChange={(event) => setBacktestTakeProfit(event.target.value)} placeholder="Disabled" /></label></div>
                {backtestMode === "single" && <div className="backtest-costs"><label>Commission rate<input type="number" min="0" max="0.999999" step="any" value={backtestCommission} onChange={(event) => setBacktestCommission(event.target.value)} /></label><label>Slippage (bps)<input type="number" min="0" step="any" value={backtestSlippage} onChange={(event) => setBacktestSlippage(event.target.value)} /></label><label>Spread (bps)<input type="number" min="0" step="any" value={backtestSpread} onChange={(event) => setBacktestSpread(event.target.value)} /></label></div>}
              </fieldset>
              {backtestError && <p className="research-error" role="alert">Backtest unavailable: {backtestError}</p>}
              <button className="refresh-button research-submit" type="submit" disabled={backtestLoading || backtestThresholdInvalid}>{backtestLoading ? "Running backtest…" : backtestMode === "walk_forward" ? "Run walk-forward evaluation" : "Run backtest"}</button>
            </form>
            <article className="panel backtest-output" aria-live="polite">
              <div className="panel-heading"><div><h3>{backtest ? `${backtest.symbol} results` : "Backtest results"}</h3><p>{backtest ? `${backtest.strategy_id.replace(/_/g, " ")} · ${backtest.data_source} data` : "Configure a run to see performance"}</p></div>{backtest && <span className="count-badge">{"folds" in backtest ? `${backtest.fold_count} folds` : `${backtest.trade_count} trades`}</span>}</div>
              {backtest ? <>
                {backtest.data_source === "synthetic" && <p className="research-disclaimer">Synthetic sample data is illustrative and does not represent actual market performance.</p>}
                {"folds" in backtest ? <>
                  <p className="research-muted">Each row reports performance on that fold’s held-out test window. Costs use the walk-forward endpoint defaults.</p>
                  {backtest.fold_count > 0 && <div className="table-wrap"><table><thead><tr><th>Strategy</th><th>Mean return</th><th>Median return</th><th>Profitable folds</th><th>Worst drawdown</th><th>Mean Sharpe</th></tr></thead><tbody>{Object.entries(backtest.summary).map(([strategy, stats]) => <tr key={strategy}><td>{strategy.replace(/_/g, " ")}</td><td>{(stats.mean_return * 100).toFixed(2)}%</td><td>{(stats.median_return * 100).toFixed(2)}%</td><td>{stats.profitable_folds}/{stats.folds} ({(stats.profitable_fold_rate * 100).toFixed(0)}%)</td><td>{(stats.worst_drawdown * 100).toFixed(2)}%</td><td>{stats.mean_sharpe_ratio.toFixed(2)}</td></tr>)}</tbody></table><p className="research-muted">Return summaries are arithmetic averages across separate test folds; they are not compounded.</p></div>}
                  {backtest.folds.length ? <div className="table-wrap"><table><thead><tr><th>Fold</th><th>Test window</th><th>Selected return</th>{backtest.strategy_id !== "moving_average" && <th>Moving average</th>}<th>Buy &amp; hold</th><th>Sharpe</th><th>Max drawdown</th><th>Trades</th></tr></thead><tbody>{backtest.folds.map((fold) => <tr key={fold.fold}><td>{fold.fold}</td><td>{new Date(fold.test_start).toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata" })} – {new Date(fold.test_end).toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata" })}</td><td>{(((fold.metrics.total_return ?? 0) * 100)).toFixed(2)}%</td>{backtest.strategy_id !== "moving_average" && <td>{(((fold.comparison.moving_average?.total_return ?? 0) * 100)).toFixed(2)}%</td>}<td>{(((fold.comparison.buy_and_hold?.total_return ?? 0) * 100)).toFixed(2)}%</td><td>{(fold.metrics.sharpe_ratio ?? 0).toFixed(2)}</td><td>{(((fold.metrics.max_drawdown ?? 0) * 100)).toFixed(2)}%</td><td>{fold.metrics.trade_count ?? 0}</td></tr>)}</tbody></table></div> : <p className="research-muted">The selected history is too short to create a complete fold.</p>}
                </> : <>
                  <div className="backtest-metrics"><BacktestMetric label="Total return" value={`${((backtest.metrics.total_return ?? 0) * 100).toFixed(2)}%`} /><BacktestMetric label="Sharpe ratio" value={(backtest.metrics.sharpe_ratio ?? 0).toFixed(2)} /><BacktestMetric label="Max drawdown" value={`${((backtest.metrics.max_drawdown ?? 0) * 100).toFixed(2)}%`} /><BacktestMetric label="Ending equity" value={formatMoney(backtest.ending_equity)} /></div>
                  <div className="backtest-comparison"><span>Strategy comparison using the same window and costs</span><strong>Moving average {( (backtest.comparison.moving_average?.total_return ?? 0) * 100).toFixed(2)}%</strong><strong>Buy &amp; hold {( (backtest.comparison.buy_and_hold?.total_return ?? 0) * 100).toFixed(2)}%</strong></div>
                  <div className="equity-chart"><svg viewBox="0 0 760 180" role="img" aria-label="Backtest equity curve"><polyline points={equityPolyline(backtest.equity_curve)} fill="none" stroke="#62d6a0" strokeWidth="2.5" vectorEffect="non-scaling-stroke" /></svg><div><span>Equity curve</span><span>{backtest.equity_curve.length} observations</span></div></div>
                  <h4>Closed trades</h4>
                  {backtest.trades.length ? (
                    <div className="table-wrap">
                      <table>
                        <thead><tr><th>Entry</th><th>Exit</th><th>Exit reason</th><th>Qty</th><th>Entry price</th><th>Exit price</th><th>P&amp;L</th></tr></thead>
                        <tbody>
                          {backtest.trades.slice().reverse().slice(0, 20).map((trade) => (
                            <tr key={`${trade.entry_time}-${trade.exit_time}`}>
                              <td>{new Date(trade.entry_time).toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata" })}</td>
                              <td>{new Date(trade.exit_time).toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata" })}</td>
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
                </>}
              </> : <EmptyState>Run a historical simulation to see metrics, equity, and trade history.</EmptyState>}
              <p className="research-footnote">Backtest fills use next-bar opens and include transaction-cost assumptions. Historical results do not predict future returns.</p>
            </article>
          </div>
        </section>
        <section className="research-section" id="research">
          <div className="section-heading"><div><p className="eyebrow">Structured inputs only</p><h2>Market research</h2></div><span className="readonly-tag">NON-TRADING</span></div>
          <div className="research-grid">
            <form className="panel research-form" onSubmit={runResearch}>
              <div className="research-form-heading"><p className="eyebrow">Analysis inputs</p><h3>Market context</h3></div>
              <p className="research-disclaimer">Provide a snapshot and source text for a local summary. This assistant does not fetch market data or place trades.</p>
              <fieldset className="research-fieldset">
                <legend>Instrument</legend>
                <label>Symbol<input required value={researchSymbol} onChange={(event) => setResearchSymbol(event.target.value)} /></label>
                <div className="research-numbers">
                  <label>Price (INR)<input type="number" min="0" step="any" value={researchPrice} onChange={(event) => setResearchPrice(event.target.value)} /></label>
                  <label>Change (%)<input type="number" step="any" value={researchChange} onChange={(event) => setResearchChange(event.target.value)} /></label>
                  <label>Volume<input type="number" min="0" step="any" value={researchVolume} onChange={(event) => setResearchVolume(event.target.value)} /></label>
                </div>
              </fieldset>
              <fieldset className="research-fieldset">
                <legend>Research sources</legend>
                <label>Headlines<textarea rows={3} value={researchNews} onChange={(event) => setResearchNews(event.target.value)} placeholder="One headline per line" /></label>
                <label>Research documents<textarea rows={3} value={researchDocuments} onChange={(event) => setResearchDocuments(event.target.value)} placeholder="One source excerpt per line" /></label>
              </fieldset>
              <fieldset className="research-fieldset">
                <legend>Objective</legend>
                <label>Research question<textarea rows={2} value={agentObjective} onChange={(event) => setAgentObjective(event.target.value)} /></label>
              </fieldset>
              {researchError && <p className="research-error" role="alert">Research unavailable: {researchError}</p>}
              {agentError && <p className="research-error" role="alert">Agent unavailable: {agentError}</p>}
              <div className="research-actions">
                <button className="refresh-button research-submit" type="submit" disabled={researchLoading}>{researchLoading ? "Preparing summary…" : "Generate summary"}</button>
                <button className="refresh-button research-submit" type="button" onClick={() => void runAgent()} disabled={agentLoading || !researchSymbol.trim() || !agentObjective.trim()}>{agentLoading ? "Reviewing inputs…" : "Run research agent"}</button>
              </div>
            </form>
            <article className="panel research-result" aria-live="polite">
              <div className="panel-heading"><div><h3>{research ? `${research.symbol} research brief` : "Research brief"}</h3><p>Generated from the inputs supplied</p></div>{research && <span className="count-badge">{research.provider}</span>}</div>
              {research ? <>
                <p className="research-summary">{research.summary}</p>
                <h4>Highlights</h4><ul>{research.highlights.map((item) => <li key={item}>{item}</li>)}</ul>
                <h4>Risks and uncertainty</h4><ul>{research.risks.map((item) => <li key={item}>{item}</li>)}</ul>
              </> : <EmptyState>Enter a symbol and optional context to create a research brief.</EmptyState>}
              <p className="research-footnote">Rule-based local interpretation of user-provided data, not an LLM response. Verify source facts independently; this is not a trading instruction.</p>
            </article>
          </div>
          <article className="panel agent-result" aria-live="polite">
            <div className="panel-heading"><div><h3>{agentReport ? `${agentReport.symbol} research workflow` : "Research agent"}</h3><p>Deterministic workflow using only the inputs above</p></div>{agentReport && <span className="count-badge">{agentReport.sentiment.sentiment} sentiment</span>}</div>
            {agentReport ? <div className="agent-result-grid">
              <section className="agent-result-column"><h4>Review plan</h4><ul>{agentReport.plan.map((item) => <li key={item}>{item}</li>)}</ul><h4>Checks</h4><ul>{agentReport.actions.map((item) => <li key={item}>{item}</li>)}</ul></section>
              <section className="agent-result-column"><h4>Retrieved research</h4>{agentReport.research_context.sources.length ? <ul>{agentReport.research_context.sources.map((source) => <li key={source.source_id}><strong>[{source.source_id}]</strong> {source.excerpt}</li>)}</ul> : <p className="research-muted">{agentReport.research_context.answer}</p>}<h4>Risks and data gaps</h4><ul>{agentReport.risks_and_uncertainties.map((item) => <li key={item}>{item}</li>)}</ul></section>
            </div> : <EmptyState>Ask a question above to run the research workflow.</EmptyState>}
            <p className="research-footnote">This workflow does not fetch or verify data, call an LLM, or approve or submit an order.</p>
          </article>
          <article className="panel job-panel" aria-live="polite">
            <div className="panel-heading"><div><p className="eyebrow">Redis worker</p><h3>Background research job</h3></div><span className={`monitoring-status ${job?.status ?? "unavailable"}`}>{job?.status ?? "idle"}</span></div>
            <form className="job-form" onSubmit={submitJob}>
              <label>Job type<select value={jobType} onChange={(event) => setJobType(event.target.value)}><option value="ai_research">AI research summary</option><option value="backtest">Synthetic moving-average backtest</option></select></label>
              <button className="refresh-button" type="submit" disabled={jobLoading}>Queue job</button>
            </form>
            {jobError && <p className="research-error" role="alert">{jobError}</p>}
            {job ? <>
              <div className="job-status">
                <span>Job ID</span><strong>{job.id}</strong>
                <span>State</span><strong className={`job-state-text ${job.status}`}>{job.status}</strong>
              </div>
              <div className="job-controls">
                <span className={jobPolling ? "job-polling active" : "job-polling"}>
                  {jobPolling ? "Checking status…" : job.status === "queued" || job.status === "running" ? "Auto-refresh every 2 seconds" : "Polling stopped"}
                </span>
                <button className="job-refresh-button" type="button" onClick={() => void refreshJob(true)} disabled={jobLoading || job.status === "succeeded" || job.status === "failed"}>
                  {jobLoading ? "Refreshing…" : "Refresh status"}
                </button>
              </div>
              {job.error && <p className="research-error">{job.error}</p>}
              {job.result && <pre className="job-result">{JSON.stringify(job.result, null, 2)}</pre>}
            </> : <p className="research-muted">Queue a bounded research or historical simulation job.</p>}
            <p className="research-footnote">Jobs use the Redis worker in Compose and remain informational. They cannot place or approve paper/live orders.</p>
          </article>
        </section>
        <footer>Research and paper-trading workspace <span>•</span> No live orders are enabled</footer>
      </section>
    </main>
  );
}

function Metric({ label, value, note, tone }: { label: string; value: string; note: string; tone?: "positive" | "negative" }) {
  return <article className={`metric-card${tone ? ` metric-card--${tone}` : ""}`}><span>{label}</span><strong className={tone ? `${tone}-text` : ""}>{value}</strong><small>{note}</small></article>;
}

function EmptyState({ children }: { children: ReactNode }) {
  return <div className="empty-state"><span aria-hidden="true">◌</span><p>{children}</p></div>;
}

function BacktestMetric({ label, value }: { label: string; value: string }) {
  return <div><span>{label}</span><strong>{value}</strong></div>;
}

function equityPolyline(points: SingleBacktestPayload["equity_curve"]) {
  if (points.length < 2) return "";
  const values = points.map((point) => point.equity);
  const min = Math.min(...values);
  const range = Math.max(...values) - min || 1;
  return values.map((value, index) => {
    const x = (index / (values.length - 1)) * 740 + 10;
    const y = 160 - ((value - min) / range) * 140;
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(" ");
}

export default App;
