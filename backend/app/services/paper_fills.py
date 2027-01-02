"""Fill paper orders from stored bars: staged orders at the next open, stops on each bar.

After the API reloads bars the worker refreshed, every stored bar newer than the
last one the paper broker saw for that symbol is sent to the broker, oldest
first. A submitted MARKET order fills at the open of the first bar whose session
opened after the order was placed, with the broker's slippage and fees; STOP and
LIMIT orders, including the protective stop a buy fill creates, are checked
against each bar's high and low. Each bar is saved in its own transaction, so a
failure keeps the broker and the database in step and the next refresh retries.

Nothing fills automatically while ENABLE_TRADING is false.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from starlette.datastructures import State
from trading.broker.order import Execution, Order
from trading.broker.paper_broker import PaperBroker

from app.core.paper_broker_transaction import state_broker_transaction
from app.services.automation_runs import record_run
from app.services.paper_storage import save_market_update
from app.services.strategy_runs import TRADING_DISABLED

logger = logging.getLogger(__name__)


def _uses_memory(state: State) -> bool:
    return getattr(state, "app_env", "") == "test" or not getattr(
        state, "database_session_factory", None
    )


def _timestamp(value: Any) -> datetime:
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _next_bar(broker: PaperBroker, symbol: str, records: list[dict[str, Any]]):
    """The oldest stored bar the broker has not seen yet, or None when up to date.

    The broker refuses bars at or before its last bar or trade for the symbol.
    A symbol it has never seen starts at the first bar after its oldest active
    order was placed, or, with no active orders, at its latest bar (which only
    updates the marks), so old history is never replayed against today's orders.
    """
    bars = sorted(
        ((_timestamp(record["timestamp"]), record) for record in records),
        key=lambda item: item[0],
    )
    seen = [
        moment
        for moment in (
            broker.last_market_timestamp_by_symbol.get(symbol),
            broker.last_trade_at_by_symbol.get(symbol),
        )
        if moment is not None
    ]
    if not seen:
        placed = [
            order.created_at
            for order in broker.orders.values()
            if order.symbol == symbol and order.is_active
        ]
        if not placed:
            return bars[-1] if bars else None
        seen = [min(placed)]
    cutoff = max(seen)
    return next(((moment, record) for moment, record in bars if moment > cutoff), None)


def _fill_reason(order: Order) -> str:
    if order.order_type == "MARKET":
        return "next_open"
    if order.order_type == "STOP":
        return "stop_loss" if order.is_sell and order.reduce_only else "stop"
    if order.is_sell and order.reduce_only and order.parent_order_id is not None:
        return "take_profit"
    return "limit"


def _describe_fill(order: Order, execution: Execution) -> dict[str, object]:
    return {
        "order_id": order.id,
        "execution_id": execution.id,
        "side": execution.side,
        "quantity": execution.quantity,
        "price": execution.price,
        "fees": execution.fees,
        "realized_pnl": execution.realized_pnl,
        "executed_at": execution.executed_at.isoformat(),
        "reason": _fill_reason(order),
    }


async def _process_next_bar(state: State, symbol: str) -> dict[str, object] | None:
    """Send the next unseen bar for ``symbol`` to the broker and save the result."""
    async with state_broker_transaction(state) as transaction:
        broker = transaction.broker
        found = _next_bar(broker, symbol, list(state.market_data_store.get(symbol, [])))
        if found is None:
            return None
        moment, bar = found
        match = broker.process_market_bar(
            symbol=symbol,
            open_price=float(bar["open"]),
            high=float(bar["high"]),
            low=float(bar["low"]),
            close=float(bar["close"]),
            timestamp=moment,
        )
        related = broker.take_related_order_changes()
        changed = list(
            {
                order.id: order
                for order in [*match.triggered_orders, *match.cancelled_orders, *related]
            }.values()
        )
        filled_ids = {order.id for order in match.triggered_orders}
        executions = [
            execution
            for execution in broker.executions_for_orders(filled_ids)
            if execution.executed_at == moment
        ]
        if not _uses_memory(state):
            await save_market_update(state, changed, executions, broker, symbol, moment)
        transaction.commit()
    orders = {order.id: order for order in match.triggered_orders}
    return {
        "timestamp": moment.isoformat(),
        "fills": [_describe_fill(orders[e.order_id], e) for e in executions],
        "cancelled": [
            {"order_id": order.id, "reason": order.rejection_reason}
            for order in match.cancelled_orders
        ],
    }


async def fill_from_stored_bars(
    state: State, *, symbols: Iterable[str] | None = None, trigger: str
) -> dict[str, object]:
    """Send each symbol's unseen stored bars to the paper broker, oldest first, and record it.

    ``symbols`` defaults to every symbol with stored bars. One symbol failing
    does not stop the others; a failed bar is not saved and is retried later.
    The result's ``id`` names its run history record (None if it could not be saved).
    """
    result = await _fill_from_stored_bars(state, symbols=symbols, trigger=trigger)
    return {"id": await record_run(state, "fills", result), **result}


async def _fill_from_stored_bars(
    state: State, *, symbols: Iterable[str] | None, trigger: str
) -> dict[str, object]:
    started_at = datetime.now(UTC).isoformat()
    if not state.settings.enable_trading:
        return {
            "trigger": trigger,
            "started_at": started_at,
            "status": "skipped",
            "reason": TRADING_DISABLED,
            "symbols": [],
        }
    store = getattr(state, "market_data_store", {})
    wanted = sorted(store if symbols is None else {s for s in symbols if s in store})
    results: list[dict[str, object]] = []
    for symbol in wanted:
        bars: list[dict[str, object]] = []
        error: str | None = None
        while True:
            try:
                processed = await _process_next_bar(state, symbol)
            except ValueError as failure:
                error = str(failure)
                break
            except Exception as failure:
                logger.exception("automatic fills failed for %s", symbol)
                error = f"unexpected {type(failure).__name__}"
                break
            if processed is None:
                break
            bars.append(processed)
        results.append(
            {
                "symbol": symbol,
                "status": "error" if error else "processed" if bars else "up_to_date",
                "bars": bars,
                "error": error,
            }
        )
    return {
        "trigger": trigger,
        "started_at": started_at,
        "status": "ran" if all(r["status"] != "error" for r in results) else "partial",
        "reason": None if results else "no stored bars for these symbols",
        "symbols": results,
    }
