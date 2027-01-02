# AI Automated Trading Platform

A modular research and paper-trading platform focused on Indian markets. Monetary values are denominated in Indian rupees (INR), and dashboard timestamps use India Standard Time. Development starts in paper mode; live trading is not implemented.

## Requirements

- Python 3.12 or newer and [uv](https://docs.astral.sh/uv/)
- Docker Desktop for the full local stack

## Local setup

```sh
cp .env.example .env
uv sync --extra dev
make run
```

The API listens at <http://localhost:8001>. Interactive API documentation is at <http://localhost:8001/docs>.

Run the read-only React operations dashboard in a second terminal:

```sh
cd frontend
npm install
npm run dev
```

It opens at <http://localhost:5173> and proxies `/api` requests to `http://localhost:8001` by default. Set `VITE_API_URL` to a different API origin when the backend is hosted elsewhere. The dashboard displays currency in INR and times in IST, refreshes every 30 seconds, and shows portfolio, individual recent paper executions with fill quantity, price, fees, execution time and fill-level slippage, pre-trade risk limits, model monitoring, alert snapshots, and current paper-account return and P&amp;L. It does not submit or fill orders.

The [`notebooks/`](notebooks/README.md) directory contains seven reproducible research notebooks for data exploration, feature engineering, backtesting, ML evaluation, walk-forward validation, and portfolio accounting. They use synthetic data and the project’s production modules.

See [Architecture](docs/architecture.md) for the current component diagram, research and paper-order flows, deployment services, and operational boundaries.

For endpoint paths, request examples, access requirements, and common errors, see the [API reference](docs/api.md). FastAPI's interactive API page is available at <http://localhost:8001/docs>.

The **AI Research** section accepts a symbol, optional market snapshot, headlines, and document excerpts, then calls `POST /api/ai/research`. By default the brief is grounded in this platform's stored data for the symbol, which become the first sources: price action from the stored daily bars (last close, 1-, 5- and 20-session returns, the high-low range over up to 250 sessions, volume), indicators computed from them (RSI, SMA 20/50, EMA 20, MACD, ATR, volatility), and up to 10 recent stored headlines. The bars are labeled as delayed end-of-day data with how many sessions behind they are, and stale bars are flagged as a risk. Untick **Use stored bars, indicators and news** (`use_stored_data: false`) to leave them out. Each input you add also becomes a numbered source (S1, S2, ...): the snapshot's price, change and volume, each headline (stored headlines that repeat yours are dropped), each excerpt. With the LLM on, Claude writes the brief as JSON in which the summary and every highlight cite source ids. The server rejects the answer, and returns the rule-based brief instead, if it cites an id that was not supplied, leaves a summary or highlight uncited, or tells the reader to trade. Source text is passed as data, and the prompt tells Claude to ignore any instructions in it. With the LLM off, the local brief cites the same sources and fills the price, change and volume you leave out from the stored bars. The response's `generation` field says which engine answered and why Claude was not used. Prices are labeled INR. The brief does not fetch external data and cannot place orders. Background `ai_research` jobs still use the local brief.

**LLM client (off by default).** `backend/app/services/llm.py` calls Claude through the Anthropic SDK when `LLM_ENABLED=true` (model `LLM_MODEL`, default `claude-opus-5-6`, with adaptive thinking, `LLM_EFFORT` and the API's server-side refusal fallback). Every problem (LLM off, API or network error, refusal, cut-off or malformed output) becomes a status rather than an error, and `complete_or_fallback` then uses the rule-based path, reporting which engine produced the result and the tokens used. Credentials: `ant auth login` (or set `ANTHROPIC_API_KEY`; Docker needs the key; ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart). `GET /api/ai/status` shows whether it is on. **Cost and safety:** each research request that uses Claude records its model, tokens, refusal category and estimated cost (from Anthropic's published per-token prices in `backend/app/services/llm_pricing.py`) on its audit log entry (migration `20261230_0021`). Before each call, today's spend (from midnight India time) is summed from the audit log. At or over `LLM_DAILY_BUDGET_USD` (default $5), research uses the rule-based brief with status `over_budget`, and if the spend can't be read, Claude isn't called either. The cap is checked before each call, so calls in flight can take the total past it by about one call. Costs are estimates: the Claude Console has the billed amounts. A refusal falls back to the rule-based brief and is logged with its category. **Eval set:** `backend/evals/research_cases.json` holds 8 research cases: grounding, stale bars, a prompt injection in a headline, a snapshot that conflicts with the bars, thin sources, a request for advice, negative news, short history. Each case is graded by code. `uv run python scripts/run_research_eval.py` lists the cases and the expected cost (about $0.56) without sending anything. Add `--yes` to run them against Claude: it's billed, and it stops at `--max-cost`, default $1. Tests use `ScriptedLLMClient` and a mocked transport and never call the API. LLM output is research only: it never places, approves or changes orders.

`POST /api/ai/rag` accepts a query and either a list of trusted document excerpts or `sources` objects with caller-assigned `source_id` and `text`. It splits long sources into overlapping chunks and ranks them with lexical inverse-document-frequency scoring. Responses include source IDs, chunk indexes, excerpt text, and relevance scores; answer text cites the source IDs used. If no supplied excerpt matches query terms, it returns `no_relevant_sources` without presenting an unrelated excerpt as an answer. This is lexical retrieval, not an embedding model or an LLM, so review the cited source text directly.

The dashboard's **Run research agent** action calls `POST /api/agents/run` with a research question and optional market snapshot, headlines, and document excerpts. The endpoint derives price change and trailing technical indicators from up to 300 locally stored OHLCV bars, and fills missing headlines from persisted news articles for the symbol. Supplied snapshot fields and headlines take precedence. The response identifies each market/news input source and includes usable input data, observations, risks, uncertainties, cited document sources, and a non-binding analysis. It reports that account-level risk limits were not evaluated. The workflow does not fetch external data, call an LLM, or place/approve orders. Callers can provide `sources` objects with stable IDs to preserve references through retrieval.

Submit caller-supplied news with `POST /api/news/ingest` (API key required when auth is enabled), then read analyzed headlines with `GET /api/news?symbol=RELIANCE.NS`. Ingestion normalizes text, deduplicates by symbol/source/headline, and stores a local keyword sentiment label and score. Its confidence field is the absolute score, not a calibrated probability. The service does not fetch external feeds. Apply migration `20261114_0015` before using these endpoints.

`GET /api/performance/summary` reports the current paper account's marked equity, total return from initial cash, realized and unrealized P&amp;L, recorded fill counts, exit-fill win rate, profit factor, and fees. Exit metrics use net realized P&amp;L from sell fills that have this value recorded; older fills without it are excluded. The service persists equity observations at startup, fills, and paper market updates. Once at least two daily observations exist, the report also calculates Sharpe ratio, maximum drawdown, and CAGR from that observed history. Apply migrations through `20261225_0020` with `make migrate` before starting the updated service.

Start PostgreSQL and Redis before running the API. The complete stack, including the API, PostgreSQL, Redis, and production-built dashboard, starts with `docker compose up --build`. The dashboard is available at <http://localhost:5173> and the API at <http://localhost:8001>. Set `VITE_API_URL` to the browser-reachable API origin when deploying elsewhere; it is embedded into the frontend at image build time. Set `FRONTEND_PORT` and `API_PORT` to change the dashboard/API published ports. Compose publishes PostgreSQL on host port `55432` and Redis on host port `56379` by default; set `POSTGRES_PORT` and `REDIS_PORT` to override these host ports. The corresponding `.env` defaults are `55432` and `56379`, respectively. Compose uses local-only development credentials by default; override them with environment variables for non-local use. For a separately started API, apply schema changes with `make migrate` before `make run`.

## Checks

```sh
make test
make lint
```

`make test` needs no PostgreSQL or Redis: the tests use the in-memory test mode and fakes, and point the database and Redis addresses at a closed port, so they cannot reach a real database by accident. Tests marked `db` store data in PostgreSQL and are skipped unless `TEST_DATABASE_URL` is set. `make test-db` runs them against the Compose PostgreSQL (`docker compose up -d postgres`). It creates and migrates a separate `trading_test` database, and empties its tables before each test so tests cannot affect each other. The URL must name a database with `test` in its name. CI runs both sets in separate jobs.

The dashboard has its own tests, which use Vitest with Testing Library and a fake API, so no backend is needed. Run them with `cd frontend && npm test`, or `npm run test:watch` while editing. The dashboard code is in `frontend/src`:
- `api/`: response types and the fetch client that adds the API key;
- `lib/`: formatting, and building the request for backtests and research;
- `hooks/`: dashboard data, the API key and the active section;
- `components/` and `sections/`: the page itself.

`GET /health` checks API liveness. `GET /health/ready` checks PostgreSQL, Redis, market-data access (the stored-bar cache), the paper broker adapter, and model-service configuration; it returns 503 when any required check is unavailable. `GET /api/deployment/status` also reports those service states plus the configured environment and broker/trading modes, with `status` set to `degraded` when a required dependency or adapter is unavailable.

## Deployment

The backend and dashboard use separate containers. The backend image is built from the repository root, runs as the configured Uvicorn service, and has no live broker adapter. The dashboard is built as static assets and served by Nginx with SPA fallback, same-origin `/api` proxying, WebSocket upgrades, and a container health endpoint. `BACKEND_URL` configures the Nginx upstream (Compose uses `http://backend:8000`). Compose waits for PostgreSQL/Redis and backend readiness before starting dependent services. CI runs the tests without services, the database tests against PostgreSQL, lint/format checks, validates Compose configuration, builds both container images, and starts the complete stack for a read-only smoke check; tagged releases publish separate backend and frontend images to GitHub Container Registry.

`POST /api/jobs` queues bounded AI research or synthetic backtest work for a Redis-backed worker; `GET /api/jobs/{job_id}` returns status and the result or error. Development/test mode uses an in-process in-memory job store, while Compose runs a separate `worker` service. Jobs remain informational and cannot place or approve orders.

The worker also refreshes the market data watchlist. Set `MARKET_DATA_WATCHLIST` to comma-separated `.NS`/`.BO` symbols (up to 100; Docker Compose defaults to `RELIANCE.NS,TCS.NS,INFY.NS`, and an empty value turns the refresh off). Once per completed session, an hour after the 15:30 IST close and only on trading days, the worker syncs each symbol's full history from Yahoo Finance into PostgreSQL, so dividend and split adjustments are picked up. It records the outcome in Redis, so a restart does not refresh twice and a worker that was down catches up when it starts. If no symbol could be refreshed, it tries again after 15 minutes. A Redis lock keeps two workers from refreshing at once. The API checks Redis every minute and reloads only the symbols whose stored bars changed, whether the worker, a sync or an ingest changed them. `GET /api/monitoring/overview` and the dashboard's monitoring panel show each watchlist symbol's last bar, how many sessions behind it is and its last refresh result, with an alert for every stale, missing or failed symbol. Set the same watchlist for the backend and the worker; Compose does.

The dashboard **Market research** section includes a background-job panel for queuing AI research or synthetic moving-average backtests and polling their status. It displays status and JSON results only; it does not expose order actions.

After starting the complete stack, run `make docker-smoke` to check backend liveness/readiness, deployment status, and frontend health. Override endpoints with `SMOKE_API_URL` and `SMOKE_FRONTEND_URL` when the published ports differ. The check is read-only and does not create paper orders or mutate account state.

The backend image installs the exact dependency versions in `uv.lock` (the build fails if the lock no longer matches `pyproject.toml`; run `uv lock` after changing dependencies) and runs as the unprivileged `app` user (uid 10001), which can read but not change the application code.

For a hosted deployment, provide a managed PostgreSQL database and Redis service, set `APP_ENV=production`, enable API authentication with a unique `API_KEY` of at least 32 characters, and configure `CORS_ALLOWED_ORIGINS` for the dashboard origin. Set `VITE_API_URL` to the public HTTPS API origin before building the frontend image. Keep `ENABLE_TRADING=false`; the application has no live broker integration. Never use Compose's local fallback database credentials on a public host.

## Market data

`trading.data.providers.yahoo.YahooFinanceProvider` fetches daily NSE (`.NS`) and BSE (`.BO`) bars from Yahoo Finance's public chart API. It returns completed sessions only (a session counts as complete one hour after the 15:30 IST close), stamps each bar at its 09:15 IST open, and adjusts open, high, low and close for splits and dividends using Yahoo's adjusted close; volume is as reported. It retries timeouts, rate limits and server errors up to three times, then raises `MarketDataUnavailableError`; unknown symbols raise `MarketDataNotFoundError`. The API is unofficial and delayed, can change or limit requests, and its terms cover personal use. Later dividends change the adjusted history, so stored bars must be refreshed after one. Its tests use a fake API and make no network requests.

`POST /api/market-data/sync` copies these bars into PostgreSQL. Send `{"symbols": ["RELIANCE.NS", "TCS.BO"]}` (1 to 25 exchange symbols) with optional `start` and `end` IST dates; without them it fetches the full history. It returns `202` with a `job_id`; poll `GET /api/jobs/{job_id}` for one result per symbol (`synced`, `not_found`, `unavailable` or `failed`, with bar counts and dates). The job fails only if every symbol fails. Each sync replaces the symbol's stored bars in the fetched window, from `start` (or the first bar returned) to `end` (or the last bar), in one transaction, so a re-sync picks up dividend and split adjustments and removes bars from other sources in that window; bars outside it are kept. Every stored bar records its `source` (`yahoo` or `ingest`) and `stored_at` time. The job runs inside the API process and refreshes the bars that process serves; if the API restarts mid-sync, run it again, since syncing is safe to repeat. Apply migration `20261225_0020` first.

The API reads only stored bars: quotes, history, validation, features, strategy signals and backtests return 404 for a symbol with nothing stored, saying how to get data. Pass `synthetic=true` to use illustrative synthetic bars instead. Responses name the `data_source` (`yahoo`, `ingest`, a mix such as `ingest+yahoo`, or `synthetic`), mark stored bars `delayed` (end of day, never live), and report `freshness`: the last bar's date and how many completed sessions it is behind. `GET /api/market-data/status` reports this for a symbol without failing. The dashboard's **Backtesting** section shows it for the chosen symbol, labelled "Delayed · end of day", warns when the bars are behind, syncs `.NS` and `.BO` symbols from Yahoo Finance with one button, and has a checkbox for synthetic sample data. Background backtest jobs still run on synthetic bars, because the worker has no database access, and must ask for them with `"synthetic": true`.

Generate a reproducible synthetic OHLCV CSV with `uv run python scripts/generate_synthetic_data.py`. The default sample symbol is `RELIANCE.NS` (NSE); use `.NS` for NSE listings and `.BO` for BSE listings when supplying symbols. Every endpoint checks symbols the same way: a ticker of up to 20 letters, digits, `&` or `-` (for example `M&M.NS` or `BAJAJ-AUTO.BO`), upper-cased, with `.NS`, `.BO` or no suffix; a bare ticker such as `DEMO` names synthetic or uploaded data. Other suffixes return 422. The NSE/BSE calendar (`trading.market.trading_calendar`) uses the 09:15-15:30 IST session and the weekday holidays in `backend/trading/market/holidays.py`. That list comes from a broker page, not the exchange circular, and covers only the dates it states; outside them only weekends count as closed, and `GET /api/market-data/calendar` says so. Synthetic prices are illustrative and are not actual Indian market data. CSV data uses `timestamp,symbol,open,high,low,close,volume`; run it through `trading.data.validation.validate_ohlcv` before research. Validation reports problems and normalizes timestamps/order, but does not drop rows or repair prices.

Generate causal, per-symbol features with:

```python
from trading.data.synthetic import generate_synthetic_ohlcv
from trading.features.feature_pipeline import engineer_features

bars = generate_synthetic_ohlcv()
features = engineer_features(bars)
```

Rolling features use current and prior observations only. Warm-up periods remain missing; they are not backfilled.

## Baseline strategy

Generate structured moving-average crossover signals from engineered features:

```python
from trading.data.synthetic import generate_synthetic_ohlcv
from trading.features.feature_pipeline import engineer_features
from trading.strategies.moving_average import MovingAverageCrossoverStrategy

features = engineer_features(generate_synthetic_ohlcv())
signals = MovingAverageCrossoverStrategy().generate_signals(features)
```

The default strategy uses SMA 20 and SMA 50. It emits BUY or SELL only on a crossover and HOLD otherwise. Signals are observations at bar close, not orders; any execution must be evaluated no earlier than the next bar and pass separate risk controls.

Backtest with next-bar-open fills, the illustrative default cost model, and optional protective exits:

```python
from trading.backtesting.engine import BacktestEngine
from trading.backtesting.metrics import calculate_performance_metrics
from trading.backtesting.costs import TransactionCosts
from trading.backtesting.engine import BacktestConfig

result = BacktestEngine().run(features, MovingAverageCrossoverStrategy())
metrics = calculate_performance_metrics(result.equity_curve, result.trades)
# Replace the illustrative default rates with your documented assumption.
custom_engine = BacktestEngine(BacktestConfig(costs=TransactionCosts(commission_rate=0.0005)))
# Optional: set `stop_loss_fraction=0.02` and/or `take_profit_fraction=0.05`
# on BacktestConfig to enable protective exits relative to the entry fill.
```

Default costs are placeholders (10 bps commission, 5 bps slippage, 2 bps spread); set `BacktestConfig(costs=TransactionCosts(...))` to match a documented market/broker assumption. Stop-loss and take-profit fractions are disabled by default. Stop-market exits use the stop level or a worse opening gap, then apply adverse slippage and spread. Take-profit limit exits use the target or a better opening price and apply commission. If a bar touches both levels, the simulator assumes the stop occurred first. The engine is single-symbol and long-only. Open final positions are marked to market, not forcibly liquidated.

`GET /api/backtests/run` reports the moving-average strategy beside a cost-adjusted Buy & Hold baseline over the same window. Sharpe and Sortino ratios are annualized for the bar size, which is worked out from the timestamps of the full price history and reported as `periods_per_year`: for example 252 for daily bars, 1,764 for hourly NSE bars, and 8,760 for hourly bars around the clock, such as the synthetic data. Results include turnover and turnover ratio, monthly returns, trade outcome/holding-period distributions, and equity/drawdown points. Optional `stop_loss_fraction` and `take_profit_fraction` query parameters enable protective exits.

Run chronological walk-forward evaluation with `GET /api/backtests/walk-forward`. The endpoint reports separate training, validation, and test ranges, per-test-fold metrics, and summary statistics for the selected strategy and its Moving Average and Buy & Hold comparisons. Summaries include mean and median fold return, profitable-fold rate, worst drawdown, and mean Sharpe ratio; fold returns are averaged independently and are not compounded. Every fold compares the selected strategy with Moving Average and Buy & Hold on the same held-out test bars and transaction cost assumptions. The ML path constructs the target as next-bar close direction, fits only on the training window (the final training label becomes observable by the first validation close), then evaluates on the later test window. Rows with unavailable warm-up features are excluded from fitting. This is a baseline comparison, not a guarantee of future performance.

Backtests, model training, predictions, and strategy calculations run in a pool of four worker threads, so the API keeps answering other requests; further calculations wait for a free thread.

Example ML walk-forward request:

```sh
curl 'http://localhost:8001/api/backtests/walk-forward?symbol=RELIANCE.NS&limit=1000&training_window=252&validation_window=63&test_window=63&step_size=63&strategy_id=ml_probability&model_type=logistic_regression&buy_threshold=0.65&sell_threshold=0.35'
```

The baseline `POST /api/ml/train` endpoint supports Logistic Regression (default) and Random Forest via `model_type`; both use chronological splits (60% train, 20% validation, remaining rows test by default). Logistic Regression scaling is fit only on the training window. Its `metrics` field reports held-out test performance, and `validation_metrics` is reported separately. The response includes a dataset hash and model-version identifier. The trained pipeline and metadata are persisted in PostgreSQL by the `registered_models` migration. Training labels are supplied by the caller and must represent the intended future-period target; the endpoint does not construct targets from raw prices. Use `GET /api/models` to list registry entries and `POST /api/models/{model_version}/predict` with one feature value per registered feature to run an inference. Promote a selected version with `POST /api/models/{model_version}/promote`, inspect it with `GET /api/models/active`, and call `POST /api/models/predict` for default inference. Promotion only changes which registered model receives default predictions; it does not enable trading. Model artifacts are Python pickle data generated by this service; only trusted database artifacts should be loaded.

The `MLProbabilityStrategy` adapter converts a trusted trained artifact's positive-class probabilities into BUY/SELL/HOLD signals using configurable thresholds. Use it with `BacktestEngine` on a strictly out-of-sample feature frame; the engine executes close-time signals at the next bar open. The model must not have been trained on any evaluated rows, and labels should describe the future horizon represented by the strategy. The single-window API can backtest a promoted active model or an exact registered `model_version` with `strategy_id=registered_model`; the response also compares Moving Average and Buy & Hold. Missing model features or unavailable models return explicit API errors. Walk-forward ML uses refit training artifacts rather than registered production artifacts.

Each prediction response now includes a `prediction_id`; prediction inputs and outputs are stored for monitoring. After the target period has elapsed, record its binary outcome with `POST /api/models/predictions/{prediction_id}/outcome` and `{"actual_label": 1}` (requires API auth when enabled). Identical retries are safe; a different label cannot overwrite an outcome. Model monitoring compares observed feature means with the training-window baseline and computes accuracy, precision, and recall from labeled observations. Feature drift is the distance between the live and training means, measured in training standard deviations (`feature_drift_unit: baseline_std`): 0.5 or more is a warning and 1.0 or more is critical. Models registered before standard deviations were recorded, and features that were constant in training, are listed in `feature_drift_unavailable` instead; retrain such a model to enable drift alerts. It reports `collecting` until at least 20 observations exist, flags feature drift after that threshold, and withholds quality alerts until at least 20 outcomes are labeled. Apply the `model_observations` migration before using these endpoints.

## Strategy decisions and paper orders

After ingesting Indian-market OHLCV data, run the latest moving-average signal through risk checks with `POST /api/strategies/run` using `{"symbol":"RELIANCE.NS","stop_loss_fraction":0.02}`. The API records the signal, risk result, and any staged paper order in PostgreSQL (`strategy_decisions` migration). A BUY is rejected while `ENABLE_TRADING=false`; an approved signal creates an unfilled paper order. Review decisions with `GET /api/strategies/decisions`. The endpoint itself never fills the order; it fills at the next session's open once that bar is synced (see automatic fills below), or earlier by hand with `POST /api/paper-trading/orders/{id}/fill`. Re-running the same strategy on the same symbol and bar is idempotent and returns the existing decision. To have a strategy run on its own later, save a **strategy schedule** with `POST /api/strategy-schedules` (`{"symbol":"TCS.NS","strategy_id":"momentum"}`; apply migration `20261231_0022` first). A schedule stores the strategy, its full parameter set and a stop-loss fraction, and can be paused with `PATCH` and removed with `DELETE`. Saving one places no orders. **Scheduled runs:** when the API reloads bars that the worker's daily refresh changed, it runs the enabled schedules for those symbols. Each run evaluates the latest bar and sends the signal through the same risk checks as `POST /api/strategies/run`; an approved signal stages an unfilled paper order. Run them yourself with `POST /api/strategy-schedules/run`. Nothing runs while `ENABLE_TRADING=false`. A bar that was already decided stages nothing new, and one failing schedule doesn't stop the others. Runs happen in the API process, which owns the paper broker, so this assumes a single API process. Put the symbol in `MARKET_DATA_WATCHLIST` so its bars are refreshed; the API warns when it isn't there. **Automatic fills:** after a refresh, and before it runs the schedules, the API sends each refreshed symbol's new bars to the paper broker, oldest first. A staged order fills at the open of the first session that began after it was placed, with the broker's slippage and fees, so a decision never fills on the bar that produced it. The fill places the protective stop-loss sell, and stops are then checked against every new bar's low, the entry bar included, as in the backtest. **Take-profit:** give a schedule an optional `take_profit_fraction` (apply migration `20270101_0023` first) and its buys carry a take-profit that far above the signal's close. The fill then places a reduce-only LIMIT sell there beside the stop, one-cancels-other: whichever fills first cancels the other. If one bar reaches both, the stop is assumed to come first, as in the backtest; a take-profit fills at its price, or at a better open after a gap. A buy that no longer passes the fill-time risk check, for example after a gap up, is cancelled with the reason. Do the same by hand with `POST /api/paper-trading/fill-from-bars`. Nothing fills automatically while `ENABLE_TRADING=false`. **Run history:** every pass of scheduled runs and automatic fills, from a refresh or by hand and skipped ones included, is recorded (apply migration `20270102_0024` first); list it with `GET /api/automation-runs`, which shows each pass's status, symbols and counts such as orders staged and fills, and open one with `GET /api/automation-runs/{id}` for its full results. Failing to record a pass is logged and does not undo it. The dashboard's **Automation** section shows whether trading is on, lists the schedules (add one with a symbol, a signal strategy at its default parameters, a stop-loss and an optional take-profit; pause, resume or remove it), runs the schedules or fills from bars on request, and shows the ten most recent runs with what each did.

## Risk controls

New exposure is disabled by default with `ENABLE_TRADING=false`. Configure risk limits with `RISK_PER_TRADE`, `MAX_POSITION_FRACTION`, `MAX_PORTFOLIO_EXPOSURE_FRACTION`, `MAX_OPEN_POSITIONS`, `MAX_DAILY_LOSS_FRACTION`, `MAX_DRAWDOWN_FRACTION`, and `SYMBOL_COOLDOWN_SECONDS`; fractions must be greater than zero and at most one. Before a buy, the risk manager requires a stop price and caps size by stop-distance risk, available cash, per-position notional, total exposure, daily loss, drawdown, open positions, and the symbol cooldown. Submitted but unfilled buy orders count towards the cash, total exposure, and open-position limits until they are filled or cancelled. Buy sizing includes the configured slippage and fees. Each buy fill is checked again at its actual price: if the kill switch has been turned off, the daily loss or drawdown limit has been reached, or the fill would exceed the cash, per-position, or total exposure limits, the order is cancelled with the reason instead of filling. A sell can only reduce an existing long position, even while the kill switch is off:

The dashboard risk summary reports the kill-switch state and current exposure, drawdown, open positions, and daily realized P&amp;L against their configured pre-trade limits. Daily loss is the net realized P&amp;L of paper fills executed on the current IST calendar day, so the limit resets at midnight IST and survives restarts; it is distinct from the portfolio's net realized-plus-unrealized P&amp;L.

The dashboard **Backtesting** section offers a single-window run or chronological walk-forward evaluation. Single-window runs support moving-average crossover, RSI mean reversion, momentum and buy-and-hold with configurable date range, costs, and optional stop-loss/take-profit fractions. Walk-forward runs support moving-average crossover, RSI mean reversion, momentum or ML probability signals with configurable training, validation, test, and step windows; ML runs also expose classifier and buy/sell thresholds. Both modes can apply stop-loss and take-profit exits. Each held-out fold shows selected strategy returns beside Moving Average and Buy & Hold returns on the same test bars. Both modes prefer ingested bars and label fallback synthetic data; simulations remain single-symbol and long-only. Its strategy list comes from `GET /api/strategies`, the strategy registry in `backend/trading/strategies/registry.py`: each entry declares where the strategy can be used, its parameters with defaults and limits, and the feature columns it needs, so adding a strategy there makes it available to the API and the dashboard. RSI mean reversion (`rsi_reversion`) buys on the bar where the 14-bar RSI crosses back up through 30 and sells on the bar where it rises above 70. Momentum (`momentum`) buys on the bar where the 20-bar return rises above 2% while the close is above its 50-bar average, and sells on the bar where the return turns negative or the close drops below that average; the gap between the 2% entry and the 0% exit keeps it from flipping on every bar. Each signal is acted on at the next bar's open. The dashboard shows the selected strategy's parameters with their defaults and limits; edited values are sent with the run, and results are still compared with moving average and buy-and-hold at their defaults.

```python
from datetime import UTC, datetime

from app.config import get_settings
from trading.risk.manager import AccountRiskState, RiskManager, TradeProposal

risk = RiskManager(enabled=get_settings().enable_trading)
proposal = TradeProposal(
    symbol="RELIANCE.NS",
    side="BUY",
    entry_price=100,
    stop_loss_price=95,
    timestamp=datetime.now(UTC),
)
account_state = AccountRiskState(equity=100_000, available_cash=100_000)
decision = risk.evaluate(proposal, account_state)
```

The paper-order API uses the configured risk manager before accepting a new order. New buys require `ENABLE_TRADING=true`, an ingested market price or positive limit price, and a `stop_loss_price` below the entry; the requested quantity cannot exceed the risk-approved quantity. `stop_price` is only the trigger of a `STOP` order. A buy `STOP` order is sized from its trigger price (or the market price, if higher), and its `stop_loss_price` must be below the trigger. Each buy fill also re-checks the loss to the stop-loss at the actual fill price against `RISK_PER_TRADE`. The `reduce_only` flag is stored with the order and survives restarts. When a buy with a `stop_loss_price` fills, the broker creates a reduce-only `STOP` sell at that price for the filled quantity, linked by `parent_order_id`; later partial fills enlarge it. It is checked from the next market update onwards, because a single candle does not show whether the entry or the stop came first. A manual sell can be placed while the protective stop is active. After any sell fills, other active sells for the symbol are reduced to the remaining position, or cancelled when it is closed. Fill and market-update responses list these orders in `related_orders`. Cancelling the protective stop leaves the position unprotected. Sells are limited to reducing an existing paper position. Send an `Idempotency-Key` header to make order submission safe to retry: matching retries return the original order, while reusing a key with different order details returns HTTP 409. The key is stored with the order and protected by a database uniqueness constraint. The default kill switch is off. Paper orders, individual executions, and account state are stored in PostgreSQL and restored on restart. Order creation, cancels, fills, market updates, and strategy runs are handled one at a time. If saving one of them to PostgreSQL fails, its in-memory changes are undone, so the running service and the database stay in step and the request can be retried. `POST /api/paper-trading/orders/{id}/fill` applies a simulated fill at the supplied reference price, including configured slippage and fees. A buy fill that fails the fill-time risk check returns HTTP 409 and cancels the order. Send an `Idempotency-Key` header on fill requests to safely retry a partial fill; a reused key with different request details returns HTTP 409. Browse the in-memory recent ledger with `GET /api/paper-trading/executions` (API key required when auth is enabled).

To evaluate already-submitted paper `STOP` and `LIMIT` orders against a candle, send its OHLC values to `POST /api/paper-trading/market-update`. The endpoint only matches active orders for that symbol; it never creates an order. Bar timestamps must be newer than the previous market update and paper fill for that symbol; duplicate or out-of-order updates return HTTP 409, and the last processed timestamp survives restarts. Stop orders fill at the trigger or a worse opening gap. Limit orders fill at the limit or a better opening price and are not filled past their limit after slippage. Fees apply and the close updates portfolio marks. To stage a stop-loss and take-profit pair, submit both sell orders with the same `oco_group`, symbol, and quantity. When either order fills, its active siblings are cancelled; if one candle touches both, STOP orders are checked first. Triggered and cancelled orders plus the portfolio snapshot are persisted together. The endpoint requires an API key when authentication is enabled.

## Safety and scope

The broker mode is fixed to paper and live trading is disabled. The paper-order endpoint can submit unfilled paper orders after risk checks; it does not connect to an external broker. Backtests and paper-trading results are research outputs, not guarantees of future performance.

Set `API_AUTH_ENABLED=true` and provide an `API_KEY` of at least 32 characters to require the `X-API-Key` request header on every `/api` route, including the market-data WebSocket; only `/health` and `/health/ready` stay open for container health checks. When the API answers 401, the dashboard asks for the key and keeps it in the browser tab's session storage until the tab closes or **Forget API key** is pressed. Do not put the key in a `VITE_` variable: those are built into the dashboard's JavaScript, where anyone who loads the page can read it. Production (`APP_ENV=production`) refuses to start without API auth enabled and a valid key. Development defaults to auth disabled for local setup. Configure browser origins as a comma-separated `CORS_ALLOWED_ORIGINS`; credentials are not allowed by CORS.

All `/api` requests use Redis-backed fixed-window rate limits configured by `RATE_LIMIT_REQUESTS` and `RATE_LIMIT_WINDOW_SECONDS` (120 requests per 60 seconds by default), counted by client address and, when sent, API key. Responses include rate-limit headers. Exceeding the limit returns HTTP 429 with `Retry-After`; if Redis is unavailable, API requests return HTTP 503. `/health` endpoints and test mode bypass rate limiting. Behind a reverse proxy, set `TRUSTED_PROXY_IPS` to the proxy's addresses (IPs or networks, comma-separated) so that limits count each client rather than the proxy: the API then takes the client address from `X-Forwarded-For` on connections from those addresses only, reading it from the right so a client cannot choose its own. Docker Compose gives the dashboard's nginx the fixed address `172.30.0.10` on the `172.30.0.0/24` network and trusts only that address, not the network gateway that direct requests to the published API port come through. If that network clashes with another one, set `DOCKER_SUBNET` and `NGINX_IP`. If another proxy or load balancer sits in front of nginx, configure nginx's `real_ip` module for it, or every client will appear as that proxy.

API write requests under `/api` create audit records with a generated request ID, actor category, route, method, response status, and UTC time. Request bodies, API keys, and other credentials are excluded. Browse recent records with `GET /api/audit-logs` (API key required when auth is enabled); records are stored in PostgreSQL by the `audit_logs` migration.

## Limitations

- The project has no live broker adapter. Paper trading, backtests, and model outputs are for engineering and research only.
- Market data is delayed end-of-day bars from Yahoo Finance's unofficial API (or bars you ingest), not a production exchange feed; news is caller-supplied, with no news provider.
- RAG uses lexical inverse-document-frequency retrieval, not embeddings or an external vector database.
- AI research and agent endpoints use deterministic local analysis and do not call an LLM or place orders.
- Single-symbol, long-only backtests do not model multi-asset portfolios or guaranteed future performance.
- Transaction-cost values are configurable assumptions; users must provide costs appropriate to their market and broker.
- Runtime market-data, paper-account, model, and news caches are process-local and require PostgreSQL/Redis for durable or shared operation.
