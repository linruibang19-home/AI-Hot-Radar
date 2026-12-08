"""Two official releases plus a distractor from the other entity."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from ahr.processing.llm import TokenUsage
from ahr.rag import service
from ahr.rag.conversation import Turn, resolve_entity_followup
from ahr.rag.retrieval import ChunkHit

NOW = datetime(2026, 12, 8, tzinfo=UTC)
THREAD = "00000000-0000-0000-0000-000000000001"


@dataclass(frozen=True)
class Release:
    entity_id: str
    name: str
    published: datetime
    url: str
    passage: str
    claim: str


JAVA = Release(
    "java",
    "OpenAI Java SDK",
    datetime(2026, 12, 5, 6, 7, tzinfo=UTC),
    "https://github.com/openai/openai-java/releases/tag/v4.119.0",
    "api: group Completions usage and costs by completion window",
    "Java SDK 支持按 completion window 分组统计用量和费用",
)
PYTHON = Release(
    "python",
    "OpenAI Python SDK",
    datetime(2025, 12, 4, 18, 14, tzinfo=UTC),
    "https://github.com/openai/openai-python/releases/tag/v2.9.0",
    "api: gpt-5.1-codex-max and responses/compact",
    "Python SDK 增加了对 gpt-5.1-codex-max 和 responses/compact 的支持",
)
# SQL returns the opposite order to the comparison question.
RELEASES = {row.entity_id: row for row in (PYTHON, JAVA)}
FIRST = Turn(f"{JAVA.name} 和 {PYTHON.name} 有什么区别？", (JAVA.name, PYTHON.name))


@pytest.fixture
def replay(monkeypatch: pytest.MonkeyPatch):
    connection = MagicMock()
    connection.__enter__.return_value = connection
    cursor = connection.cursor.return_value.__enter__.return_value

    def execute(sql: str, parameters: tuple) -> None:
        if "position(lower(name)" in sql:
            query = parameters[1].lower()
            cursor.fetchall.return_value = [
                (row.entity_id, row.name) for row in RELEASES.values() if row.name.lower() in query
            ]
            return
        rows = [RELEASES[entity_id] for entity_id in parameters[-1]]
        if "s.repository" in sql:
            cursor.fetchall.return_value = [
                (row.entity_id, row.entity_id, None, row.entity_id, "primary", None, row.url)
                for row in rows
            ]
        elif "left(body_text" in sql:
            cursor.fetchall.return_value = [(row.entity_id, row.passage) for row in rows]
        else:
            assert "ch.body_text" in sql
            cursor.fetchall.return_value = [
                (
                    row.entity_id,
                    row.entity_id,
                    row.passage,
                    row.name,
                    row.name,
                    "primary",
                    row.published,
                    row.url,
                    None,
                    1,
                    row.published,
                )
                for row in rows
            ]

    def search(*_args, window, **_kwargs) -> list[ChunkHit]:
        return [
            ChunkHit(row.entity_id, row.entity_id, 1, row.name, row.name, row.entity_id, "primary")
            for row in RELEASES.values()
            if window is None or window[0] <= row.published < window[1]
        ]

    cursor.execute.side_effect = execute
    monkeypatch.setattr(service.psycopg, "connect", Mock(return_value=connection))
    monkeypatch.setattr(service, "get_settings", lambda: SimpleNamespace(database_url="fixture"))
    turns = [FIRST]
    monkeypatch.setattr(service, "turns_for", AsyncMock(return_value=turns))
    for name in ("dense_search", "sparse_search", "temporal_search"):
        monkeypatch.setattr(service, name, Mock(side_effect=search))
    monkeypatch.setattr(service, "expand_vendor_entity_ids", Mock(return_value=frozenset(RELEASES)))
    monkeypatch.setattr(service, "expand_vendor_aliases", Mock(return_value=[]))
    monkeypatch.setattr(service, "entity_names", Mock(return_value=[]))
    monkeypatch.setattr(
        service,
        "load_item_metadata",
        Mock(return_value={key: {"subject_entities": {key}} for key in RELEASES}),
    )
    monkeypatch.setattr(service, "expand_parent", Mock(return_value=None))
    monkeypatch.setattr(service, "_record_answer_usage", Mock())
    monkeypatch.setattr(service, "_persist", Mock())
    monkeypatch.setattr(
        service,
        "remember",
        AsyncMock(side_effect=lambda _, prior, latest: prior.append(latest)),
    )
    cache = AsyncMock(
        return_value=(None, service._CacheState(key="fixture", fingerprint="fixture"))
    )
    monkeypatch.setattr(service, "_from_cache", cache)
    return connection, cache, turns


def _model(expected: Release | None) -> Mock:
    async def summarize(*, user_prompt: str, **_kwargs) -> tuple[str, TokenUsage]:
        assert expected is not None, "no provider call is expected"
        assert expected.passage in user_prompt
        assert all(row.passage not in user_prompt for row in RELEASES.values() if row != expected)
        return (
            json.dumps(
                {
                    "answer_markdown": f"{expected.claim} [E1]。",
                    "claims": [{"text": expected.claim, "evidence_ids": ["E1"]}],
                },
                ensure_ascii=False,
            ),
            TokenUsage(),
        )

    return Mock(
        model_name="offline-replay",
        model_config_version=1,
        summarize=AsyncMock(side_effect=summarize),
    )


async def _ask(question: str, llm: Mock, **options) -> service.Answer:
    return await service.answer_question(
        question,
        embedder=Mock(embed=AsyncMock(return_value=[[0.1]])),
        reranker=None,
        llm=llm,
        asked_at=NOW,
        conversation_id=THREAD,
        **options,
    )


@pytest.mark.parametrize(
    ("question", "expected"),
    [("前者有哪些新变化？", JAVA), ("后者有什么更新？", PYTHON), ("那 OpenAI Java SDK 呢？", JAVA)],
)
async def test_clear_reference_cites_only_the_selected_entity(
    replay,
    question: str,
    expected: Release,
) -> None:
    _, cache, _ = replay
    llm = _model(expected)
    result = await _ask(question, llm, persist=False)

    assert result.question == question
    assert result.plan and expected.name in result.plan.question
    assert not result.refused and result.kind == "rag"
    assert [row["url"] for row in result.as_dict()["citations"]] == [expected.url]
    assert result.citations[0].excerpt == expected.passage
    llm.summarize.assert_awaited_once()
    assert cache.await_args.kwargs["followup_entity_id"] == expected.entity_id


async def test_ambiguous_reference_clarifies_and_then_resumes_the_time_scope(replay) -> None:
    _, cache, turns = replay
    llm = _model(None)
    clarification = await _ask("那它上周有哪些更新？", llm, persist=True)

    assert clarification.kind == "clarification" and not clarification.refused
    assert not clarification.citations
    assert (
        JAVA.name in clarification.answer_markdown and PYTHON.name in clarification.answer_markdown
    )
    assert clarification.plan and clarification.plan.time_range
    saved = service._as_conversation(
        (
            "saved",
            clarification.question,
            clarification.answer_markdown,
            "ANSWERED",
            clarification.plan.as_dict(),
            clarification.metrics,
            NOW,
            [],
            THREAD,
            [],
        )
    )
    assert saved["kind"] == "clarification" and not saved["refused"]
    assert turns[-1].question == clarification.question
    cache.assert_not_awaited()
    service.dense_search.assert_not_called()  # type: ignore[attr-defined]
    llm.summarize.assert_not_awaited()

    refused = await _ask(PYTHON.name, llm, persist=False)
    assert refused.refused and refused.kind == "rag" and not refused.citations
    assert refused.metrics["refusal_cause"] == "missing_followup_entity_evidence"
    assert refused.plan and refused.plan.freshness_required and refused.plan.time_range
    assert (refused.plan.time_range.start, refused.plan.time_range.end) == (
        clarification.plan.time_range.start,
        clarification.plan.time_range.end,
    )
    assert refused.metrics["channels"]["dense"] == 1  # Java has a release in the same week.
    assert refused.metrics["fused"] == 0
    llm.summarize.assert_not_awaited()


async def test_explicit_date_override_refuses_even_with_the_other_entity_in_range(replay) -> None:
    llm = _model(None)
    result = await _ask(
        "后者有哪些更新？",
        llm,
        persist=False,
        window_override=(date(2026, 12, 5), date(2026, 12, 5)),
    )
    assert result.refused and result.refusal_reason == service.FOLLOWUP_EVIDENCE_MISSING
    assert not result.citations and result.metrics["channels"]["dense"] == 1
    llm.summarize.assert_not_awaited()


def test_a_request_about_both_entities_stays_on_the_general_path(replay) -> None:
    connection, _, _ = replay
    assert resolve_entity_followup(connection, "它们哪个更新多？", [FIRST]) is None
    assert resolve_entity_followup(connection, "前者和后者有什么区别？", [FIRST]) is None
    assert resolve_entity_followup(connection, "还有其它资讯吗？", [FIRST]) is None


async def test_semantic_and_exact_caches_are_bounded_by_subject(monkeypatch) -> None:
    monkeypatch.setattr(service, "corpus_fingerprint", Mock(return_value="fixed-corpus"))
    monkeypatch.setattr(service, "cache_client", Mock())
    monkeypatch.setattr(service, "get_answer", AsyncMock(return_value=None))
    monkeypatch.setattr(service, "get_embedding", AsyncMock(return_value=[0.1]))
    monkeypatch.setattr(service, "record", AsyncMock())
    lookup = AsyncMock(return_value=None)
    monkeypatch.setattr(service, "semantic_lookup", lookup)

    states = []
    for subject in (JAVA.entity_id, PYTHON.entity_id, None):
        _, state = await service._from_cache(
            Mock(),
            "有哪些新变化？",
            embedder=Mock(),
            asked_at=NOW,
            report=AsyncMock(),
            followup_entity_id=subject,
        )
        states.append(state)
    assert len({state.key for state in states}) == 3
    assert len({call.kwargs["fingerprint"] for call in lookup.await_args_list}) == 3
