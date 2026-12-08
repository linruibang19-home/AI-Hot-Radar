from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from ahr.processing.llm import TokenUsage
from ahr.rag import service
from ahr.rag.planner import plan
from ahr.rag.release_evidence import release_candidates, requested_release_version
from ahr.rag.retrieval import ChunkHit

REPOSITORY = "openai/openai-java"
ASKED_AT = datetime(2026, 12, 8, tzinfo=UTC)


@dataclass(frozen=True)
class Release:
    tag: str
    passage: str
    repository: str = REPOSITORY
    source: str = "OpenAI Java SDK Releases"

    @property
    def url(self) -> str:
        return f"https://github.com/{self.repository}/releases/tag/{self.tag}"

    @property
    def source_id(self) -> str:
        return self.repository


# Compact replay of the failure: several older Java releases fill the source
# quota before the requested one, which arrived at rerank position six.
# Positions two and six contain lines from the corresponding official releases.
REPLAY = (
    Release("v4.44.0", "Older SDK release notes."),
    Release("v4.112.0", "add automatic Chat Completions tool runner"),
    Release("v4.46.0", "Older SDK release notes."),
    Release("v4.48.0", "Older SDK release notes."),
    Release("v4.51.0", "Unrelated SDK release.", "openai/openai-python", "OpenAI Python SDK"),
    Release("v4.119.0", "api: group Completions usage and costs by completion window"),
    Release("v4.99999.0", "Unrelated SDK release.", "openai/openai-python", "OpenAI Python SDK"),
)


@pytest.fixture
def replay() -> tuple[MagicMock, list[ChunkHit]]:
    """Replay database rows through the real fact and evidence loaders."""
    hits = [
        ChunkHit(
            f"chunk-{index}",
            f"item-{index}",
            1 / (index + 1),
            release.tag,
            release.source,
            release.source_id,
            "primary",
        )
        for index, release in enumerate(REPLAY)
    ]
    facts = {
        hit.chunk_id: (
            hit.chunk_id,
            hit.content_item_id,
            None,
            release.source_id,
            "primary",
            release.repository,
            release.url,
        )
        for hit, release in zip(hits, REPLAY, strict=True)
    }
    passages = {
        hit.chunk_id: (
            hit.chunk_id,
            hit.content_item_id,
            release.passage,
            release.tag,
            release.source,
            "primary",
            ASKED_AT,
            release.url,
            None,
            1,
            ASKED_AT,
        )
        for hit, release in zip(hits, REPLAY, strict=True)
    }
    connection = MagicMock()
    connection.__enter__.return_value = connection
    cursor = connection.cursor.return_value.__enter__.return_value

    def execute(sql: str, parameters: tuple[list[str]] | tuple[int, list[str]]) -> None:
        if "left(body_text" in sql:
            keys = parameters[-1]
            cursor.fetchall.return_value = [(key, passages[key][2]) for key in keys]
            return
        rows = facts if "s.repository" in sql else passages
        cursor.fetchall.return_value = [rows[key] for key in parameters[-1]]

    cursor.execute.side_effect = execute
    return connection, hits


def test_replay_reproduces_the_old_source_limit(replay: tuple[MagicMock, list[ChunkHit]]) -> None:
    connection, hits = replay
    ordinary, stats = service.select_evidence(connection, hits)
    assert hits[5].chunk_id not in ordinary
    assert hits[1].chunk_id in ordinary
    assert sum(hits[index].chunk_id in ordinary for index in (0, 1, 2, 3, 5)) == 3
    assert stats["source_capped"] == 2


@pytest.mark.parametrize(
    ("question", "target_index"),
    [
        ("站内收录的 OpenAI Java SDK v4.119.0 有哪些更新？请引用发布来源。", 5),
        ("openai/openai-java 4.112.0 release notes", 1),
        ("OpenAI Java SDK v4.99999.0 有哪些更新？", None),
    ],
)
@pytest.mark.asyncio
async def test_exact_release_replay_through_answer_service(
    monkeypatch: pytest.MonkeyPatch,
    replay: tuple[MagicMock, list[ChunkHit]],
    question: str,
    target_index: int | None,
) -> None:
    connection, hits = replay
    monkeypatch.setattr(service.psycopg, "connect", Mock(return_value=connection))
    monkeypatch.setattr(service, "get_settings", lambda: SimpleNamespace(database_url="fixture"))
    monkeypatch.setattr(service, "expand_parent", Mock(return_value=None))
    monkeypatch.setattr(service, "_record_answer_usage", Mock())
    monkeypatch.setattr(
        service,
        "_from_cache",
        AsyncMock(return_value=(None, service._CacheState(key="fixture", fingerprint="fixture"))),
    )
    monkeypatch.setattr(
        service,
        "retrieve",
        AsyncMock(return_value=(hits, plan(question, asked_at=ASKED_AT), {"stages_ms": {}})),
    )

    llm = MagicMock()
    llm.model_name = "offline-replay"
    llm.model_config_version = 1
    llm.summarize = AsyncMock()
    if target_index is not None:
        release = REPLAY[target_index]
        llm.summarize.return_value = (
            json.dumps(
                {
                    "answer_markdown": f"{release.passage} [E1]",
                    "claims": [{"text": release.passage, "evidence_ids": ["E1"]}],
                }
            ),
            TokenUsage(),
        )

    answer = await service.answer_question(
        question, embedder=Mock(), reranker=None, llm=llm, asked_at=ASKED_AT, persist=False
    )
    if target_index is None:
        assert answer.refused
        assert answer.refusal_reason == "缺少目标版本的官方证据"
        assert answer.metrics["refusal_cause"] == "missing_exact_release_evidence"
        assert not answer.citations
        llm.summarize.assert_not_awaited()
    else:
        assert not answer.refused, answer.limitations
        assert [citation.canonical_url for citation in answer.citations] == [release.url]
        assert [citation.chunk_id for citation in answer.citations] == [hits[target_index].chunk_id]
        prompt = llm.summarize.await_args.kwargs["user_prompt"]
        assert release.passage in prompt
        assert all(other.passage not in prompt for other in REPLAY if other != release)


@pytest.mark.parametrize(
    ("question", "version"),
    [
        ("OpenAI Java SDK 4.119.0 的更新", "4.119.0"),
        ("What changed in openai/openai-java v4.119.0?", "4.119.0"),
        ("What's new in openai/openai-java v4.119.0-rc.1?", "4.119.0-rc.1"),
        ("OpenAI Java SDK v4.119.0 和 v4.112.0 的改动对比", None),
        ("What changed since v4.119.0?", None),
        ("OpenAI Java SDK v4.119.0 是否兼容 Android？", None),
        ("OpenAI Java SDK 更新 v4.119.0.1？", None),
    ],
)
def test_exact_version_is_scoped(question: str, version: str | None) -> None:
    assert requested_release_version(question) == version


@pytest.mark.parametrize(
    "tag_url",
    [
        "https://github.com/openai/openai-java/releases/tag/v4.119.0-rc.1",
        "https://github.com/elsewhere/openai-java/releases/tag/v4.119.0",
        "https://example.org/openai/openai-java/releases/tag/v4.119.0",
    ],
)
def test_target_requires_the_registered_repository_and_exact_tag(
    replay: tuple[MagicMock, list[ChunkHit]], tag_url: str
) -> None:
    connection, hits = replay
    facts = service.load_chunk_facts(connection, [hit.chunk_id for hit in hits])
    target_id = hits[5].chunk_id
    facts[target_id] = replace(facts[target_id], canonical_url=tag_url)
    assert release_candidates("OpenAI Java SDK v4.119.0 的更新", "4.119.0", hits, facts) == []


@pytest.mark.asyncio
async def test_versioned_answer_does_not_replay_or_seed_semantic_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    question = "OpenAI Java SDK v4.119.0 有哪些更新？"
    lookup = AsyncMock(return_value=None)
    remember = AsyncMock()
    exact = AsyncMock(return_value=None)
    write = AsyncMock()
    monkeypatch.setattr(service, "corpus_fingerprint", Mock(return_value="corpus"))
    monkeypatch.setattr(service, "cache_client", Mock())
    monkeypatch.setattr(service, "get_answer", exact)
    monkeypatch.setattr(service, "get_embedding", AsyncMock(return_value=[0.1]))
    monkeypatch.setattr(service, "record", AsyncMock())
    monkeypatch.setattr(service, "semantic_lookup", lookup)
    monkeypatch.setattr(service, "semantic_remember", remember)
    monkeypatch.setattr(service, "put_answer", write)

    _, state = await service._from_cache(
        Mock(), question, embedder=Mock(), asked_at=ASKED_AT, report=AsyncMock()
    )
    await service._store_in_cache(service.Answer(question, "Test", []), state)
    exact.assert_awaited_once()
    write.assert_awaited_once()
    lookup.assert_not_awaited()
    remember.assert_not_awaited()
