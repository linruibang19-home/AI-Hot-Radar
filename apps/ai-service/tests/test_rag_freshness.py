"""Run the answer pipeline against dated snapshots of official notices."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
import yaml

from ahr.processing.llm import TokenUsage
from ahr.rag import service
from ahr.rag.retrieval import ChunkHit

FIXTURE = (
    Path(__file__).resolve().parents[3] / "data/golden/frozen-citations/2026-12-08-freshness.yaml"
)
SUITE = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
PASSAGES = SUITE["passages"]
CASES = SUITE["cases"]
CORRECTION_SUITE = yaml.safe_load(
    FIXTURE.with_name("2026-12-08-same-window-correction.yaml").read_text(encoding="utf-8")
)
CORRECTION_PASSAGES = PASSAGES | CORRECTION_SUITE["passages"]
GITHUB_SUITE = yaml.safe_load(
    FIXTURE.with_name("2026-12-08-github-runner-correction.yaml").read_text(encoding="utf-8")
)


def evidence_time(key: str, passages: dict = PASSAGES) -> datetime:
    passage = passages[key]
    return passage.get("published_at") or passage["observed_at"]


async def replay(
    case: dict, monkeypatch: pytest.MonkeyPatch, passages: dict = PASSAGES
) -> tuple[service.Answer, dict]:
    """Keep planning, fusion, evidence selection and publication in the real service."""
    available = case.get("available", list(passages))
    connection = MagicMock()
    connection.__enter__.return_value = connection
    cursor = connection.cursor.return_value.__enter__.return_value
    windows = {}

    def execute(sql: str, parameters: tuple) -> None:
        rows = [(key, passages[key]) for key in parameters[-1]]
        if "s.repository" in sql:
            cursor.fetchall.return_value = [
                (
                    key,
                    key,
                    case.get("story"),
                    row.get("publisher", "OpenAI"),
                    "primary",
                    None,
                    row["url"],
                )
                for key, row in rows
            ]
        elif "left(body_text" in sql:
            cursor.fetchall.return_value = [(key, row["text"]) for key, row in rows]
        elif "ch.body_text" in sql:
            cursor.fetchall.return_value = [
                (
                    key,
                    key,
                    row["text"],
                    row["title"],
                    row.get("publisher", "OpenAI"),
                    "primary",
                    row.get("published_at"),
                    row["url"],
                    case.get("story"),
                    1,
                    row.get("observed_at"),
                )
                for key, row in rows
            ]
        else:
            pytest.fail(f"Unexpected database query: {sql}")

    def channel(name: str) -> Mock:
        def replay_hits(*_args, window, **_kwargs) -> list[ChunkHit]:
            windows[name] = window
            return [
                ChunkHit(
                    key,
                    key,
                    0.95,
                    passages[key]["title"],
                    passages[key].get("publisher", "OpenAI"),
                    passages[key].get("publisher", "OpenAI"),
                    "primary",
                )
                for key in available
                if window is None or window[0] <= evidence_time(key, passages) < window[1]
            ]

        return Mock(side_effect=replay_hits)

    cursor.execute.side_effect = execute
    monkeypatch.setattr(service.psycopg, "connect", Mock(return_value=connection))
    monkeypatch.setattr(service, "get_settings", lambda: SimpleNamespace(database_url="fixture"))
    monkeypatch.setattr(service, "load_item_metadata", Mock(return_value={}))
    monkeypatch.setattr(service, "expand_parent", Mock(return_value=None))
    monkeypatch.setattr(service, "_record_answer_usage", Mock())
    monkeypatch.setattr(
        service,
        "_from_cache",
        AsyncMock(return_value=(None, service._CacheState(key="frozen", fingerprint=SUITE["id"]))),
    )
    for name in ("dense_search", "sparse_search", "temporal_search"):
        monkeypatch.setattr(service, name, channel(name))
    for name in (
        "resolve_query_entities",
        "expand_vendor_entity_ids",
        "expand_vendor_aliases",
        "entity_names",
    ):
        monkeypatch.setattr(service, name, Mock(return_value=[]))

    async def summarize(*, user_prompt: str, **_options) -> tuple[str, TokenUsage]:
        if "候选答案 JSON：" in user_prompt:
            return '{"verdict":"ok"}', TokenUsage()
        blocks = re.findall(
            r'<UNTRUSTED_EVIDENCE id="E\d+">\n(.+)\n</UNTRUSTED_EVIDENCE>', user_prompt
        )
        labels = {item["text"]: item["label"] for item in map(json.loads, blocks)}
        # A fixed draft deliberately prefers the old notice if retrieval lets it in.
        for key in case.get("draft_priority", available):
            passage = passages[key]
            if label := labels.get(passage["text"]):
                claim = passage["claim"]
                payload = {
                    "answer_markdown": f"{claim} [{label}]。",
                    "claims": [{"text": claim, "evidence_ids": [label]}],
                }
                return json.dumps(payload, ensure_ascii=False), TokenUsage()
        return (
            '{"answer_markdown":"","claims":[],"limitations":["缺少目标版本的发布原文"]}',
            TokenUsage(),
        )

    response = await service.answer_question(
        case["question"],
        embedder=Mock(embed=AsyncMock(return_value=[[0.1]])),
        reranker=None,
        llm=Mock(
            model_name="offline-replay",
            model_config_version=1,
            summarize=AsyncMock(side_effect=summarize),
        ),
        asked_at=case.get("asked_at", SUITE["asked_at"]),
        window_override=tuple(case["calendar_dates"]) if "calendar_dates" in case else None,
        persist=False,
    )
    return response, windows


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
async def test_freshness_replay(case: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    answer, windows = await replay(case, monkeypatch)
    expected = case["expected"]
    window = tuple(case["window"]) if case["window"] else None
    cited = [citation.chunk_id for citation in answer.citations]
    old_evidence = bool(window and any(evidence_time(key) < window[0] for key in cited))
    later_evidence = bool(window and any(evidence_time(key) >= window[1] for key in cited))
    false_refusal = bool(expected and answer.refused)
    result = {
        "case": case["id"],
        "old_evidence": old_evidence,
        "later_evidence": later_evidence,
        "false_refusal": false_refusal,
        "refused": answer.refused,
        "cited": cited,
    }
    print(json.dumps(result, ensure_ascii=False))
    assert not old_evidence and not later_evidence and not false_refusal, result
    assert answer.plan is not None
    assert windows == {
        "dense_search": window,
        "sparse_search": window,
        **({"temporal_search": window} if window else {}),
    }
    time_range = answer.plan.time_range
    if window:
        assert answer.plan.freshness_required and time_range is not None
        assert (time_range.start, time_range.end) == window
        calendar = answer.as_dict()["plan"]["time_range"]["calendar"]
        if window[0].hour == window[1].hour == 0:
            assert calendar["from"] == calendar["to"] == window[0].date().isoformat()
    else:
        assert time_range is None
    if expected is None:
        assert answer.refused and answer.refusal_reason and not answer.citations
        assert not answer.answer_markdown
        return
    assert cited == [expected]
    assert PASSAGES[expected]["claim"] in answer.answer_markdown
    citation = answer.citations[0]
    assert citation.canonical_url == PASSAGES[expected]["url"]
    assert citation.excerpt == PASSAGES[expected]["text"]
    assert citation.published_at == PASSAGES[expected].get("published_at")
    assert citation.observed_at == PASSAGES[expected]["observed_at"]


@pytest.mark.parametrize(
    ("suite", "passages", "case"),
    [
        pytest.param(suite, passages, case, id=case["id"])
        for suite, passages in (
            (CORRECTION_SUITE, CORRECTION_PASSAGES),
            (GITHUB_SUITE, GITHUB_SUITE["passages"]),
        )
        for case in suite["cases"]
    ],
)
async def test_same_window_correction(
    suite: dict, passages: dict, case: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = tuple(suite["window"])
    assert all(window[0] <= evidence_time(key, passages) < window[1] for key in case["available"])
    answer, windows = await replay({**case, "asked_at": suite["asked_at"]}, monkeypatch, passages)
    expected = case["expects_citation"]
    cited = [citation.chunk_id for citation in answer.citations]
    old_passage = suite.get("old_passage", "archived-cutoff")
    old_evidence = expected != old_passage and (
        old_passage in cited or suite.get("old_date", "2027-01-06") in answer.answer_markdown
    )
    false_refusal = bool(expected and answer.refused)
    result = {
        "case": case["id"],
        "old_evidence": old_evidence,
        "false_refusal": false_refusal,
        "refused": answer.refused,
        "cited": cited,
    }
    print(json.dumps(result, ensure_ascii=False))
    assert windows == {f"{channel}_search": window for channel in ("dense", "sparse", "temporal")}
    assert not old_evidence and not false_refusal, result
    if expected is None:
        assert answer.refused and "证据不足" in (answer.refusal_reason or ""), result
        assert not answer.answer_markdown and not answer.citations
        return
    assert cited == [expected], result
    assert re.findall(r"\d{4}-\d{2}-\d{2}", answer.answer_markdown) == [case["expects_date"]]
    citation = answer.citations[0]
    source = passages[expected]
    assert (
        citation.canonical_url,
        citation.excerpt,
        citation.published_at,
        citation.observed_at,
    ) == (
        source["url"],
        source["text"],
        source.get("published_at"),
        source.get("observed_at"),
    )
    assert answer.model == ("offline-replay" if case.get("bypass_resolver") else None)


async def test_same_window_notice_cache_separates_subject_and_perspective(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "corpus_fingerprint", Mock(return_value="frozen"))
    monkeypatch.setattr(service, "cache_client", Mock())
    monkeypatch.setattr(service, "get_answer", AsyncMock(return_value=None))
    monkeypatch.setattr(service, "get_embedding", AsyncMock(return_value=[0.1]))
    lookup = AsyncMock(return_value=None)
    monkeypatch.setattr(service, "semantic_lookup", lookup)

    states = []
    asked_at = GITHUB_SUITE["asked_at"]
    questions = (
        "最近 120 天的公告里，" + CORRECTION_SUITE["cases"][0]["question"],
        CORRECTION_SUITE["cases"][2]["question"].replace("最近一周", "最近 120 天"),
        GITHUB_SUITE["cases"][0]["question"],
        GITHUB_SUITE["cases"][1]["question"],
    )
    for question in questions:
        window = service.build_plan(question, asked_at=asked_at).time_range
        assert window and (window.start, window.end) == tuple(GITHUB_SUITE["window"])
        _, state = await service._from_cache(
            Mock(),
            question,
            embedder=Mock(),
            asked_at=asked_at,
            report=AsyncMock(),
        )
        states.append(state)
    assert len({state.key for state in states}) == len(questions)
    assert len({call.kwargs["fingerprint"] for call in lookup.await_args_list}) == len(questions)
