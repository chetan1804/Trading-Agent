"""The LLM client layer: the real Anthropic SDK against a mock transport, no network."""

import json

import anthropic
import httpx2
import pytest
from app.config import Settings
from app.main import create_app
from app.services.llm import (
    FALLBACK_BETA,
    AnthropicLLMClient,
    LLMRequest,
    LLMResult,
    LLMUsage,
    ScriptedLLMClient,
    build_llm_client,
    complete_or_fallback,
)
from fastapi.testclient import TestClient
from pydantic import ValidationError

SCHEMA = {
    "type": "object",
    "properties": {"summary": {"type": "string"}},
    "required": ["summary"],
    "additionalProperties": False,
}
REQUEST = LLMRequest(
    purpose="research", system="You write research notes.", prompt="Summarise.", schema=SCHEMA
)


def _message(content: list[dict], stop_reason: str = "end_turn", **extra) -> dict:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-6",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {
            "input_tokens": 120,
            "output_tokens": 40,
            "cache_read_input_tokens": 10,
            "cache_creation_input_tokens": 5,
        },
        **extra,
    }


THINKING = {"type": "thinking", "thinking": "", "signature": "sig"}


def _client(respond, sent: list[httpx2.Request] | None = None) -> AnthropicLLMClient:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        if sent is not None:
            sent.append(request)
        return respond(request)

    sdk = anthropic.AsyncAnthropic(
        api_key="sk-test-not-a-real-key",
        max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    return AnthropicLLMClient(model="claude-opus-5-6", effort="medium", client=sdk)


def _reply(body: dict, status: int = 200) -> object:
    return lambda _request: httpx2.Response(status, json=body, headers={"request-id": "req_42"})


async def test_sends_one_structured_request_with_adaptive_thinking_and_refusal_fallback() -> None:
    sent: list[httpx2.Request] = []
    client = _client(
        _reply(_message([THINKING, {"type": "text", "text": '{"summary": "Steady."}'}])), sent
    )

    result = await client.complete(REQUEST)

    assert result.ok
    assert result.data == {"summary": "Steady."}
    assert result.model == "claude-opus-5-6"
    assert result.request_id == "req_42"
    assert result.usage == LLMUsage(120, 40, 10, 5)
    body = json.loads(sent[0].content)
    assert body["model"] == "claude-opus-5-6"
    assert body["max_tokens"] == 16_000
    assert body["system"] == "You write research notes."
    assert body["messages"] == [{"role": "user", "content": "Summarise."}]
    assert body["thinking"] == {"type": "adaptive"}
    assert body["output_config"] == {
        "effort": "medium",
        "format": {"type": "json_schema", "schema": SCHEMA},
    }
    assert body["fallbacks"] == "default"
    assert FALLBACK_BETA in sent[0].headers["anthropic-beta"]


async def test_plain_text_requests_send_no_schema_and_return_the_text() -> None:
    sent: list[httpx2.Request] = []
    client = _client(_reply(_message([THINKING, {"type": "text", "text": "Hello."}])), sent)

    result = await client.complete(
        LLMRequest(purpose="t", system="s", prompt="p", max_tokens=500, effort="low")
    )

    assert result.ok and result.text == "Hello." and result.data is None
    body = json.loads(sent[0].content)
    assert body["output_config"] == {"effort": "low"}
    assert body["max_tokens"] == 500


@pytest.mark.parametrize(
    ("message", "status", "detail"),
    [
        (
            _message(
                [],
                "refusal",
                stop_details={"type": "refusal", "category": "cyber", "explanation": None},
            ),
            "refused",
            "the model declined the request",
        ),
        (
            _message([{"type": "text", "text": '{"summ'}], "max_tokens"),
            "incomplete",
            "stopped early (max_tokens)",
        ),
        (
            _message([], "schema_enforcement_failed"),
            "invalid_output",
            "output did not match the schema",
        ),
        (
            _message([{"type": "text", "text": "Sure! Here it is."}]),
            "invalid_output",
            "output is not JSON",
        ),
        (_message([{"type": "text", "text": "[1, 2]"}]), "invalid_output", "not a JSON object"),
        (_message([THINKING]), "invalid_output", "no text in the response"),
    ],
)
async def test_unusable_responses_become_statuses(message: dict, status: str, detail: str) -> None:
    result = await _client(_reply(message)).complete(REQUEST)

    assert result.status == status
    assert detail in (result.detail or "")
    assert result.data is None
    assert result.usage.input_tokens == 120  # still billed, so still reported
    if status == "refused":
        assert result.refusal_category == "cyber"


@pytest.mark.parametrize(
    ("status", "detail"),
    [
        (400, "request rejected: bad thing"),
        (401, "authentication failed"),
        (403, "may not use this model"),
        (404, "model claude-opus-5-6 was not found"),
        (429, "rate limited after retries"),
        (500, "API error 500"),
        (529, "API error 529"),
    ],
)
async def test_api_errors_become_error_results(status: int, detail: str) -> None:
    error = {"type": "error", "error": {"type": "x", "message": "bad thing"}}

    result = await _client(_reply(error, status)).complete(REQUEST)

    assert result.status == "error"
    assert detail in (result.detail or "")
    assert "sk-test" not in (result.detail or "")


async def test_network_failures_become_error_results() -> None:
    def fail(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route", request=request)

    result = await _client(fail).complete(REQUEST)

    assert result.status == "error"
    assert result.detail == "could not reach the Anthropic API"


async def test_the_fallback_runs_when_the_llm_is_off_fails_or_answers_badly() -> None:
    calls: list[str] = []

    def rule_based() -> str:
        calls.append("rule")
        return "rule-based note"

    def parse(result: LLMResult) -> str:
        if "summary" not in (result.data or {}):
            raise ValueError("summary is missing")
        return result.data["summary"]

    off_value, off = await complete_or_fallback(None, REQUEST, parse=parse, fallback=rule_based)
    assert (off_value, off.engine, off.llm_status) == ("rule-based note", "rule_based", "disabled")

    good = ScriptedLLMClient([LLMResult(status="ok", model="m", data={"summary": "LLM note"})])
    value, generation = await complete_or_fallback(good, REQUEST, parse=parse, fallback=rule_based)
    assert (value, generation.engine, generation.llm_status) == ("LLM note", "llm", "ok")
    assert good.requests == [REQUEST]
    assert calls == ["rule"]  # only the disabled case used the fallback so far

    refused = ScriptedLLMClient(
        [LLMResult(status="refused", model="m", refusal_category="bio", usage=LLMUsage(9, 1))]
    )
    value, generation = await complete_or_fallback(
        refused, REQUEST, parse=parse, fallback=rule_based
    )
    assert value == "rule-based note"
    assert generation.as_dict() == {
        "engine": "rule_based",
        "llm_status": "refused",
        "model": "m",
        "detail": None,
        "refusal_category": "bio",
        "request_id": None,
        "usage": {
            "input_tokens": 9,
            "output_tokens": 1,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        },
        # Model "m" is not in the price table, so it is priced at the highest rates.
        "cost_usd": 0.000112,
        "price_known": False,
    }

    rejected = ScriptedLLMClient([LLMResult(status="ok", model="m", data={"other": 1})])
    value, generation = await complete_or_fallback(
        rejected, REQUEST, parse=parse, fallback=rule_based
    )
    assert value == "rule-based note"
    assert (generation.engine, generation.llm_status, generation.detail) == (
        "rule_based",
        "invalid_output",
        "summary is missing",
    )


async def test_the_fallback_can_be_async() -> None:
    async def rule_based() -> str:
        return "async note"

    value, generation = await complete_or_fallback(
        ScriptedLLMClient([LLMResult(status="error", detail="timed out")]),
        REQUEST,
        parse=lambda result: "unused",
        fallback=rule_based,
    )

    assert value == "async note"
    assert generation.llm_status == "error" and generation.detail == "timed out"


def test_llm_calls_are_off_unless_enabled() -> None:
    assert Settings(app_env="test").llm_enabled is False
    assert build_llm_client(Settings(app_env="test")) is None

    client = build_llm_client(
        Settings(app_env="test", llm_enabled=True, llm_model="claude-opus-5-5", llm_effort="high")
    )
    assert isinstance(client, AnthropicLLMClient)
    assert (client.model, client.effort, client.max_tokens) == ("claude-opus-5-5", "high", 16_000)
    with pytest.raises(ValidationError):
        Settings(app_env="test", llm_effort="extreme")
    with pytest.raises(ValidationError):
        Settings(app_env="test", llm_max_tokens=100)


def test_status_reports_the_llm_without_credentials() -> None:
    with TestClient(create_app(Settings(app_env="test"))) as client:
        off = client.get("/api/ai/status").json()
    settings = Settings(
        app_env="test", llm_enabled=True, anthropic_api_key="sk-ant-secret-value-123"
    )
    with TestClient(create_app(settings)) as client:
        on = client.get("/api/ai/status")

    assert off["llm_enabled"] is False and off["model"] is None
    assert off["api_key_configured"] is False
    assert on.json()["llm_enabled"] is True
    assert on.json()["model"] == "claude-opus-5-6"
    assert on.json()["effort"] == "medium"
    assert on.json()["api_key_configured"] is True
    assert "sk-ant-secret" not in on.text


def test_the_app_closes_the_client_on_shutdown() -> None:
    app = create_app(Settings(app_env="test"))
    scripted = ScriptedLLMClient()
    app.state.llm_client = scripted

    with TestClient(app):
        assert not scripted.closed
    assert scripted.closed


def test_a_blank_api_key_counts_as_unset() -> None:
    # Docker Compose passes an unset ANTHROPIC_API_KEY through as "".
    assert Settings(app_env="test", anthropic_api_key="  ").anthropic_api_key is None
