from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from trading.strategies.base import TradingSignal
from trading.strategies.registry import STRATEGIES

from app.api.strategy_parameters import (
    ParametersQuery,
    features_for,
    parse_parameters_query,
    resolve_parameters,
    strategy_spec,
)
from app.api.symbols import SymbolParam
from app.core.cpu_work import run_cpu_bound
from app.core.security import require_api_key
from app.services.market_bars import current_time, load_bars
from app.services.strategy_runs import (
    StrategyRunError,
    list_decisions,
    run_strategy_on_latest_bar,
)

router = APIRouter(prefix="/api", tags=["strategies"])


class StrategyRunRequest(BaseModel):
    symbol: SymbolParam = "RELIANCE.NS"
    strategy_id: str = Field(default="moving_average", max_length=64)
    parameters: dict[str, object] = Field(
        default_factory=dict,
        max_length=20,
        description="Strategy parameters; omitted ones use their defaults.",
    )
    stop_loss_fraction: float = Field(default=0.02, gt=0, lt=1)
    # Sell at this fraction above the entry close; omit for no take-profit.
    take_profit_fraction: float | None = Field(default=None, gt=0, le=1)


@router.get("/strategies")
async def list_strategies() -> dict[str, object]:
    """Every strategy, where it can be used, and its parameters with defaults and limits."""
    return {"strategies": [spec.as_dict() for spec in STRATEGIES.values()]}


@router.get("/strategies/generate")
async def generate_strategy_signals(
    request: Request,
    symbol: SymbolParam = "RELIANCE.NS",
    limit: int = Query(default=20, ge=1, le=200),
    synthetic: bool = Query(default=False, description="Use illustrative synthetic bars"),
    strategy_id: str = Query(default="moving_average", max_length=64),
    parameters: ParametersQuery = None,
) -> dict[str, object]:
    spec = strategy_spec(strategy_id, "signals")
    strategy_parameters = resolve_parameters(spec, parse_parameters_query(parameters))
    strategy = spec.build(strategy_parameters)
    market_bars = load_bars(
        request.app.state, symbol.upper(), synthetic=synthetic, synthetic_periods=max(limit, 50)
    )

    def calculate_signals() -> list[TradingSignal]:
        return strategy.generate_signals(
            features_for(market_bars.frame(), spec, strategy_parameters)
        )

    latest = (await run_cpu_bound(calculate_signals))[-limit:]

    return {
        "symbol": symbol.upper(),
        **market_bars.labels(current_time(request.app.state)),
        "count": int(len(latest)),
        "strategy_id": strategy.strategy_id,
        "parameters": strategy_parameters,
        "signals": [
            {
                "timestamp": signal.timestamp.isoformat(),
                "action": signal.action,
                "confidence": float(signal.confidence),
                "reason": signal.reason,
            }
            for signal in latest
        ],
    }


@router.post("/strategies/run")
async def run_strategy(
    request: Request,
    payload: StrategyRunRequest,
    _auth: None = Depends(require_api_key),
) -> dict[str, object]:
    """Evaluate the latest close, pass actionable signals through risk, and stage paper orders."""
    symbol = payload.symbol.strip().upper()
    if not symbol:
        raise HTTPException(status_code=422, detail="symbol cannot be blank")
    spec = strategy_spec(payload.strategy_id, "signals")
    strategy_parameters = resolve_parameters(spec, payload.parameters)
    try:
        return await run_strategy_on_latest_bar(
            request.app.state,
            symbol=symbol,
            spec=spec,
            parameters=strategy_parameters,
            stop_loss_fraction=payload.stop_loss_fraction,
            take_profit_fraction=payload.take_profit_fraction,
        )
    except StrategyRunError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.get("/strategies/decisions")
async def list_strategy_decisions(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    _auth: None = Depends(require_api_key),
) -> dict[str, object]:
    decisions = await list_decisions(request.app.state, limit)
    return {"count": len(decisions), "decisions": decisions}
