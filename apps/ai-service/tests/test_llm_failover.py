from __future__ import annotations

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from ahr.processing.llm import (
    FailoverLlmClient,
    LlmClient,
    LlmConfig,
    LlmUnavailableError,
    StandbyDeferredError,
    TokenUsage,
    build_client_from_env,
)
from ahr.processing.llm_protocol import GenerationProtocol
from ahr.processing.llm_routing import GenerationCooldown
from ahr.processing.llm_standby import StandbyBudget, StandbyPurpose, standby_for


def message() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": "mini answer"}],
            "usage": {"input_tokens": 20, "output_tokens": 8},
        },
    )


def chat() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"finish_reason": "stop", "message": {"content": "standby answer"}}],
            "usage": {"prompt_tokens": 15, "completion_tokens": 4},
        },
    )


@asynccontextmanager
async def routed(primary_handler, standby_handler, *, budget=None):
    if budget is None:
        budget = AsyncMock(spec=StandbyBudget)
        budget.reserve.return_value = True
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(primary_handler)) as p,
        httpx.AsyncClient(transport=httpx.MockTransport(standby_handler)) as s,
    ):
        primary = LlmClient(
            LlmConfig(
                "https://api.minimaxi.com/anthropic",
                "test-primary",
                "MiniMax-M4",
                max_attempts=1,
                model_config_version=6,
                input_cny_per_million=5,
                protocol=GenerationProtocol.MESSAGES,
            ),
            client=p,
        )
        standby = LlmClient(
            LlmConfig(
                "https://api.deepseek.com",
                "test-standby",
                "deepseek-v4-flash",
                max_attempts=1,
                model_config_version=6,
                input_cny_per_million=1,
            ),
            client=s,
        )
        cooldown = GenerationCooldown(None, namespace=uuid4().hex)
        async with FailoverLlmClient(primary, standby, cooldown, budget) as client:
            with standby_for(StandbyPurpose.ANSWER):
                yield client


@pytest.mark.asyncio
@pytest.mark.parametrize("status,code", [(200, 2067), (429, 2056), (429, None)])
async def test_quota_or_rate_limit_routes_once_and_keeps_actual_usage(status, code):
    hosts = []

    def primary(request):
        hosts.append((request.url.host, request.url.path))
        body = {"base_resp": {"status_code": code}} if code else {}
        return httpx.Response(status, json=body)

    def standby(request):
        hosts.append((request.url.host, request.url.path))
        assert json.loads(request.content)["model"] == "deepseek-v4-flash"
        return chat()

    async with routed(primary, standby) as client:
        text, usage = await client.summarize(system_prompt="s", user_prompt="u")
        assert text == "standby answer"
        assert usage.model is not None and usage.model.name == "deepseek-v4-flash"
        assert usage.attempts == 2 and usage.prompt_tokens == 15
        assert [
            (model.name, model.prices[0], row.prompt_tokens, ok)
            for model, row, ok in usage.rows(client)
        ] == [("MiniMax-M4", 5, 0, False), ("deepseek-v4-flash", 1, 15, True)]
        await client.summarize(system_prompt="s", user_prompt="u")

    assert hosts == [
        ("api.minimaxi.com", "/anthropic/v1/messages"),
        ("api.deepseek.com", "/chat/completions"),
        ("api.deepseek.com", "/chat/completions"),
    ]


@pytest.mark.asyncio
async def test_success_uses_primary_and_does_not_touch_standby():
    def skipped(_request):
        pytest.fail("unexpected standby request")

    async with routed(lambda _: message(), skipped) as client:
        text, usage = await client.summarize(system_prompt="s", user_prompt="u")
        assert text == "mini answer"
        assert usage.model is not None and usage.model.name == "MiniMax-M4"


@pytest.mark.asyncio
@pytest.mark.parametrize("status,code", [(200, 1026), (400, 2013), (401, 1004), (200, 1039)])
async def test_input_authentication_and_policy_failures_are_not_routed(status, code):
    def skipped(_request):
        pytest.fail("unexpected standby request")

    async with routed(
        lambda _: httpx.Response(status, json={"base_resp": {"status_code": code}}), skipped
    ) as client:
        with pytest.raises(LlmUnavailableError):
            await client.summarize(system_prompt="s", user_prompt="u")


@pytest.mark.asyncio
async def test_both_providers_unavailable_stops_without_a_retry_loop():
    attempts = []

    def standby(_):
        attempts.append(1)
        return httpx.Response(402, json={})

    async with routed(lambda _: httpx.Response(503, json={}), standby) as client:
        with pytest.raises(LlmUnavailableError, match="insufficient_balance"):
            await client.summarize(system_prompt="s", user_prompt="u")
    assert attempts == [1]


def sse(*events: dict) -> httpx.Response:
    return httpx.Response(
        200,
        headers={"Content-Type": "text/event-stream"},
        text="".join(f"data: {json.dumps(e)}\n\n" for e in events),
    )


@pytest.mark.asyncio
async def test_stream_can_fail_over_before_visible_output():
    async with routed(
        lambda _: sse({"type": "error", "error": {"code": 2067}}),
        lambda _: sse(
            {"choices": [{"delta": {"content": "backup stream"}, "finish_reason": "stop"}]}
        ),
    ) as client:
        usage = TokenUsage()
        result = [
            piece
            async for piece in client.stream_summarize(
                system_prompt="s", user_prompt="u", usage=usage
            )
        ]
        assert "".join(result) == "backup stream"
        assert usage.model is not None and usage.model.name == "deepseek-v4-flash"


@pytest.mark.asyncio
async def test_stream_cannot_change_provider_after_it_yields():
    def skipped(_request):
        pytest.fail("unexpected standby request")

    async with routed(
        lambda _: sse(
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "started"}},
            {"type": "error", "error": {"code": 2067}},
        ),
        skipped,
    ) as client:
        usage = TokenUsage()
        seen = []
        with pytest.raises(LlmUnavailableError):
            async for piece in client.stream_summarize(
                system_prompt="s", user_prompt="u", usage=usage
            ):
                seen.append(piece)
        assert seen == ["started"]


@pytest.mark.asyncio
async def test_cooldown_allows_one_recovery_probe_and_returns_to_primary(monkeypatch):
    now = [1000.0]
    import ahr.processing.llm_routing as routing

    monkeypatch.setattr(routing.time, "monotonic", lambda: now[0])
    gate = GenerationCooldown(None, namespace=uuid4().hex)
    first = await gate.choose()
    assert first.primary
    await gate.finish(first, delay=300)
    assert not (await gate.choose()).primary
    now[0] += 301
    probe = await gate.choose()
    assert probe.primary and probe.probe
    assert not (await gate.choose()).primary
    await gate.finish(probe, recovered=True)
    restored = await gate.choose()
    assert restored.primary and not restored.probe


def test_fallback_requires_an_explicit_key_and_official_primary(monkeypatch):
    for name in ("DATABASE_URL", "POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LLM_BASE_URL", "https://api.minimaxi.com/anthropic")
    monkeypatch.setenv("LLM_API_KEY", "for-test-only")
    monkeypatch.setenv("LLM_MODEL", "MiniMax-M4")
    monkeypatch.setenv("LLM_API_PROTOCOL", "anthropic_messages")
    monkeypatch.delenv("LLM_DEEPSEEK_FALLBACK_API_KEY", raising=False)
    assert type(build_client_from_env()) is LlmClient
    monkeypatch.setenv("LLM_DEEPSEEK_FALLBACK_API_KEY", "test-only-standby")
    assert isinstance(build_client_from_env(), FailoverLlmClient)
    monkeypatch.setenv("LLM_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("LLM_API_PROTOCOL", "chat_completions")
    assert type(build_client_from_env()) is LlmClient


@pytest.mark.asyncio
async def test_background_does_not_reserve_or_contact_paid_standby():
    budget = AsyncMock(spec=StandbyBudget)

    def deny_request(_request):
        pytest.fail("unexpected standby request")

    async with routed(lambda _: httpx.Response(429), deny_request, budget=budget) as client:
        with standby_for(None), pytest.raises(StandbyDeferredError, match="standby_deferred"):
            await client.summarize(system_prompt="s", user_prompt="u")

    budget.reserve.assert_not_awaited()


@pytest.mark.asyncio
async def test_standby_uses_the_due_report_allocation_before_sending():
    budget = AsyncMock(spec=StandbyBudget)
    budget.reserve.return_value = True

    def standby(_request):
        budget.reserve.assert_awaited_once_with(StandbyPurpose.DAILY_REPORT)
        return chat()

    async with routed(lambda _: httpx.Response(429), standby, budget=budget) as client:
        with standby_for(StandbyPurpose.DAILY_REPORT):
            text, _ = await client.summarize(system_prompt="s", user_prompt="u")
    assert text == "standby answer"


@pytest.mark.asyncio
async def test_exhausted_budget_denies_stream_but_allows_primary_recovery(monkeypatch):
    import ahr.processing.llm_routing as routing

    now = [1000.0]
    monkeypatch.setattr(routing, "time", SimpleNamespace(monotonic=lambda: now[0]))
    budget = AsyncMock(spec=StandbyBudget)
    budget.reserve.return_value = False

    def primary(_request):
        if now[0] == 1000:
            return sse({"type": "error", "error": {"code": 2067}})
        return message()

    def deny_request(_request):
        pytest.fail("unexpected standby request")

    async with routed(primary, deny_request, budget=budget) as client:
        with pytest.raises(StandbyDeferredError, match="standby_daily_budget_unavailable"):
            async for _ in client.stream_summarize(
                system_prompt="s", user_prompt="u", usage=TokenUsage()
            ):
                pytest.fail("unexpected stream fragment")

        now[0] += 301
        with standby_for(None):
            text, _ = await client.summarize(system_prompt="s", user_prompt="u")
            assert text == "mini answer"
        budget.reserve.assert_awaited_once_with(StandbyPurpose.ANSWER)
