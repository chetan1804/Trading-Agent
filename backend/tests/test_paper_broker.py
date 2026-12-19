from datetime import UTC, datetime, timedelta

import pytest
from trading.broker.order import Order, OrderStatus
from trading.broker.paper_broker import FillBlockedByRisk, PaperBroker
from trading.risk.manager import RiskDecision, RiskManager

NOW = datetime(2024, 1, 2, tzinfo=UTC)


def test_order_tracks_fill_lifecycle() -> None:
    order = Order(symbol="AAPL", side="BUY", quantity=10, limit_price=100.0)

    assert order.status is OrderStatus.NEW
    assert order.remaining_quantity == pytest.approx(10)

    order.apply_fill(4, 99.0)
    assert order.status is OrderStatus.PARTIALLY_FILLED
    assert order.filled_quantity == pytest.approx(4)
    assert order.remaining_quantity == pytest.approx(6)

    order.apply_fill(6, 101.0)
    assert order.status is OrderStatus.FILLED
    assert order.filled_quantity == pytest.approx(10)
    assert order.avg_fill_price == pytest.approx(100.2)
    assert order.remaining_quantity == pytest.approx(0)


def test_paper_broker_rejects_risk_denied_orders() -> None:
    broker = PaperBroker(initial_cash=100_000.0, risk_manager=RiskManager(enabled=True))

    order = Order(symbol="MSFT", side="BUY", quantity=5, limit_price=200.0)
    broker.submit_order(order, risk_decision=RiskDecision(False, "maximum drawdown reached"))

    stored = broker.get_order(order.id)
    assert stored is not None
    assert stored.status is OrderStatus.REJECTED
    assert stored.rejection_reason == "maximum drawdown reached"


def test_paper_broker_executes_fills_and_updates_positions() -> None:
    broker = PaperBroker(initial_cash=50_000.0, slippage_bps=0.0)
    order = broker.create_order(symbol="NVDA", side="BUY", quantity=10, limit_price=100.0)

    broker.submit_order(order, market_price=101.0)
    assert order.status is OrderStatus.OPEN

    broker.fill_order(order.id, price=101.5, quantity=10)
    assert order.status is OrderStatus.FILLED
    assert broker.positions["NVDA"] == pytest.approx(10)
    assert broker.cash < 50_000.0
    assert broker.last_prices["NVDA"] == pytest.approx(101.5)


def test_cancelled_order_cannot_be_filled() -> None:
    broker = PaperBroker(initial_cash=10_000.0)
    order = broker.create_order(symbol="META", side="SELL", quantity=2, limit_price=250.0)

    broker.cancel_order(order.id)
    with pytest.raises(ValueError, match="cancelled"):
        broker.fill_order(order.id, price=250.0, quantity=2)


def test_reduce_only_sell_rejects_missing_or_excess_position() -> None:
    broker = PaperBroker(initial_cash=10_000.0)
    broker.positions["DEMO"] = 5.0

    missing_position = broker.create_order(
        symbol="OTHER",
        side="SELL",
        quantity=1,
        limit_price=100,
        reduce_only=True,
    )
    broker.submit_order(missing_position, market_price=100)

    excess_position = broker.create_order(
        symbol="DEMO",
        side="SELL",
        quantity=6,
        limit_price=100,
        reduce_only=True,
    )
    broker.submit_order(excess_position, market_price=100)

    assert missing_position.status is OrderStatus.REJECTED
    assert missing_position.rejection_reason == "reduce_only sell has no position to reduce"
    assert excess_position.status is OrderStatus.REJECTED
    assert excess_position.rejection_reason == "reduce_only sell exceeds the existing position"


def test_market_bar_triggers_gap_through_stop_and_marks_close() -> None:
    broker = PaperBroker(initial_cash=10_000, fee_rate=0, slippage_bps=0)
    entry = broker.create_order(symbol="DEMO", side="BUY", quantity=10)
    broker.submit_order(entry, market_price=100)
    broker.fill_order(entry.id, price=100, timestamp=NOW - timedelta(minutes=1))
    stop = broker.create_order(
        symbol="DEMO", side="SELL", quantity=10, order_type="STOP", stop_price=95
    )
    broker.submit_order(stop, market_price=100)

    match = broker.process_market_bar(
        symbol="demo", open_price=90, high=93, low=89, close=92, timestamp=NOW
    )

    assert match.triggered_orders == [stop]
    assert match.cancelled_orders == []
    assert stop.status is OrderStatus.FILLED
    assert stop.avg_fill_price == pytest.approx(90)
    assert broker.positions == {}
    assert broker.last_prices["DEMO"] == pytest.approx(92)
    assert broker.daily_pnl_on(NOW) == pytest.approx(-100)


def _broker_with_realized_loss(closed_at: datetime) -> PaperBroker:
    """Realize a loss of 2,200, beyond the default 2% daily limit on 100,000."""
    broker = PaperBroker(
        initial_cash=100_000,
        risk_manager=RiskManager(enabled=True),
        fee_rate=0,
        slippage_bps=0,
    )
    opened_at = closed_at - timedelta(minutes=1)
    entry = broker.create_order(symbol="LOSS", side="BUY", quantity=100, stop_loss_price=95)
    broker.submit_order(entry, market_price=100, timestamp=opened_at)
    broker.fill_order(entry.id, price=100, timestamp=opened_at)
    exit_order = broker.create_order(symbol="LOSS", side="SELL", quantity=100, reduce_only=True)
    broker.submit_order(exit_order, market_price=78, timestamp=closed_at)
    broker.fill_order(exit_order.id, price=78, timestamp=closed_at)
    return broker


def _submit_buy(broker: PaperBroker, symbol: str, timestamp: datetime) -> Order:
    order = broker.create_order(symbol=symbol, side="BUY", quantity=1, stop_loss_price=95)
    return broker.submit_order(order, market_price=100, timestamp=timestamp)


def test_daily_loss_limit_resets_at_midnight_ist() -> None:
    # 18:30 UTC is midnight IST, so the limit must not wait for the UTC date to change.
    midnight_ist = datetime(2024, 1, 2, 18, 30, tzinfo=UTC)
    broker = _broker_with_realized_loss(midnight_ist - timedelta(hours=2))

    blocked = _submit_buy(broker, "BEFORE", midnight_ist - timedelta(seconds=1))
    assert blocked.status is OrderStatus.REJECTED
    assert blocked.rejection_reason == "maximum daily loss reached"

    allowed = _submit_buy(broker, "AFTER", midnight_ist)
    assert allowed.status is OrderStatus.OPEN
    assert broker.daily_pnl_on(midnight_ist) == 0
    assert broker.realized_pnl == pytest.approx(-2_200)


def test_daily_loss_limit_does_not_reset_at_midnight_utc() -> None:
    closed_at = datetime(2024, 1, 2, 23, 0, tzinfo=UTC)
    broker = _broker_with_realized_loss(closed_at)

    order = _submit_buy(broker, "NEXT", datetime(2024, 1, 3, 4, 0, tzinfo=UTC))

    assert order.rejection_reason == "maximum daily loss reached"


def test_daily_loss_limit_survives_restart_and_still_resets() -> None:
    closed_at = datetime(2024, 1, 2, 6, 0, tzinfo=UTC)
    original = _broker_with_realized_loss(closed_at)
    restored = PaperBroker(risk_manager=RiskManager(enabled=True))
    restored.restore_executions(original.list_executions())
    restored.restore_state(original.snapshot_state())

    same_day = _submit_buy(restored, "SAME", closed_at + timedelta(hours=1))
    next_day = _submit_buy(restored, "NEXT", closed_at + timedelta(days=1))

    assert same_day.rejection_reason == "maximum daily loss reached"
    assert next_day.status is OrderStatus.OPEN


def test_limit_fill_respects_limit_price_after_slippage() -> None:
    broker = PaperBroker(initial_cash=10_000, fee_rate=0, slippage_bps=100)
    order = broker.create_order(
        symbol="DEMO", side="BUY", quantity=10, order_type="LIMIT", limit_price=95
    )
    broker.submit_order(order, market_price=95)

    match = broker.process_market_bar(symbol="DEMO", open_price=90, high=96, low=89, close=93)

    assert match.triggered_orders == [order]
    assert order.status is OrderStatus.FILLED
    assert order.avg_fill_price == pytest.approx(90.9)


def test_oco_stop_fill_cancels_take_profit_even_when_both_levels_hit() -> None:
    broker = PaperBroker(initial_cash=10_000, fee_rate=0, slippage_bps=0)
    entry = broker.create_order(symbol="DEMO", side="BUY", quantity=10)
    broker.submit_order(entry, market_price=100)
    broker.fill_order(entry.id, price=100)
    target = broker.create_order(
        symbol="DEMO",
        side="SELL",
        quantity=10,
        order_type="LIMIT",
        limit_price=110,
        oco_group="position-1",
    )
    stop = broker.create_order(
        symbol="DEMO",
        side="SELL",
        quantity=10,
        order_type="STOP",
        stop_price=95,
        oco_group="position-1",
    )
    broker.submit_order(target, market_price=100)
    broker.submit_order(stop, market_price=100)

    match = broker.process_market_bar(symbol="DEMO", open_price=100, high=115, low=90, close=105)

    assert match.triggered_orders == [stop]
    assert match.cancelled_orders == [target]
    assert stop.status is OrderStatus.FILLED
    assert target.status is OrderStatus.CANCELLED
    assert broker.positions == {}


def test_stop_and_limit_order_types_require_trigger_prices() -> None:
    with pytest.raises(ValueError, match="limit orders require"):
        Order(symbol="DEMO", side="BUY", quantity=1, order_type="LIMIT")
    with pytest.raises(ValueError, match="stop orders require"):
        Order(symbol="DEMO", side="SELL", quantity=1, order_type="STOP")


def test_oco_orders_must_match_symbol_side_and_quantity() -> None:
    broker = PaperBroker(initial_cash=10_000)
    stop = broker.create_order(
        symbol="DEMO",
        side="SELL",
        quantity=10,
        order_type="STOP",
        stop_price=95,
        oco_group="position-1",
    )
    broker.submit_order(stop, market_price=100)
    mismatched = broker.create_order(
        symbol="OTHER",
        side="SELL",
        quantity=10,
        order_type="LIMIT",
        limit_price=110,
        oco_group="position-1",
    )

    broker.submit_order(mismatched, market_price=110)

    assert mismatched.status is OrderStatus.REJECTED
    assert mismatched.rejection_reason == "OCO orders must match symbol, side, and quantity"


def test_market_updates_reject_duplicate_or_out_of_order_bars_and_restore_cursor() -> None:
    broker = PaperBroker(initial_cash=10_000)
    first = {
        "symbol": "DEMO",
        "open_price": 100,
        "high": 102,
        "low": 99,
        "close": 101,
        "timestamp": NOW,
    }
    broker.process_market_bar(**first)

    with pytest.raises(ValueError, match="later than the previous update"):
        broker.process_market_bar(**first)
    with pytest.raises(ValueError, match="later than the previous update"):
        broker.process_market_bar(**{**first, "timestamp": NOW - timedelta(minutes=1)})

    restored = PaperBroker(initial_cash=1)
    restored.restore_state(broker.snapshot_state())
    assert restored.last_market_timestamp_by_symbol == {"DEMO": NOW}


def test_partial_fills_create_auditable_executions_and_retry_idempotently() -> None:
    broker = PaperBroker(initial_cash=10_000, fee_rate=0, slippage_bps=0)
    order = broker.create_order(symbol="DEMO", side="BUY", quantity=10)
    broker.submit_order(order, market_price=100)

    broker.fill_order(
        order.id,
        price=100,
        quantity=4,
        timestamp=NOW,
        idempotency_key="fill-request-1",
    )
    retry = broker.fill_order(
        order.id,
        price=100,
        quantity=4,
        timestamp=NOW,
        idempotency_key="fill-request-1",
    )

    assert retry is order
    assert order.filled_quantity == pytest.approx(4)
    assert len(broker.executions) == 1
    execution = broker.executions[0]
    assert execution.order_id == order.id
    assert execution.quantity == pytest.approx(4)
    assert execution.price == pytest.approx(100)
    assert execution.executed_at == NOW

    with pytest.raises(ValueError, match="reused with different details"):
        broker.fill_order(
            order.id,
            price=101,
            quantity=4,
            timestamp=NOW,
            idempotency_key="fill-request-1",
        )


def _risk_broker() -> PaperBroker:
    return PaperBroker(
        initial_cash=100_000,
        risk_manager=RiskManager(enabled=True),
        fee_rate=0,
        slippage_bps=0,
    )


def _submit_pending_buy(broker: PaperBroker, symbol: str, quantity: float = 100) -> Order:
    order = broker.create_order(symbol=symbol, side="BUY", quantity=quantity, stop_loss_price=95)
    return broker.submit_order(order, market_price=100, timestamp=NOW)


def test_unfilled_buys_cannot_overcommit_the_portfolio() -> None:
    broker = _risk_broker()

    orders = [_submit_pending_buy(broker, f"S{index}") for index in range(15)]

    open_orders = [order for order in orders if order.status is OrderStatus.OPEN]
    assert len(open_orders) == 8  # 8 x 10,000 reaches the 80% exposure limit.
    assert orders[8].rejection_reason == "maximum portfolio exposure reached"
    for order in open_orders:
        broker.fill_order(order.id, price=100, timestamp=NOW)
    assert broker.current_exposure == pytest.approx(80_000)
    assert broker.pending_buy_cost_by_symbol == {}


def test_cancelled_and_filled_quantities_release_reserved_capital() -> None:
    broker = _risk_broker()
    order = _submit_pending_buy(broker, "DEMO")
    assert broker.pending_buy_cost_by_symbol == {"DEMO": pytest.approx(10_000)}

    broker.fill_order(order.id, price=100, quantity=40, timestamp=NOW)
    assert broker.pending_buy_cost_by_symbol == {"DEMO": pytest.approx(6_000)}

    broker.cancel_order(order.id)
    assert broker.pending_buy_cost_by_symbol == {}


def test_pending_reservations_survive_restart_and_include_costs() -> None:
    original = PaperBroker(risk_manager=RiskManager(enabled=True), fee_rate=0.001, slippage_bps=100)
    _submit_pending_buy(original, "DEMO", quantity=10)

    restored = PaperBroker(fee_rate=0.001, slippage_bps=100)
    restored.restore_orders(original.list_orders())

    assert restored.pending_buy_cost_by_symbol == {"DEMO": pytest.approx(1_000 * 1.01 * 1.001)}


def test_oco_buy_siblings_reserve_capital_once() -> None:
    broker = _risk_broker()
    for limit_price in (100, 98):
        order = broker.create_order(
            symbol="DEMO",
            side="BUY",
            quantity=50,
            order_type="LIMIT",
            limit_price=limit_price,
            stop_loss_price=95,
            oco_group="entry",
        )
        broker.submit_order(order, market_price=limit_price, timestamp=NOW)
        assert order.status is OrderStatus.OPEN

    assert broker.pending_buy_cost_by_symbol == {"DEMO": pytest.approx(5_000)}


def test_buy_fill_is_blocked_when_kill_switch_is_turned_off_after_approval() -> None:
    broker = _risk_broker()
    order = _submit_pending_buy(broker, "DEMO")
    assert order.status is OrderStatus.OPEN

    broker.risk_manager.set_enabled(False)
    with pytest.raises(FillBlockedByRisk, match="trading kill switch is disabled"):
        broker.fill_order(order.id, price=100, timestamp=NOW)

    assert order.status is OrderStatus.CANCELLED
    assert order.rejection_reason == "trading kill switch is disabled"
    assert broker.cash == pytest.approx(100_000)
    assert broker.positions == {}
    assert broker.executions == []
    assert broker.pending_buy_cost_by_symbol == {}


def test_buy_fill_is_rechecked_at_the_actual_fill_price() -> None:
    broker = _risk_broker()
    order = _submit_pending_buy(broker, "DEMO")  # 100 shares fill the 10% position limit.

    broker.fill_order(order.id, price=100, quantity=50, timestamp=NOW)
    # 5,000 already held plus 50 more at 110 would be a 10,500 position.
    with pytest.raises(FillBlockedByRisk, match="maximum position size"):
        broker.fill_order(order.id, price=110, timestamp=NOW)

    assert order.status is OrderStatus.CANCELLED
    assert order.filled_quantity == pytest.approx(50)
    assert broker.positions == {"DEMO": pytest.approx(50)}


def test_full_size_buy_fills_at_the_reference_price_despite_costs() -> None:
    broker = PaperBroker(
        initial_cash=100_000,
        risk_manager=RiskManager(enabled=True),
        fee_rate=0.001,
        slippage_bps=50,
    )
    # 100 shares at 100 is exactly 10% of equity, but costs make it 10,060.
    too_big = broker.create_order(symbol="DEMO", side="BUY", quantity=100, stop_loss_price=95)
    broker.submit_order(too_big, market_price=100, timestamp=NOW)
    assert too_big.rejection_reason == (
        "order quantity exceeds the quantity approved by risk management"
    )

    order = broker.create_order(symbol="DEMO", side="BUY", quantity=99.4, stop_loss_price=95)
    broker.submit_order(order, market_price=100, timestamp=NOW)
    assert order.status is OrderStatus.OPEN
    broker.fill_order(order.id, price=100, timestamp=NOW)

    assert order.status is OrderStatus.FILLED
    assert broker.current_exposure == pytest.approx(9_994, rel=1e-3)


def test_risk_blocked_fill_does_not_block_selling() -> None:
    broker = _risk_broker()
    entry = _submit_pending_buy(broker, "DEMO")
    broker.fill_order(entry.id, price=100, timestamp=NOW)
    broker.risk_manager.set_enabled(False)

    exit_order = broker.create_order(symbol="DEMO", side="SELL", quantity=100, reduce_only=True)
    broker.submit_order(exit_order, market_price=100, timestamp=NOW)
    broker.fill_order(exit_order.id, price=100, timestamp=NOW)

    assert exit_order.status is OrderStatus.FILLED
    assert broker.positions == {}


def test_market_bar_cancels_a_buy_that_fails_the_fill_check() -> None:
    broker = _risk_broker()
    order = broker.create_order(
        symbol="DEMO",
        side="BUY",
        quantity=100,
        order_type="LIMIT",
        limit_price=100,
        stop_loss_price=95,
    )
    broker.submit_order(order, market_price=100, timestamp=NOW)
    broker.risk_manager.set_enabled(False)

    match = broker.process_market_bar(
        symbol="DEMO",
        open_price=101,
        high=102,
        low=99,
        close=100,
        timestamp=NOW + timedelta(minutes=1),
    )

    assert match.triggered_orders == []
    assert match.cancelled_orders == [order]
    assert order.rejection_reason == "trading kill switch is disabled"
    assert broker.positions == {}


def test_buy_stop_order_is_sized_from_its_trigger_and_fills_when_triggered() -> None:
    broker = _risk_broker()
    order = broker.create_order(
        symbol="DEMO",
        side="BUY",
        quantity=90,
        order_type="STOP",
        stop_price=110,
        stop_loss_price=104.5,
    )
    broker.submit_order(order, market_price=100, timestamp=NOW)
    # 90 shares x 110 fits the 10,000 position limit; at 100 it would allow 100 shares.
    assert order.status is OrderStatus.OPEN
    assert order.reference_price == pytest.approx(110)

    untouched = broker.process_market_bar(
        symbol="DEMO", open_price=100, high=105, low=99, close=104, timestamp=NOW
    )
    assert untouched.triggered_orders == []
    triggered = broker.process_market_bar(
        symbol="DEMO",
        open_price=104,
        high=112,
        low=103,
        close=111,
        timestamp=NOW + timedelta(minutes=1),
    )

    assert triggered.triggered_orders == [order]
    assert order.avg_fill_price == pytest.approx(110)
    assert broker.positions == {"DEMO": pytest.approx(90)}


def test_buy_stop_order_too_large_for_its_trigger_price_is_rejected() -> None:
    broker = _risk_broker()
    order = broker.create_order(
        symbol="DEMO",
        side="BUY",
        quantity=100,
        order_type="STOP",
        stop_price=110,
        stop_loss_price=104.5,
    )
    broker.submit_order(order, market_price=100, timestamp=NOW)

    assert order.rejection_reason == (
        "order quantity exceeds the quantity approved by risk management"
    )


def test_stop_price_is_only_a_trigger_and_stop_loss_only_applies_to_buys() -> None:
    with pytest.raises(ValueError, match="use stop_loss_price"):
        Order(symbol="DEMO", side="BUY", quantity=1, stop_price=95)
    with pytest.raises(ValueError, match="buy orders only"):
        Order(symbol="DEMO", side="SELL", quantity=1, stop_loss_price=95)
    with pytest.raises(ValueError, match="below the entry price"):
        Order(
            symbol="DEMO",
            side="BUY",
            quantity=1,
            order_type="STOP",
            stop_price=110,
            stop_loss_price=110,
        )
    with pytest.raises(ValueError, match="below the entry price"):
        Order(
            symbol="DEMO",
            side="BUY",
            quantity=1,
            order_type="LIMIT",
            limit_price=100,
            stop_loss_price=101,
        )


def test_buy_fill_after_a_gap_up_is_blocked_when_stop_loss_risk_is_too_high() -> None:
    broker = _risk_broker()
    # A 20-point stop sizes the trade by risk: 1,000 / 20 = 50 shares.
    order = broker.create_order(symbol="DEMO", side="BUY", quantity=50, stop_loss_price=80)
    broker.submit_order(order, market_price=100, timestamp=NOW)
    assert order.status is OrderStatus.OPEN

    with pytest.raises(FillBlockedByRisk, match="maximum risk per trade"):
        broker.fill_order(order.id, price=101, timestamp=NOW)

    assert order.status is OrderStatus.CANCELLED
    assert broker.positions == {}


def _protective_stop(broker: PaperBroker, entry: Order) -> Order:
    (stop,) = [order for order in broker.orders.values() if order.parent_order_id == entry.id]
    return stop


def test_buy_fill_creates_a_protective_stop_that_grows_with_partial_fills() -> None:
    broker = _risk_broker()
    entry = _submit_pending_buy(broker, "DEMO")

    broker.fill_order(entry.id, price=100, quantity=40, timestamp=NOW)
    stop = _protective_stop(broker, entry)
    assert (stop.side, stop.order_type, stop.stop_price) == ("SELL", "STOP", 95)
    assert stop.reduce_only
    assert stop.status is OrderStatus.OPEN
    assert stop.quantity == pytest.approx(40)
    assert broker.take_related_order_changes() == [stop]

    broker.fill_order(entry.id, price=100, timestamp=NOW)
    assert _protective_stop(broker, entry) is stop
    assert stop.quantity == pytest.approx(100)
    assert broker.take_related_order_changes() == [stop]
    assert broker.take_related_order_changes() == []


def test_buy_without_a_stop_loss_gets_no_protective_stop() -> None:
    broker = PaperBroker(initial_cash=10_000)
    entry = broker.create_order(symbol="DEMO", side="BUY", quantity=10)
    broker.submit_order(entry, market_price=100)

    broker.fill_order(entry.id, price=100)

    assert broker.take_related_order_changes() == []
    assert [order.id for order in broker.orders.values()] == [entry.id]


def test_protective_stop_closes_the_position_when_the_price_falls() -> None:
    broker = _risk_broker()
    entry = _submit_pending_buy(broker, "DEMO")
    broker.fill_order(entry.id, price=100, timestamp=NOW)
    stop = _protective_stop(broker, entry)

    match = broker.process_market_bar(
        symbol="DEMO",
        open_price=97,
        high=98,
        low=94,
        close=96,
        timestamp=NOW + timedelta(minutes=1),
    )

    assert match.triggered_orders == [stop]
    assert stop.avg_fill_price == pytest.approx(95)
    assert broker.positions == {}


def test_manual_exit_is_allowed_and_keeps_the_protective_stop_in_step() -> None:
    broker = _risk_broker()
    entry = _submit_pending_buy(broker, "DEMO")
    broker.fill_order(entry.id, price=100, timestamp=NOW)
    stop = _protective_stop(broker, entry)
    broker.take_related_order_changes()

    partial_exit = broker.create_order(symbol="DEMO", side="SELL", quantity=30)
    broker.submit_order(partial_exit, market_price=100, timestamp=NOW)
    assert partial_exit.status is OrderStatus.OPEN
    broker.fill_order(partial_exit.id, price=100, timestamp=NOW)
    assert stop.quantity == pytest.approx(70)
    assert broker.take_related_order_changes() == [stop]

    final_exit = broker.create_order(symbol="DEMO", side="SELL", quantity=70)
    broker.submit_order(final_exit, market_price=100, timestamp=NOW)
    broker.fill_order(final_exit.id, price=100, timestamp=NOW)
    assert stop.status is OrderStatus.CANCELLED
    assert stop.rejection_reason == "position closed by another sell"
    assert broker.take_related_order_changes() == [stop]


def test_protective_stop_from_a_market_bar_fill_waits_for_the_next_bar() -> None:
    broker = _risk_broker()
    entry = broker.create_order(
        symbol="DEMO",
        side="BUY",
        quantity=100,
        order_type="LIMIT",
        limit_price=100,
        stop_loss_price=95,
    )
    broker.submit_order(entry, market_price=100, timestamp=NOW)

    # The bar reaches both prices, but the order of the two within it is unknown.
    match = broker.process_market_bar(
        symbol="DEMO",
        open_price=101,
        high=101,
        low=94,
        close=96,
        timestamp=NOW + timedelta(minutes=1),
    )

    assert match.triggered_orders == [entry]
    stop = _protective_stop(broker, entry)
    assert stop.status is OrderStatus.OPEN
    assert broker.positions == {"DEMO": pytest.approx(100)}


def test_rollback_restores_the_broker_to_its_checkpoint() -> None:
    broker = _risk_broker()
    entry = _submit_pending_buy(broker, "DEMO")
    checkpoint = broker.checkpoint()

    broker.fill_order(entry.id, price=100, quantity=40, timestamp=NOW)
    later = _submit_pending_buy(broker, "OTHER")
    broker.rollback(checkpoint)

    # The same order object is restored in place, and orders created since are gone.
    assert broker.orders == {entry.id: entry}
    assert entry.status is OrderStatus.OPEN
    assert entry.filled_quantity == 0
    assert later.id not in broker.orders
    assert broker.cash == pytest.approx(100_000)
    assert broker.positions == {}
    assert broker.position_cost_basis == {}
    assert broker.executions == []
    assert broker.last_trade_at_by_symbol == {}
    assert broker.take_related_order_changes() == []
    assert broker.pending_buy_cost_by_symbol == {"DEMO": pytest.approx(10_000)}
    assert broker.risk_manager is not None

    # The checkpoint stays usable after a rollback.
    broker.fill_order(entry.id, price=100, timestamp=NOW)
    broker.rollback(checkpoint)
    assert entry.status is OrderStatus.OPEN
    assert broker.positions == {}
