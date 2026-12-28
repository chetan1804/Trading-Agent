from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from trading.ai.rag import RAGResearchAssistant
from trading.ai.research import MarketResearchAssistant
from trading.ai.sentiment import SentimentAnalyzer

from app.api.symbols import SymbolParam

router = APIRouter(prefix="/api", tags=["ai"])


class AIResearchRequest(BaseModel):
    symbol: SymbolParam
    market_snapshot: dict[str, object] = Field(default_factory=dict)
    news: list[str] = Field(default_factory=list, max_length=100)
    documents: list[str] = Field(default_factory=list, max_length=100)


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
        "note": "LLM output is research only; it never places, approves or changes orders.",
    }


@router.post("/ai/research")
async def ai_research(request: AIResearchRequest) -> dict[str, object]:
    assistant = MarketResearchAssistant.default()
    return assistant.generate_report(
        symbol=request.symbol,
        market_snapshot=request.market_snapshot,
        news=request.news,
        documents=request.documents,
    )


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
