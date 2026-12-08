"""Paired, deterministic replays of original release passages and near misses."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from ahr.processing.llm import TokenUsage
from ahr.rag import service
from ahr.rag.parent import ParentBlock
from ahr.rag.planner import plan
from ahr.rag.retrieval import ChunkHit
from ahr.rag.sentence_support import cited_sentences

ASKED_AT = datetime(2026, 12, 8, 1, tzinfo=UTC)


@dataclass(frozen=True)
class Passage:
    id: str
    repo: str
    tag: str
    published: datetime
    text: str

    @property
    def url(self) -> str:
        return f"https://github.com/{self.repo}/releases/tag/{self.tag}"


@dataclass(frozen=True)
class Replay:
    question: str
    claim: str
    direct: Passage
    weak: Passage


JAVA = Replay(
    "OpenAI Java SDK v4.119.0 按什么维度分组统计 Completions 的用量和费用？",
    "OpenAI Java SDK v4.119.0 按 completion window 分组统计用量和费用",
    Passage(
        "java-window",
        "openai/openai-java",
        "v4.119.0",
        datetime(2026, 12, 5, 6, 7, tzinfo=UTC),
        "api: group Completions usage and costs by completion window",
    ),
    Passage(
        "java-runner",
        "openai/openai-java",
        "v4.112.0",
        datetime(2026, 11, 23, 21, 50, tzinfo=UTC),
        "add automatic Chat Completions tool runner",
    ),
)
PYTHON = Replay(
    "OpenAI Python SDK v2.9.0 的更新说明提到哪个用于压缩 Responses 的接口？",
    "OpenAI Python SDK v2.9.0 的发布说明列出 responses/compact 接口",
    Passage(
        "python-compact",
        "openai/openai-python",
        "v2.9.0",
        datetime(2025, 12, 4, 18, 14, tzinfo=UTC),
        "api: gpt-5.1-codex-max and responses/compact",
    ),
    Passage(
        "python-streaming",
        "openai/openai-python",
        "v2.9.0",
        datetime(2025, 12, 4, 18, 14, tzinfo=UTC),
        "ensure streams are always closed",
    ),
)


async def _replay(
    monkeypatch: pytest.MonkeyPatch,
    pair: Replay,
    *,
    has_direct: bool,
    draft_asserts: bool,
    weak_score: float = 0.12,
) -> service.Answer:
    # Python's weak paragraph is in the same official release. Keep the same
    # hit in both arms and only expose the supporting sibling in the positive arm.
    same_release = pair.weak.url == pair.direct.url
    hit = pair.direct if has_direct and not same_release else pair.weak
    parent_passages = (pair.direct, hit) if has_direct and same_release else (hit,)
    by_id = {passage.id: passage for passage in parent_passages}
    parent_text = "\n\n".join(passage.text for passage in parent_passages)
    connection = MagicMock()
    connection.__enter__.return_value = connection
    monkeypatch.setattr(service.psycopg, "connect", Mock(return_value=connection))
    monkeypatch.setattr(service, "get_settings", lambda: SimpleNamespace(database_url="fixture"))
    monkeypatch.setattr(
        service,
        "_from_cache",
        AsyncMock(return_value=(None, service._CacheState("replay", "test"))),
    )
    monkeypatch.setattr(
        service,
        "retrieve",
        AsyncMock(
            return_value=(
                [ChunkHit(hit.id, hit.url, 1, hit.tag, hit.repo, hit.repo, "primary")],
                plan(pair.question, asked_at=ASKED_AT),
                {"stages_ms": {}},
            ),
        ),
    )
    cursor = connection.cursor.return_value.__enter__.return_value

    def execute(sql: str, parameters: tuple) -> None:
        rows = [by_id[chunk_id] for chunk_id in parameters[-1]]
        if "left(body_text" in sql:
            cursor.fetchall.return_value = [(row.id, row.text) for row in rows]
        elif "s.repository" in sql:
            cursor.fetchall.return_value = [
                (row.id, row.url, None, row.repo, "primary", row.repo, row.url) for row in rows
            ]
        else:
            assert "ch.body_text" in sql
            cursor.fetchall.return_value = [
                (
                    row.id,
                    row.url,
                    row.text,
                    row.tag,
                    row.repo,
                    "primary",
                    row.published,
                    row.url,
                    None,
                    1,
                    row.published,
                )
                for row in rows
            ]

    cursor.execute.side_effect = execute
    monkeypatch.setattr(
        service,
        "expand_parent",
        Mock(
            return_value=ParentBlock(
                hit.id,
                hit.url,
                "document",
                parent_text,
                64,
                tuple(by_id),
                tuple(p.text for p in parent_passages),
            )
        ),
    )
    monkeypatch.setattr(service, "_record_answer_usage", Mock())

    async def summarize(*, user_prompt: str, **_kwargs) -> tuple[str, TokenUsage]:
        assert hit.text in user_prompt
        assert (pair.direct.text in user_prompt) is has_direct
        raw = {
            "answer_markdown": f"{pair.claim} [E1]。" if draft_asserts else "",
            "claims": [{"text": pair.claim, "evidence_ids": ["E1"]}] if draft_asserts else [],
        }
        return json.dumps(raw, ensure_ascii=False), TokenUsage()

    async def score(query: str, documents: list[str], *, top_n: int):
        assert pair.claim in query
        ranked = [
            (index, 0.92 if pair.direct.text in text else weak_score)
            for index, text in enumerate(documents)
        ]
        return sorted(ranked, key=lambda item: item[1], reverse=True)[:top_n]

    return await service.answer_question(
        pair.question,
        embedder=Mock(),
        reranker=Mock(rerank=AsyncMock(side_effect=score)),
        llm=Mock(
            model_name="offline-replay",
            model_config_version=1,
            summarize=AsyncMock(side_effect=summarize),
        ),
        asked_at=ASKED_AT,
        persist=False,
    )


def _audit(pair: Replay, answer: service.Answer, *, has_direct: bool) -> dict[str, object]:
    # Independent human labels above. Reranker scores, title and URL alone
    # are insufficient: Python's weak passage is from the same canonical URL.
    citations = {citation.number: citation for citation in answer.citations}
    unsupported = [
        (sentence.text, citations[number].chunk_id)
        for sentence in cited_sentences(answer.answer_markdown)
        for number in sentence.numbers
        if (
            not has_direct
            or sentence.text.rstrip("。") != pair.claim
            or citations[number].chunk_id != pair.direct.id
            or citations[number].canonical_url != pair.direct.url
            or citations[number].excerpt != pair.direct.text
        )
    ]
    return {
        "false_refusal": has_direct and answer.refused,
        "unsupported_citations": unsupported,
        "refusal_cause": answer.metrics.get("refusal_cause"),
    }


@pytest.mark.parametrize("pair", [JAVA, PYTHON], ids=["java-other-version", "python-same-release"])
@pytest.mark.parametrize("has_direct", [True, False], ids=["direct", "weak-only"])
async def test_same_question_with_and_without_supporting_original_passage(
    monkeypatch: pytest.MonkeyPatch,
    pair: Replay,
    has_direct: bool,
) -> None:
    answer = await _replay(monkeypatch, pair, has_direct=has_direct, draft_asserts=True)
    assert _audit(pair, answer, has_direct=has_direct) == {
        "false_refusal": False,
        "unsupported_citations": [],
        "refusal_cause": None if has_direct else "all_citations_unsupported",
    }
    if has_direct:
        assert [citation.chunk_id for citation in answer.citations] == [pair.direct.id]
        assert pair.claim in answer.answer_markdown
    else:
        assert answer.refused and answer.refusal_reason
        assert not answer.citations
        assert pair.claim not in answer.answer_markdown
        assert answer.metrics["evidence"] == 1
        assert answer.metrics["support_dropped"] == 1


async def test_model_abstention_with_only_weak_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer = await _replay(monkeypatch, PYTHON, has_direct=False, draft_asserts=False)
    assert answer.refused and not answer.citations
    assert answer.metrics["refusal_cause"] == "model_declined"


async def test_audit_distinguishes_false_refusal_from_bad_citation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    declined = await _replay(monkeypatch, PYTHON, has_direct=True, draft_asserts=False)
    assert _audit(PYTHON, declined, has_direct=True) == {
        "false_refusal": True,
        "unsupported_citations": [],
        "refusal_cause": "model_declined",
    }

    mis_scored = await _replay(
        monkeypatch, PYTHON, has_direct=False, draft_asserts=True, weak_score=0.92
    )
    assert _audit(PYTHON, mis_scored, has_direct=False) == {
        "false_refusal": False,
        "unsupported_citations": [(PYTHON.claim + "。", PYTHON.weak.id)],
        "refusal_cause": None,
    }
