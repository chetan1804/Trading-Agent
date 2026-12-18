import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from trading.risk.limits import RiskLimits
from trading.risk.position_sizing import PositionSize, size_position

logger = logging.getLogger(__name__)


def _exceeds(amount: float, limit: float) -> bool:
    """Compare money amounts, ignoring floating-point rounding noise."""
    return amount > limit + max(abs(limit), 1.0) * 1e-9


@dataclass(frozen=True)
class TradeProposal:
    symbol: str
    side: Literal["BUY", "SELL"]
    entry_price: float
    timestamp: datetime
    stop_loss_price: float | None = None
    reduce_quantity: float | None = None


@dataclass(frozen=True)
class AccountRiskState:
    equity: float
    available_cash: float
    current_exposure: float = 0.0
    positions: Mapping[str, float] = field(default_factory=dict)
    daily_pnl: float = 0.0
    peak_equity: float | None = None
    last_trade_at_by_symbol: Mapping[str, datetime] = field(default_factory=dict)
    # Capital committed to submitted but unfilled buys, keyed by symbol.
    pending_buy_cost_by_symbol: Mapping[str, float] = field(default_factory=dict)

    def pending_buy_cost(self, *, excluding: str | None = None) -> float:
        return sum(
            cost for symbol, cost in self.pending_buy_cost_by_symbol.items() if symbol != excluding
        )

    def committed_position_count(self, *, excluding: str | None = None) -> int:
        """Count symbols that are held or would be held once pending buys fill."""
        held = {symbol for symbol, quantity in self.positions.items() if quantity > 0}
        return len((held | set(self.pending_buy_cost_by_symbol)) - {excluding})


@dataclass(frozen=True)
class RiskDecision:
    approved: bool
    reason: str
    quantity: float = 0.0
    capital_required: float = 0.0
    estimated_risk: float = 0.0


class RiskManager:
    def __init__(self, limits: RiskLimits | None = None, *, enabled: bool = False) -> None:
        self.limits = limits or RiskLimits()
        self.enabled = enabled

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        logger.warning("trading_kill_switch enabled=%s", enabled)

    def status_snapshot(self, account: AccountRiskState) -> dict[str, object]:
        """Summarize current account limits for read-only status views."""
        equity = account.equity
        peak_equity = account.peak_equity if account.peak_equity is not None else equity
        daily_loss_limit = equity * self.limits.max_daily_loss_fraction
        exposure_limit = equity * self.limits.max_portfolio_exposure_fraction
        drawdown_fraction = (
            max(0.0, (peak_equity - equity) / peak_equity) if peak_equity > 0 else 0.0
        )
        daily_loss_fraction = max(0.0, -account.daily_pnl) / equity if equity > 0 else 0.0
        exposure_fraction = account.current_exposure / equity if equity > 0 else 0.0
        open_positions = sum(quantity > 0 for quantity in account.positions.values())
        pending_buy_cost = account.pending_buy_cost()
        committed_positions = account.committed_position_count()

        reasons = []
        if equity <= 0:
            reasons.append("equity must be positive")
        if account.available_cash - pending_buy_cost <= 0:
            reasons.append("available cash must be positive")
        if equity > 0 and account.daily_pnl <= -daily_loss_limit:
            reasons.append("maximum daily loss reached")
        if drawdown_fraction >= self.limits.max_drawdown_fraction:
            reasons.append("maximum drawdown reached")
        if equity > 0 and account.current_exposure + pending_buy_cost >= exposure_limit:
            reasons.append("maximum portfolio exposure reached")
        if committed_positions >= self.limits.max_open_positions:
            reasons.append("maximum open positions reached")

        if not self.enabled:
            status = "disabled"
        elif reasons:
            status = "blocked"
        else:
            status = "clear"

        return {
            "status": status,
            "new_exposure_allowed": self.enabled and not reasons,
            "daily_pnl": account.daily_pnl,
            "daily_pnl_basis": "realized",
            "daily_loss_fraction": daily_loss_fraction,
            "max_daily_loss_fraction": self.limits.max_daily_loss_fraction,
            "drawdown_fraction": drawdown_fraction,
            "max_drawdown_fraction": self.limits.max_drawdown_fraction,
            "exposure": account.current_exposure,
            "exposure_fraction": exposure_fraction,
            "max_portfolio_exposure_fraction": self.limits.max_portfolio_exposure_fraction,
            "pending_buy_cost": pending_buy_cost,
            "open_positions": open_positions,
            "pending_buy_positions": committed_positions - open_positions,
            "max_open_positions": self.limits.max_open_positions,
            "reasons": reasons,
        }

    def evaluate(self, proposal: TradeProposal, account: AccountRiskState) -> RiskDecision:
        if not proposal.symbol.strip():
            return self._reject("symbol is required")
        if proposal.side not in ("BUY", "SELL"):
            return self._reject("side must be BUY or SELL")
        if proposal.timestamp.tzinfo is None:
            return self._reject("proposal timestamp must be timezone-aware")
        if not math.isfinite(proposal.entry_price) or proposal.entry_price <= 0:
            return self._reject("entry price must be finite and positive")
        account_values = (
            account.equity,
            account.available_cash,
            account.current_exposure,
            account.daily_pnl,
        )
        if not all(math.isfinite(value) for value in account_values):
            return self._reject("account risk values must be finite")
        if account.peak_equity is not None and not math.isfinite(account.peak_equity):
            return self._reject("peak equity must be finite")
        invalid_positions = any(
            not math.isfinite(quantity) or quantity < 0 for quantity in account.positions.values()
        )
        if invalid_positions:
            return self._reject("position quantities must be finite and non-negative")
        if any(
            not math.isfinite(cost) or cost < 0
            for cost in account.pending_buy_cost_by_symbol.values()
        ):
            return self._reject("pending buy costs must be finite and non-negative")

        current_quantity = account.positions.get(proposal.symbol, 0.0)
        if proposal.side == "SELL":
            return self._evaluate_reduction(proposal, current_quantity)

        blocked_reason = self._buy_block_reason(proposal, account, current_quantity)
        if blocked_reason:
            return self._reject(blocked_reason)
        if proposal.stop_loss_price is None:
            return self._reject("a stop-loss price is required to size a new position")

        equity = account.equity
        # Another pending order for this symbol is either an OCO sibling, of which
        # only one can fill, or a duplicate that the broker rejects.
        pending_buy_cost = account.pending_buy_cost(excluding=proposal.symbol)
        max_exposure = equity * self.limits.max_portfolio_exposure_fraction
        max_position_notional = min(
            equity * self.limits.max_position_fraction,
            max_exposure - account.current_exposure - pending_buy_cost,
        )
        if max_position_notional <= 0:
            return self._reject("maximum portfolio exposure reached")

        try:
            size = size_position(
                equity=equity,
                available_cash=account.available_cash - pending_buy_cost,
                entry_price=proposal.entry_price,
                stop_loss_price=proposal.stop_loss_price,
                risk_fraction=self.limits.risk_per_trade,
                max_position_notional=max_position_notional,
            )
        except ValueError as error:
            return self._reject(str(error))
        if size.quantity <= 0:
            return self._reject("no positive position size fits the risk limits")
        return self._approve(size)

    def evaluate_buy_fill(
        self,
        *,
        symbol: str,
        fill_quantity: float,
        fill_cost: float,
        account: AccountRiskState,
        held_quantity: float = 0.0,
        held_value: float = 0.0,
        held_cost: float = 0.0,
        stop_loss_price: float | None = None,
    ) -> str | None:
        """Re-check an approved buy when it fills; return why it is blocked, if it is.

        `fill_cost` is the cash this fill takes, including slippage and fees. The
        `held_*` values describe what is already held in the symbol, such as from
        earlier partial fills: its quantity, market value and cost including fees.
        Cooldown and open-position-count checks are not repeated: they apply to the
        decision to trade, which was approved when the order was placed.
        """
        if not self.enabled:
            return "trading kill switch is disabled"
        values = (
            fill_quantity,
            fill_cost,
            held_quantity,
            held_value,
            held_cost,
            account.equity,
            account.available_cash,
            account.daily_pnl,
        )
        if not all(math.isfinite(value) for value in values):
            return "fill and account risk values must be finite"
        if fill_quantity <= 0:
            return "fill quantity must be positive"
        if account.equity <= 0:
            return "equity must be positive"
        if account.daily_pnl <= -account.equity * self.limits.max_daily_loss_fraction:
            return "maximum daily loss reached"
        peak_equity = account.peak_equity if account.peak_equity is not None else account.equity
        if peak_equity > 0 and (peak_equity - account.equity) / peak_equity >= (
            self.limits.max_drawdown_fraction
        ):
            return "maximum drawdown reached"

        # Other symbols' pending buys keep their reservations; this order's own
        # reservation (and any OCO sibling's) is replaced by the fill itself.
        reserved = account.pending_buy_cost(excluding=symbol)
        if _exceeds(fill_cost, account.available_cash - reserved):
            return "fill cost exceeds cash not reserved by other pending buys"
        if _exceeds(held_value + fill_cost, account.equity * self.limits.max_position_fraction):
            return "fill would exceed the maximum position size"
        max_exposure = account.equity * self.limits.max_portfolio_exposure_fraction
        if _exceeds(account.current_exposure + reserved + fill_cost, max_exposure):
            return "fill would exceed the maximum portfolio exposure"

        if stop_loss_price is not None:
            if fill_cost / fill_quantity <= stop_loss_price:
                return "fill price is at or below the stop-loss price"
            # The loss if the whole position is sold at its stop-loss.
            risk = held_cost + fill_cost - (held_quantity + fill_quantity) * stop_loss_price
            if _exceeds(risk, account.equity * self.limits.risk_per_trade):
                return "fill would exceed the maximum risk per trade"
        return None

    def _buy_block_reason(
        self,
        proposal: TradeProposal,
        account: AccountRiskState,
        current_quantity: float,
    ) -> str | None:
        if not self.enabled:
            return "trading kill switch is disabled"
        if account.equity <= 0 or account.available_cash <= 0:
            return "equity and available cash must be positive"
        if account.available_cash <= account.pending_buy_cost(excluding=proposal.symbol):
            return "available cash is reserved by pending buy orders"
        if account.current_exposure < 0:
            return "current exposure cannot be negative"
        if current_quantity > 0:
            return "symbol already has an open long position"
        open_positions = account.committed_position_count(excluding=proposal.symbol)
        if open_positions >= self.limits.max_open_positions:
            return "maximum open positions reached"
        if account.daily_pnl <= -account.equity * self.limits.max_daily_loss_fraction:
            return "maximum daily loss reached"

        peak_equity = account.peak_equity if account.peak_equity is not None else account.equity
        if peak_equity <= 0:
            return "peak equity must be positive"
        drawdown_fraction = max(0.0, (peak_equity - account.equity) / peak_equity)
        if drawdown_fraction >= self.limits.max_drawdown_fraction:
            return "maximum drawdown reached"

        last_trade_at = account.last_trade_at_by_symbol.get(proposal.symbol)
        if last_trade_at is not None:
            if last_trade_at.tzinfo is None:
                return "last trade timestamp must be timezone-aware"
            elapsed = (proposal.timestamp - last_trade_at).total_seconds()
            if elapsed < 0:
                return "proposal timestamp precedes the last trade"
            if elapsed < self.limits.cooldown_seconds:
                return "symbol is in cooldown"
        return None

    def _evaluate_reduction(self, proposal: TradeProposal, current_quantity: float) -> RiskDecision:
        if current_quantity <= 0:
            return self._reject("no open position to reduce")
        quantity = (
            current_quantity if proposal.reduce_quantity is None else proposal.reduce_quantity
        )
        invalid_quantity = (
            not math.isfinite(quantity) or quantity <= 0 or quantity > current_quantity
        )
        if invalid_quantity:
            return self._reject(
                "sell quantity must be positive and no greater than the open position"
            )
        return self._approve(PositionSize(quantity, quantity * proposal.entry_price, 0.0))

    @staticmethod
    def _reject(reason: str) -> RiskDecision:
        logger.warning("risk_decision approved=false reason=%s", reason)
        return RiskDecision(approved=False, reason=reason)

    @staticmethod
    def _approve(size: PositionSize) -> RiskDecision:
        logger.info(
            "risk_decision approved=true quantity=%s estimated_risk=%s",
            size.quantity,
            size.estimated_risk,
        )
        return RiskDecision(
            approved=True,
            reason="approved",
            quantity=size.quantity,
            capital_required=size.capital_required,
            estimated_risk=size.estimated_risk,
        )
