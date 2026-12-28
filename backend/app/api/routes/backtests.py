import math
import statistics
from datetime import date, timedelta
from typing import Literal

import pandas as pd
from fastapi import APIRouter, HTTPException, Query, Request
from trading.backtesting.costs import TransactionCosts
from trading.backtesting.engine import BacktestConfig, BacktestEngine, BacktestResult
from trading.backtesting.metrics import (
    calculate_monthly_returns,
    calculate_performance_metrics,
    calculate_trade_distribution,
    infer_periods_per_year,
)
from trading.backtesting.walk_forward import WalkForwardConfig, run_walk_forward
from trading.ml.targets import next_period_direction
from trading.ml.trainer import SignalModelTrainer
from trading.strategies.base import Strategy
from trading.strategies.ml_strategy import MLProbabilityStrategy
from trading.strategies.registry import (
    BENCHMARK_STRATEGY_IDS,
    ParameterValue,
    StrategySpec,
    get_strategy,
)

from app.api.strategy_parameters import (
    ParametersQuery,
    features_for,
    is_default,
    parse_parameters_query,
    resolve_parameters,
    strategy_spec,
)
from app.api.symbols import SymbolParam
from app.core.cpu_work import run_cpu_bound
from app.repositories.models import ModelRegistryRepository
from app.services.market_bars import MarketBars, current_time, load_bars

router = APIRouter(prefix="/api", tags=["backtests"])


def _finite_metrics(metrics: dict[str, float | int]) -> dict[str, float | int | None]:
    return {
        key: float(value) if isinstance(value, (int, float)) and math.isfinite(value) else None
        for key, value in metrics.items()
    }


def _prepare_backtest_data(
    market_bars: MarketBars,
    limit: int,
    start_date: date | None,
    end_date: date | None,
    spec: StrategySpec,
    parameters: dict[str, ParameterValue],
) -> tuple[pd.DataFrame, float]:
    """Return the requested bars with features, and the history's bars per year."""
    # Engineer indicators over the complete history so the requested window
    # retains its warm-up values and can detect crossovers at its boundary.
    feature_frame = features_for(market_bars.frame(), spec, parameters)
    timestamps = pd.to_datetime(feature_frame["timestamp"], utc=True)
    # Use the whole history: the requested window can be shorter than a trading day.
    periods_per_year = infer_periods_per_year(timestamps)
    if start_date:
        feature_frame = feature_frame.loc[timestamps >= pd.Timestamp(start_date, tz="UTC")]
        timestamps = pd.to_datetime(feature_frame["timestamp"], utc=True)
    if end_date:
        end_exclusive = pd.Timestamp(end_date + timedelta(days=1), tz="UTC")
        feature_frame = feature_frame.loc[timestamps < end_exclusive]
    return feature_frame.tail(limit).reset_index(drop=True), periods_per_year


def _require_columns(
    spec: StrategySpec, data: pd.DataFrame, parameters: dict[str, ParameterValue] | None = None
) -> None:
    missing = sorted(spec.required_columns(parameters).difference(data.columns))
    if missing:
        raise HTTPException(
            status_code=422,
            detail=f"{spec.id} needs feature columns the data lacks: {', '.join(missing)}",
        )


def _run_with_metrics(
    engine: BacktestEngine,
    run_data: pd.DataFrame,
    strategies: list[Strategy],
    periods_per_year: float,
) -> list[tuple[BacktestResult, dict[str, float | int]]]:
    results = [engine.run(run_data, strategy) for strategy in strategies]
    return [
        (
            result,
            calculate_performance_metrics(
                result.equity_curve,
                result.trades,
                periods_per_year=periods_per_year,
                turnover_value=result.turnover,
            ),
        )
        for result in results
    ]


@router.get("/backtests/run")
async def run_backtest(
    request: Request,
    symbol: SymbolParam = "RELIANCE.NS",
    strategy_id: str = Query(default="moving_average", max_length=64),
    parameters: ParametersQuery = None,
    model_version: str | None = None,
    buy_threshold: float = Query(default=0.65, gt=0, le=1),
    sell_threshold: float = Query(default=0.35, ge=0, lt=1),
    limit: int = Query(default=60, ge=20, le=300),
    initial_cash: float = Query(default=100000.0, gt=0),
    commission_rate: float = Query(default=0.001, ge=0, lt=1),
    slippage_bps: float = Query(default=5.0, ge=0),
    spread_bps: float = Query(default=2.0, ge=0),
    stop_loss_fraction: float | None = Query(default=None, gt=0, le=1),
    take_profit_fraction: float | None = Query(default=None, gt=0, le=1),
    start_date: date | None = None,
    end_date: date | None = None,
    synthetic: bool = Query(default=False, description="Use illustrative synthetic bars"),
) -> dict[str, object]:
    if start_date and end_date and start_date > end_date:
        raise HTTPException(status_code=422, detail="start_date must be on or before end_date")
    spec = strategy_spec(strategy_id, "single")
    strategy_parameters = resolve_parameters(spec, parse_parameters_query(parameters))
    symbol_upper = symbol.upper()
    market_bars = load_bars(
        request.app.state, symbol_upper, synthetic=synthetic, synthetic_periods=max(limit, 120)
    )
    run_data, periods_per_year = await run_cpu_bound(
        _prepare_backtest_data,
        market_bars,
        limit,
        start_date,
        end_date,
        spec,
        strategy_parameters,
    )
    if run_data.empty:
        raise HTTPException(status_code=422, detail="no market bars fall within the selected range")

    costs = TransactionCosts(
        commission_rate=commission_rate,
        slippage_bps=slippage_bps,
        spread_bps=spread_bps,
    )
    engine = BacktestEngine(
        BacktestConfig(
            initial_cash=initial_cash,
            costs=costs,
            stop_loss_fraction=stop_loss_fraction,
            take_profit_fraction=take_profit_fraction,
        )
    )
    if spec.id == "registered_model":
        if sell_threshold >= buy_threshold:
            raise HTTPException(
                status_code=422,
                detail="sell_threshold must be less than buy_threshold",
            )
        async with request.app.state.database_session_factory() as session:
            repository = ModelRegistryRepository(session)
            if model_version:
                model = await repository.get(model_version)
            else:
                active = await repository.get_active()
                model = active[0] if active else None
        if model is None:
            detail = (
                f"registered model {model_version} not found"
                if model_version
                else "no active registered model"
            )
            raise HTTPException(status_code=404, detail=detail)

        missing_features = sorted(set(model.feature_names).difference(run_data.columns))
        if missing_features:
            raise HTTPException(
                status_code=422,
                detail=f"backtest data is missing model features: {', '.join(missing_features)}",
            )
        selected_strategy = MLProbabilityStrategy(
            artifact=model.artifact,
            feature_names=tuple(model.feature_names),
            buy_threshold=buy_threshold,
            sell_threshold=sell_threshold,
            model_version=model.model_version,
        )
    else:
        _require_columns(spec, run_data, strategy_parameters)
        selected_strategy = spec.build(strategy_parameters)

    benchmarks = [get_strategy(benchmark_id) for benchmark_id in BENCHMARK_STRATEGY_IDS]
    for benchmark in benchmarks:
        _require_columns(benchmark, run_data)
    *benchmark_runs, (result, metrics) = await run_cpu_bound(
        _run_with_metrics,
        engine,
        run_data,
        [*(benchmark.build() for benchmark in benchmarks), selected_strategy],
        periods_per_year,
    )

    normalized_metrics = _finite_metrics(metrics)
    return {
        "symbol": symbol_upper,
        "strategy_id": (
            f"registered_model:{model.model_version}" if spec.id == "registered_model" else spec.id
        ),
        "parameters": strategy_parameters,
        **market_bars.labels(current_time(request.app.state)),
        "initial_cash": float(result.initial_cash),
        "ending_cash": float(result.ending_cash),
        "ending_equity": float(result.ending_equity),
        "trade_count": int(len(result.trades)),
        "metrics": normalized_metrics,
        "monthly_returns": calculate_monthly_returns(result.equity_curve),
        "trade_distribution": calculate_trade_distribution(result.trades),
        "trades": [
            {
                "symbol": str(row.symbol),
                "strategy_id": str(row.strategy_id),
                "entry_time": pd.Timestamp(row.entry_time).isoformat(),
                "exit_time": pd.Timestamp(row.exit_time).isoformat(),
                "quantity": float(row.quantity),
                "entry_price": float(row.entry_price),
                "exit_price": float(row.exit_price),
                "pnl": float(row.pnl),
                "return_fraction": float(row.return_fraction),
                "holding_bars": int(row.holding_bars),
                "exit_reason": str(row.exit_reason),
            }
            for row in result.trades.itertuples(index=False)
        ],
        "equity_curve": [
            {
                "timestamp": pd.Timestamp(row.timestamp).isoformat(),
                "equity": float(row.equity),
                "drawdown": float(row.drawdown),
            }
            for row in result.equity_curve.itertuples(index=False)
        ],
        "comparison": {
            benchmark.id: _finite_metrics(benchmark_metrics)
            for benchmark, (_, benchmark_metrics) in zip(benchmarks, benchmark_runs, strict=True)
        },
    }


@router.get("/backtests/walk-forward")
async def walk_forward_backtest(
    request: Request,
    symbol: SymbolParam = "RELIANCE.NS",
    limit: int = Query(default=1000, ge=3, le=10000),
    training_window: int = Query(default=252, ge=1),
    validation_window: int = Query(default=63, ge=1),
    test_window: int = Query(default=63, ge=1),
    step_size: int = Query(default=63, ge=1),
    initial_cash: float = Query(default=100000.0, gt=0),
    strategy_id: str = Query(default="moving_average", max_length=64),
    parameters: ParametersQuery = None,
    model_type: Literal["logistic_regression", "random_forest"] = "logistic_regression",
    buy_threshold: float = Query(default=0.65, gt=0, le=1),
    sell_threshold: float = Query(default=0.35, ge=0, lt=1),
    stop_loss_fraction: float | None = Query(default=None, gt=0, le=1),
    take_profit_fraction: float | None = Query(default=None, gt=0, le=1),
    synthetic: bool = Query(default=False, description="Use illustrative synthetic bars"),
) -> dict[str, object]:
    spec = strategy_spec(strategy_id, "walk_forward")
    strategy_parameters = resolve_parameters(spec, parse_parameters_query(parameters))
    symbol_upper = symbol.upper()
    market_bars = load_bars(
        request.app.state, symbol_upper, synthetic=synthetic, synthetic_periods=limit
    )

    def prepare_data() -> pd.DataFrame:
        featured = features_for(market_bars.frame(), spec, strategy_parameters)
        return featured.tail(limit).reset_index(drop=True)

    featured_data = await run_cpu_bound(prepare_data)
    if spec.kind == "rule":
        _require_columns(spec, featured_data, strategy_parameters)
    config = WalkForwardConfig(
        training_window=training_window,
        validation_window=validation_window,
        test_window=test_window,
        step_size=step_size,
    )
    if spec.kind == "model" and sell_threshold >= buy_threshold:
        raise HTTPException(
            status_code=422,
            detail="sell_threshold must be less than buy_threshold",
        )

    def build_strategy(training: pd.DataFrame, validation: pd.DataFrame):
        if spec.kind == "rule":
            return spec.build(strategy_parameters)

        # The final training label uses the first validation close. At the end
        # of validation, that outcome is known; no test rows enter model fitting.
        available = pd.concat([training, validation], ignore_index=True)
        training_frame = training.reset_index(drop=True)
        labels = (
            next_period_direction(available["close"]).iloc[: len(training)].reset_index(drop=True)
        )
        feature_names = [
            column
            for column in training_frame.select_dtypes(include="number").columns
            if column not in {"open", "high", "low", "close", "volume"}
        ]
        usable = labels.notna()
        for column in feature_names:
            usable &= training_frame[column].notna() & training_frame[column].map(math.isfinite)
        fit_rows = training_frame.loc[usable]
        fit_labels = labels.loc[usable].astype(int)
        artifact = SignalModelTrainer().fit_artifact(
            features={column: fit_rows[column].astype(float).tolist() for column in feature_names},
            labels=fit_labels.tolist(),
            model_type=model_type,
        )
        return MLProbabilityStrategy(
            artifact=artifact,
            feature_names=tuple(feature_names),
            buy_threshold=buy_threshold,
            sell_threshold=sell_threshold,
            model_version=f"walk-forward-{model_type}",
        )

    try:
        result = await run_cpu_bound(
            run_walk_forward,
            featured_data,
            build_strategy,
            config=config,
            backtest_config=BacktestConfig(
                initial_cash=initial_cash,
                stop_loss_fraction=stop_loss_fraction,
                take_profit_fraction=take_profit_fraction,
            ),
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    def summarize(metrics: list[dict[str, float | int | None]]) -> dict[str, float | int]:
        returns = [float(item.get("total_return") or 0.0) for item in metrics]
        drawdowns = [float(item.get("max_drawdown") or 0.0) for item in metrics]
        sharpes = [float(item.get("sharpe_ratio") or 0.0) for item in metrics]
        profitable_folds = sum(value > 0 for value in returns)
        return {
            "folds": len(metrics),
            "mean_return": statistics.mean(returns) if returns else 0.0,
            "median_return": statistics.median(returns) if returns else 0.0,
            "profitable_folds": profitable_folds,
            "profitable_fold_rate": profitable_folds / len(returns) if returns else 0.0,
            "worst_drawdown": min(drawdowns) if drawdowns else 0.0,
            "mean_sharpe_ratio": statistics.mean(sharpes) if sharpes else 0.0,
        }

    # A benchmark is reported beside the selected strategy unless it is the same
    # strategy with the same (default) parameters.
    def is_selected(benchmark: str) -> bool:
        return benchmark == spec.id and is_default(spec, strategy_parameters)

    summary_metrics: dict[str, list[dict[str, float | int | None]]] = {
        spec.id: [_finite_metrics(fold.metrics) for fold in result.folds]
    }
    for benchmark in BENCHMARK_STRATEGY_IDS:
        if not is_selected(benchmark):
            # The selected strategy keeps its id; a customised copy's default is
            # reported as, e.g., moving_average_default.
            key = f"{benchmark}_default" if benchmark == spec.id else benchmark
            summary_metrics[key] = [
                _finite_metrics(fold.comparison[benchmark])
                for fold in result.folds
                if benchmark in fold.comparison
            ]

    return {
        "symbol": result.symbol,
        **market_bars.labels(current_time(request.app.state)),
        "strategy_id": spec.id,
        "parameters": strategy_parameters,
        "model_type": model_type if spec.id == "ml_probability" else None,
        "fold_count": len(result.folds),
        "summary": {name: summarize(metrics) for name, metrics in summary_metrics.items()},
        "folds": [
            {
                "fold": fold.fold,
                "training_start": fold.training_start.isoformat(),
                "training_end": fold.training_end.isoformat(),
                "validation_start": fold.validation_start.isoformat(),
                "validation_end": fold.validation_end.isoformat(),
                "test_start": fold.test_start.isoformat(),
                "test_end": fold.test_end.isoformat(),
                "metrics": _finite_metrics(fold.metrics),
                "comparison": {
                    strategy: _finite_metrics(strategy_metrics)
                    for strategy, strategy_metrics in fold.comparison.items()
                    if not is_selected(strategy)
                },
            }
            for fold in result.folds
        ],
    }
