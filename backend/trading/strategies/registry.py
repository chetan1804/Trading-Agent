"""The strategies the platform offers, in one place.

Each :class:`StrategySpec` says what a strategy is called, where it can be used,
which parameters it takes (with defaults and limits), and which feature columns
it reads. API routes and the dashboard list strategies from here instead of
keeping their own lists.

Rule strategies are built here from their parameters. Model strategies are
listed too, but callers build them: they need a registered model artifact or a
model fitted on each walk-forward training window.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from trading.strategies.base import Strategy
from trading.strategies.buy_hold import BuyAndHoldStrategy
from trading.strategies.momentum import MomentumStrategy
from trading.strategies.moving_average import MovingAverageCrossoverStrategy
from trading.strategies.rsi_reversion import RsiMeanReversionStrategy

# Where a strategy can be used:
# - single: a single-window backtest
# - walk_forward: as the evaluated strategy in a walk-forward backtest
# - signals: signal generation and strategy runs that stage paper orders
StrategyMode = Literal["single", "walk_forward", "signals"]
StrategyKind = Literal["rule", "model"]
ParameterValue = int | float


class UnknownStrategyError(ValueError):
    pass


@dataclass(frozen=True)
class StrategyParameter:
    name: str
    label: str
    kind: Literal["int", "float"]
    default: ParameterValue
    minimum: ParameterValue
    maximum: ParameterValue
    description: str

    def parse(self, value: object) -> ParameterValue:
        """Check one value against this parameter's type and limits."""
        if isinstance(value, bool):
            raise ValueError(f"{self.name} must be a number")
        try:
            number = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError) as error:
            raise ValueError(f"{self.name} must be a number") from error
        if not math.isfinite(number):
            raise ValueError(f"{self.name} must be a finite number")
        if self.kind == "int":
            if not number.is_integer():
                raise ValueError(f"{self.name} must be a whole number")
            number = int(number)
        if not self.minimum <= number <= self.maximum:
            raise ValueError(f"{self.name} must be between {self.minimum} and {self.maximum}")
        return number

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "label": self.label,
            "kind": self.kind,
            "default": self.default,
            "minimum": self.minimum,
            "maximum": self.maximum,
            "description": self.description,
        }


@dataclass(frozen=True)
class StrategySpec:
    id: str
    name: str
    description: str
    kind: StrategyKind
    modes: frozenset[StrategyMode]
    parameters: tuple[StrategyParameter, ...] = ()
    builder: Callable[[Mapping[str, ParameterValue]], Strategy] | None = None
    input_columns: Callable[[Mapping[str, ParameterValue]], frozenset[str]] = field(
        default=lambda _parameters: frozenset()
    )

    def resolve(self, given: Mapping[str, object] | None = None) -> dict[str, ParameterValue]:
        """Defaults overridden by ``given``; unknown names and bad values raise ValueError."""
        given = dict(given or {})
        known = {parameter.name: parameter for parameter in self.parameters}
        unknown = sorted(set(given).difference(known))
        if unknown:
            raise ValueError(f"{self.id} has no parameter {', '.join(unknown)}")
        return {
            name: parameter.parse(given[name]) if name in given else parameter.default
            for name, parameter in known.items()
        }

    def build(self, given: Mapping[str, object] | None = None) -> Strategy:
        if self.builder is None:
            raise ValueError(f"{self.id} is built from a model, not from parameters")
        return self.builder(self.resolve(given))

    def required_columns(self, given: Mapping[str, object] | None = None) -> frozenset[str]:
        return self.input_columns(self.resolve(given))

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "kind": self.kind,
            "modes": sorted(self.modes),
            "parameters": [parameter.as_dict() for parameter in self.parameters],
        }


def _moving_average(parameters: Mapping[str, ParameterValue]) -> Strategy:
    return MovingAverageCrossoverStrategy(
        fast_window=int(parameters["fast_window"]), slow_window=int(parameters["slow_window"])
    )


def _rsi_reversion(parameters: Mapping[str, ParameterValue]) -> Strategy:
    return RsiMeanReversionStrategy(
        window=int(parameters["rsi_window"]),
        oversold=float(parameters["oversold"]),
        overbought=float(parameters["overbought"]),
    )


def _momentum(parameters: Mapping[str, ParameterValue]) -> Strategy:
    return MomentumStrategy(
        lookback=int(parameters["lookback"]),
        trend_window=int(parameters["trend_window"]),
        threshold=float(parameters["entry_return_pct"]) / 100,
    )


_STRATEGIES = (
    StrategySpec(
        id="moving_average",
        name="Moving average crossover",
        description=(
            "Buys when the fast simple moving average crosses above the slow one and "
            "sells when it crosses back below."
        ),
        kind="rule",
        modes=frozenset({"single", "walk_forward", "signals"}),
        parameters=(
            StrategyParameter(
                "fast_window", "Fast window (bars)", "int", 20, 2, 200, "Bars in the fast average."
            ),
            StrategyParameter(
                "slow_window", "Slow window (bars)", "int", 50, 3, 400, "Bars in the slow average."
            ),
        ),
        builder=_moving_average,
        input_columns=lambda parameters: frozenset(
            {f"sma_{parameters['fast_window']}", f"sma_{parameters['slow_window']}"}
        ),
    ),
    StrategySpec(
        id="rsi_reversion",
        name="RSI mean reversion",
        description=(
            "Buys when RSI crosses back up through the oversold level and sells when it "
            "rises above the overbought level."
        ),
        kind="rule",
        modes=frozenset({"single", "walk_forward", "signals"}),
        parameters=(
            StrategyParameter(
                "rsi_window", "RSI window (bars)", "int", 14, 2, 100, "Bars in the RSI."
            ),
            StrategyParameter(
                "oversold",
                "Oversold level",
                "float",
                30.0,
                1.0,
                49.0,
                "Buy when RSI crosses up through this.",
            ),
            StrategyParameter(
                "overbought",
                "Overbought level",
                "float",
                70.0,
                51.0,
                99.0,
                "Sell when RSI rises above this.",
            ),
        ),
        builder=_rsi_reversion,
        input_columns=lambda parameters: frozenset({f"rsi_{parameters['rsi_window']}"}),
    ),
    StrategySpec(
        id="momentum",
        name="Momentum with trend filter",
        description=(
            "Buys when the return over the lookback rises above the entry level while the "
            "close is above its trend average; sells when the return turns negative or the "
            "close drops below the trend average."
        ),
        kind="rule",
        modes=frozenset({"single", "walk_forward", "signals"}),
        parameters=(
            StrategyParameter(
                "lookback", "Lookback (bars)", "int", 20, 1, 250, "Bars in the rate of change."
            ),
            StrategyParameter(
                "trend_window",
                "Trend window (bars)",
                "int",
                50,
                2,
                400,
                "Bars in the trend average.",
            ),
            StrategyParameter(
                "entry_return_pct",
                "Entry return (%)",
                "float",
                2.0,
                0.0,
                50.0,
                "Buy only when the lookback return is above this.",
            ),
        ),
        builder=_momentum,
        input_columns=lambda parameters: frozenset(
            {"close", f"return_{parameters['lookback']}", f"sma_{parameters['trend_window']}"}
        ),
    ),
    StrategySpec(
        id="buy_and_hold",
        name="Buy and hold",
        description="Buys on the first bar and holds to the end; the passive baseline.",
        kind="rule",
        modes=frozenset({"single"}),
        builder=lambda _parameters: BuyAndHoldStrategy(),
    ),
    StrategySpec(
        id="registered_model",
        name="Registered ML model",
        description=(
            "Trades on a registered model's probability of a positive next-bar return, "
            "against buy and sell thresholds."
        ),
        kind="model",
        modes=frozenset({"single"}),
    ),
    StrategySpec(
        id="ml_probability",
        name="ML probability",
        description=(
            "Refits a classifier on each walk-forward training window and trades its "
            "probability on the later test window."
        ),
        kind="model",
        modes=frozenset({"walk_forward"}),
    ),
)

STRATEGIES: dict[str, StrategySpec] = {spec.id: spec for spec in _STRATEGIES}

# Every backtest also reports these, with their default parameters, for comparison.
BENCHMARK_STRATEGY_IDS = ("moving_average", "buy_and_hold")


def strategies_for(mode: StrategyMode) -> list[StrategySpec]:
    return [spec for spec in STRATEGIES.values() if mode in spec.modes]


def get_strategy(strategy_id: str, mode: StrategyMode | None = None) -> StrategySpec:
    """The spec for ``strategy_id``; with ``mode``, it must be usable there."""
    spec = STRATEGIES.get(strategy_id)
    if spec is None or (mode is not None and mode not in spec.modes):
        allowed = [item.id for item in (strategies_for(mode) if mode else STRATEGIES.values())]
        where = f" for {mode.replace('_', '-')} use" if mode else ""
        raise UnknownStrategyError(
            f"unknown strategy {strategy_id!r}{where}; choose one of: {', '.join(allowed)}"
        )
    return spec
