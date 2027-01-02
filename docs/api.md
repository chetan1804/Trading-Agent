# API reference

The API is served by FastAPI. For a local run, the base URL is `http://localhost:8001`; the interactive OpenAPI page is at `/docs` and the schema is at `/openapi.json`.

All routes below are relative to the base URL. Paths beginning with `/api` are subject to Redis-backed rate limits. In production, configure `API_AUTH_ENABLED=true` and a unique `API_KEY` of at least 32 characters. When API authentication is enabled, every `/api` route requires the `X-API-Key` header, marked **Key when enabled**; this includes the market-data WebSocket, which closes with code 1008 without it. Only `/health` and `/health/ready` stay open, for container health checks, and are marked **Public**. FastAPI's `/docs` and `/openapi.json` also stay open: they describe the routes but return no account data.

## Health

| Method | Path | Description | Access |
| --- | --- | --- | --- |
| `GET` | `/health` | Liveness check; returns `{"status":"ok"}`. | Public |
| `GET` | `/health/ready` | Checks PostgreSQL, Redis, market-data access (the stored-bar cache), the paper broker adapter, and model-service configuration; returns 503 if any check is unavailable. | Public |

Health routes are outside the `/api` rate limiter.

## Market data and features

| Method | Path | Description | Access |
| --- | --- | --- | --- |
| `GET` | `/api/market-data/calendar` | NSE/BSE equity session status in IST: open or closed, weekend or holiday name, session times, next open, and the last completed session. Query: `at` (optional, timezone-aware; default now). Reports `holidays_known` and the known holiday range. | Key when enabled |
| `GET` | `/api/market-data/status` | What is stored for a symbol: `stored`, `bar_count`, `first_bar_at`, `data_source`, `delayed` and `freshness`. Never synthetic and never 404. Query: `symbol`. | Key when enabled |
| `GET` | `/api/market-data/quote` | The latest stored daily bar (delayed end-of-day data, not a live quote). Query: `symbol` (default `RELIANCE.NS`), `synthetic`. | Key when enabled |
| `GET` | `/api/market-data/history` | Recent stored OHLCV bars, each with its `source`. Query: `symbol`, `limit` (1–500, default 20), `synthetic`. | Key when enabled |
| `GET` | `/api/market-data/news` | Deterministic sample headlines. Query: `symbol`, `limit` (1–10, default 5). | Key when enabled |
| `GET` | `/api/market-data/validate` | Validate stored bars, with optional cadence and return-outlier checks. Query: `symbol`, `synthetic`, `limit` (1–500, default 20), `expected_interval` (Pandas duration such as `1h` or `1D`), `max_abs_close_return` (positive fractional threshold, default 1.0), `check_outliers` (default true). | Key when enabled |
| `GET` | `/api/market-data/stored` | Cached bars currently available to this API process. Query: `symbol`, `limit` (1–500, default 50). | Key when enabled |
| `WebSocket` | `/api/market-data/stream` | Read-only bounded stream of local quote snapshots. Query: `symbol`, `max_updates` (1–60, default 10), `interval_ms` (100–60000, default 1000). | Key when enabled |
| `POST` | `/api/market-data/ingest` | Validate, persist, and cache up to 10,000 supplied OHLCV bars per request. | Key when enabled |
| `POST` | `/api/market-data/sync` | Start a job that copies completed daily bars for 1–25 `.NS`/`.BO` symbols from Yahoo Finance into PostgreSQL, replacing each symbol's stored bars in the fetched window. Body: `symbols`, optional `start` and `end` (IST dates; default full history). Returns `202` with `job_id`; poll `GET /api/jobs/{job_id}` for per-symbol results. | Key when enabled |
| `GET` | `/api/features/engineer` | Latest engineered feature rows from stored bars. Query: `symbol`, `limit` (1–200, default 20), `synthetic`. | Key when enabled |
| `POST` | `/api/news/ingest` | Normalize supplied headlines, deduplicate them, score lexical sentiment, and persist the results. Accepts 1–500 articles. | Key when enabled |
| `GET` | `/api/news` | Recent persisted headlines and sentiment. Query: required `symbol`, `limit` (1–200, default 20). | Key when enabled |

Market-data bars use timestamps and `open`, `high`, `low`, `close`, and `volume`. Ingestion normalizes naive timestamps as UTC, validates OHLC constraints, rejects duplicate normalized timestamps within one batch, and upserts by symbol and timestamp across requests. PostgreSQL writes are split into batches of 1,000 rows and committed together. The `stored` endpoint returns the process cache; PostgreSQL is the durable store.

Every route that reads bars (quote, history, validate, stream, features, strategy signals, backtests) uses the bars stored for the symbol: synced from Yahoo Finance with `POST /api/market-data/sync`, or posted to the ingest endpoint. With nothing stored they return 404 saying how to get data; synthetic bars are used only when the request passes `synthetic=true`, and then even if bars are stored. Responses carry:

- `data_source`: `yahoo`, `ingest`, several joined with `+` (for example `ingest+yahoo`), or `synthetic`.
- `delayed`: `true` for stored bars, which are end-of-day data, never live prices; `false` for synthetic bars.
- `freshness` (`null` for synthetic bars): `last_bar_at`, `last_bar_date` (IST), `last_completed_session`, `sessions_behind` and `stale`. A session counts as completed an hour after the 15:30 IST close, when a sync can first fetch it; weekends and known holidays are not counted as missed.

Do not treat synthetic values as market observations.

The WebSocket stream at `/api/market-data/stream` replay-sends up to 60 recent local snapshots at a caller-selected interval. It sends stored bars, labelled with `data_source` and `delayed`; with nothing stored it closes with code 4404 unless `synthetic=true` is passed. It is bounded, read-only, and cannot submit or fill orders.

The validation endpoint reports structured `quality_issues` with severity and affected row counts. Set `expected_interval` to detect missing bars; `missing_intervals` counts the estimated absent intervals. `max_abs_close_return` flags close-to-close fractional moves above a chosen threshold (1.0 means 100%); set `check_outliers=false` to disable that check. Data-gap and outlier warnings do not make `valid` false, while data-quality errors do. For example, `/api/market-data/validate?symbol=RELIANCE.NS&expected_interval=1h&max_abs_close_return=0.25` checks one-hour gaps and flags moves above 25%.

News ingestion only processes caller-supplied articles; it does not connect to external feeds. Duplicate detection uses normalized symbol, source, and headline. Sentiment uses the local keyword analyzer; confidence is the absolute sentiment score, not a calibrated probability. Apply migration `20261114_0015` before using the news endpoints.

Example ingestion request:

```sh
curl -X POST 'http://localhost:8001/api/market-data/ingest' \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: YOUR_API_KEY' \
  -d '{
    "symbol": "RELIANCE.NS",
    "bars": [{
      "timestamp": "2026-11-12T10:00:00Z",
      "open": 1450.0,
      "high": 1462.0,
      "low": 1445.0,
      "close": 1458.0,
      "volume": 125000
    }]
  }'
```

Omit `X-API-Key` only when API authentication is disabled. Synthetic fallback data is illustrative, not actual market data.

## Strategies, backtests, and risk

| Method | Path | Description | Access |
| --- | --- | --- | --- |
| `GET` | `/api/strategies` | Every strategy in the registry: `id`, `name`, `description`, `kind` (`rule` or `model`), `modes` it can be used in (`single`, `walk_forward`, `signals`), and `parameters` with defaults and limits. | Key when enabled |
| `GET` | `/api/strategies/generate` | Generate signals from stored bars. Query: `symbol`, `limit` (1–200, default 20), `synthetic`, `strategy_id` (a `signals` strategy; default `moving_average`), `parameters` (JSON object, see below). | Key when enabled |
| `POST` | `/api/strategies/run` | Evaluate the latest stored bar (never synthetic), risk-check a signal, and record a decision or stage an unfilled paper order. Optional `take_profit_fraction` (above 0, at most 1) gives a buy a take-profit that far above the close. | Key when enabled |
| `GET` | `/api/strategies/decisions` | Recent strategy decisions. Query: `limit` (1–200, default 50). | Key when enabled |
| `GET` | `/api/strategy-schedules` | Saved strategy schedules (symbol, strategy, full parameters, stop-loss fraction, take-profit fraction or null, enabled), each with `in_watchlist` and a note when the daily refresh does not cover its symbol; also `trading_enabled`. | Key when enabled |
| `POST` | `/api/strategy-schedules` | Add a schedule: `{"symbol", "strategy_id", "parameters", "stop_loss_fraction" (default 0.02), "take_profit_fraction" (optional, above 0 and at most 1), "enabled" (default true)}`. The strategy must support signals and its parameters are checked like a run's. One schedule per symbol and strategy (409 on a repeat), at most 50. Saving places no orders. | Key when enabled |
| `POST` | `/api/strategy-schedules/run` | Run the enabled schedules now, as happens after each daily refresh; optional body `{"symbols": [...]}`. Each run evaluates the latest stored bar and sends the signal through risk; an approved signal stages a paper order that fills at the next session's open. Returns one result per schedule (`ran` with the action, approval, risk reason, order id and `new_decision`, or `error`). A bar already decided stages nothing new. While `ENABLE_TRADING=false` it returns `status: skipped` and runs nothing. | Key when enabled |
| `PATCH` | `/api/strategy-schedules/{id}` | Change `parameters`, `stop_loss_fraction`, `take_profit_fraction` (`null` removes it) or `enabled`; invalid parameters leave the schedule unchanged (422). | Key when enabled |
| `DELETE` | `/api/strategy-schedules/{id}` | Remove a schedule (204; 404 when unknown). | Key when enabled |
| `GET` | `/api/automation-runs` | Run history, newest first: each pass of scheduled runs (`kind: schedules`) and automatic fills (`kind: fills`), from a refresh or a manual call (`trigger`), skipped ones included. Each record has `status`, `reason`, `started_at`, `finished_at`, `symbols` and a `summary` of counts (schedules: `schedules`, `new_decisions`, `orders_staged`, `errors`; fills: `symbols`, `bars`, `fills`, `cancelled`, `errors`). Query: `kind`, `limit` (1–200, default 20), `details=true` to include the per-item results. Both run endpoints return the record's `id`. | Key when enabled |
| `GET` | `/api/automation-runs/{id}` | One run history record with its per-schedule or per-symbol results (404 when unknown). | Key when enabled |
| `GET` | `/api/backtests/run` | Single-window backtest of a registered strategy (moving average, RSI mean reversion, momentum, Buy & Hold or a registered model) and comparison on stored bars (`synthetic=true` for sample bars). | Key when enabled |
| `GET` | `/api/backtests/walk-forward` | Chronological fold evaluation on stored bars (`synthetic=true` for sample bars); supports moving-average, RSI mean reversion, momentum and ML probability strategies. | Key when enabled |
| `POST` | `/api/risk/evaluate` | Evaluate a supplied proposal and account state against configured risk limits. | Key when enabled |

Backtest parameters:

- `/api/backtests/run`: `symbol`, `strategy_id` (any strategy with the `single` mode in `GET /api/strategies`; today `moving_average`, `rsi_reversion`, `momentum`, `buy_and_hold` or `registered_model`), `parameters`, optional `model_version`, `buy_threshold`, `sell_threshold`, `limit`, `initial_cash`, `commission_rate`, `slippage_bps`, `spread_bps`, optional `start_date`, `end_date`, `stop_loss_fraction`, and `take_profit_fraction`.
- `/api/backtests/walk-forward`: `symbol`, `limit`, `training_window`, `validation_window`, `test_window`, `step_size`, `initial_cash`, `strategy_id` (a `walk_forward` strategy: `moving_average`, `rsi_reversion`, `momentum` or `ml_probability`), `parameters`, `model_type`, `buy_threshold`, `sell_threshold`, and optional stop/take-profit fractions.

The detailed output includes metrics, trades, equity points, and benchmark comparisons. Historical results do not predict future returns. For example:

```sh
curl -G 'http://localhost:8001/api/backtests/walk-forward' \
  --data-urlencode 'symbol=RELIANCE.NS' \
  --data-urlencode 'limit=1000' \
  --data-urlencode 'training_window=252' \
  --data-urlencode 'validation_window=63' \
  --data-urlencode 'test_window=63' \
  --data-urlencode 'step_size=63' \
  --data-urlencode 'strategy_id=ml_probability' \
  --data-urlencode 'model_type=logistic_regression'
```

`POST /api/strategies/run` requires stored bars. A typical body is `{"symbol":"RELIANCE.NS","stop_loss_fraction":0.02}`; `strategy_id` (a `signals` strategy) defaults to `moving_average`. The `signals` strategies are `moving_average`, `rsi_reversion` and `momentum`. Routes refuse a strategy that is unknown or not usable there with 422, listing the ones they accept. Every backtest compares the chosen strategy with moving average and buy-and-hold at their default parameters.

**Strategy parameters.** `GET /api/strategies` lists each strategy's parameters with their default, minimum and maximum. GET routes take the ones to change as a JSON object in the `parameters` query parameter, for example `parameters={"fast_window":10,"slow_window":30}` (URL-encoded); `POST /api/strategies/run` takes the same object as a `parameters` field in its body. Omitted parameters use their defaults. Unknown names, values outside the limits, fractions for whole-number parameters and combinations the strategy cannot use (a fast window not below the slow window) are refused with 422. Model strategies take no parameters. Responses echo the full `parameters` used, and the signal's `strategy_id` includes them (`moving_average_crossover_10_30`), so runs with different parameters are separate strategy decisions. Feature columns for non-default windows (`sma_N`, `rsi_N`, `return_N`) are computed from the same history. In walk-forward results, a customised moving average is compared with the default one, which the summary names `moving_average_default`. An approved BUY still requires `ENABLE_TRADING=true`; this endpoint stages an unfilled paper order and does not fill it.

For a single-window registered-model backtest, set `strategy_id=registered_model`. If `model_version` is omitted, the currently promoted active model is used. Otherwise the exact registered version is loaded. The requested bar frame must contain every registered feature name. This path never promotes a model or enables trading.

## Models and monitoring

| Method | Path | Description | Access |
| --- | --- | --- | --- |
| `POST` | `/api/ml/train` | Chronologically train and register Logistic Regression or Random Forest. | Key when enabled |
| `GET` | `/api/models` | List registered model metadata. | Key when enabled |
| `GET` | `/api/models/active` | Get the promoted model metadata. | Key when enabled |
| `POST` | `/api/models/{model_version}/predict` | Predict from a registered model and record a prediction observation. | Key when enabled |
| `POST` | `/api/models/predict` | Predict using the currently promoted model and record an observation. | Key when enabled |
| `POST` | `/api/models/predictions/{prediction_id}/outcome` | Record the later binary outcome for a prediction. | Key when enabled |
| `POST` | `/api/models/{model_version}/promote` | Select a registered model for default inference. | Key when enabled |
| `GET` | `/api/monitoring/overview` | Model, paper-execution and market data monitoring snapshot with alerts. `market_data` reports the `MARKET_DATA_WATCHLIST`: each symbol's last bar, sessions behind and last refresh result, the latest completed session, and the last refresh; status `healthy`, `warning` or `disabled`. Stale, missing or failed symbols each add an alert. | Key when enabled |

Training body:

```json
{
  "features": {
    "return_1": [0.01, -0.02, 0.03, 0.01, -0.01, 0.02, -0.03, 0.01, 0.02, -0.01],
    "rsi_14": [48, 52, 55, 49, 47, 53, 44, 51, 56, 50]
  },
  "labels": [1, 0, 1, 0, 1, 0, 0, 1, 1, 0],
  "model_type": "logistic_regression",
  "train_fraction": 0.6,
  "validation_fraction": 0.2
}
```

Feature arrays must have equal lengths and labels must be binary. Labels are caller-provided: construct the intended future-period target without crossing chronological split boundaries. Predictions return a `prediction_id`; submit its eventual outcome only after the target horizon has elapsed. Model promotion affects default inference only and does not enable paper trading.

## Portfolio and paper trading

| Method | Path | Description | Access |
| --- | --- | --- | --- |
| `GET` | `/api/dashboard/overview` | Combined portfolio, performance, execution, and risk dashboard snapshot. | Key when enabled |
| `GET` | `/api/portfolio/summary` | Current paper cash, positions, marks, and P&L. | Key when enabled |
| `GET` | `/api/portfolio/snapshot` | Alias returning the current portfolio snapshot. | Key when enabled |
| `GET` | `/api/performance/summary` | Marked account return, P&L, fills, and available historical metrics. | Key when enabled |
| `POST` | `/api/paper-trading/orders` | Risk-check and stage an unfilled paper order. | Key when enabled |
| `POST` | `/api/paper-trading/orders/{order_id}/cancel` | Cancel an active paper order. | Key when enabled |
| `POST` | `/api/paper-trading/orders/{order_id}/fill` | Apply an explicit simulated fill with fees and slippage. | Key when enabled |
| `POST` | `/api/paper-trading/market-update` | Match existing orders against an OHLC bar and update marks: submitted MARKET orders placed before the bar's timestamp fill at its open, then STOP/LIMIT orders (including protective stops those fills created) are checked against its high and low. | Key when enabled |
| `POST` | `/api/paper-trading/fill-from-bars` | Send each symbol's stored bars that the paper broker has not seen yet to it, oldest first, as happens after each daily refresh; optional body `{"symbols": [...]}` (default: every symbol with stored bars). Staged MARKET orders fill at the open of the first session after they were placed, with slippage and fees; stops are checked on every bar. A buy the fill-time risk check refuses (for example after a gap up) is cancelled with the reason. Returns per symbol `processed`, `up_to_date` or `error`, with each bar's fills (`reason`: `next_open`, `stop_loss`, `take_profit`, `stop` or `limit`) and cancellations. While `ENABLE_TRADING=false` it returns `status: skipped` and fills nothing. | Key when enabled |
| `GET` | `/api/paper-trading/orders` | List paper orders. | Key when enabled |
| `GET` | `/api/paper-trading/executions` | Recent fill-level execution ledger. Query: `limit` (1–500, default 100). | Key when enabled |

For order creation, send `symbol`, `side` (`BUY`/`SELL`), `quantity`, `order_type` (`MARKET`/`LIMIT`/`STOP`), and the corresponding optional `limit_price`, `stop_price` (the trigger of a `STOP` order only), `stop_loss_price` (a buy's planned exit, required for risk sizing), `oco_group`, and `reduce_only` values. A buy fill with a `stop_loss_price` creates a protective `STOP` sell, returned in the fill response's `related_orders` and linked by `parent_order_id`. `Idempotency-Key` can be sent on order creation and fill requests to make supported retries safe. New buys are blocked unless `ENABLE_TRADING=true` and risk checks approve them. Sells can only reduce an existing long position.

Example explicit fill request:

```sh
curl -X POST 'http://localhost:8001/api/paper-trading/orders/ORDER_ID/fill' \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: YOUR_API_KEY' \
  -H 'Idempotency-Key: fill-request-0001' \
  -d '{"price": 1458.0, "quantity": 2}'
```

Market updates match existing orders only; they do not create orders. Bar timestamps must be newer than the previous update and paper fill for that symbol. Duplicate or out-of-order bars return 409. When using OCO exits, STOP matching is checked before LIMIT matching if one bar touches both.

## AI research, audit, and deployment status

| Method | Path | Description | Access |
| --- | --- | --- | --- |
| `GET` | `/api/ai/status` | Whether LLM research is on (`LLM_ENABLED`), its model and effort, whether an API key is configured, and the daily budget: `daily_budget_usd`, `spent_today_usd`, `remaining_today_usd` (estimates, from midnight India time). Never returns the key. | Key when enabled |
| `POST` | `/api/ai/research` | Research brief grounded in the symbol's stored bars, indicators computed from them, and up to 10 recent stored headlines (`use_stored_data`, default `true`), plus the caller's snapshot, headlines (up to 1,000 characters each) and excerpts (up to 8,000), numbered as sources S1, S2, .... Each source has `kind` (`market_data`, `indicators`, `market_snapshot`, `news`, `document`) and `meta` (origin; for stored news its source and date). `data_used` reports the bars' source and freshness and the stored news count. Written by Claude when `LLM_ENABLED` is on, otherwise by local rules. `summary_citations` and each highlight's and risk's `citations` name source ids, and Claude's answer is used only if every id exists. `generation` reports the engine, `llm_status` (`ok`, `disabled`, `skipped`, `over_budget`, `refused`, `incomplete`, `invalid_output`, `error`), model, reason, tokens and estimated `cost_usd`. | Key when enabled |
| `POST` | `/api/ai/sentiment` | Rule-based sentiment summary of supplied headlines. | Key when enabled |
| `POST` | `/api/ai/rag` | Chunked lexical retrieval with citations for supplied document excerpts or source objects. | Key when enabled |
| `POST` | `/api/agents/run` | Deterministic research workflow returning supplied data, indicators, observations, risks, uncertainties, sources, and a non-binding analysis. | Key when enabled |
| `POST` | `/api/jobs` | Queue a bounded `ai_research` or synthetic-data `backtest` background job. The worker has no database access, so a `backtest` job needs `"synthetic": true`; use `GET /api/backtests/run` for stored bars. | Key when enabled |
| `GET` | `/api/jobs/{job_id}` | Read queued, running, succeeded, or failed job status and result. | Key when enabled |
| `GET` | `/api/audit-logs` | Recent write-request audit metadata. Requests that used the LLM also carry `details.llm` (purpose, engine, status, model, request id, tokens, refusal category) and `llm_cost_usd`. Query: `limit` (1–500, default 100). | Key when enabled |
| `GET` | `/api/broker/status` | Configured broker mode and live-trading status. | Key when enabled |
| `GET` | `/api/deployment/status` | Runtime configuration and live deployment readiness summary. Returns `ok` or `degraded` and reports PostgreSQL, Redis, market-data, broker, and model-service availability. | Key when enabled |

For `/api/ai/rag`, `documents` remains a list of strings with generated IDs (`document-1`, etc.). Alternatively, provide `sources` as objects containing a stable caller-assigned `source_id` and `text`. Long sources are split into overlapping chunks, ranked using lexical inverse-document-frequency scores, and returned with chunk indexes and cited source IDs. Retrieval is local and lexical; it does not use embeddings or an LLM.

`/api/agents/run` accepts the same optional `sources` objects alongside `documents`. The route derives latest price, one-bar percentage change, volume, and available trailing indicators from up to 300 locally stored OHLCV bars. Supplied snapshot values override derived values. If `news` is empty, it loads up to 20 recent persisted articles; supplied headlines take precedence. `data_used.market_data_source` and `data_used.news_source` identify whether each input came from the caller, local storage, a combination, or was unavailable. The report preserves retrieved document source IDs and reports which numeric snapshot fields were usable. It flags missing or invalid inputs and explicitly states that it does not check account-level risk limits.

AI and agent endpoints do not fetch external news or call an LLM, approve trades, or submit orders. Audit records contain request metadata, not request bodies, API keys, or other credentials.

## Common errors and operational notes

- `401`: missing or invalid `X-API-Key` on a protected route when API authentication is enabled.
- `409`: conflicting idempotency key, duplicate or stale market bar, or invalid order lifecycle transition.
- `422`: invalid request data or unsupported backtest/model parameters.
- `429`: API rate limit exceeded; the response includes `Retry-After`.
- `503`: a required dependency or storage service is unavailable.

Rate-limit settings are `RATE_LIMIT_REQUESTS` and `RATE_LIMIT_WINDOW_SECONDS`. Health endpoints and test mode bypass the API limiter. The API is paper-only; live broker execution is not implemented.
