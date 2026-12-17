"""Share only the HTTPX trust store during one answer, never clients or credentials."""

from __future__ import annotations

import asyncio
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar

import httpx

_verify: ContextVar[ssl.SSLContext | bool] = ContextVar("provider_verify", default=True)


def provider_verify() -> ssl.SSLContext | bool:
    # Outside an answer HTTPX keeps its usual per-client defaults.
    return _verify.get()


@asynccontextmanager
async def answer_transport() -> AsyncIterator[None]:
    # Disk I/O and certificate parsing are synchronous. Use HTTPX's own defaults,
    # including custom CA environment settings. Rotate on the next request.
    context = await asyncio.to_thread(httpx.create_ssl_context)
    token = _verify.set(context)
    try:
        yield
    finally:
        _verify.reset(token)
