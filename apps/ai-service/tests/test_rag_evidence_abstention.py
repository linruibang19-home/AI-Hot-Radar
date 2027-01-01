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
    canonical_url: str | None = None

    @property
    def url(self) -> str:
        return self.canonical_url or f"https://github.com/{self.repo}/releases/tag/{self.tag}"


@dataclass(frozen=True)
class Replay:
    question: str
    claim: str
    direct: Passage
    weak: Passage | None = None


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
PRICING = Replay(
    "Claude Opus 5.5 的每百万 token 缓存读取价格相比 Opus 5 降了多少？",
    "每百万 token 的缓存读取价格从 $0.50 降至 $0.20，下降 60%",
    Passage(
        "opus-cache-price",
        "Anthropic",
        "Claude Opus 5.5 pricing",
        datetime(2026, 9, 22, tzinfo=UTC),
        "Prices per 1M tokens | Claude Opus 5.5 | Claude Opus 5\nCache reads | $0.20 | $0.50",
        "https://www.anthropic.com/claude-opus-5-5",
    ),
)


async def _replay(
    monkeypatch: pytest.MonkeyPatch,
    pair: Replay,
    *,
    has_direct: bool,
    draft_asserts: bool,
    weak_score: float = 0.12,
    draft_claim: str | None = None,
    second_claim: str | None = None,
    events: list[str] | None = None,
    unavailable: int | None = None,
    audit_replies: tuple[str, ...] = (),
) -> service.Answer:
    # Python's weak paragraph is in the same official release. Keep the same
    # hit in both arms and only expose the supporting sibling in the positive arm.
    weak = pair.weak or pair.direct
    same_release = weak != pair.direct and weak.url == pair.direct.url
    hit = pair.direct if has_direct and not same_release else weak
    claim = draft_claim or pair.claim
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
        "expand_many",
        Mock(
            return_value={
                hit.id: ParentBlock(
                    hit.id,
                    hit.url,
                    "document",
                    parent_text,
                    64,
                    tuple(by_id),
                    tuple(p.text for p in parent_passages),
                )
            }
        ),
    )
    monkeypatch.setattr(service, "_record_answer_usage", Mock())

    async def report(name: str, detail: dict[str, object]) -> None:
        if events is not None:
            state = "start" if detail.get("started") else detail.get("status", "end")
            events.append(f"{name}:{state}")

    audit_calls = 0

    async def summarize(*, user_prompt: str, **_kwargs) -> tuple[str, TokenUsage]:
        nonlocal audit_calls
        assert json.dumps(hit.text, ensure_ascii=False)[1:-1] in user_prompt
        assert (json.dumps(pair.direct.text, ensure_ascii=False)[1:-1] in user_prompt) is has_direct
        if "候选答案 JSON：" in user_prompt:
            if events is not None:
                events.append("provider:audit")
            audit_calls += 1
            if unavailable == audit_calls:
                raise service.LlmUnavailableError("fixture")
            if audit_replies:
                return audit_replies[audit_calls - 1], TokenUsage()
            return '{"verdict":"ok"}', TokenUsage(prompt_tokens=30, completion_tokens=4)
        sentences = [claim, second_claim] if second_claim else [claim]
        raw = {
            "answer_markdown": "\n".join(f"{line} [E1]。" for line in sentences)
            if draft_asserts
            else "",
            "claims": [{"text": claim, "evidence_ids": ["E1"]}] if draft_asserts else [],
        }
        return json.dumps(raw, ensure_ascii=False), TokenUsage(
            prompt_tokens=200, completion_tokens=40, cached_tokens=50
        )

    async def score(query: str, documents: list[str], *, top_n: int):
        assert (
            claim in query
            or (second_claim and second_claim in query)
            or (audit_replies and pair.claim in query)
        )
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
        on_stage=report,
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


async def test_audit_flags_false_refusal_even_when_no_bad_citation_was_published(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    declined = await _replay(monkeypatch, PYTHON, has_direct=True, draft_asserts=False)
    assert _audit(PYTHON, declined, has_direct=True) == {
        "false_refusal": True,
        "unsupported_citations": [],
        "refusal_cause": "model_declined",
    }


@pytest.mark.parametrize("has_direct", [True, False], ids=["direct", "high-score-mismatch"])
@pytest.mark.parametrize("pair", [JAVA, PYTHON], ids=["version", "same-page"])
async def test_high_relevance_does_not_override_the_cited_passage(
    monkeypatch: pytest.MonkeyPatch, pair: Replay, has_direct: bool
) -> None:
    answer = await _replay(
        monkeypatch, pair, has_direct=has_direct, draft_asserts=True, weak_score=0.95
    )
    report = _audit(pair, answer, has_direct=has_direct)
    assert not report["false_refusal"], report
    assert not report["unsupported_citations"], report
    assert answer.refused is not has_direct, report
    assert [citation.chunk_id for citation in answer.citations] == (
        [pair.direct.id] if has_direct else []
    )
    if has_direct:
        assert answer.citations[0].support_score == 0.92
    else:
        assert answer.metrics["support"]["scored"] == 1
        assert answer.metrics["citation_pairs_rejected"] == 1
        assert answer.metrics["refusal_cause"] == "citation_target_mismatch"


async def test_shared_marker_stays_on_the_supported_sentence_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    supported = "OpenAI Python SDK v2.9.0 修复了流关闭"
    answer = await _replay(
        monkeypatch,
        PYTHON,
        has_direct=False,
        draft_asserts=True,
        weak_score=0.95,
        second_claim=supported,
    )
    assert not answer.refused
    assert [sentence.text for sentence in cited_sentences(answer.answer_markdown)] == [
        supported + "。"
    ]
    assert PYTHON.weak is not None
    assert len(answer.citations) == 1 and answer.citations[0].excerpt == PYTHON.weak.text
    assert answer.citations[0].claim_text == supported + "。"
    assert answer.citations[0].support_score is None


@pytest.mark.parametrize("correct", [True, False], ids=["original-price", "reversed-denominator"])
async def test_high_relevance_cannot_validate_the_wrong_price_denominator(
    monkeypatch: pytest.MonkeyPatch, correct: bool
) -> None:
    claim = PRICING.claim if correct else PRICING.claim.replace("60%", "150%")
    answer = await _replay(
        monkeypatch, PRICING, has_direct=True, draft_asserts=True, draft_claim=claim
    )
    report = _audit(PRICING, answer, has_direct=correct)
    assert not report["false_refusal"], report
    assert not report["unsupported_citations"], report
    assert answer.refused is not correct, report
    if correct:
        assert answer.citations[0].excerpt == PRICING.direct.text
    else:
        assert answer.metrics["numeric_audit"]["status"] == "invalid_fail_closed"


async def test_real_numeric_progress_precedes_model_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    passed = await _replay(monkeypatch, PRICING, has_direct=True, draft_asserts=True, events=events)
    timings = passed.metrics["timing_ms"]
    assert 0 <= timings["before_retrieval"] <= passed.metrics["total_ms"]
    assert 0 <= timings["numeric_first"] <= passed.metrics["stages_ms"]["numeric_audit"]
    assert "numeric_repair" not in timings
    assert passed.metrics["stage_tokens"] == {
        "generate": {"prompt": 200, "completion": 40, "cached": 50},
        "numeric_first": {"prompt": 30, "completion": 4, "cached": 0},
    }
    assert passed.metrics["prompt_tokens"] == 230
    assert passed.metrics["completion_tokens"] == 44
    assert not timings.keys() & passed.metrics["stages_ms"].keys()
    expected = [
        "prepare:start",
        "retrieve:start",
        "generate:start",
        "generate:end",
        "numeric_audit:start",
        "provider:audit",
        "numeric_audit:passed",
        "support:start",
        "support:end",
    ]
    assert [e for e in events if e in expected] == expected
    events.clear()
    skipped = await _replay(
        monkeypatch, PYTHON, has_direct=True, draft_asserts=False, events=events
    )
    assert "numeric_first" not in skipped.metrics["timing_ms"]
    assert list(skipped.metrics["stage_tokens"]) == ["generate"]
    assert "numeric_audit:skipped" in events and "numeric_audit:start" not in events
    events.clear()
    failed = await _replay(
        monkeypatch,
        PRICING,
        has_direct=True,
        draft_asserts=True,
        draft_claim=PRICING.claim.replace("60%", "150%"),
        events=events,
    )
    assert failed.refused
    assert failed.metrics["stage_tokens"]["numeric_repair"]["completion"] == 4
    assert failed.metrics["completion_tokens"] == 48
    timings = failed.metrics["timing_ms"]
    assert (
        timings["numeric_first"] + timings["numeric_repair"]
        <= (failed.metrics["stages_ms"]["numeric_audit"])
    )
    assert [name for name in events if name.startswith(("numeric_audit:", "provider:"))] == [
        "numeric_audit:start",
        "provider:audit",
        "numeric_audit:start",
        "provider:audit",
        "numeric_audit:invalid_fail_closed",
    ]


@pytest.mark.parametrize("attempt", [1, 2])
async def test_unavailable_audit_keeps_elapsed_but_never_invents_usage(
    monkeypatch: pytest.MonkeyPatch, attempt: int
) -> None:
    failed = await _replay(
        monkeypatch,
        PRICING,
        has_direct=True,
        draft_asserts=True,
        draft_claim=PRICING.claim.replace("60%", "150%"),
        unavailable=attempt,
    )
    assert failed.refused and not failed.citations
    assert failed.metrics["numeric_audit"]["status"] == "unavailable_fail_closed"
    times = failed.metrics["timing_ms"]
    assert "numeric_first" in times
    assert ("numeric_repair" in times) is (attempt == 2)
    usage = failed.metrics["stage_tokens"]
    assert ("numeric_first" in usage) is (attempt == 2)
    assert "numeric_repair" not in usage


@pytest.mark.parametrize("repaired", [False, True])
async def test_numeric_edit_rebinds_to_actual_sentence(
    monkeypatch: pytest.MonkeyPatch, repaired: bool
) -> None:
    edited = '{"verdict":"edit","edits":[{"old":"$0.22","new":"$0.20"}]}'
    missing = edited.replace("0.20", "0.25")
    answer = await _replay(
        monkeypatch,
        PRICING,
        has_direct=True,
        draft_asserts=True,
        draft_claim=PRICING.claim.replace("0.20", "0.22"),
        audit_replies=(missing, edited) if repaired else (edited,),
    )
    assert not answer.refused
    assert answer.answer_markdown == PRICING.claim + " [1]。"
    assert answer.citations[0].claim_text == PRICING.claim + "。"
    assert answer.citations[0].excerpt == PRICING.direct.text
    audit = answer.metrics["numeric_audit"]
    assert audit["verdict"] == "edited" and audit["changed"]
    assert audit["attempts"] == 1 + int(repaired)


@pytest.mark.parametrize(
    "repair",
    [
        '{"verdict":"ok"}',
        '{"verdict":"repair"}',
        "{}",
        json.dumps({"answer_markdown": PRICING.claim + " [E1]。", "claims": [], "limitations": []}),
    ],
)
async def test_requested_full_correction_cannot_reuse_the_disputed_draft(
    monkeypatch: pytest.MonkeyPatch, repair: str
) -> None:
    answer = await _replay(
        monkeypatch,
        PRICING,
        has_direct=True,
        draft_asserts=True,
        audit_replies=('{"verdict":"repair"}', repair),
    )
    audit = answer.metrics["numeric_audit"]
    assert audit["attempts"] == 2 and audit["failures"][0] == "repair_requested"
    assert audit["status"] == "invalid_fail_closed"
    assert answer.refused and not answer.citations and not answer.answer_markdown


async def test_requested_full_correction_requires_a_checked_second_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corrected = json.dumps(
        {"answer_markdown": PRICING.claim + " [E1]。", "claims": [], "limitations": []}
    )
    answer = await _replay(
        monkeypatch,
        PRICING,
        has_direct=True,
        draft_asserts=True,
        draft_claim=PRICING.claim.replace("0.20", "0.22"),
        audit_replies=('{"verdict":"repair"}', corrected),
    )
    assert not answer.refused and answer.metrics["numeric_audit"]["attempts"] == 2
    assert answer.citations[0].claim_text == PRICING.claim + "。"


@pytest.mark.parametrize("second", ["same_edit", "ok", "format_only"])
async def test_unsupported_edits_never_publish_after_repair(
    monkeypatch: pytest.MonkeyPatch, second: str
) -> None:
    unsupported = '{"verdict":"edit","edits":[{"old":"$0.22","new":"$0.25"}]}'
    retry = {
        "same_edit": unsupported,
        "ok": '{"verdict":"ok"}',
        "format_only": json.dumps(
            {
                "answer_markdown": PRICING.claim.replace("0.20", "**0.22**") + " [E1]。",
                "claims": [],
                "limitations": [],
            }
        ),
    }[second]
    answer = await _replay(
        monkeypatch,
        PRICING,
        has_direct=True,
        draft_asserts=True,
        draft_claim=PRICING.claim.replace("0.20", "0.22"),
        audit_replies=(unsupported, retry),
    )
    assert answer.refused and not answer.citations and not answer.answer_markdown
    assert answer.metrics["numeric_audit"]["status"] == "invalid_fail_closed"
