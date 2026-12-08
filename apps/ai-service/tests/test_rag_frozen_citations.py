"""RAG publication replay with frozen official passages and hand-checked anchors."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
import yaml

from ahr.processing.llm import TokenUsage
from ahr.rag import service
from ahr.rag.planner import plan
from ahr.rag.retrieval import ChunkHit
from ahr.rag.sentence_support import cited_sentences

FIXTURE = Path(__file__).resolve().parents[3] / "data/golden/frozen-citations/2026-12-08.yaml"
SUITE = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
PASSAGES = SUITE["passages"]
CASES = SUITE["cases"]


def test_frozen_cases_are_balanced_and_refer_to_available_original_passages() -> None:
    assert len({case["id"] for case in CASES}) == len(CASES)
    counts = Counter((case["category"], bool(case["expected_passages"])) for case in CASES)
    assert counts == {
        (category, answerable): 2
        for category in ("joint", "unit", "bilingual")
        for answerable in (True, False)
    }
    pairs = Counter((case["pair"], bool(case["expected_passages"])) for case in CASES)
    assert set(pairs.values()) == {1} and len(pairs) == len(CASES)
    assert {p for pair, _ in pairs for p in ((pair, True), (pair, False))} == set(pairs)
    for case in CASES:
        assert case["retrieved"] and set(case["retrieved"]) <= PASSAGES.keys()
        assert set(case["expected_passages"]) <= set(case["retrieved"])


async def replay(monkeypatch: pytest.MonkeyPatch, case: dict) -> service.Answer:
    passage_ids = case["retrieved"]
    asked_at = SUITE["asked_at"]
    question = case["question"]
    connection = MagicMock()
    connection.__enter__.return_value = connection
    cursor = connection.cursor.return_value.__enter__.return_value

    def execute(sql: str, parameters: tuple) -> None:
        rows = [(key, PASSAGES[key]) for key in parameters[-1]]
        if "left(body_text" in sql:
            cursor.fetchall.return_value = [(key, row["text"]) for key, row in rows]
        elif "s.repository" in sql:
            cursor.fetchall.return_value = [
                (key, key, None, row["url"], "primary", None, row["url"]) for key, row in rows
            ]
        else:
            assert "ch.body_text" in sql
            cursor.fetchall.return_value = [
                (
                    key,
                    key,
                    row["text"],
                    row["title"],
                    row["title"],
                    "primary",
                    row.get("published_at"),
                    row["url"],
                    None,
                    1,
                    asked_at,
                )
                for key, row in rows
            ]

    cursor.execute.side_effect = execute
    monkeypatch.setattr(service.psycopg, "connect", Mock(return_value=connection))
    monkeypatch.setattr(service, "get_settings", lambda: SimpleNamespace(database_url="fixture"))
    monkeypatch.setattr(service, "_record_answer_usage", Mock())
    monkeypatch.setattr(service, "expand_parent", Mock(return_value=None))
    monkeypatch.setattr(
        service,
        "_from_cache",
        AsyncMock(return_value=(None, service._CacheState(key="frozen", fingerprint=SUITE["id"]))),
    )
    hits = [
        ChunkHit(key, key, 1.0, PASSAGES[key]["title"], "Official documentation", key, "primary")
        for key in passage_ids
    ]
    monkeypatch.setattr(
        service,
        "retrieve",
        AsyncMock(return_value=(hits, plan(question, asked_at=asked_at), {"stages_ms": {}})),
    )

    async def summarize(*, user_prompt: str, **_kwargs) -> tuple[str, TokenUsage]:
        for key, row in PASSAGES.items():
            excerpt = json.dumps(row["text"], ensure_ascii=False)[1:-1]
            assert (excerpt in user_prompt) is (key in passage_ids)
        # Freeze an overconfident judge too. This exercises the server's
        # deterministic checks even when every model signal says "supported".
        if "候选答案 JSON：" in user_prompt:
            return '{"verdict":"ok"}', TokenUsage()
        ids = [f"E{number}" for number in range(1, len(hits) + 1)]
        markers = "".join(f"[{label}]" for label in ids)
        return (
            json.dumps(
                {
                    "answer_markdown": f"{case['draft']} {markers}。",
                    "claims": [{"text": case["draft"], "evidence_ids": ids}],
                },
                ensure_ascii=False,
            ),
            TokenUsage(),
        )

    async def rank(_query: str, documents: list[str], *, top_n: int):
        return [(index, 0.95) for index in range(min(top_n, len(documents)))]

    return await service.answer_question(
        question,
        embedder=Mock(),
        reranker=Mock(rerank=AsyncMock(side_effect=rank)),
        llm=Mock(
            model_name="offline-fixture",
            model_config_version=1,
            summarize=AsyncMock(side_effect=summarize),
        ),
        asked_at=asked_at,
        persist=False,
    )


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
async def test_frozen_publication(case: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    answer = await replay(monkeypatch, case)
    expected = set(case["expected_passages"])
    citations = {citation.number: citation for citation in answer.citations}
    supported = [
        (
            sentence.text.rstrip("。"),
            {citations[number].chunk_id for number in sentence.numbers},
        )
        for sentence in cited_sentences(answer.answer_markdown)
    ]
    missed_block = (not expected and (not answer.refused or bool(answer.citations))) or any(
        claim != case["draft"] or passages != expected for claim, passages in supported
    )
    false_refusal = bool(expected) and answer.refused
    missing_claim = bool(expected) and not supported
    result = {
        "case_id": case["id"],
        "missed_block": missed_block,
        "false_refusal": false_refusal,
        "missing_claim": missing_claim,
        "refusal_cause": answer.metrics.get("refusal_cause"),
        "cited_passages": [citation.chunk_id for citation in answer.citations],
    }
    print(json.dumps(result, ensure_ascii=False))
    assert not missed_block and not false_refusal and not missing_claim, result
    if not expected:
        assert not answer.answer_markdown and answer.refusal_reason
    for citation in answer.citations:
        assert citation.canonical_url == PASSAGES[citation.chunk_id]["url"]
        assert citation.excerpt == PASSAGES[citation.chunk_id]["text"]
