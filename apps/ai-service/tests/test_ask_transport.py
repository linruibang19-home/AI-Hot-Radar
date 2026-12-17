"""Offline only. No DB, provider or Redis traffic."""

import asyncio
import ssl
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import HTTPException
from starlette.requests import Request

from ahr.provider_http import answer_transport, provider_verify
from ahr.rag import api


@pytest.mark.parametrize("stream", [True, False])
async def test_one_snapshot_and_one_trust_store_per_request(monkeypatch, stream):
    monkeypatch.setattr(api, "_enforce_quota", AsyncMock())
    monkeypatch.setattr(api, "_enforce_spend", lambda: None)
    for key in ("DATABASE_URL", "POSTGRES_PASSWORD", "LLM_DEEPSEEK_FALLBACK_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    for prefix in ("LLM", "EMBEDDING", "RERANKER"):
        monkeypatch.setenv(prefix + "_BASE_URL", "https://offline.invalid")
        monkeypatch.setenv(prefix + "_API_KEY", "fixture")
        monkeypatch.setenv(prefix + "_MODEL", "fixture")
    clients = Mock(wraps=api._clients)
    monkeypatch.setattr(api, "_clients", clients)
    original = httpx.AsyncClient
    transports = []

    def make_client(**kwargs):
        assert kwargs["verify"] is provider_verify()
        assert kwargs["verify"].verify_mode == ssl.CERT_REQUIRED
        assert kwargs["verify"].check_hostname
        client = original(**kwargs)
        transports.append(client)
        return client

    monkeypatch.setattr(httpx, "AsyncClient", make_client)

    async def answer(question, **kwargs):
        assert len({id(c) for c in transports}) == 3
        assert all(not c.is_closed for c in transports)
        return Mock(as_dict=lambda: {"question": question})

    monkeypatch.setattr(api, "answer_question", answer)
    req = api.AskRequest(question="离线验收")
    http = Request({"type": "http", "headers": []})
    if stream:
        response = await api.ask_stream(req, http)
        frames = [frame async for frame in response.body_iterator]
        assert len(frames) == 1 and frames[0].startswith("event: answer")
    else:
        assert await api.ask(req, http) == {"question": req.question}
    clients.assert_called_once()
    assert all(c.is_closed for c in transports)
    assert provider_verify() is True


async def test_concurrent_requests_reset_context_even_on_error():
    async def enter():
        with pytest.raises(ValueError, match="offline"):
            async with answer_transport():
                ctx = provider_verify()
                await asyncio.sleep(0)
                assert provider_verify() is ctx
                raise ValueError("offline")
        assert provider_verify() is True
        return ctx

    first, second = await asyncio.gather(enter(), enter())
    assert first is not second


async def test_preflight_failure_is_a_503_before_stream(monkeypatch):
    monkeypatch.setattr(api, "_enforce_quota", AsyncMock())
    monkeypatch.setattr(api, "_enforce_spend", lambda: None)
    monkeypatch.setattr(api, "_clients", Mock(side_effect=HTTPException(503)))
    with pytest.raises(HTTPException) as exc:
        await api.ask_stream(
            api.AskRequest(question="离线验收"), Request({"type": "http", "headers": []})
        )
    assert exc.value.status_code == 503
