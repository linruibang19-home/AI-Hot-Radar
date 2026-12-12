"""Replay Chinese follow-ups through planning, evidence loading and answer binding."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from ahr.processing.llm import TokenUsage
from ahr.rag import conversation, service
from ahr.rag.planner import plan, range_from_dates
from ahr.rag.retrieval import ChunkHit

ASKED = datetime(2026, 12, 6, 16, 5, tzinfo=UTC)  # Monday, 00:05 in Shanghai.
THREAD = "00000000-0000-0000-0000-000000000001"
SOURCE = "OpenAI Java SDK Releases"
FIRST_QUESTION = "OpenAI Java SDK 上周有哪些新变化？"


@dataclass(frozen=True)
class Release:
    tag: str
    published_at: datetime
    passage: str
    claim: str

    @property
    def url(self) -> str:
        return f"https://github.com/openai/openai-java/releases/tag/{self.tag}"


RECENT = Release(
    "v4.119.0",
    datetime(2026, 12, 5, 6, 7, tzinfo=UTC),
    "api: group Completions usage and costs by completion window",
    "此版本按 completion window 分组统计 Completions 用量和费用",
)
OLDER = Release(
    "v4.112.0",
    datetime(2026, 11, 23, 21, 50, tzinfo=UTC),
    "add automatic Chat Completions tool runner",
    "此版本增加了自动运行 Chat Completions 工具的功能",
)
# Synthetic row exactly on the interval's exclusive end, ahead of the real hits.
BOUNDARY = Release(
    "boundary-fixture",
    datetime(2026, 12, 6, 16, 0, tzinfo=UTC),
    "This test row belongs to the next week.",
    "",
)
RELEASES = {row.tag: row for row in (BOUNDARY, RECENT, OLDER)}


@pytest.fixture
def replay(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Replace database results and remote calls at the replay boundary."""
    first = plan(FIRST_QUESTION, asked_at=ASKED)
    assert first.time_range is not None
    original_range = (first.time_range.start.isoformat(), first.time_range.end.isoformat())
    connection = MagicMock()
    connection.__enter__.return_value = connection
    cursor = connection.cursor.return_value.__enter__.return_value

    def execute(sql: str, parameters: tuple) -> None:
        if "FROM rag_query q" in sql:
            times = tuple(raw[:10] for raw in original_range) if "left(" in sql else original_range
            cursor.fetchall.return_value = [(FIRST_QUESTION, *times, [SOURCE])]
            assert parameters[0] == THREAD
            return
        rows = [RELEASES[tag] for tag in parameters[-1]]
        if "s.repository" in sql:
            cursor.fetchall.return_value = [
                (row.tag, row.tag, None, SOURCE, "primary", None, row.url) for row in rows
            ]
        elif "left(body_text" in sql:
            cursor.fetchall.return_value = [(row.tag, row.passage) for row in rows]
        else:
            assert "ch.body_text" in sql
            cursor.fetchall.return_value = [
                (
                    row.tag,
                    row.tag,
                    row.passage,
                    row.tag,
                    SOURCE,
                    "primary",
                    row.published_at,
                    row.url,
                    None,
                    1,
                    row.published_at,
                )
                for row in rows
            ]

    def search(*_args, window, **_kwargs) -> list[ChunkHit]:
        return [
            ChunkHit(row.tag, row.tag, 1.0, row.tag, SOURCE, SOURCE, "primary")
            for row in RELEASES.values()
            if window is None or window[0] <= row.published_at < window[1]
        ]

    cursor.execute.side_effect = execute
    monkeypatch.setattr(service.psycopg, "connect", Mock(return_value=connection))
    monkeypatch.setattr(service, "get_settings", lambda: SimpleNamespace(database_url="replay"))
    monkeypatch.setattr(conversation, "cache_client", Mock())
    monkeypatch.setattr(conversation, "get_transcript", AsyncMock(return_value=None))
    monkeypatch.setattr(conversation, "put_transcript", AsyncMock())
    monkeypatch.setattr(conversation, "entity_mentions", Mock(return_value=[]))
    for name in ("dense_search", "sparse_search", "temporal_search"):
        monkeypatch.setattr(service, name, Mock(side_effect=search))
    for name in (
        "resolve_query_entities",
        "expand_vendor_entity_ids",
        "expand_vendor_aliases",
        "entity_names",
    ):
        monkeypatch.setattr(service, name, Mock(return_value=[]))
    monkeypatch.setattr(service, "load_item_metadata", Mock(return_value={}))
    monkeypatch.setattr(service, "expand_parent", Mock(return_value=None))
    monkeypatch.setattr(service, "_record_answer_usage", Mock())
    monkeypatch.setattr(service, "_persist", Mock())
    monkeypatch.setattr(
        service,
        "_from_cache",
        AsyncMock(return_value=(None, service._CacheState(key="replay", fingerprint="replay"))),
    )
    return connection


@pytest.mark.parametrize(
    ("question", "rewrite", "override", "start", "end", "expected"),
    [
        (
            "那它有哪些新变化？",
            "OpenAI Java SDK 最近有哪些新变化？",
            None,
            "2026-11-30",
            "2026-12-07",
            RECENT,
        ),
        (
            "那上个月呢？",
            "OpenAI Java SDK 有什么变化？",
            None,
            "2026-11-01",
            "2026-12-01",
            OLDER,
        ),
        (
            "那上个月呢？",
            "OpenAI Java SDK 有什么变化？",
            (date(2026, 12, 5), date(2026, 12, 5)),
            "2026-12-05",
            "2026-12-06",
            RECENT,
        ),
        (
            "那上周呢？",
            "OpenAI Java SDK 有什么变化？",
            (date(2026, 12, 2), date(2026, 12, 2)),
            "2026-12-02",
            "2026-12-03",
            None,
        ),
    ],
)
async def test_chinese_followup_preserves_evidence_scope(
    replay: MagicMock,
    question: str,
    rewrite: str,
    override: tuple[date, date] | None,
    start: str,
    end: str,
    expected: Release | None,
) -> None:
    async def summarize(
        *, system_prompt: str, user_prompt: str, **_options
    ) -> tuple[str, TokenUsage]:
        if system_prompt == conversation.SYSTEM_PROMPT:
            assert FIRST_QUESTION in user_prompt and SOURCE in user_prompt
            assert question in user_prompt
            return rewrite, TokenUsage()
        assert expected is not None, "empty evidence must not call the answer generator"
        assert expected.passage in user_prompt
        assert all(row.passage not in user_prompt for row in RELEASES.values() if row != expected)
        payload = {
            "answer_markdown": f"{expected.claim} [E1]。",
            "claims": [{"text": expected.claim, "evidence_ids": ["E1"]}],
        }
        return json.dumps(payload, ensure_ascii=False), TokenUsage()

    llm = Mock(
        model_name="offline-replay",
        model_config_version=1,
        summarize=AsyncMock(side_effect=summarize),
    )
    embedder = Mock(embed=AsyncMock(return_value=[[0.1]]))
    answer = await service.answer_question(
        question,
        embedder=embedder,
        reranker=None,
        llm=llm,
        asked_at=ASKED,
        window_override=override,
        conversation_id=THREAD,
        persist=expected is None,
    )

    assert answer.question == question
    assert answer.rewritten_question == rewrite
    assert answer.conversation_id == THREAD
    assert answer.plan is not None and answer.plan.time_range is not None
    wanted = tuple(datetime.fromisoformat(f"{day}T00:00:00+08:00") for day in (start, end))
    assert (answer.plan.time_range.start, answer.plan.time_range.end) == wanted
    embedder.embed.assert_awaited_once_with([rewrite])
    for search in (service.dense_search, service.sparse_search, service.temporal_search):
        assert search.call_args.kwargs["window"] == wanted  # type: ignore[attr-defined]
    assert llm.summarize.await_count == (1 if expected is None else 2)
    if expected is None:
        assert answer.refused and answer.refusal_reason == "检索为空"
        assert answer.metrics["execution"]["reason"] == "no_evidence"
        assert answer.metrics["total_ms"] >= answer.metrics["retrieval_ms"]
        assert not answer.answer_markdown and not answer.citations
        service._persist.assert_called_once_with(replay, answer)  # type: ignore[attr-defined]
        transcript = conversation.put_transcript.await_args.args[2]  # type: ignore[attr-defined]
        assert transcript[-1] == {
            "question": rewrite,
            "citedTitles": [],
            "window": [boundary.isoformat() for boundary in wanted],
        }
    else:
        assert not answer.refused, answer.limitations
        assert expected.claim in answer.answer_markdown
        assert [(row.chunk_id, row.canonical_url, row.excerpt) for row in answer.citations] == [
            (expected.tag, expected.url, expected.passage),
        ]
        assert answer.as_dict()["citations"][0]["url"] == expected.url


async def test_same_question_cannot_replay_across_inherited_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "corpus_fingerprint", Mock(return_value="fixed-corpus"))
    monkeypatch.setattr(service, "cache_client", Mock())
    monkeypatch.setattr(service, "get_answer", AsyncMock(return_value=None))
    monkeypatch.setattr(service, "get_embedding", AsyncMock(return_value=[0.1]))
    monkeypatch.setattr(service, "record", AsyncMock())
    lookup = AsyncMock(return_value=None)
    monkeypatch.setattr(service, "semantic_lookup", lookup)

    async def cache(start: date, end: date) -> service._CacheState:
        _, state = await service._from_cache(
            Mock(),
            "OpenAI Java SDK 有哪些新变化？",
            embedder=Mock(),
            asked_at=ASKED,
            report=AsyncMock(),
            inherited_window=range_from_dates(start, end),
        )
        return state

    november = await cache(date(2026, 11, 1), date(2026, 11, 30))
    december = await cache(date(2026, 12, 1), date(2026, 12, 31))
    november_repeat = await cache(date(2026, 11, 1), date(2026, 11, 30))

    assert november.key == november_repeat.key != december.key
    assert [call.kwargs["fingerprint"] for call in lookup.await_args_list] == [
        november.fingerprint,
        december.fingerprint,
        november.fingerprint,
    ]
    assert november.fingerprint != december.fingerprint
