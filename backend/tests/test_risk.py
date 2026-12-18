from datetime import UTC, datetime, timedelta

import pytest
from app.config import Settings
from trading.risk.limits import RiskLimits
from trading.risk.manager import AccountRiskState, RiskManager, TradeProposal
from trading.risk.position_sizing import size_position

NOW = datetime(2024, 1, 2, tzinfo=UTC)


def _proposal(
    side: str = "BUY",
    *,
    stop_loss_price: float | None = 95,
    reduce_quantity: float | None = None,
) -> TradeProposal:
    return TradeProposal(
        symbol="DEMO",
        side=side,  # type: ignore[arg-type]
        entry_price=100,
        timestamp=NOW,
        stop_loss_price=stop_loss_price,
        reduce_quantity=reduce_quantity,
    )


def _account(**overrides: object) -> AccountRiskState:
    values: dict[str, object] = {
        "equity": 100_000.0,
        "available_cash": 100_000.0,
    }
    values.update(overrides)
    return AccountRiskState(**values)  # type: ignore[arg-type]


def test_position_size_uses_stop_risk_and_exposure_caps() -> None:
    size = size_position(
        equity=100_000,
        available_cash=100_000,
        entry_price=100,
        stop_loss_price=95,
        risk_fraction=0.01,
        max_position_notional=30_000,
    )

    assert size.quantity == pytest.approx(200)
    assert size.capital_required == pytest.approx(20_000)
    assert size.estimated_risk == pytest.approx(1_000)


def test_sizing_caps_position_by_cash_and_notional() -> None:
    size = size_position(
        equity=100_000,
        available_cash=2_000,
        entry_price=100,
        stop_loss_price=99,
        risk_fraction=0.01,
        max_position_notional=1_000,
    )

    assert size.quantity == pytest.approx(10)
    assert size.capital_required == pytest.approx(1_000)
    assert size.estimated_risk == pytest.approx(10)


def test_manager_fails_closed_and_requires_a_stop() -> None:
    disabled = RiskManager()
    enabled = RiskManager(enabled=True)

    assert disabled.evaluate(_proposal(), _account()).reason == "trading kill switch is disabled"
    decision = enabled.evaluate(_proposal(stop_loss_price=None), _account())
    assert not decision.approved
    assert "stop-loss" in decision.reason


@pytest.mark.parametrize(
    ("account_changes", "limits", "expected_reason"),
    [
        ({"daily_pnl": -2_000}, RiskLimits(), "maximum daily loss"),
        ({"equity": 80_000, "peak_equity": 100_000}, RiskLimits(), "maximum drawdown"),
        ({"positions": {"OTHER": 1}}, RiskLimits(max_open_positions=1), "maximum open positions"),
        ({"current_exposure": 80_000}, RiskLimits(), "maximum portfolio exposure"),
        (
            {"last_trade_at_by_symbol": {"DEMO": NOW - timedelta(minutes=30)}},
            RiskLimits(),
            "cooldown",
        ),
    ],
)
def test_manager_blocks_limit_violations(
    account_changes: dict[str, object],
    limits: RiskLimits,
    expected_reason: str,
) -> None:
    decision = RiskManager(limits, enabled=True).evaluate(_proposal(), _account(**account_changes))

    assert not decision.approved
    assert expected_reason in decision.reason


def test_manager_approves_sized_position_within_limits() -> None:
    decision = RiskManager(enabled=True).evaluate(_proposal(), _account())

    assert decision.approved
    assert decision.quantity == pytest.approx(100)
    assert decision.capital_required == pytest.approx(10_000)
    assert decision.estimated_risk == pytest.approx(500)


def test_cooldown_is_per_symbol() -> None:
    account = _account(
        last_trade_at_by_symbol={"OTHER": NOW - timedelta(minutes=1)},
    )

    decision = RiskManager(enabled=True).evaluate(_proposal(), account)

    assert decision.approved


def test_sell_reduction_is_allowed_while_kill_switch_is_off() -> None:
    decision = RiskManager(enabled=False).evaluate(
        _proposal(side="SELL", stop_loss_price=None),
        _account(positions={"DEMO": 10}),
    )

    assert decision.approved
    assert decision.quantity == 10


def test_sell_cannot_increase_a_position() -> None:
    decision = RiskManager(enabled=False).evaluate(
        _proposal(side="SELL", stop_loss_price=None, reduce_quantity=11),
        _account(positions={"DEMO": 10}),
    )

    assert not decision.approved
    assert "no greater than the open position" in decision.reason


def test_settings_default_to_trading_disabled() -> None:
    assert Settings().enable_trading is False


def test_risk_limits_validate_fraction_ranges() -> None:
    with pytest.raises(ValueError, match="risk fractions"):
        RiskLimits(risk_per_trade=0)


def test_non_finite_account_values_are_rejected() -> None:
    decision = RiskManager(enabled=True).evaluate(_proposal(), _account(equity=float("nan")))

    assert not decision.approved
    assert "must be finite" in decision.reason


def test_pending_buys_count_towards_cash_exposure_and_position_limits() -> None:
    manager = RiskManager(RiskLimits(max_open_positions=2), enabled=True)

    near_exposure = manager.evaluate(
        _proposal(),
        _account(current_exposure=50_000, pending_buy_cost_by_symbol={"OTHER": 29_000}),
    )
    assert near_exposure.approved
    assert near_exposure.capital_required == pytest.approx(1_000)

    at_exposure = manager.evaluate(
        _proposal(), _account(pending_buy_cost_by_symbol={"OTHER": 80_000})
    )
    assert at_exposure.reason == "maximum portfolio exposure reached"

    no_cash = manager.evaluate(
        _proposal(),
        _account(available_cash=5_000, pending_buy_cost_by_symbol={"OTHER": 5_000}),
    )
    assert no_cash.reason == "available cash is reserved by pending buy orders"

    # A partially filled order is one position, not two.
    partly_filled = _account(positions={"OTHER": 1}, pending_buy_cost_by_symbol={"OTHER": 100})
    assert manager.evaluate(_proposal(), partly_filled).approved
    full = _account(positions={"OTHER": 1}, pending_buy_cost_by_symbol={"THIRD": 100})
    assert manager.evaluate(_proposal(), full).reason == "maximum open positions reached"
    assert manager.status_snapshot(full)["pending_buy_positions"] == 1
    assert manager.status_snapshot(full)["status"] == "blocked"


def test_pending_buys_do_not_block_reducing_a_position() -> None:
    account = _account(positions={"DEMO": 5}, pending_buy_cost_by_symbol={"OTHER": 500_000})

    assert RiskManager().evaluate(_proposal("SELL"), account).approved


def test_buy_fill_is_rechecked_against_current_limits() -> None:
    manager = RiskManager(enabled=True)

    def check(fill_cost: float = 10_000, held_value: float = 0, **overrides: object) -> str | None:
        return manager.evaluate_buy_fill(
            symbol="DEMO",
            fill_quantity=100,
            fill_cost=fill_cost,
            held_value=held_value,
            account=_account(**overrides),
        )

    assert check() is None
    # The fill's own reservation does not count against it; other symbols' do.
    assert check(pending_buy_cost_by_symbol={"DEMO": 10_000, "OTHER": 70_000}) is None
    assert check(fill_cost=10_001) == "fill would exceed the maximum position size"
    assert check(fill_cost=4_000, held_value=6_001) == (
        "fill would exceed the maximum position size"
    )
    assert check(current_exposure=60_000, pending_buy_cost_by_symbol={"OTHER": 10_001}) == (
        "fill would exceed the maximum portfolio exposure"
    )
    assert check(available_cash=15_000, pending_buy_cost_by_symbol={"OTHER": 5_001}) == (
        "fill cost exceeds cash not reserved by other pending buys"
    )
    assert check(daily_pnl=-2_000) == "maximum daily loss reached"
    assert check(peak_equity=120_000) == "maximum drawdown reached"

    manager.set_enabled(False)
    assert check() == "trading kill switch is disabled"


def test_buy_fill_is_rechecked_against_the_stop_loss_risk() -> None:
    manager = RiskManager(enabled=True)

    def check(stop_loss_price: float, **held: float) -> str | None:
        return manager.evaluate_buy_fill(
            symbol="DEMO",
            fill_quantity=50,
            fill_cost=5_000,  # 100 per share
            stop_loss_price=stop_loss_price,
            account=_account(),
            **held,
        )

    # The risk budget is 1% of 100,000 equity: 1,000.
    assert check(80) is None
    assert check(79.99) == "fill would exceed the maximum risk per trade"
    # Earlier partial fills of 50 shares count towards the same position's risk.
    partly_filled = {"held_quantity": 50, "held_value": 5_000, "held_cost": 5_000}
    assert check(90, **partly_filled) is None
    assert check(89.99, **partly_filled) == "fill would exceed the maximum risk per trade"
    assert check(100) == "fill price is at or below the stop-loss price"
