"""Official MiniMax wire shapes without network, money or real credentials."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from ahr.processing.llm import (
    LlmClient,
    LlmConfig,
    LlmUnavailableError,
    TokenUsage,
    build_client_from_env,
)
from ahr.processing.llm_protocol import GenerationProtocol
from ahr.processing.report import ReportSummaryOutput

CHAT = GenerationProtocol.CHAT
MESSAGES = GenerationProtocol.MESSAGES
RESPONSES = GenerationProtocol.RESPONSES
ANSWER = '{"summary":"verified synthetic response"}'
PRIVATE = "synthetic hidden thinking"


def _config(protocol: GenerationProtocol, base: str | None = None) -> LlmConfig:
    prefix = "/anthropic" if protocol == MESSAGES else "/v1"
    return LlmConfig(
        base_url=base or f"https://api.minimax.cn{prefix}",
        api_key="test-only",
        model="MiniMax-M4",
        protocol=protocol,
    )


def _body(protocol: GenerationProtocol) -> dict[str, Any]:
    if protocol == MESSAGES:
        return {
            "stop_reason": "end_turn",
            "content": [
                {"type": "thinking", "thinking": PRIVATE},
                {"type": "text", "text": ANSWER},
            ],
            "usage": {"input_tokens": 8, "output_tokens": 5, "cache_read_input_tokens": 2},
        }
    if protocol == RESPONSES:
        return {
            "status": "completed",
            "output": [
                {"type": "reasoning", "content": [{"type": "reasoning_text", "text": PRIVATE}]},
                {"type": "message", "content": [{"type": "output_text", "text": ANSWER}]},
            ],
            "usage": {
                "input_tokens": 10,
                "output_tokens": 5,
                "input_tokens_details": {"cached_tokens": 2},
            },
        }
    return {
        "choices": [
            {"finish_reason": "stop", "message": {"content": ANSWER, "reasoning_content": PRIVATE}}
        ],
        "base_resp": {"status_code": 0},
        "usage": {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "prompt_tokens_details": {"cached_tokens": 2},
        },
    }


def _events(protocol: GenerationProtocol) -> list[dict[str, Any] | str]:
    first, last = ANSWER[:12], ANSWER[12:]
    if protocol == MESSAGES:
        return [
            {
                "type": "message_start",
                "message": {"usage": {"input_tokens": 8, "cache_read_input_tokens": 2}},
            },
            {
                "type": "content_block_delta",
                "delta": {"type": "thinking_delta", "thinking": PRIVATE},
            },
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": first}},
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": last}},
            {
                "type": "message_delta",
                "delta": {"stop_reason": None},
                "usage": {"output_tokens": 3},
            },
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn"},
                "usage": {"output_tokens": 5},
            },
            {"type": "message_stop"},
        ]
    if protocol == RESPONSES:
        return [
            {"type": "response.reasoning_text.delta", "delta": PRIVATE},
            {"type": "response.output_text.delta", "delta": first},
            {"type": "response.output_text.delta", "delta": last},
            {"type": "response.completed", "response": _body(RESPONSES)},
        ]
    return [
        {"choices": [{"delta": {"reasoning_content": PRIVATE}}]},
        {"choices": [{"delta": {"content": first}}]},
        {"choices": [{"delta": {"content": last}, "finish_reason": "stop"}]},
        {"choices": [], "usage": _body(CHAT)["usage"]},
        "[DONE]",
    ]


def _sse(events: list[dict[str, Any] | str]) -> httpx.Response:
    frames = [event if isinstance(event, str) else json.dumps(event) for event in events]
    return httpx.Response(
        200,
        text="".join(f"data: {frame}\n\n" for frame in frames),
        headers={"Content-Type": "text/event-stream"},
    )


def _usage(usage: TokenUsage) -> tuple[int, int, int, int]:
    return usage.prompt_tokens, usage.completion_tokens, usage.cached_tokens, usage.attempts


@pytest.mark.parametrize(
    ("protocol", "path"),
    [
        (CHAT, "/v1/chat/completions"),
        (MESSAGES, "/anthropic/v1/messages"),
        (RESPONSES, "/v1/responses"),
    ],
)
async def test_protocols_accept_only_visible_text_and_account_usage(
    protocol: GenerationProtocol, path: str
) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == path
        payload = json.loads(req.content)
        assert payload["model"] == "MiniMax-M4"
        assert "response_format" not in payload and "thinking" not in payload
        assert "Return only the requested JSON object." in str(payload)
        if protocol == MESSAGES:
            assert payload["messages"] == [{"role": "user", "content": "u"}]
            assert payload["max_tokens"] == 4096
            assert payload["output_config"]["effort"] == "low"
        elif protocol == RESPONSES:
            assert payload["input"] == [{"role": "user", "content": "u"}]
            assert payload["store"] is False
        else:
            assert payload["reasoning_split"] is True
        if payload["stream"]:
            return _sse(_events(protocol))
        return httpx.Response(200, json=_body(protocol))

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client,
        LlmClient(_config(protocol), client=client) as llm,
    ):
        text, usage = await llm.summarize(system_prompt="s", user_prompt="u", json_mode=True)
        assert text == ANSWER
        assert (
            ReportSummaryOutput.model_validate_json(text).summary == "verified synthetic response"
        )
        assert _usage(usage) == (10, 5, 2, 1)

        usage = TokenUsage()
        chunks = [
            text
            async for text in llm.stream_summarize(
                system_prompt="s", user_prompt="u", usage=usage, json_mode=True
            )
        ]
        assert "".join(chunks) == ANSWER
        assert PRIVATE not in "".join(chunks)
        assert _usage(usage) == (10, 5, 2, 1)


@pytest.mark.parametrize("protocol", [CHAT, MESSAGES, RESPONSES])
async def test_provider_http_200_error_is_not_success(protocol: GenerationProtocol) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"base_resp": {"status_code": 1004, "status_msg": PRIVATE}})

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client,
        LlmClient(_config(protocol), client=client) as llm,
    ):
        with pytest.raises(LlmUnavailableError, match="provider returned an error") as failure:
            await llm.summarize(system_prompt="s", user_prompt="u")
        assert PRIVATE not in str(failure.value)


@pytest.mark.parametrize("protocol", [CHAT, MESSAGES, RESPONSES])
async def test_truncated_provider_stream_is_not_success(protocol: GenerationProtocol) -> None:
    async with (
        httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: _sse(_events(protocol)[:-1]))
        ) as c,
        LlmClient(_config(protocol), client=c) as llm,
    ):
        with pytest.raises(
            LlmUnavailableError, match="stream ended without a complete answer"
        ) as failure:
            async for _ in llm.stream_summarize(
                system_prompt="s", user_prompt="u", usage=TokenUsage()
            ):
                pass
        assert failure.value.reason == "incomplete_stream"


async def test_messages_token_limit_reports_a_safe_stop_reason() -> None:
    events = _events(MESSAGES)
    events[-2] = {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}}
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(lambda _: _sse(events))) as c,
        LlmClient(_config(MESSAGES), client=c) as llm,
    ):
        with pytest.raises(LlmUnavailableError, match="without a complete message") as failed:
            async for _ in llm.stream_summarize(
                system_prompt="s", user_prompt="u", usage=TokenUsage()
            ):
                pass
    assert failed.value.reason == "max_tokens"


@pytest.mark.parametrize(
    "base",
    [
        "http://api.minimax.cn/anthropic",
        "https://api.minimax.cn:443/anthropic",
        "https://api.minimax.cn.evil.example/anthropic",
        "https://token@api.minimax.cn/anthropic",
        "https://api.minimax.cn/anthropic/v1/messages",
        "https://api.minimax.cn/anthropic?query=yes",
        "https://api.minimax.cn/anthropic#fragment",
    ],
)
async def test_invalid_official_endpoint_never_calls_transport(base: str) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        pytest.fail("A blocked endpoint reached the transport")

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client,
        LlmClient(_config(MESSAGES, base), client=client) as llm,
    ):
        with pytest.raises(LlmUnavailableError, match="official MiniMax HTTPS base URL"):
            await llm.summarize(system_prompt="s", user_prompt="u")


@pytest.mark.parametrize("code", [2062, 98765])
async def test_rate_limit_reaches_shared_cooldown_without_immediate_retry(code: int) -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            429,
            json={"base_resp": {"status_code": code}, "message": PRIVATE},
            headers={"Retry-After": "120"},
        )

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c,
        LlmClient(_config(MESSAGES), client=c) as llm,
    ):
        with pytest.raises(LlmUnavailableError, match="429") as failure:
            await llm.summarize(system_prompt="s", user_prompt="u")
        assert calls == 1
        assert getattr(failure.value, "cooldown", 0) == 120
        assert PRIVATE not in str(failure.value)


@pytest.mark.parametrize("status", [307, 401, 402])
async def test_redirect_and_auth_failure_do_not_forward_body_or_retry(status: int) -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            status, text=PRIVATE, headers={"Location": "https://elsewhere.example"}
        )

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as c,
        LlmClient(_config(RESPONSES), client=c) as llm,
    ):
        with pytest.raises(LlmUnavailableError, match=str(status)) as failure:
            await llm.summarize(system_prompt="s", user_prompt="u")
        assert calls == 1
        assert PRIVATE not in str(failure.value)


async def test_owned_messages_client_sends_bearer_to_official_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_client = httpx.AsyncClient

    def handler(req: httpx.Request) -> httpx.Response:
        assert str(req.url) == "https://api.minimax.cn/anthropic/v1/messages"
        assert req.headers["Authorization"] == "Bearer test-only"
        return httpx.Response(200, json=_body(MESSAGES))

    def factory(**kwargs: Any) -> httpx.AsyncClient:
        return original_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    async with LlmClient(_config(MESSAGES)) as llm:
        text, _ = await llm.summarize(system_prompt="s", user_prompt="u")
        assert text == ANSWER


async def test_deepseek_chat_keeps_previous_payload_and_path() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert str(req.url) == "https://api.deepseek.com/chat/completions"
        assert json.loads(req.content) == {
            "model": "deepseek-v4-flash",
            "messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}],
            "temperature": 0.2,
            "thinking": {"type": "disabled"},
            "response_format": {"type": "json_object"},
            "stream": False,
        }
        return httpx.Response(200, json=_body(CHAT))

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client,
        LlmClient(
            LlmConfig("https://api.deepseek.com", "test-only", "deepseek-v4-flash"), client=client
        ) as llm,
    ):
        text, _ = await llm.summarize(system_prompt="s", user_prompt="u", json_mode=True)
        assert text == ANSWER


def test_bad_protocol_env_fails_before_configuring_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_API_PROTOCOL", "gemini")
    with pytest.raises(LlmUnavailableError, match="unsupported LLM_API_PROTOCOL"):
        build_client_from_env()
