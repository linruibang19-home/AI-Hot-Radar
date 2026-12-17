"""P6. Prove the event loop can serve progress while reads are still in flight."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from ahr.rag import service
from ahr.rag.answer import Answer, Evidence


async def test_retrieval_keeps_order_but_does_not_block_sse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = object()
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    owner = threading.get_ident()
    stages: list[str] = []
    reads: list[str] = []

    async def report(name: str, _: dict[str, Any]) -> None:
        assert threading.get_ident() == owner
        stages.append(name)

    def install(name: str, result: Any) -> None:
        def query(conn: object, *args: Any, **kwargs: Any) -> Any:
            assert conn is connection
            assert threading.get_ident() != owner
            reads.append(name)
            if name == "sparse_search":
                assert kwargs["entity_terms"] == ["智谱", "GLM"]
                loop.call_soon_threadsafe(entered.set)
                assert release.wait(timeout=3)
            if name == "temporal_search":
                assert kwargs["entity_ids"] == frozenset({"vendor", "model"})
            return result

        monkeypatch.setattr(service, name, query)

    expected = {
        "dense_search": [],
        "resolve_query_entities": frozenset({"vendor"}),
        "expand_vendor_entity_ids": frozenset({"vendor", "model"}),
        "expand_vendor_aliases": ["GLM"],
        "entity_names": ["智谱"],
        "sparse_search": [],
        "temporal_search": [],
        "load_item_metadata": {},
    }
    for name, result in expected.items():
        install(name, result)
    task = asyncio.create_task(
        service.retrieve(
            connection,
            "最近智谱有什么动态？",
            embedder=Mock(),
            query_vector=[0.1],
            reranker=None,
            asked_at=datetime(2026, 12, 17, tzinfo=UTC),
            window_override=(date(2026, 12, 10), date(2026, 12, 17)),
            on_stage=report,
        )
    )
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert stages == ["plan", "embed", "dense"]
        assert not task.done()
    finally:
        release.set()
        hits, _, metrics = await task
    assert hits == []
    assert reads == list(expected)
    assert stages == ["plan", "embed", "dense", "sparse", "temporal", "fuse", "rerank"]
    assert list(metrics["stages_ms"]) == stages


@pytest.mark.parametrize("cancel_fails", [False, True])
async def test_cancellation_drains_read_before_connection_exit(cancel_fails: bool) -> None:
    entered = asyncio.Event()
    cancelling = asyncio.Event()
    release = threading.Event()
    closed = threading.Event()
    loop = asyncio.get_running_loop()

    def read() -> None:
        loop.call_soon_threadsafe(entered.set)
        try:
            assert release.wait(timeout=3)
            raise RuntimeError("cancelled read")
        finally:
            closed.set()

    def cancel_safe(*, timeout: float) -> None:
        assert 0 < timeout <= 2
        loop.call_soon_threadsafe(cancelling.set)
        if cancel_fails:
            raise RuntimeError("cancel connection unavailable")

    conn = SimpleNamespace(cancel_safe=cancel_safe)
    task = asyncio.create_task(service._db_read(conn, read))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        await asyncio.wait_for(cancelling.wait(), 2)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed.is_set()


async def test_worker_failure_propagates_unchanged() -> None:
    conn = Mock()
    error = RuntimeError("read failed")
    with pytest.raises(RuntimeError) as raised:
        await service._db_read(conn, Mock(side_effect=error))
    assert raised.value is error
    conn.cancel_safe.assert_not_called()


@pytest.mark.parametrize("known", [True, False])
async def test_stream_offsets_wait_for_a_resolved_citation(
    monkeypatch: pytest.MonkeyPatch, known: bool
) -> None:
    now = 0.0
    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=lambda: now))
    chunks: list[str] = []
    timings: dict[str, int] = {}

    async def stream(**_: Any) -> AsyncIterator[str]:
        nonlocal now
        for piece in (" ", '{"answer_markdown":"结果', "[E", "2]" if known else "9]", '。"}'):
            now += 0.25
            yield piece

    async def collect(text: str) -> None:
        chunks.append(text)

    await service._generate(
        SimpleNamespace(stream_summarize=stream),
        system_prompt="system",
        user_prompt="question",
        evidence=[Evidence(2, "chunk", "item", "title", "source", "primary", None, "", "text")],
        on_delta=collect,
        timing_ms=timings,
    )
    assert timings["generation_first_content"] == 500
    if known:
        assert timings["generation_first_draft"] == 1000
        assert "".join(chunks) == "结果[1]。"
    else:
        assert "generation_first_draft" not in timings
        assert chunks == []


@pytest.mark.parametrize("outcome", ["exact", "semantic"])
def test_reuse_never_charges_original_substage_times(outcome: str) -> None:
    answer = Answer("question", "answer", [])
    answer.metrics = {
        "cache": {"outcome": outcome},
        "timing_ms": {"generation_first_draft": 8000, "numeric_first": 15000},
        "stage_tokens": {"generate": {"completion": 20}},
        "numeric_audit": {"ms": 15000, "status": "passed"},
    }
    service._finish(answer, service.time.monotonic(), service.RetrievalTrace())
    assert "timing_ms" not in answer.metrics
    assert "stage_tokens" not in answer.metrics
    assert answer.metrics["numeric_audit"] == {"status": "passed"}
    assert answer.metrics["execution"]["status"] == "cached"


async def test_prepare_is_delivered_before_opening_the_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue: asyncio.Queue[str] = asyncio.Queue()
    connect = Mock(side_effect=AssertionError("unexpected connection"))
    monkeypatch.setattr(service.psycopg, "connect", connect)
    monkeypatch.setattr(service, "get_settings", lambda: SimpleNamespace(database_url="fixture"))

    async def report(name: str, detail: dict[str, Any]) -> None:
        await queue.put(name)

    task = asyncio.create_task(
        service.answer_question(
            "问题", embedder=Mock(), reranker=None, llm=Mock(), on_stage=report, persist=False
        )
    )
    try:
        async with asyncio.timeout(2):
            assert await queue.get() == "prepare"
        connect.assert_not_called()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
