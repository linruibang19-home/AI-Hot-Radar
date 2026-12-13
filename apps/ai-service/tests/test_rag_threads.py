"""The conversation as a unit the reader can see, leave and come back to.

Multi-turn worked end to end and was invisible, which for the person using it is
indistinguishable from not existing. Three things had to be true before it was a
conversation rather than a feature that happened to be running:

* every turn reaches `rag_query` under its thread — including the ones served
  from cache, which is where this was leaking;
* a thread can be listed and reopened, so the history offers something to
  resume rather than a flat list of follow-ups detached from what they followed;
* a stored turn carries its `conversation_id` back out, so a shared answer is
  somewhere to keep asking from rather than a dead end.
"""

from __future__ import annotations

import inspect
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

from ahr.rag import api, service
from ahr.rag.planner import plan
from ahr.rag.service import load_recent_threads


class _Cursor:
    def __init__(self, rows: list[tuple[object, ...]], log: list[tuple[str, object]]) -> None:
        self.rows = rows
        self.log = log

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: object = ()) -> None:
        self.log.append((sql, params))

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows


class _Connection:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows
        self.log: list[tuple[str, object]] = []

    def cursor(self) -> _Cursor:
        return _Cursor(self.rows, self.log)


# --- a cache hit is still a turn -------------------------------------------


def test_a_cached_answer_joins_the_thread_it_was_asked_in() -> None:
    """The defect: a follow-up served from cache returned before `_persist`, so
    it never reached `rag_query` under this conversation. It vanished on reload,
    and the *next* follow-up was rewritten against a transcript with a hole in
    it. What the cache exists to save is three provider round trips, not the row
    recording what was asked.
    """
    source = inspect.getsource(service.answer_question)
    branch = source[source.index("if cached is not None:") :]
    branch = branch[: branch.index("return cached")]

    assert "cached.conversation_id = conversation_id" in branch
    assert "_persist(connection, cached)" in branch
    assert "await _extend_thread(cached" in branch


async def test_a_replay_keeps_this_readers_question_and_time(monkeypatch) -> None:
    stored_at = datetime(2026, 12, 8, 1, tzinfo=UTC)
    asked_at = datetime(2026, 12, 8, 2, tzinfo=UTC)
    original = "OpenAI 上个月发布了什么？"
    question = "上个月 OpenAI 有哪些更新？"
    stored_plan = plan(original, asked_at=stored_at)
    cached = service.Answer(original, "缓存的回答", [], asked_at=stored_at, plan=stored_plan)
    cached.metrics = {
        "cache": {"outcome": "semantic"},
        "total_ms": 999999,
        "retrieval_ms": 111,
        "stages_ms": {"generate": 100},
        "numeric_audit": {"status": "ok", "ms": 35},
        "execution": {"status": "answered", "candidate_count": 20},
    }
    monkeypatch.setattr(service.psycopg, "connect", Mock(return_value=MagicMock()))
    monkeypatch.setattr(service, "get_settings", lambda: SimpleNamespace(database_url="fixture"))
    monkeypatch.setattr(
        service,
        "_from_cache",
        AsyncMock(return_value=(cached, service._CacheState(key="test", fingerprint="test"))),
    )
    answer = await service.answer_question(
        question,
        embedder=Mock(),
        reranker=None,
        llm=Mock(),
        asked_at=asked_at,
        persist=False,
    )

    assert answer.question == question
    assert 0 <= answer.metrics["total_ms"] < 999999
    assert answer.metrics["cache"]["bypassed"] is False
    assert 0 <= answer.metrics["cache"]["lookup_ms"] <= answer.metrics["total_ms"]
    assert "retrieval_ms" not in answer.metrics and "stages_ms" not in answer.metrics
    assert "ms" not in answer.metrics.get("numeric_audit", {})
    assert answer.metrics["execution"] == {
        "status": "cached",
        "reason": "semantic",
        "candidate_count": 0,
    }
    assert answer.as_dict()["askedAt"] == asked_at.isoformat()
    assert answer.plan is not None
    assert answer.plan.question == question
    assert answer.plan.asked_at == asked_at
    assert answer.plan.time_range == stored_plan.time_range


async def test_cache_trace_unavailable_still_commits_this_attempt(monkeypatch) -> None:
    connection = MagicMock()
    connection.__enter__.return_value = connection
    old_id = "11111111-2222-4333-8444-555555555555"
    request_id = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    cached = service._replay(
        {
            "queryId": old_id,
            "answerMarkdown": "缓存回答 [1]",
            "citations": [{"excerpt": "官方原文"}],
        },
        outcome="exact",
        similarity=None,
    )
    monkeypatch.setattr(service.psycopg, "connect", Mock(return_value=connection))
    monkeypatch.setattr(service, "get_settings", lambda: SimpleNamespace(database_url="fixture"))
    monkeypatch.setattr(service, "current_request_id", lambda: request_id)
    monkeypatch.setattr(service, "_from_cache", AsyncMock(return_value=(cached, None)))

    def unavailable(conn, replayed):
        assert replayed == old_id
        conn.commit.assert_called_once()
        raise RuntimeError("trace unavailable")

    monkeypatch.setattr(service, "load_trace", unavailable)
    result = await service.answer_question(
        "最近发布了哪些模型？", embedder=Mock(), reranker=None, llm=Mock()
    )
    assert result.query_id and result.query_id != old_id
    assert result.metrics["cache"]["replayOf"] == old_id
    assert result.metrics["execution"]["reason"] == "exact"
    assert result.citations[0].excerpt == "官方原文" and result.trace == []
    assert result.answer_markdown == "缓存回答 [1]"
    connection.rollback.assert_called_once()
    params = connection.cursor.return_value.__enter__.return_value.execute.call_args.args[1]
    stored = params[7].obj
    assert stored["cache"]["bypassed"] is False
    assert stored["cache"]["outcome"] == "exact"
    assert stored["cache"]["replayOf"] == old_id
    assert stored["request_id"] == request_id
    assert request_id not in str(result.as_dict())
    row = (
        result.query_id,
        result.question,
        result.answer_markdown,
        "ANSWERED",
        {},
        stored,
        None,
        [],
        None,
        [],
    )
    assert request_id not in str(service._as_conversation(row))
    assert stored["request_id"] == request_id


def test_the_replayed_answers_own_permalink_stays_reachable() -> None:
    """`_persist` mints a new id, and that row owns no retrieval trace because
    no retrieval ran. The answer being replayed does own one."""
    source = inspect.getsource(service.answer_question)
    assert '"replayOf"' in source


# --- the conversation list -------------------------------------------------


ROWS = [
    (
        "2c9a1d44-5c1f-4f8e-9c3d-7a1b2c3d4e5f",
        "最近千问的动态有哪些",
        3,
        None,
    )
]


def test_a_thread_is_titled_by_the_question_that_started_it() -> None:
    """The first question is the one typed in full, before pronouns started
    standing in for it. Titling by the newest would label a conversation
    「那它的性能表现怎么样」, which says nothing about what it is about."""
    threads = load_recent_threads(_Connection(ROWS))

    assert threads[0]["title"] == "最近千问的动态有哪些"
    assert threads[0]["turns"] == 3
    assert threads[0]["conversationId"] == ROWS[0][0]


def test_the_list_groups_turns_into_conversations() -> None:
    """A flat list of turns is what a single-shot question box has. In a thread
    it reads as duplication — 「那它的性能表现怎么样」 three times, each detached from
    what it was following up on — and offers nothing to reopen."""
    connection = _Connection(ROWS)
    load_recent_threads(connection)

    sql, _ = connection.log[0]
    assert "GROUP BY conversation_id" in sql
    assert "conversation_id IS NOT NULL" in sql
    # Ordered by the most recent activity, not by when the thread started: a
    # conversation someone is still in belongs at the top.
    assert "ORDER BY max(completed_at) DESC" in sql


def test_the_list_is_bounded() -> None:
    connection = _Connection(ROWS)
    load_recent_threads(connection, 5)

    assert connection.log[0][1] == (5,)
    assert "LIMIT %s" in connection.log[0][0]


def test_reading_a_thread_list_is_not_charged_against_the_ask_quota() -> None:
    """It reads rows that were already paid for. Metering it would make the
    history unusable for anyone who had spent their twenty questions."""
    assert "_enforce_quota" not in inspect.getsource(api.threads)


# --- a stored turn can be continued ----------------------------------------


def test_a_stored_turn_carries_the_thread_it_belongs_to() -> None:
    """Without this a shared answer was a dead end: the page could render it and
    had no way to let the reader keep asking from there."""
    assert "q.conversation_id::text" in service._CONVERSATION_SELECT
    assert '"conversationId"' in inspect.getsource(service._as_conversation)


def test_one_thread_is_read_in_the_order_it_happened() -> None:
    """A transcript is the one thing where order is the content."""
    source = inspect.getsource(service.load_thread)
    assert "q.conversation_id = %s::uuid" in source
    assert "ORDER BY q.completed_at ASC" in source
