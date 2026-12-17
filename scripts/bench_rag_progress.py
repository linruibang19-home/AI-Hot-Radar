"""Offline RAG progress replay for a fixed schedule of synchronous reads.

Run with the target revision's apps/ai-service/src on PYTHONPATH. No server,
credentials, sockets or database. Exercise the real retrieve() and SSE queue;
substitute only the data sources and the work after retrieval. Times measure
delivery to the stream consumer, not insertion into an unbounded queue.
"""

from __future__ import annotations

import asyncio
import json
import statistics
import time
from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, patch

from starlette.requests import Request

from ahr.rag import api, service
from ahr.rag.answer import Answer

READ_MS = {"dense": 40, "sparse": 80, "temporal": 20}
MODEL_MS = {"generate": 60, "numeric_audit": 80, "support": 10}
STAGES = ["plan", "embed", *READ_MS, "fuse", "rerank", *MODEL_MS, "answer"]


def slow_read(name):
    def read(*args, **kwargs):
        time.sleep(READ_MS[name] / 1000)
        return []

    return read


async def replay(question, *, on_stage, **kwargs):
    await service.retrieve(
        object(),
        question,
        embedder=None,  # A precomputed query vector bypasses the provider.
        query_vector=[0.1],
        reranker=None,
        asked_at=datetime(2026, 12, 17, tzinfo=UTC),
        window_override=(date(2026, 12, 10), date(2026, 12, 17)),
        on_stage=on_stage,
    )
    for name, ms in MODEL_MS.items():
        await asyncio.sleep(ms / 1000)
        await on_stage(name, {"ms": ms})
    return Answer(question, "fixture", [])


async def sample(concurrency):
    responses = [
        await api.ask_stream(
            api.AskRequest(question="最近有什么动态？"),
            Request({"type": "http", "headers": []}),
        )
        for _ in range(concurrency)
    ]

    async def consume(response):
        events = {}
        async for frame in response.body_iterator:
            event, data = frame.splitlines()[:2]
            name = "answer" if event == "event: answer" else json.loads(data[6:])["stage"]
            assert name not in events
            events[name] = (time.perf_counter() - started) * 1000
        assert list(events) == STAGES
        return events

    started = time.perf_counter()
    rows = await asyncio.gather(*(consume(resp) for resp in responses))
    # Measure the last concurrent reader to receive each event.
    return {name: round(max(row[name] for row in rows), 2) for name in STAGES}


async def main():
    with (
        patch.object(api, "_enforce_quota", AsyncMock(return_value=None)),
        patch.object(api, "_preflight", return_value=(None, None, None)),
        patch.object(api, "_answer", replay),
        patch.multiple(
            service,
            dense_search=slow_read("dense"),
            sparse_search=slow_read("sparse"),
            temporal_search=slow_read("temporal"),
            resolve_query_entities=lambda *_: frozenset(),
            expand_vendor_entity_ids=lambda *_: frozenset(),
            expand_vendor_aliases=lambda *_: [],
            entity_names=lambda *_: [],
            load_item_metadata=lambda *_: {},
        ),
    ):
        await sample(2)
        for concurrency in (1, 2):
            rows = [await sample(concurrency) for _ in range(7)]
            print(
                json.dumps(
                    {
                        "concurrency": concurrency,
                        "median_arrival_ms": {
                            key: statistics.median(row[key] for row in rows) for key in STAGES
                        },
                        "runs": rows,
                    }
                ),
                flush=True,
            )


if __name__ == "__main__":
    asyncio.run(main())
