export type DashboardPayload = {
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

export type ResearchClaim = { text: string; citations: string[] };

export type ResearchSource = {
  id: string;
  kind: "market_data" | "indicators" | "market_snapshot" | "news" | "document";
  text: string;
  meta?: { origin?: string; source?: string | null; published_at?: string | null };
};

export type ResearchDataUsed = {
  stored_data: boolean;
  market_data?: { data_source: string; delayed: boolean; freshness: { last_bar_date: string; sessions_behind: number; stale: boolean } | null } | null;
  stored_bars?: number;
  stored_news?: number;
  news_status?: string;
};

export type ResearchGeneration = {
  engine: "llm" | "rule_based";
  llm_status: string;
  model: string | null;
  detail: string | null;
  refusal_category: string | null;
  cost_usd?: number;
};

export type ResearchReport = {
  symbol: string;
  provider: string;
  summary: string;
  summary_citations: string[];
  highlights: ResearchClaim[];
  risks: ResearchClaim[];
  confidence: string;
  sources: ResearchSource[];
  generation: ResearchGeneration;
  data_used?: ResearchDataUsed;
};

export type AgentReport = {
  symbol: string;
  status: string;
  objective: string;
  plan: string[];
  actions: string[];
  sentiment: { sentiment: string; score: number; headline_count: number };
  research_context: { answer: string; citations: string[]; sources: { source_id: string; excerpt: string; relevance_score: number }[] };
  risks_and_uncertainties: string[];
};

export type MonitoringPayload = {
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
  market_data?: WatchlistReport;
};

/** Monitoring's view of the daily-refreshed market data watchlist. */
export type WatchlistReport = {
  status: "healthy" | "warning" | "disabled";
  watchlist: string[];
  due_session: string | null;
  last_refresh: {
    session: string | null;
    attempted_session: string | null;
    attempted_at: string | null;
    succeeded: boolean | null;
    error: string | null;
  } | null;
  symbols: {
    symbol: string;
    stored: boolean;
    last_bar_date: string | null;
    sessions_behind: number | null;
    stale: boolean;
    refresh_status: string | null;
    refresh_error: string | null;
  }[];
};

/** How far stored bars are behind the last completed NSE/BSE session. */
export type Freshness = {
  last_bar_at: string;
  last_bar_date: string;
  last_completed_session: string;
  sessions_behind: number;
  stale: boolean;
};

export type MarketDataStatus = {
  symbol: string;
  stored: boolean;
  bar_count: number;
  first_bar_at: string | null;
  data_source: string | null;
  delayed: boolean | null;
  freshness: Freshness | null;
};

export type SingleBacktestPayload = {
  /** The strategy parameters the run used, defaults included. */
  parameters?: Record<string, number>;
  symbol: string;
  strategy_id: string;
  data_source: string;
  delayed: boolean;
  freshness: Freshness | null;
  initial_cash: number;
  ending_equity: number;
  trade_count: number;
  metrics: Record<string, number | null>;
  comparison: Record<string, Record<string, number | null>>;
  equity_curve: { timestamp: string; equity: number; drawdown: number }[];
  trades: { entry_time: string; exit_time: string; quantity: number; entry_price: number; exit_price: number; pnl: number; holding_bars: number; exit_reason: string }[];
};

export type WalkForwardBacktestPayload = {
  /** The strategy parameters the run used, defaults included. */
  parameters?: Record<string, number>;
  symbol: string;
  strategy_id: string;
  model_type: string | null;
  data_source: string;
  delayed: boolean;
  freshness: Freshness | null;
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

export type BacktestPayload = SingleBacktestPayload | WalkForwardBacktestPayload;

export type BackgroundJob = {
  id: string;
  status: "queued" | "running" | "succeeded" | "failed";
  payload: Record<string, unknown>;
  result?: Record<string, unknown>;
  error?: string;
};

export type StrategyMode = "single" | "walk_forward" | "signals";

/** One entry of GET /api/strategies. */
export type StrategyParameter = {
  name: string;
  label: string;
  kind: "int" | "float";
  default: number;
  minimum: number;
  maximum: number;
  description: string;
};

export type StrategyInfo = {
  id: string;
  name: string;
  description: string;
  kind: "rule" | "model";
  modes: StrategyMode[];
  parameters: StrategyParameter[];
};

export type StrategySchedule = {
  id: string;
  symbol: string;
  strategy_id: string;
  parameters: Record<string, unknown>;
  stop_loss_fraction: number;
  take_profit_fraction: number | null;
  enabled: boolean;
  created_at: string;
  updated_at: string;
  in_watchlist: boolean;
  note: string | null;
};

export type SchedulesPayload = {
  count: number;
  schedules: StrategySchedule[];
  trading_enabled: boolean;
};

export type AutomationRun = {
  id: string;
  kind: "schedules" | "fills";
  trigger: "refresh" | "manual";
  status: "ran" | "partial" | "skipped";
  reason: string | null;
  started_at: string;
  finished_at: string;
  symbols: string[];
  summary: Record<string, number>;
};
