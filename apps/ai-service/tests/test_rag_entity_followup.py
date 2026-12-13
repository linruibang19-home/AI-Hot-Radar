"""Two official releases plus a distractor from the other entity."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from ahr.processing.llm import LlmUnavailableError, StandbyDeferredError, TokenUsage
from ahr.rag import conversation, service
from ahr.rag.conversation import Turn, resolve_entity_followup
from ahr.rag.planner import range_from_dates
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
    subjects: frozenset[str] | None = None


JAVA = Release(
    "java",
    "OpenAI Java SDK",
    datetime(2026, 12, 5, 6, 7, 5, tzinfo=UTC),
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
    corpus = RELEASES.copy()

    def execute(sql: str, parameters: tuple) -> None:
        if "position(lower(name)" in sql:
            query = parameters[1].lower()
            cursor.fetchall.return_value = [
                (row.entity_id, row.name) for row in RELEASES.values() if row.name.lower() in query
            ]
            return
        rows = [(key, corpus[key]) for key in parameters[-1]]
        if "s.repository" in sql:
            cursor.fetchall.return_value = [
                (
                    key,
                    key,
                    None,
                    row.entity_id,
                    "primary",
                    row.url.split("/releases/")[0].removeprefix("https://github.com/"),
                    row.url,
                )
                for key, row in rows
            ]
        elif "left(body_text" in sql:
            cursor.fetchall.return_value = [(key, row.passage) for key, row in rows]
        else:
            assert "ch.body_text" in sql
            cursor.fetchall.return_value = [
                (
                    key,
                    key,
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
                for key, row in rows
            ]

    def search(*_args, window, **_kwargs) -> list[ChunkHit]:
        return [
            ChunkHit(key, key, 1, row.name, row.name, row.entity_id, "primary")
            for key, row in corpus.items()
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
        Mock(
            side_effect=lambda _, keys: {
                key: {
                    "subject_entities": (
                        corpus[key].subjects
                        if corpus[key].subjects is not None
                        else {corpus[key].entity_id}
                    ),
                    "published_at": corpus[key].published,
                }
                for key in keys
            }
        ),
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
    connection.replay_corpus = corpus
    return connection, cache, turns


def _model(expected: Release | None) -> Mock:
    async def summarize(*, user_prompt: str, **_kwargs) -> tuple[str, TokenUsage]:
        assert expected is not None, "no provider call is expected"
        assert expected.passage in user_prompt
        assert all(
            row.passage not in user_prompt
            for row in RELEASES.values()
            if row.passage != expected.passage
        )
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


@pytest.mark.parametrize("refresh", [True, False])
async def test_refresh_marks_only_the_attempt_not_its_retrieval(replay, refresh) -> None:
    answer = await _ask("前者有哪些新变化？", _model(JAVA), persist=False, bypass_cache=refresh)
    assert answer.citations[0].excerpt == JAVA.passage
    assert answer.metrics["cache"]["outcome"] == "miss"
    assert answer.metrics["cache"]["bypassed"] is refresh
    assert 0 <= answer.metrics["cache"]["lookup_ms"] <= answer.metrics["total_ms"]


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
    assert clarification.metrics["total_ms"] >= 0
    assert clarification.metrics["execution"] == {
        "status": "clarified",
        "reason": "ambiguous_reference",
        "candidate_count": 0,
    }
    assert "stages_ms" not in clarification.metrics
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
    assert refused.metrics["total_ms"] >= refused.metrics["retrieval_ms"]
    assert refused.metrics["execution"]["status"] == "refused"
    assert refused.plan and refused.plan.freshness_required and refused.plan.time_range
    assert (refused.plan.time_range.start, refused.plan.time_range.end) == (
        clarification.plan.time_range.start,
        clarification.plan.time_range.end,
    )
    assert refused.metrics["channels"]["dense"] == 1  # Java has a release in the same week.
    assert refused.metrics["fused"] == 0
    llm.summarize.assert_not_awaited()


async def test_generation_failure_retains_request_and_stays_out_of_context(replay) -> None:
    _, _, turns = replay
    llm = _model(JAVA)
    llm.summarize.side_effect = LlmUnavailableError("truncated response", reason="max_tokens")
    question = "前者有哪些新变化？"
    window = (date(2026, 12, 5), date(2026, 12, 5))
    result = await _ask(question, llm, persist=True, window_override=window)

    assert result.question == question and result.conversation_id == THREAD
    assert result.rewritten_question and JAVA.name in result.rewritten_question
    assert result.plan and result.plan.time_range == range_from_dates(*window)
    assert result.refused and not result.citations and not result.answer_markdown
    assert result.metrics["refusal_cause"] == "generation_unavailable"
    assert result.metrics["generation_failure"] == {"stage": "generate", "reason": "max_tokens"}
    assert result.metrics["execution"]["status"] == "failed"
    assert result.metrics["total_ms"] >= result.metrics["stages_ms"]["generate"]
    assert turns == [FIRST]
    service._persist.assert_called_once_with(replay[0], result)  # type: ignore[attr-defined]


@pytest.mark.parametrize("failed", [False, True])
async def test_answer_commits_before_optional_trace_failure(replay, monkeypatch, failed) -> None:
    connection, _, turns = replay
    order = []

    def save(_conn, result):
        order.append(result.metrics["execution"]["status"])
        result.query_id = THREAD

    def fail_trace(_conn, _identifier, trace):
        order.append("trace")
        assert trace.candidates
        raise RuntimeError("optional table unavailable")

    monkeypatch.setattr(service, "_persist", save)
    monkeypatch.setattr(service, "persist_trace", fail_trace)
    monkeypatch.setattr(service, "_store_in_cache", AsyncMock())
    llm = _model(JAVA)
    if failed:
        llm.summarize.side_effect = LlmUnavailableError("offline", reason="max_tokens")
    result = await _ask("前者有哪些新变化？", llm)
    assert order == ["failed" if failed else "answered", "trace"]
    connection.rollback.assert_called_once()
    assert result.metrics["execution"]["candidate_count"] > 0
    if failed:
        assert not result.citations and turns == [FIRST]
    else:
        assert result.citations[0].excerpt == JAVA.passage
        assert JAVA.claim in result.answer_markdown


async def test_empty_retrieval_records_zero_without_manufacturing_rows(replay, monkeypatch):
    connection, _, _ = replay
    connection.replay_corpus.clear()
    saved = Mock()
    monkeypatch.setattr(service, "persist_trace", saved)
    result = await _ask("前者有哪些新变化？", _model(None))
    assert result.refused and not result.citations
    assert result.metrics["total_ms"] >= result.metrics["retrieval_ms"]
    assert result.metrics["execution"] == {
        "status": "refused",
        "reason": result.metrics["refusal_cause"],
        "candidate_count": 0,
    }
    saved.assert_not_called()


async def test_daily_brief_does_not_inherit_the_previous_subject(
    replay, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, cache, _ = replay
    rewrite = AsyncMock(side_effect=AssertionError("a complete daily brief needs no rewrite"))
    monkeypatch.setattr(service, "rewrite", rewrite)
    release_day = date(2026, 12, 5)
    question = "今日 AI 前沿动态"
    result = await _ask(
        question, _model(JAVA), persist=False, window_override=(release_day, release_day)
    )
    assert not result.refused and result.question == question and not result.rewritten_question
    assert (
        result.plan and result.plan.time_range and result.plan.time_range.basis == "published_time"
    )
    assert cache.await_args.kwargs["followup_entity_id"] is None
    rewrite.assert_not_awaited()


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


VERSION_QUESTION = "那这个版本的用量和费用是按什么窗口分组的？"


@pytest.mark.parametrize(
    ("exact_present", "previous_question"),
    [
        (True, "OpenAI Java SDK v4.119.0 的官方发布说明有哪些新增功能？"),
        (True, "OpenAI Java SDK v4.119.0 支持这个用法吗？"),
        (False, "OpenAI Java SDK v4.119.0 的官方发布说明有哪些新增功能？"),
    ],
)
async def test_version_followup_when_rewrite_cannot_use_standby(
    replay, exact_present, previous_question
) -> None:
    connection, cache, turns = replay
    scope = range_from_dates(date(2026, 12, 5), date(2026, 12, 5))
    turns[:] = [
        Turn(
            previous_question,
            ("OpenAI Java SDK v4.119.0 发布",),
            (scope.start.isoformat(), scope.end.isoformat()),
        )
    ]
    corpus = connection.replay_corpus
    corpus.update(
        {
            "python": replace(PYTHON, published=JAVA.published),
            "previous": replace(
                JAVA, url=JAVA.url.replace("v4.119.0", "v4.118.0"), passage="旧版发布说明"
            ),
        }
    )
    if not exact_present:
        del corpus["java"]

    llm = _model(JAVA if exact_present else None)
    generate = llm.summarize.side_effect

    async def summarize(*, system_prompt, user_prompt, **kwargs):
        if system_prompt == conversation.SYSTEM_PROMPT:
            raise StandbyDeferredError("standby_deferred")
        assert corpus["previous"].passage not in user_prompt
        return await generate(user_prompt=user_prompt, **kwargs)

    llm.summarize.side_effect = summarize
    answer = await _ask(VERSION_QUESTION, llm, persist=False)

    assert answer.question == VERSION_QUESTION
    assert answer.plan and answer.plan.time_range and answer.plan.freshness_required
    assert "OpenAI Java SDK v4.119.0" in answer.plan.question
    assert answer.plan.time_range.start == scope.start
    assert answer.plan.time_range.end == scope.end
    assert cache.await_args.kwargs["followup_entity_id"] == JAVA.entity_id
    assert answer.metrics["channels"]["dense"] == len(corpus)
    assert answer.refused is not exact_present
    assert [(row.canonical_url, row.excerpt) for row in answer.citations] == (
        [(JAVA.url, JAVA.passage)] if exact_present else []
    )
    assert llm.summarize.await_count == int(exact_present)
    if not exact_present:
        assert answer.metrics["refusal_cause"] == "missing_exact_release_evidence"


@pytest.mark.parametrize("case", ["matching", "missing", "outside_window"])
async def test_version_followup_with_production_subject_aliases(
    replay, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    connection, _, turns = replay
    scope = range_from_dates(date(2026, 12, 5), date(2026, 12, 5))
    turns[:] = [
        Turn(
            "OpenAI Java SDK v4.119.0 的官方发布说明有哪些新增功能？",
            ("OpenAI Java SDK v4.119.0 发布",),
            (scope.start.isoformat(), scope.end.isoformat()),
        )
    ]

    # Production: the question resolves to the SDK name, while the official
    # accepted release's subjects are the vendor and repository slug.
    subject_aliases = frozenset({"OpenAI", "openai-java"})
    exact = replace(JAVA, subjects=subject_aliases)
    corpus = connection.replay_corpus
    corpus.clear()
    corpus.update(
        {
            "previous": replace(
                exact, url=exact.url.replace("v4.119.0", "v4.118.0"), passage="旧版发布说明"
            ),
            "python-same-tag": replace(
                PYTHON,
                published=JAVA.published,
                url=PYTHON.url.replace("v2.9.0", "v4.119.0"),
                subjects=frozenset({"OpenAI", "openai-python"}),
            ),
        }
    )
    if case != "missing":
        corpus["exact"] = exact
    if case == "outside_window":
        # Deliberately return the release from one channel even though the
        # reader overrode the date. The alias exemption must still reject it.
        monkeypatch.setattr(
            service,
            "dense_search",
            Mock(
                return_value=[
                    ChunkHit("exact", "exact", 1, JAVA.name, JAVA.name, "java", "primary")
                ]
            ),
        )

    rewrite = AsyncMock(side_effect=StandbyDeferredError("standby_deferred"))
    monkeypatch.setattr(service, "rewrite", rewrite)
    llm = _model(exact if case == "matching" else None)
    generate = llm.summarize.side_effect

    async def summarize(*, user_prompt, **kwargs):
        assert corpus["previous"].passage not in user_prompt
        return await generate(user_prompt=user_prompt, **kwargs)

    llm.summarize.side_effect = summarize
    override = (date(2026, 12, 4), date(2026, 12, 4)) if case == "outside_window" else None
    result = await _ask(VERSION_QUESTION, llm, persist=False, window_override=override)

    rewrite.assert_not_awaited()
    assert result.plan and result.plan.time_range and result.plan.freshness_required
    assert "OpenAI Java SDK v4.119.0" in result.plan.question
    assert result.plan.time_range == (
        range_from_dates(*override)
        if override
        else replace(scope, label=f"沿用对话 · {scope.label}")
    )
    assert result.metrics["channels"]["dense"] == (1 if override else len(corpus))
    if case == "matching":
        assert not result.refused
        assert [(row.canonical_url, row.excerpt) for row in result.citations] == [
            (JAVA.url, JAVA.passage),
        ]
        llm.summarize.assert_awaited_once()
    else:
        assert result.refused and not result.citations
        assert result.metrics["refusal_cause"] == "missing_exact_release_evidence"
        llm.summarize.assert_not_awaited()


async def test_version_followup_clarifies_after_two_entities(replay) -> None:
    _, cache, turns = replay
    turns[:] = [Turn("OpenAI Java SDK v4.119.0 和 OpenAI Python SDK v2.9.0 有哪些变化？", ())]
    llm = _model(None)

    answer = await _ask(VERSION_QUESTION, llm, persist=False)

    assert answer.kind == "clarification"
    assert JAVA.name in answer.answer_markdown and PYTHON.name in answer.answer_markdown
    assert not answer.citations
    cache.assert_not_awaited()
    llm.summarize.assert_not_awaited()


async def test_version_followup_clarifies_after_two_versions_of_one_entity(replay) -> None:
    _, cache, turns = replay
    turns[:] = [Turn("OpenAI Java SDK v4.118.0 和 v4.119.0 的改动有哪些不同？", ())]
    llm = _model(None)

    answer = await _ask(VERSION_QUESTION, llm, persist=False)

    assert answer.kind == "clarification"
    assert "版本号" in answer.answer_markdown
    assert not answer.citations
    cache.assert_not_awaited()
    llm.summarize.assert_not_awaited()


async def test_semantic_and_exact_caches_are_bounded_by_subject_and_release(monkeypatch) -> None:
    monkeypatch.setattr(service, "corpus_fingerprint", Mock(return_value="fixed-corpus"))
    monkeypatch.setattr(service, "cache_client", Mock())
    monkeypatch.setattr(service, "get_answer", AsyncMock(return_value=None))
    monkeypatch.setattr(service, "get_embedding", AsyncMock(return_value=[0.1]))
    monkeypatch.setattr(service, "record", AsyncMock())
    lookup = AsyncMock(return_value=None)
    monkeypatch.setattr(service, "semantic_lookup", lookup)

    states = []
    for subject, version in (
        (JAVA.entity_id, None),
        (PYTHON.entity_id, None),
        (None, None),
        (JAVA.entity_id, "4.119.0"),
        (JAVA.entity_id, "4.118.0"),
    ):
        _, state = await service._from_cache(
            Mock(),
            "有哪些新变化？",
            embedder=Mock(),
            asked_at=NOW,
            report=AsyncMock(),
            followup_entity_id=subject,
            required_release_version=version,
        )
        states.append(state)
    assert len({state.key for state in states}) == 5
    assert [state.allow_semantic for state in states] == [True, True, True, False, False]
    assert {call.kwargs["fingerprint"] for call in lookup.await_args_list} == {
        state.fingerprint for state in states[:3]
    }
