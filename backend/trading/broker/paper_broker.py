from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from trading.broker.order import Execution, Order, OrderStatus
from trading.risk.manager import AccountRiskState, RiskDecision, RiskManager, TradeProposal

# Indian markets define the trading day; IST has no daylight-saving changes.
IST = timezone(timedelta(hours=5, minutes=30), "IST")


class FillBlockedByRisk(ValueError):
    """A buy fill failed the fill-time risk check; the order has been cancelled."""

    def __init__(self, order: Order) -> None:
        super().__init__(f"fill blocked by risk management: {order.rejection_reason}")
        self.order = order


@dataclass(frozen=True)
class BrokerCheckpoint:
    """In-memory broker state saved by `PaperBroker.checkpoint`."""

    attributes: dict[str, Any]
    order_fields: dict[str, dict[str, Any]]


@dataclass(frozen=True)
class MarketBarMatch:
    triggered_orders: list[Order]
    cancelled_orders: list[Order]


class PaperBroker:
    def __init__(
        self,
        *,
        initial_cash: float = 100_000.0,
        risk_manager: RiskManager | None = None,
        fee_rate: float = 0.0005,
        slippage_bps: float = 10.0,
    ) -> None:
        self.initial_cash = float(initial_cash)
        self.cash = float(initial_cash)
        self.positions: dict[str, float] = {}
        self.orders: dict[str, Order] = {}
        self.executions: list[Execution] = []
        self.last_prices: dict[str, float] = {}
        self.position_cost_basis: dict[str, float] = {}
        self.realized_pnl = 0.0
        self.risk_manager = risk_manager
        self.fee_rate = float(fee_rate)
        self.slippage_bps = float(slippage_bps)
        self.peak_equity = self.initial_cash
        self.last_trade_at_by_symbol: dict[str, datetime] = {}
        self.last_market_timestamp_by_symbol: dict[str, datetime] = {}
        # Other orders created or changed by fills, waiting to be saved.
        self._related_order_changes: dict[str, Order] = {}

    @property
    def equity(self) -> float:
        position_value = sum(
            quantity * self.last_prices.get(symbol, 0.0)
            for symbol, quantity in self.positions.items()
        )
        return self.cash + position_value

    @property
    def current_exposure(self) -> float:
        return sum(
            abs(quantity) * self.last_prices.get(symbol, 0.0)
            for symbol, quantity in self.positions.items()
        )

    @property
    def unrealized_pnl(self) -> float:
        return sum(
            self.last_prices.get(symbol, 0.0) * quantity - self.position_cost_basis.get(symbol, 0.0)
            for symbol, quantity in self.positions.items()
            if quantity > 0
        )

    @property
    def pending_buy_cost_by_symbol(self) -> dict[str, float]:
        """Estimated cash needed to fill each symbol's submitted buy orders.

        Includes slippage and fees. Only one order of an OCO group can fill, so
        a symbol reserves its most expensive pending order rather than the sum.
        """
        pending: dict[str, float] = {}
        for order in self.orders.values():
            # NEW orders have not passed risk checks and cannot be filled.
            if not order.is_buy or not order.is_active or order.status is OrderStatus.NEW:
                continue
            cost = order.remaining_quantity * self._expected_unit_cost(
                self._reservation_price(order)
            )
            pending[order.symbol] = max(pending.get(order.symbol, 0.0), cost)
        return pending

    def _expected_unit_cost(self, price: float) -> float:
        """Cash needed per share bought at `price`, including slippage and fees."""
        return price * (1 + self.slippage_bps / 10_000) * (1 + self.fee_rate)

    def expected_unit_cost(self, price: float) -> float:
        """Cash needed per share bought at `price`, including slippage and fees.

        Size a buy on this, not the bare price: submit_order re-checks risk on it
        and rejects an order larger than that check allows.
        """
        return self._expected_unit_cost(price)

    def _reservation_price(self, order: Order) -> float:
        if order.order_type == "LIMIT" and order.limit_price is not None:
            return order.limit_price
        # Orders stored before reference prices were recorded use the best known price.
        return (
            order.reference_price
            or self.last_prices.get(order.symbol)
            or order.limit_price
            or order.stop_price
            or 0.0
        )

    @property
    def daily_pnl(self) -> float:
        """Net realized P&L for the current IST calendar day."""
        return self.daily_pnl_on(datetime.now(UTC))

    def daily_pnl_on(self, moment: datetime) -> float:
        """Net realized P&L from fills on the IST calendar day containing ``moment``.

        Derived from the durable fill ledger, so it rolls over at midnight IST
        and stays correct across restarts without a separate reset.
        """
        if moment.tzinfo is None:
            raise ValueError("daily P&L moment must be timezone-aware")
        trading_day = moment.astimezone(IST).date()
        return sum(
            (
                execution.realized_pnl
                for execution in self.executions
                if execution.realized_pnl is not None
                and execution.executed_at.astimezone(IST).date() == trading_day
            ),
            0.0,
        )

    def create_order(
        self,
        *,
        symbol: str,
        side: str,
        quantity: float,
        order_type: str = "MARKET",
        limit_price: float | None = None,
        stop_price: float | None = None,
        stop_loss_price: float | None = None,
        reduce_only: bool = False,
        idempotency_key: str | None = None,
        oco_group: str | None = None,
        take_profit_price: float | None = None,
    ) -> Order:
        if oco_group is not None:
            oco_group = oco_group.strip()
        if idempotency_key is not None:
            for existing in self.orders.values():
                if existing.idempotency_key != idempotency_key:
                    continue
                same_request = (
                    existing.symbol == symbol
                    and existing.side == side
                    and existing.quantity == quantity
                    and existing.order_type == order_type
                    and existing.limit_price == limit_price
                    and existing.stop_price == stop_price
                    and existing.stop_loss_price == stop_loss_price
                    and existing.take_profit_price == take_profit_price
                    and existing.oco_group == oco_group
                    and existing.reduce_only == reduce_only
                )
                if not same_request:
                    raise ValueError("idempotency key was already used for a different order")
                return existing
        order = Order(
            symbol=symbol,
            side=side,
            quantity=quantity,
            order_type=order_type,
            limit_price=limit_price,
            stop_price=stop_price,
            stop_loss_price=stop_loss_price,
            take_profit_price=take_profit_price,
            idempotency_key=idempotency_key,
            oco_group=oco_group,
            reduce_only=reduce_only,
        )
        self.orders[order.id] = order
        return order

    def get_order(self, order_id: str) -> Order | None:
        return self.orders.get(order_id)

    def list_orders(self) -> list[Order]:
        return list(self.orders.values())

    def list_executions(self, *, limit: int | None = None) -> list[Execution]:
        executions = list(self.executions)
        return executions[-limit:] if limit is not None else executions

    def executions_for_orders(self, order_ids: set[str]) -> list[Execution]:
        return [execution for execution in self.executions if execution.order_id in order_ids]

    def execution_by_idempotency_key(self, idempotency_key: str) -> Execution | None:
        return next(
            (
                execution
                for execution in self.executions
                if execution.idempotency_key == idempotency_key
            ),
            None,
        )

    def restore_orders(self, orders: list[Order]) -> None:
        """Load durable order records into this broker instance."""
        self.orders = {order.id: order for order in orders}

    def restore_executions(self, executions: list[Execution]) -> None:
        """Load the durable paper fill ledger into this broker instance."""
        self.executions = list(executions)

    def snapshot_state(self) -> dict[str, Any]:
        return {
            "initial_cash": self.initial_cash,
            "cash": self.cash,
            "positions": dict(self.positions),
            "last_prices": dict(self.last_prices),
            "position_cost_basis": dict(self.position_cost_basis),
            "realized_pnl": self.realized_pnl,
            "daily_pnl": self.daily_pnl,
            "peak_equity": self.peak_equity,
            "last_trade_at_by_symbol": {
                symbol: timestamp.isoformat()
                for symbol, timestamp in self.last_trade_at_by_symbol.items()
            },
            "last_market_timestamp_by_symbol": {
                symbol: timestamp.isoformat()
                for symbol, timestamp in self.last_market_timestamp_by_symbol.items()
            },
        }

    def restore_state(self, state: dict[str, Any]) -> None:
        """Restore a previously persisted paper account snapshot.

        Daily P&L is derived from restored executions, not from the snapshot.
        """
        self.initial_cash = float(state["initial_cash"])
        self.cash = float(state["cash"])
        self.positions = {key: float(value) for key, value in state["positions"].items()}
        self.last_prices = {key: float(value) for key, value in state["last_prices"].items()}
        self.position_cost_basis = {
            key: float(value) for key, value in state["position_cost_basis"].items()
        }
        self.realized_pnl = float(state["realized_pnl"])
        self.peak_equity = float(state["peak_equity"])
        self.last_trade_at_by_symbol = {
            symbol: datetime.fromisoformat(timestamp)
            for symbol, timestamp in state["last_trade_at_by_symbol"].items()
        }
        self.last_market_timestamp_by_symbol = {
            symbol: datetime.fromisoformat(timestamp)
            for symbol, timestamp in state.get("last_market_timestamp_by_symbol", {}).items()
        }

    def submit_order(
        self,
        order: Order,
        *,
        risk_decision: RiskDecision | None = None,
        market_price: float | None = None,
        timestamp: datetime | None = None,
    ) -> Order:
        self.orders.setdefault(order.id, order)
        blocked_states = {
            OrderStatus.REJECTED,
            OrderStatus.CANCELLED,
            OrderStatus.CANCELED,
            OrderStatus.FILLED,
        }
        if order.status in blocked_states:
            raise ValueError(f"cannot submit an order in status {order.status}")

        if order.reduce_only:
            held_quantity = max(self.positions.get(order.symbol, 0.0), 0.0)
            if held_quantity <= 0:
                return order.reject("reduce_only sell has no position to reduce")
            if order.quantity > held_quantity:
                return order.reject("reduce_only sell exceeds the existing position")

        active_orders = [
            existing
            for existing in self.orders.values()
            if existing.id != order.id and existing.symbol == order.symbol and existing.is_active
        ]
        duplicate_active_order = any(
            (order.oco_group is None or existing.oco_group != order.oco_group)
            # A protective stop must not stop the position from being exited by hand.
            and not (order.is_sell and existing.parent_order_id is not None)
            for existing in active_orders
        )
        if duplicate_active_order:
            return order.reject("an active order already exists for this symbol")

        if order.oco_group is not None:
            group_members = [
                existing
                for existing in self.orders.values()
                if existing.is_active and existing.oco_group == order.oco_group
            ]
            if any(
                existing.symbol != order.symbol
                or existing.side != order.side
                or existing.quantity != order.quantity
                for existing in group_members
            ):
                return order.reject("OCO orders must match symbol, side, and quantity")

        if risk_decision is not None and not risk_decision.approved:
            return order.reject(risk_decision.reason)

        if self.risk_manager is not None:
            reference_price = (
                market_price
                if market_price is not None
                else order.limit_price or self.last_prices.get(order.symbol)
            )
            if reference_price is None or reference_price <= 0:
                raise ValueError("market price must be positive for risk evaluation")
            if order.is_buy and order.order_type == "STOP" and order.stop_price is not None:
                # A buy stop fills at its trigger or higher.
                reference_price = max(reference_price, order.stop_price)
            evaluated_at = timestamp or datetime.now(UTC)
            account = self.risk_account(as_of=evaluated_at)
            proposal = TradeProposal(
                symbol=order.symbol,
                side=order.side,
                # Size buys on the expected all-in cost so that a fill at the
                # reference price still fits the limits it is re-checked against.
                entry_price=(
                    self._expected_unit_cost(float(reference_price))
                    if order.is_buy
                    else float(reference_price)
                ),
                timestamp=evaluated_at,
                stop_loss_price=order.stop_loss_price,
                reduce_quantity=None,
            )
            decision = self.risk_manager.evaluate(proposal, account)
            if not decision.approved:
                return order.reject(decision.reason)
            if order.quantity > decision.quantity:
                return order.reject(
                    "order quantity exceeds the quantity approved by risk management"
                )
            order.reference_price = float(reference_price)

        order.submit()
        return order

    def place_order(self, *args: Any, **kwargs: Any) -> Order:
        return self.submit_order(*args, **kwargs)

    def fill_order(
        self,
        order_id: str,
        *,
        price: float,
        quantity: float | None = None,
        fees: float | None = None,
        timestamp: datetime | None = None,
        idempotency_key: str | None = None,
    ) -> Order:
        order = self.orders.get(order_id)
        if order is None:
            raise KeyError(f"unknown order id {order_id}")
        if idempotency_key is not None:
            existing = next(
                (
                    execution
                    for execution in self.executions
                    if execution.idempotency_key == idempotency_key
                ),
                None,
            )
            if existing is not None:
                request_matches = (
                    existing.order_id == order_id
                    and existing.requested_price == price
                    and existing.requested_quantity == quantity
                    and existing.requested_fees == fees
                )
                if not request_matches:
                    raise ValueError("execution idempotency key was reused with different details")
                return order
        if order.status is OrderStatus.FILLED:
            return order
        if order.status not in {OrderStatus.OPEN, OrderStatus.PARTIALLY_FILLED}:
            raise ValueError(f"cannot fill an order in status {order.status.value.lower()}")

        if not math.isfinite(price) or price <= 0:
            raise ValueError("fill price must be finite and positive")

        fill_quantity = order.remaining_quantity if quantity is None else float(quantity)
        if not math.isfinite(fill_quantity) or fill_quantity <= 0:
            raise ValueError("fill quantity must be finite and positive")
        if fill_quantity > order.remaining_quantity:
            raise ValueError("fill quantity exceeds remaining order quantity")

        adjusted_price = float(price)
        if order.side == "BUY":
            adjusted_price *= 1 + (self.slippage_bps / 10_000)
        else:
            adjusted_price *= 1 - (self.slippage_bps / 10_000)
        if order.order_type == "LIMIT" and order.limit_price is not None:
            if order.side == "BUY":
                adjusted_price = min(adjusted_price, order.limit_price)
            else:
                adjusted_price = max(adjusted_price, order.limit_price)

        fee = float(fees) if fees is not None else adjusted_price * fill_quantity * self.fee_rate
        if not math.isfinite(fee) or fee < 0:
            raise ValueError("fees must be finite and non-negative")
        executed_at = timestamp or datetime.now(UTC)
        if executed_at.tzinfo is None:
            raise ValueError("execution timestamp must be timezone-aware")
        executed_at = executed_at.astimezone(UTC)
        notional = adjusted_price * fill_quantity
        if order.side == "BUY" and notional + fee > self.cash:
            raise ValueError("insufficient paper cash to fill order")
        if order.side == "SELL" and fill_quantity > self.positions.get(order.symbol, 0.0):
            raise ValueError("sell fill quantity exceeds the open paper position")
        if order.side == "BUY" and self.risk_manager is not None:
            # Limits, prices and the kill switch may have changed since approval.
            held_quantity = self.positions.get(order.symbol, 0.0)
            blocked_reason = self.risk_manager.evaluate_buy_fill(
                symbol=order.symbol,
                fill_quantity=fill_quantity,
                fill_cost=notional + fee,
                held_quantity=held_quantity,
                held_value=held_quantity * self.last_prices.get(order.symbol, 0.0),
                held_cost=self.position_cost_basis.get(order.symbol, 0.0),
                stop_loss_price=order.stop_loss_price,
                account=self.risk_account(as_of=executed_at),
            )
            if blocked_reason is not None:
                order.cancel(reason=blocked_reason)
                raise FillBlockedByRisk(order)

        net_realized: float | None = None
        order.apply_fill(fill_quantity, adjusted_price)
        if order.side == "BUY":
            self.cash -= notional + fee
            current_quantity = self.positions.get(order.symbol, 0.0)
            new_quantity = current_quantity + fill_quantity
            total_basis = self.position_cost_basis.get(order.symbol, 0.0)
            self.position_cost_basis[order.symbol] = total_basis + notional + fee
            self.positions[order.symbol] = new_quantity
        else:
            self.cash += notional - fee
            current = self.positions.get(order.symbol, 0.0)
            current_basis = self.position_cost_basis.get(order.symbol, 0.0)
            avg_cost = 0.0 if current <= 0 else current_basis / current
            realized = (adjusted_price - avg_cost) * fill_quantity
            net_realized = realized - fee
            self.realized_pnl += net_realized
            next_position = current - fill_quantity
            if next_position == 0:
                self.positions.pop(order.symbol, None)
                self.position_cost_basis.pop(order.symbol, None)
            else:
                self.positions[order.symbol] = next_position
                self.position_cost_basis[order.symbol] = avg_cost * next_position

        if order.side == "BUY" and (
            order.stop_loss_price is not None or order.take_profit_price is not None
        ):
            self._protect_buy_fill(order, fill_quantity, executed_at)
        elif order.side == "SELL":
            self._limit_sells_to_position(order.symbol, filled_order_id=order.id)

        self.last_prices[order.symbol] = adjusted_price
        self.peak_equity = max(self.peak_equity, self.equity)
        self.last_trade_at_by_symbol[order.symbol] = executed_at
        self.executions.append(
            Execution(
                order_id=order.id,
                symbol=order.symbol,
                side=order.side,
                quantity=fill_quantity,
                price=adjusted_price,
                fees=fee,
                executed_at=executed_at,
                requested_price=float(price),
                requested_quantity=quantity,
                requested_fees=fees,
                idempotency_key=idempotency_key,
                realized_pnl=net_realized,
            )
        )
        return order

    def checkpoint(self) -> BrokerCheckpoint:
        """Save the broker's in-memory state so a failed request can be undone.

        Containers are copied one level deep. That is enough because executions
        are immutable and orders are restored field by field, so code holding an
        order object still sees the restored values.
        """
        attributes = {
            name: copy.copy(value)
            for name, value in vars(self).items()
            # The risk manager is shared application state, not broker state.
            if name != "risk_manager"
        }
        order_fields = {order_id: dict(vars(order)) for order_id, order in self.orders.items()}
        return BrokerCheckpoint(attributes, order_fields)

    def rollback(self, checkpoint: BrokerCheckpoint) -> None:
        """Return to the state saved by `checkpoint`, dropping orders created since."""
        for name, value in checkpoint.attributes.items():
            setattr(self, name, copy.copy(value))
        for order_id, fields in checkpoint.order_fields.items():
            vars(self.orders[order_id]).update(fields)

    def take_related_order_changes(self) -> list[Order]:
        """Return, and forget, the orders that fills created or changed as a side effect.

        These are protective stops created or enlarged by buy fills, and sell
        orders reduced or cancelled because a sell fill shrank the position.
        """
        changes = list(self._related_order_changes.values())
        self._related_order_changes.clear()
        return changes

    def _protect_buy_fill(self, order: Order, fill_quantity: float, timestamp: datetime) -> None:
        """Keep the buy's exits sized to its filled quantity.

        A reduce-only STOP sell at the stop-loss and, when the buy has a take-profit,
        a reduce-only LIMIT sell there. With both, they share an OCO group, so the
        one that fills cancels the other.
        """
        exits = {
            existing.order_type: existing
            for existing in self.orders.values()
            if existing.parent_order_id == order.id and existing.is_active
        }
        oco_group = (
            f"exits-{order.id}"
            if order.stop_loss_price is not None and order.take_profit_price is not None
            else None
        )
        wanted = []
        if order.stop_loss_price is not None:
            wanted.append(("STOP", {"stop_price": order.stop_loss_price}))
        if order.take_profit_price is not None:
            wanted.append(("LIMIT", {"limit_price": order.take_profit_price}))
        for order_type, price in wanted:
            exit_order = exits.get(order_type)
            if exit_order is None:
                exit_order = Order(
                    symbol=order.symbol,
                    side="SELL",
                    quantity=fill_quantity,
                    created_at=timestamp,
                    order_type=order_type,  # type: ignore[arg-type]
                    reduce_only=True,
                    parent_order_id=order.id,
                    oco_group=oco_group,
                    **price,
                )
                self.orders[exit_order.id] = exit_order
                exit_order.submit()
            else:
                exit_order.quantity += fill_quantity
            self._related_order_changes[exit_order.id] = exit_order

    def _limit_sells_to_position(self, symbol: str, *, filled_order_id: str) -> None:
        """Shrink or cancel other sells for `symbol` that now exceed the held position."""
        held = max(self.positions.get(symbol, 0.0), 0.0)
        for other in self.orders.values():
            if (
                other.id == filled_order_id
                or other.symbol != symbol
                or not other.is_sell
                or not other.is_active
                or other.remaining_quantity <= held
            ):
                continue
            if held <= 0:
                other.cancel(reason="position closed by another sell")
            else:
                other.quantity = other.filled_quantity + held
            self._related_order_changes[other.id] = other

    def process_market_bar(
        self,
        *,
        symbol: str,
        open_price: float,
        high: float,
        low: float,
        close: float,
        timestamp: datetime | None = None,
    ) -> MarketBarMatch:
        """Match active paper orders against one OHLC bar.

        Submitted MARKET orders placed before the bar's session opened fill at
        its open, as in the backtest; orders placed later wait for the next bar,
        so a decision made on a close never fills on that same bar. STOP and
        LIMIT orders are checked next, including protective stops that those
        fills just created: a stop gap fills at the worse open; a limit gap
        receives the better open. If no order triggers, the bar close still
        updates portfolio marks.
        """
        prices = (open_price, high, low, close)
        if any(not math.isfinite(value) or value <= 0 for value in prices):
            raise ValueError("OHLC prices must be finite and positive")
        if high < max(open_price, close) or low > min(open_price, close) or low > high:
            raise ValueError("OHLC prices violate high/low constraints")
        if not symbol or not symbol.strip():
            raise ValueError("symbol is required")
        event_time = timestamp or datetime.now(UTC)
        if event_time.tzinfo is None:
            raise ValueError("market bar timestamp must be timezone-aware")
        event_time = event_time.astimezone(UTC)

        normalized_symbol = symbol.strip().upper()
        previous_time = self.last_market_timestamp_by_symbol.get(normalized_symbol)
        previous_trade_time = self.last_trade_at_by_symbol.get(normalized_symbol)
        latest_activity = max(
            (value for value in (previous_time, previous_trade_time) if value is not None),
            default=None,
        )
        if latest_activity is not None and event_time <= latest_activity:
            raise ValueError("market bar timestamp must be later than the previous update")
        triggered: list[Order] = []
        cancelled: list[Order] = []
        triggered_groups: set[str] = set()
        market_orders = sorted(
            (
                order
                for order in self.orders.values()
                if order.symbol == normalized_symbol
                and order.order_type == "MARKET"
                and order.status in {OrderStatus.OPEN, OrderStatus.PARTIALLY_FILLED}
                and order.created_at < event_time
            ),
            key=lambda order: (order.created_at, order.id),
        )
        for order in market_orders:
            if not order.is_active:
                continue
            if order.oco_group is not None and order.oco_group in triggered_groups:
                order.cancel()
                cancelled.append(order)
                continue
            self._fill_at_bar(order, open_price, event_time, triggered, cancelled)
            if order.status is OrderStatus.FILLED and order.oco_group is not None:
                triggered_groups.add(order.oco_group)

        active_orders = sorted(
            self.orders.values(),
            key=lambda order: (order.order_type != "STOP", order.created_at, order.id),
        )
        for order in active_orders:
            if (
                order.symbol != normalized_symbol
                or not order.is_active
                or order.order_type == "MARKET"
            ):
                continue
            if order.oco_group is not None and order.oco_group in triggered_groups:
                order.cancel()
                cancelled.append(order)
                continue
            reference_price: float | None = None
            if order.order_type == "STOP" and order.stop_price is not None:
                if order.side == "BUY" and high >= order.stop_price:
                    reference_price = max(open_price, order.stop_price)
                elif order.side == "SELL" and low <= order.stop_price:
                    reference_price = min(open_price, order.stop_price)
            elif order.order_type == "LIMIT" and order.limit_price is not None:
                if order.side == "BUY" and low <= order.limit_price:
                    reference_price = min(open_price, order.limit_price)
                elif order.side == "SELL" and high >= order.limit_price:
                    reference_price = max(open_price, order.limit_price)
            if reference_price is not None:
                changed_before = set(self._related_order_changes)
                try:
                    self.fill_order(
                        order.id,
                        price=reference_price,
                        timestamp=event_time,
                    )
                except FillBlockedByRisk:
                    cancelled.append(order)
                    continue
                triggered.append(order)
                # Sells the fill cancelled because the position closed.
                cancelled.extend(
                    changed
                    for changed_id, changed in self._related_order_changes.items()
                    if changed_id not in changed_before and changed.is_cancelled
                )
                if order.oco_group is not None:
                    triggered_groups.add(order.oco_group)
                    for sibling in active_orders:
                        if (
                            sibling.id != order.id
                            and sibling.oco_group == order.oco_group
                            and sibling.is_active
                        ):
                            sibling.cancel()
                            cancelled.append(sibling)

        self.last_prices[normalized_symbol] = float(close)
        self.last_market_timestamp_by_symbol[normalized_symbol] = event_time
        self.peak_equity = max(self.peak_equity, self.equity)
        return MarketBarMatch(triggered, cancelled)

    def _fill_at_bar(
        self,
        order: Order,
        price: float,
        event_time: datetime,
        triggered: list[Order],
        cancelled: list[Order],
    ) -> None:
        """Fill a market order at a bar's open, or cancel it if it can no longer fill."""
        changed_before = set(self._related_order_changes)
        try:
            self.fill_order(order.id, price=price, timestamp=event_time)
        except FillBlockedByRisk:
            cancelled.append(order)
            return
        except ValueError as error:
            # Not enough cash at the open, or nothing left to sell.
            order.cancel(reason=f"could not fill at the open: {error}")
            cancelled.append(order)
            return
        triggered.append(order)
        cancelled.extend(
            changed
            for changed_id, changed in self._related_order_changes.items()
            if changed_id not in changed_before and changed.is_cancelled
        )

    def cancel_order(self, order_id: str) -> Order:
        order = self.orders.get(order_id)
        if order is None:
            raise KeyError(f"unknown order id {order_id}")
        return order.cancel()

    def risk_account(self, *, as_of: datetime | None = None) -> AccountRiskState:
        """Expose a risk snapshot without allowing state mutation."""
        return AccountRiskState(
            equity=self.equity,
            available_cash=self.cash,
            current_exposure=self.current_exposure,
            positions=dict(self.positions),
            pending_buy_cost_by_symbol=self.pending_buy_cost_by_symbol,
            daily_pnl=self.daily_pnl if as_of is None else self.daily_pnl_on(as_of),
            peak_equity=self.peak_equity,
            last_trade_at_by_symbol=dict(self.last_trade_at_by_symbol),
        )
