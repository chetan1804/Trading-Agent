"""A small client layer for LLM calls, with a rule-based fallback.

The platform's research works without an LLM. When ``LLM_ENABLED`` is true,
callers can ask Claude through :class:`AnthropicLLMClient`; every problem
(the LLM being off, an API or network error, a refusal, cut-off or malformed
output) comes back as an :class:`LLMResult` status instead of an exception, and
:func:`complete_or_fallback` then runs the caller's rule-based path.

Nothing here places, approves or changes orders: an LLM result is text or JSON
for research output only.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Protocol

import anthropic

from app.config import Settings
from app.services.llm_pricing import estimate_cost_usd

logger = logging.getLogger(__name__)

Effort = Literal["low", "medium", "high", "xhigh", "max"]
LLMStatus = Literal["ok", "refused", "incomplete", "invalid_output", "error"]

# Server-side refusal fallback: if the model declines, the API re-runs the request
# on a fallback model it chooses by refusal category, within the same call.
FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass(frozen=True)
class LLMRequest:
    """One single-turn request. ``schema`` asks for JSON matching that JSON Schema."""

    purpose: str
    system: str
    prompt: str
    schema: dict[str, Any] | None = None
    max_tokens: int | None = None
    effort: Effort | None = None


@dataclass(frozen=True)
class LLMUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
        }


@dataclass(frozen=True)
class LLMResult:
    status: LLMStatus
    model: str | None = None
    text: str | None = None
    data: dict[str, Any] | None = None
    stop_reason: str | None = None
    detail: str | None = None
    refusal_category: str | None = None
    request_id: str | None = None
    usage: LLMUsage = field(default_factory=LLMUsage)

    @property
    def ok(self) -> bool:
        return self.status == "ok"


class LLMClient(Protocol):
    model: str

    async def complete(self, request: LLMRequest) -> LLMResult: ...

    async def aclose(self) -> None: ...


class AnthropicLLMClient:
    """Claude through the Anthropic SDK; never raises for API or output problems."""

    def __init__(
        self,
        *,
        model: str,
        effort: Effort = "medium",
        max_tokens: int = 16_000,
        api_key: str | None = None,
        timeout_seconds: float = 120.0,
        max_retries: int = 2,
        client: anthropic.AsyncAnthropic | None = None,
    ) -> None:
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        # The SDK retries rate limits, overloads and connection errors itself.
        options: dict[str, Any] = {"timeout": timeout_seconds, "max_retries": max_retries}
        if api_key:
            options["api_key"] = api_key
        self._client = client or anthropic.AsyncAnthropic(**options)

    async def complete(self, request: LLMRequest) -> LLMResult:
        output_config: dict[str, Any] = {"effort": request.effort or self.effort}
        if request.schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": request.schema}
        try:
            response = await self._client.beta.messages.create(
                model=self.model,
                max_tokens=request.max_tokens or self.max_tokens,
                system=request.system,
                messages=[{"role": "user", "content": request.prompt}],
                thinking={"type": "adaptive"},
                output_config=output_config,
                betas=[FALLBACK_BETA],
                fallbacks="default",
            )
        except anthropic.AuthenticationError:
            return self._error("authentication failed; check ANTHROPIC_API_KEY")
        except anthropic.PermissionDeniedError:
            return self._error("the credential may not use this model")
        except anthropic.NotFoundError:
            return self._error(f"model {self.model} was not found")
        except anthropic.RateLimitError:
            return self._error("rate limited after retries")
        except anthropic.BadRequestError as error:
            return self._error(f"request rejected: {_api_message(error)}")
        except anthropic.APIStatusError as error:
            return self._error(f"API error {error.status_code}")
        except anthropic.APITimeoutError:
            return self._error("timed out")
        except anthropic.APIConnectionError:
            return self._error("could not reach the Anthropic API")
        except anthropic.AnthropicError as error:
            # For example no credentials at all: the SDK fails before sending.
            return self._error(f"client error: {type(error).__name__}")
        return _read_response(response, expects_json=request.schema is not None)

    async def aclose(self) -> None:
        await self._client.close()

    def _error(self, detail: str) -> LLMResult:
        logger.warning("llm call failed: %s", detail)
        return LLMResult(status="error", model=self.model, detail=detail)


def _api_message(error: anthropic.APIStatusError) -> str:
    """The API's own explanation, without the rest of the error body."""
    body = error.body
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        message = body["error"].get("message")
        if isinstance(message, str) and message:
            return message[:300]
    return f"HTTP {error.status_code}"


def _read_response(response: Any, *, expects_json: bool) -> LLMResult:
    usage = LLMUsage(
        input_tokens=response.usage.input_tokens or 0,
        output_tokens=response.usage.output_tokens or 0,
        cache_read_input_tokens=response.usage.cache_read_input_tokens or 0,
        cache_creation_input_tokens=response.usage.cache_creation_input_tokens or 0,
    )
    common = {
        # The model that served the call: a refusal fallback can change it.
        "model": response.model,
        "stop_reason": response.stop_reason,
        "request_id": getattr(response, "_request_id", None),
        "usage": usage,
    }
    if response.stop_reason == "refusal":
        details = response.stop_details
        category = getattr(details, "category", None) if details else None
        return LLMResult(
            status="refused",
            detail="the model declined the request",
            refusal_category=category,
            **common,
        )
    if response.stop_reason == "schema_enforcement_failed":
        return LLMResult(
            status="invalid_output", detail="output did not match the schema", **common
        )
    if response.stop_reason != "end_turn":
        # max_tokens, pause_turn and the like: the answer may be cut short.
        return LLMResult(
            status="incomplete", detail=f"stopped early ({response.stop_reason})", **common
        )

    texts = [block.text for block in response.content if block.type == "text"]
    if not texts:
        return LLMResult(status="invalid_output", detail="no text in the response", **common)
    # Structured output is in the last text block.
    text = texts[-1]
    if not expects_json:
        return LLMResult(status="ok", text="".join(texts), **common)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return LLMResult(status="invalid_output", text=text, detail="output is not JSON", **common)
    if not isinstance(data, dict):
        return LLMResult(
            status="invalid_output", text=text, detail="output is not a JSON object", **common
        )
    return LLMResult(status="ok", text=text, data=data, **common)


def build_llm_client(settings: Settings) -> LLMClient | None:
    """The configured client, or None when LLM calls are off."""
    if not settings.llm_enabled:
        return None
    return AnthropicLLMClient(
        model=settings.llm_model,
        effort=settings.llm_effort,
        max_tokens=settings.llm_max_tokens,
        api_key=(
            settings.anthropic_api_key.get_secret_value() if settings.anthropic_api_key else None
        ),
        timeout_seconds=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
    )


@dataclass(frozen=True)
class Generation:
    """How a result was produced, for API responses and the audit log."""

    engine: Literal["llm", "rule_based"]
    # "skipped": the LLM is on but the caller chose not to call it (nothing to ask).
    # "over_budget": the LLM is on but today's spending cap is reached.
    llm_status: LLMStatus | Literal["disabled", "skipped", "over_budget"]
    model: str | None = None
    detail: str | None = None
    refusal_category: str | None = None
    request_id: str | None = None
    usage: LLMUsage = field(default_factory=LLMUsage)

    def as_dict(self) -> dict[str, object]:
        cost, known = estimate_cost_usd(self.model, self.usage)
        return {
            "engine": self.engine,
            "llm_status": self.llm_status,
            "model": self.model,
            "detail": self.detail,
            "refusal_category": self.refusal_category,
            "request_id": self.request_id,
            "usage": self.usage.as_dict(),
            "cost_usd": cost,
            # False when the model is not in the price table and was priced high.
            "price_known": known if self.model else None,
        }


async def complete_or_fallback[T](
    client: LLMClient | None,
    request: LLMRequest,
    *,
    parse: Callable[[LLMResult], T],
    fallback: Callable[[], T] | Callable[[], Awaitable[T]],
) -> tuple[T, Generation]:
    """Use the LLM when it is on and answers well; otherwise the rule-based ``fallback``.

    ``parse`` turns a successful result into the caller's value and raises
    ValueError when the content is unusable (for example a citation to a source
    that does not exist); that also falls back.
    """
    if client is None:
        return await _call(fallback), Generation(engine="rule_based", llm_status="disabled")

    result = await client.complete(request)
    generation = Generation(
        engine="llm",
        llm_status=result.status,
        model=result.model,
        detail=result.detail,
        refusal_category=result.refusal_category,
        request_id=result.request_id,
        usage=result.usage,
    )
    if result.ok:
        try:
            return parse(result), generation
        except ValueError as error:
            logger.warning("llm %s output rejected: %s", request.purpose, error)
            generation = replace(generation, llm_status="invalid_output", detail=str(error))
    else:
        logger.info("llm %s fell back: %s (%s)", request.purpose, result.status, result.detail)
    return await _call(fallback), replace(generation, engine="rule_based")


async def _call(fallback: Callable[[], Any]) -> Any:
    value = fallback()
    if isinstance(value, Awaitable):
        return await value
    return value


class ScriptedLLMClient:
    """A stand-in for tests: returns scripted results and records each request.

    Pass results, or a function from the request to a result; with neither it
    answers ``ok`` with an empty JSON object.
    """

    def __init__(
        self,
        results: Iterable[LLMResult] | Callable[[LLMRequest], LLMResult] | None = None,
        *,
        model: str = "scripted-model",
    ) -> None:
        self.model = model
        self.requests: list[LLMRequest] = []
        self.closed = False
        if callable(results):
            self._respond = results
        else:
            queue = list(results or [])

            def respond(_request: LLMRequest) -> LLMResult:
                if not queue:
                    return LLMResult(status="ok", model=self.model, text="{}", data={})
                return queue.pop(0)

            self._respond = respond

    async def complete(self, request: LLMRequest) -> LLMResult:
        self.requests.append(request)
        return self._respond(request)

    async def aclose(self) -> None:
        self.closed = True
