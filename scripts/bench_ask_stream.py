"""Offline SSE transport comparison, no DB, HTTP calls or application server.

Run with apps/ai-service/src on PYTHONPATH (Python 3.12). This is a controlled
delay replay. Only preflight/client setup, framing and delivery are measured.
"""

import asyncio
import json
import os
import statistics
import time
from unittest.mock import AsyncMock, patch

from starlette.requests import Request

from ahr.rag import api

# Fixed stage budgets in ms, based on two December 17 traces. Residual time
# includes e.g. preparation and persistence. It is not a separate model call.
CASES = {"question": (1133, 2181, 138, 3917), "followup": (1137, 7871, 112, 11313)}


class Result:
    def as_dict(self):
        return {"answerMarkdown": "offline fixture"}


async def sample(timings):
    retrieve, generate, support, total = timings
    started = time.perf_counter()
    opened = 0.0

    async def replay(question, *, on_stage, **kwargs):
        nonlocal opened
        opened = time.perf_counter()
        await on_stage("plan", {"ms": 0})
        await asyncio.sleep(retrieve / 1000)
        await on_stage("generate", {"started": True})
        await asyncio.sleep(generate / 1000)
        await asyncio.sleep(support / 1000)
        await on_stage("support", {"ms": support})
        await asyncio.sleep((total - retrieve - generate - support) / 1000)
        return Result()

    with patch.object(api, "answer_question", replay):
        response = await api.ask_stream(
            api.AskRequest(question="离线回放"), Request({"type": "http", "headers": []})
        )
        arrivals = []
        events = []
        async for frame in response.body_iterator:
            events.append(frame.splitlines()[0])
            arrivals.append(round((time.perf_counter() - started) * 1000, 1))
        assert events == ["event: stage"] * 3 + ["event: answer"]
        return [round((opened - started) * 1000, 1), arrivals[0], arrivals[-1]]


async def main():
    env = {"NO_PROXY": "*"}  # Never inherit host or OS proxy transports.
    for prefix in ("LLM", "EMBEDDING", "RERANKER"):
        env[prefix + "_BASE_URL"] = "https://offline.invalid"
        env[prefix + "_API_KEY"] = "fixture"
        env[prefix + "_MODEL"] = "fixture"
    with (
        patch.dict(os.environ, env, clear=True),
        patch.object(api, "_enforce_quota", AsyncMock(return_value=None)),
        patch.object(api, "_enforce_spend", lambda: None),
    ):
        await sample((0, 0, 0, 0))
        for name, timings in CASES.items():
            rows = [await sample(timings) for _ in range(3)]
            print(
                json.dumps(
                    {
                        "case": name,
                        "fixed_ms": timings,
                        "setup_first_event_final_ms": rows,
                        "median": [statistics.median(col) for col in zip(*rows, strict=True)],
                    }
                ),
                flush=True,
            )


if __name__ == "__main__":
    asyncio.run(main())
