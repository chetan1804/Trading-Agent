from __future__ import annotations

from datetime import UTC, datetime
import math
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, field_validator, model_validator
from trading.risk.manager import AccountRiskState, RiskManager, TradeProposal

router = APIRouter(prefix="/api", tags=["risk"])


class AccountStateRequest(BaseModel):
    equity: float = Field(..., gt=0, allow_inf_nan=False)
    available_cash: float = Field(..., ge=0, allow_inf_nan=False)
    current_exposure: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    positions: dict[str, float] = Field(default_factory=dict)
    daily_pnl: float = Field(default=0.0, allow_inf_nan=False)
    peak_equity: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    last_trade_at_by_symbol: dict[str, datetime] = Field(default_factory=dict)

    @field_validator("positions")
    @classmethod
    def validate_positions(cls, positions: dict[str, float]) -> dict[str, float]:
        if any(not math.isfinite(quantity) or quantity < 0 for quantity in positions.values()):
            raise ValueError("position quantities must be finite and non-negative")
        return positions


class RiskEvaluationRequest(BaseModel):
    enabled: bool = False
    symbol: str = Field(..., min_length=1, max_length=32)
    side: Literal["BUY", "SELL"]
    entry_price: float = Field(..., gt=0, allow_inf_nan=False)
    timestamp: datetime | None = None
    stop_loss_price: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    reduce_quantity: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    account: AccountStateRequest

    @field_validator("symbol", mode="before")
    @classmethod
    def normalize_symbol(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("side", mode="before")
    @classmethod
    def normalize_side(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def validate_timestamp(self) -> RiskEvaluationRequest:
        if self.timestamp is not None and self.timestamp.tzinfo is None:
            raise ValueError("timestamp must be timezone-aware")
        return self


@router.post("/risk/evaluate")
async def evaluate_risk(request: Request, payload: RiskEvaluationRequest) -> dict[str, object]:
    proposal = TradeProposal(
        symbol=payload.symbol.strip(),
        side=payload.side.upper(),
        entry_price=payload.entry_price,
        timestamp=payload.timestamp or datetime.now(UTC),
        stop_loss_price=payload.stop_loss_price,
        reduce_quantity=payload.reduce_quantity,
    )
    account = AccountRiskState(
        equity=payload.account.equity,
        available_cash=payload.account.available_cash,
        current_exposure=payload.account.current_exposure,
        positions=payload.account.positions,
        daily_pnl=payload.account.daily_pnl,
        peak_equity=payload.account.peak_equity,
        last_trade_at_by_symbol=payload.account.last_trade_at_by_symbol,
    )
    configured_manager = getattr(request.app.state, "risk_manager", None)
    decision = RiskManager(
        limits=configured_manager.limits if configured_manager else None,
        enabled=payload.enabled,
    ).evaluate(proposal, account)
    return {
        "approved": decision.approved,
        "reason": decision.reason,
        "quantity": decision.quantity,
        "capital_required": decision.capital_required,
        "estimated_risk": decision.estimated_risk,
    }
