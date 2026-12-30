from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError
from trading.ai.rag import RAGResearchAssistant
from trading.ai.sentiment import SentimentAnalyzer

from app.api.symbols import SymbolParam
from app.services.llm_budget import (
    budget_block_reason,
    budget_day_start,
    record_llm_use,
    spent_today,
)
from app.services.market_bars import current_time
from app.services.research import research_brief
from app.services.research_context import load_stored_context

router = APIRouter(prefix="/api", tags=["ai"])

# Each item becomes a source in the LLM prompt, so keep them bounded.
Headline = Annotated[str, Field(max_length=1_000)]
DocumentExcerpt = Annotated[str, Field(max_length=8_000)]


class AIResearchRequest(BaseModel):
    symbol: SymbolParam
    market_snapshot: dict[str, object] = Field(default_factory=dict)
    news: list[Headline] = Field(default_factory=list, max_length=100)
    documents: list[DocumentExcerpt] = Field(default_factory=list, max_length=100)
    # Add the symbol's stored bars, indicators and recent news as sources.
    use_stored_data: bool = True


class RAGSource(BaseModel):
    source_id: str = Field(..., min_length=1, max_length=128)
    text: str = Field(..., min_length=1, max_length=100_000)


class RAGRequest(BaseModel):
    query: str = Field(..., min_length=1)
    documents: list[str] = Field(default_factory=list, max_length=100)
    sources: list[RAGSource] = Field(default_factory=list, max_length=100)


class SentimentRequest(BaseModel):
    symbol: SymbolParam
    headlines: list[str] = Field(default_factory=list)


@router.get("/ai/status")
async def ai_status(request: Request) -> dict[str, object]:
    """Whether LLM research is on, and which model it uses. Never shows credentials."""
    settings = request.app.state.settings
    client = getattr(request.app.state, "llm_client", None)
    return {
        "llm_enabled": client is not None,
        "model": client.model if client is not None else None,
        "effort": settings.llm_effort if client is not None else None,
        "api_key_configured": settings.anthropic_api_key is not None,
        "fallback": "rule_based",
        **await _budget_status(request),
        "note": "LLM output is research only; it never places, approves or changes orders.",
    }


async def _budget_status(request: Request) -> dict[str, object]:
    budget = request.app.state.settings.llm_daily_budget_usd
    now = current_time(request.app.state)
    try:
        spent: float | None = round(await spent_today(request.app.state, now), 6)
    except (SQLAlchemyError, OSError):
        spent = None
    return {
        "daily_budget_usd": budget,
        "spent_today_usd": spent,
        "remaining_today_usd": None if spent is None else round(max(budget - spent, 0.0), 6),
        "budget_day_started_at": budget_day_start(now).isoformat(),
        "costs_are_estimates": True,
    }


@router.post("/ai/research")
async def ai_research(body: AIResearchRequest, request: Request) -> dict[str, object]:
    """A research brief citing numbered sources: Claude when on, otherwise rule-based."""
    symbol = body.symbol.strip().upper()
    stored = await load_stored_context(request.app.state, symbol) if body.use_stored_data else None
    client = getattr(request.app.state, "llm_client", None)
    blocked = None
    if client is not None:
        blocked = await budget_block_reason(
            request.app.state, request.app.state.settings, current_time(request.app.state)
        )
    report = await research_brief(
        client,
        symbol=body.symbol,
        market_snapshot=body.market_snapshot,
        news=body.news,
        documents=body.documents,
        stored=stored,
        blocked_reason=blocked,
    )
    record_llm_use(request, "research", report["generation"])
    return report


@router.post("/ai/sentiment")
async def ai_sentiment(request: SentimentRequest) -> dict[str, object]:
    analyzer = SentimentAnalyzer()
    analysis = analyzer.analyze(request.headlines)
    return {
        "symbol": request.symbol.upper(),
        "sentiment": analysis["sentiment"],
        "score": analysis["score"],
        "headline_count": analysis["headline_count"],
        "signals": analysis["signals"],
    }


@router.post("/ai/rag")
async def ai_rag(request: RAGRequest) -> dict[str, object]:
    assistant = RAGResearchAssistant()
    return assistant.answer(
        query=request.query,
        documents=request.documents,
        sources=[source.model_dump() for source in request.sources],
    )
