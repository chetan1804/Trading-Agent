from datetime import UTC, datetime
from hashlib import sha256

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from trading.broker.order import Order
from trading.portfolio.manager import PortfolioManager
from trading.risk.manager import TradeProposal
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
from app.core.paper_broker_transaction import PaperBrokerTransaction, paper_broker_transaction
from app.core.security import require_api_key
from app.repositories.paper_orders import PaperOrderRepository
from app.repositories.strategy_decisions import StrategyDecisionRepository
from app.services.market_bars import current_time, load_bars, stored_bars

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


async def _persist_decision(request: Request, payload: dict[str, object]) -> None:
    session_factory = getattr(request.app.state, "database_session_factory", None)
    if getattr(request.app.state, "app_env", "") == "test" or session_factory is None:
        decisions = getattr(request.app.state, "strategy_decisions", {})
        decisions.setdefault(str(payload["id"]), payload)
        request.app.state.strategy_decisions = decisions
        return
    async with session_factory() as session:
        await StrategyDecisionRepository(session).save(payload)


async def _get_decision(request: Request, decision_id: str) -> dict[str, object] | None:
    session_factory = getattr(request.app.state, "database_session_factory", None)
    if getattr(request.app.state, "app_env", "") == "test" or session_factory is None:
        return getattr(request.app.state, "strategy_decisions", {}).get(decision_id)
    async with session_factory() as session:
        return await StrategyDecisionRepository(session).get(decision_id)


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
    strategy = spec.build(strategy_parameters)
    market_bars = stored_bars(request.app.state, symbol)
    if market_bars is None:
        raise HTTPException(
            status_code=422, detail="sync or ingest market data before running a strategy"
        )

    def evaluate_latest_close() -> tuple[TradingSignal, float]:
        market_data = market_bars.frame()
        signals = strategy.generate_signals(features_for(market_data, spec, strategy_parameters))
        return signals[-1], float(market_data.sort_values("timestamp").iloc[-1]["close"])

    signal, entry_price = await run_cpu_bound(evaluate_latest_close)
    decision_id = sha256(
        f"{strategy.strategy_id}:{symbol}:{signal.timestamp.isoformat()}".encode()
    ).hexdigest()
    # Hold the order lock from the duplicate-decision check until the decision is
    # saved, so two runs for the same signal cannot both stage an order.
    async with paper_broker_transaction(request) as transaction:
        return await _stage_strategy_decision(
            request, payload, symbol, signal, entry_price, decision_id, transaction
        )


async def _stage_strategy_decision(
    request: Request,
    payload: StrategyRunRequest,
    symbol: str,
    signal: TradingSignal,
    entry_price: float,
    decision_id: str,
    transaction: PaperBrokerTransaction,
) -> dict[str, object]:
    existing = await _get_decision(request, decision_id)
    if existing is not None:
        return existing

    broker = transaction.broker
    risk_manager = getattr(request.app.state, "risk_manager", None)
    created_at = datetime.now(UTC)
    approved = False
    risk_reason = "no actionable signal"
    quantity = 0.0
    order_id: str | None = None
    order: Order | None = None

    if signal.action in {"BUY", "SELL"}:
        stop_loss_price = (
            entry_price * (1 - payload.stop_loss_fraction) if signal.action == "BUY" else None
        )
        proposal = TradeProposal(
            symbol=symbol,
            side=signal.action,
            entry_price=entry_price,
            timestamp=created_at,
            stop_loss_price=stop_loss_price,
        )
        risk_decision = risk_manager.evaluate(proposal, broker.risk_account())
        approved = risk_decision.approved
        risk_reason = risk_decision.reason
        quantity = risk_decision.quantity
        if approved:
            order = broker.create_order(
                symbol=symbol,
                side=signal.action,
                quantity=quantity,
                order_type="MARKET",
                stop_loss_price=stop_loss_price,
                reduce_only=signal.action == "SELL",
            )
            broker.submit_order(
                order,
                risk_decision=risk_decision,
                market_price=entry_price,
                timestamp=created_at,
            )
            approved = order.status.value != "REJECTED"
            if not approved:
                risk_reason = order.rejection_reason or "paper broker rejected the order"
                quantity = 0.0
            else:
                order_id = order.id
                session_factory = getattr(request.app.state, "database_session_factory", None)
                if (
                    session_factory is not None
                    and getattr(request.app.state, "app_env", "") != "test"
                ):
                    async with session_factory() as session:
                        await PaperOrderRepository(session).save(order)
                # The order is staged; keep it even if saving the decision fails.
                transaction.commit()

    result: dict[str, object] = {
        "id": decision_id,
        "strategy_id": signal.strategy_id,
        "symbol": symbol,
        "signal_timestamp": signal.timestamp.isoformat(),
        "action": signal.action,
        "confidence": signal.confidence,
        "reason": signal.reason,
        "reference_price": entry_price,
        "approved": approved,
        "risk_reason": risk_reason,
        "quantity": quantity,
        "order_id": order_id,
        "created_at": created_at.isoformat(),
        "order": None
        if order is None
        else {
            "id": order.id,
            "status": order.status.value,
            "side": order.side,
            "quantity": order.quantity,
            "stop_loss_price": order.stop_loss_price,
        },
        "execution_note": (
            "Order is staged unfilled; paper fills remain a separate explicit action."
        ),
        "portfolio": PortfolioManager.from_broker(broker).snapshot(),
    }
    await _persist_decision(request, result)
    transaction.commit()
    return result


@router.get("/strategies/decisions")
async def list_strategy_decisions(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    _auth: None = Depends(require_api_key),
) -> dict[str, object]:
    session_factory = getattr(request.app.state, "database_session_factory", None)
    if getattr(request.app.state, "app_env", "") == "test" or session_factory is None:
        decisions = list(getattr(request.app.state, "strategy_decisions", {}).values())
        return {"count": len(decisions), "decisions": decisions[-limit:]}
    async with session_factory() as session:
        decisions = await StrategyDecisionRepository(session).list_recent(limit)
    return {"count": len(decisions), "decisions": decisions}
