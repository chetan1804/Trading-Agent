"""Run a strategy on a symbol's latest stored bar, and run the saved strategy schedules.

A run evaluates the latest close, sends an actionable signal through the risk
manager and, if approved, stages an unfilled paper order. The decision is keyed
by strategy, symbol and bar, so running again on the same bar returns the
existing decision and stages nothing new.

Scheduled runs happen in the API process, which owns the paper broker and its
lock: after the API reloads bars the worker refreshed, it runs the enabled
schedules for those symbols. Nothing runs while ENABLE_TRADING is false. This
assumes one API process, as the in-memory paper broker already does.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any

from starlette.datastructures import State
from trading.broker.order import Order
from trading.portfolio.manager import PortfolioManager
from trading.risk.manager import TradeProposal
from trading.strategies.base import TradingSignal
from trading.strategies.registry import StrategySpec, UnknownStrategyError, get_strategy

from app.api.strategy_parameters import features_for
from app.core.cpu_work import run_cpu_bound
from app.core.paper_broker_transaction import PaperBrokerTransaction, state_broker_transaction
from app.repositories.paper_orders import PaperOrderRepository
from app.repositories.strategy_decisions import StrategyDecisionRepository
from app.services.automation_runs import record_run
from app.services.market_bars import stored_bars
from app.services.strategy_schedules import list_schedules

logger = logging.getLogger(__name__)

TRADING_DISABLED = "trading is disabled (ENABLE_TRADING=false)"


class StrategyRunError(ValueError):
    """The run could not start: unknown strategy, bad parameters or no stored bars."""


def _uses_memory(state: State) -> bool:
    return getattr(state, "app_env", "") == "test" or not getattr(
        state, "database_session_factory", None
    )


async def _persist_decision(state: State, payload: dict[str, object]) -> None:
    if _uses_memory(state):
        decisions = getattr(state, "strategy_decisions", {})
        decisions.setdefault(str(payload["id"]), payload)
        state.strategy_decisions = decisions
        return
    async with state.database_session_factory() as session:
        await StrategyDecisionRepository(session).save(payload)


async def _get_decision(state: State, decision_id: str) -> dict[str, object] | None:
    if _uses_memory(state):
        return getattr(state, "strategy_decisions", {}).get(decision_id)
    async with state.database_session_factory() as session:
        return await StrategyDecisionRepository(session).get(decision_id)


async def list_decisions(state: State, limit: int) -> list[dict[str, object]]:
    if _uses_memory(state):
        return list(getattr(state, "strategy_decisions", {}).values())[-limit:]
    async with state.database_session_factory() as session:
        return await StrategyDecisionRepository(session).list_recent(limit)


def resolve_strategy(
    strategy_id: str, parameters: Mapping[str, object] | None
) -> tuple[StrategySpec, dict[str, Any]]:
    """The signal strategy and its full parameters. Raises StrategyRunError."""
    try:
        spec = get_strategy(strategy_id, "signals")
        resolved = spec.resolve(parameters)
        if spec.kind == "rule":
            spec.build(resolved)
    except UnknownStrategyError as error:
        raise StrategyRunError(str(error)) from error
    except ValueError as error:
        raise StrategyRunError(f"{strategy_id}: {error}") from error
    return spec, dict(resolved)


async def run_strategy_on_latest_bar(
    state: State,
    *,
    symbol: str,
    spec: StrategySpec,
    parameters: Mapping[str, Any],
    stop_loss_fraction: float,
    take_profit_fraction: float | None = None,
) -> dict[str, object]:
    """Evaluate the latest close, pass an actionable signal through risk, stage a paper order."""
    strategy = spec.build(parameters)
    market_bars = stored_bars(state, symbol)
    if market_bars is None:
        raise StrategyRunError("sync or ingest market data before running a strategy")

    def evaluate_latest_close() -> tuple[TradingSignal, float]:
        market_data = market_bars.frame()
        signals = strategy.generate_signals(features_for(market_data, spec, parameters))
        return signals[-1], float(market_data.sort_values("timestamp").iloc[-1]["close"])

    signal, entry_price = await run_cpu_bound(evaluate_latest_close)
    decision_id = sha256(
        f"{strategy.strategy_id}:{symbol}:{signal.timestamp.isoformat()}".encode()
    ).hexdigest()
    # Hold the order lock from the duplicate-decision check until the decision is
    # saved, so two runs for the same signal cannot both stage an order.
    async with state_broker_transaction(state) as transaction:
        return await _stage_decision(
            state,
            symbol,
            signal,
            entry_price,
            decision_id,
            stop_loss_fraction,
            take_profit_fraction,
            transaction,
        )


async def _stage_decision(
    state: State,
    symbol: str,
    signal: TradingSignal,
    entry_price: float,
    decision_id: str,
    stop_loss_fraction: float,
    take_profit_fraction: float | None,
    transaction: PaperBrokerTransaction,
) -> dict[str, object]:
    existing = await _get_decision(state, decision_id)
    if existing is not None:
        return existing

    broker = transaction.broker
    risk_manager = getattr(state, "risk_manager", None)
    created_at = datetime.now(UTC)
    approved = False
    risk_reason = "no actionable signal"
    quantity = 0.0
    order_id: str | None = None
    order: Order | None = None

    if signal.action in {"BUY", "SELL"}:
        stop_loss_price = entry_price * (1 - stop_loss_fraction) if signal.action == "BUY" else None
        take_profit_price = (
            entry_price * (1 + take_profit_fraction)
            if signal.action == "BUY" and take_profit_fraction is not None
            else None
        )
        proposal = TradeProposal(
            symbol=symbol,
            side=signal.action,
            # Size a buy on its all-in cost, as the broker's own check at submit does;
            # sized on the bare close it is always slightly too large and rejected.
            entry_price=(
                broker.expected_unit_cost(entry_price) if signal.action == "BUY" else entry_price
            ),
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
                take_profit_price=take_profit_price,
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
                if not _uses_memory(state):
                    async with state.database_session_factory() as session:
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
            "take_profit_price": order.take_profit_price,
        },
        "execution_note": (
            "Order is staged unfilled; it fills at the open of the next synced session."
        ),
        "portfolio": PortfolioManager.from_broker(broker).snapshot(),
    }
    await _persist_decision(state, result)
    transaction.commit()
    return result


async def run_schedules(
    state: State, *, symbols: Iterable[str] | None = None, trigger: str
) -> dict[str, object]:
    """Run every enabled schedule (only those for ``symbols`` when given), and record it.

    One schedule failing does not stop the others; each result says what happened.
    The result's ``id`` names its run history record (None if it could not be saved).
    """
    result = await _run_schedules(state, symbols=symbols, trigger=trigger)
    return {"id": await record_run(state, "schedules", result), **result}


async def _run_schedules(
    state: State, *, symbols: Iterable[str] | None, trigger: str
) -> dict[str, object]:
    started_at = datetime.now(UTC).isoformat()
    wanted = None if symbols is None else set(symbols)
    if not state.settings.enable_trading:
        return {
            "trigger": trigger,
            "started_at": started_at,
            "status": "skipped",
            "reason": TRADING_DISABLED,
            "runs": [],
        }
    schedules = [
        s
        for s in await list_schedules(state)
        if s["enabled"] and (wanted is None or s["symbol"] in wanted)
    ]
    runs: list[dict[str, object]] = []
    for schedule in schedules:
        base = {
            "schedule_id": schedule["id"],
            "symbol": schedule["symbol"],
            "strategy_id": schedule["strategy_id"],
        }
        try:
            spec, parameters = resolve_strategy(
                str(schedule["strategy_id"]), schedule["parameters"]
            )
            decision = await run_strategy_on_latest_bar(
                state,
                symbol=str(schedule["symbol"]),
                spec=spec,
                parameters=parameters,
                stop_loss_fraction=float(schedule["stop_loss_fraction"]),
                take_profit_fraction=schedule.get("take_profit_fraction"),
            )
        except StrategyRunError as error:
            runs.append({**base, "status": "error", "error": str(error)})
            continue
        except Exception as error:
            logger.exception("scheduled run failed for %s %s", base["symbol"], base["strategy_id"])
            runs.append({**base, "status": "error", "error": f"unexpected {type(error).__name__}"})
            continue
        runs.append(
            {
                **base,
                "status": "ran",
                # False when this bar was already decided: nothing new was staged.
                "new_decision": str(decision["created_at"]) >= started_at,
                "decision_id": decision["id"],
                "signal_timestamp": decision["signal_timestamp"],
                "action": decision["action"],
                "approved": decision["approved"],
                "risk_reason": decision["risk_reason"],
                "quantity": decision["quantity"],
                "order_id": decision["order_id"],
            }
        )
    return {
        "trigger": trigger,
        "started_at": started_at,
        "status": "ran" if all(r["status"] == "ran" for r in runs) else "partial",
        "reason": None if runs else "no enabled schedules for these symbols",
        "runs": runs,
    }
