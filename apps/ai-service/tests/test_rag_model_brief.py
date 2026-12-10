"""Frozen A/B replay of the reported question without a database or provider."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from ahr.processing.llm import LlmUnavailableError, TokenUsage
from ahr.rag import service
from ahr.rag.answer import Answer
from ahr.rag.folding import ChunkFacts
from ahr.rag.model_brief import brief_queries
from ahr.rag.retrieval import ChunkHit

QUESTION = "最近各家的大模型厂商发布了什么样的模型呢？现在的模型能力效果怎么样？"
DATES = (date(2025, 11, 18), date(2025, 11, 24))
ASKED_AT = datetime(2025, 11, 25, 6, tzinfo=UTC)


@dataclass(frozen=True)
class Page:
    organization: str
    day: datetime
    text: str
    url: str
    group: str = "official"
    content_type: str = "model_release"
    has_published_at: bool = True

    @property
    def tier(self) -> str:
        return "primary" if self.group == "official" else "secondary"


def day(number: int) -> datetime:
    return datetime(2025, 11, number, 5, tzinfo=UTC)


# The dates and launch snippets are from the linked announcements. The remaining
# passages are synthetic controls, including all evaluation scores below.
OPUS = "Claude Opus 4.5"
GEMINI = "Gemini 3 Pro"
CRASHTRAL = "Mistral Crash Dynamics"
GOOGLE_URL = "https://blog.google/products-and-platforms/products/gemini/gemini-3/"
PAGES = {
    "opus": Page(
        "Anthropic",
        day(24),
        "Our newest model, Claude Opus 4.5, is available today.",
        "https://www.anthropic.com/news/claude-opus-4-5",
    ),
    "gemini": Page(
        "Google",
        datetime(2025, 11, 18, 17, tzinfo=UTC),
        "November 18, 2025\n"
        "We’re beginning the Gemini 3 era by releasing Gemini 3 Pro in preview "
        "and making it available today across a suite of Google products "
        "so you can use it in your daily life to learn, build and plan anything.",
        GOOGLE_URL,
    ),
    "vendor": Page(
        "Google DeepMind",
        day(19),
        "In our benchmark, Gemini 3 Pro scored 80% on reasoning tasks.",
        "https://example.test/google-own-benchmark",
        content_type="research",
    ),
    "lab": Page(
        "Test Lab",
        day(20),
        "We tested Gemini 3 Pro on 30 coding tasks and it passed 18.",
        "https://example.test/lab-results",
        group="media_en",
        content_type="research",
    ),
    "repost": Page(
        "Reporting Desk",
        day(24),
        "According to Google, Gemini 3 Pro scored 80% in its reasoning benchmark.",
        "https://example.test/news-repost",
        group="media_en",
        content_type="research",
    ),
    "other_variant": Page(
        "Test Lab",
        day(20),
        "We tested Gemini 3 Pro Image on 30 coding tasks and it passed 29.",
        "https://example.test/wrong-variant",
        group="media_en",
        content_type="research",
    ),
    "recap": Page(
        "Vendor A",
        day(24),
        "We released Model A 2 on 2025-11-12.",
        "https://example.test/recap",
    ),
    "undated": Page(
        "Vendor B",
        day(24),
        "Model B 2 is available today.",
        "https://example.test/undated",
        has_published_at=False,
    ),
    "next_day": Page(
        "Vendor C",
        datetime(2025, 11, 24, 16, tzinfo=UTC),
        "Model C 2 is available today.",
        "https://example.test/next-day",
    ),
    "teaser": Page(
        "Vendor D",
        day(23),
        "We will release Model D 2 on 2025-11-24.",
        "https://example.test/teaser",
    ),
    "hosting": Page(
        "Cloud Host",
        day(23),
        "GLM-5.4 is available today on Mistral Cloud.",
        "https://example.test/cloud-marketplace",
    ),
    "update": Page(
        "Vendor E",
        day(23),
        "Model E 2 was announced last month. A new app feature is available today.",
        "https://example.test/update",
    ),
}
RELEASES = {
    "opus": OPUS,
    "gemini": GEMINI,
    "recap": "Model A 2",
    "undated": "Model B 2",
    "next_day": "Model C 2",
    "teaser": "Model D 2",
    "update": "Model E 2",
    "hosting": "GLM-5.4",
}


async def replay(
    monkeypatch: pytest.MonkeyPatch,
    *,
    baseline: bool = False,
    excluded: tuple[str, ...] = (),
    capability_unavailable: bool = False,
    omit_assessments: bool = False,
) -> tuple[Answer, list[str], AsyncMock]:
    connection = MagicMock()
    connection.__enter__.return_value = connection
    cursor = connection.cursor.return_value.__enter__.return_value
    queries: list[str] = []

    def execute(sql: str, params: tuple) -> None:
        rows = [(key, PAGES[key]) for key in params[0]]
        if "s.organization, s.source_group" in sql:
            cursor.fetchall.return_value = [
                (key, page.organization, page.group) for key, page in rows
            ]
        elif "ch.body_text" in sql:
            cursor.fetchall.return_value = [
                (
                    key,
                    key,
                    page.text,
                    key,
                    page.organization,
                    page.tier,
                    page.day if page.has_published_at else None,
                    page.url,
                    None,
                    1,
                    page.day,
                )
                for key, page in rows
            ]
        else:
            pytest.fail(f"Unexpected DB query: {sql}")

    def hits(keys: list[str], window: tuple[datetime, datetime] | None) -> list[ChunkHit]:
        return [
            ChunkHit(key, key, 0.9, key, PAGES[key].organization, key, PAGES[key].tier)
            for key in keys
            if key not in excluded and (window is None or window[0] <= PAGES[key].day < window[1])
        ]

    def ranked(query: str) -> list[str]:
        if "官方模型发布公告" in query:
            # The mixed channels miss every official release in this replay.
            return ["repost", "other_variant", "lab"]
        # Single mixed query loses the assessment passages from its bounded recall.
        return ["repost", "recap", "opus", "gemini"]

    async def embed(inputs: list[str]) -> list[list[float]]:
        queries.extend(inputs)
        return [[1.0]]

    async def summarize(*, user_prompt: str, **_kwargs) -> tuple[str, TokenUsage]:
        blocks = map(
            json.loads,
            re.findall(r'<UNTRUSTED_EVIDENCE id="E\d+">\n(.+)\n</UNTRUSTED_EVIDENCE>', user_prompt),
        )
        labels = {row["title"]: row["label"] for row in blocks}
        if baseline:
            # The baseline generator uses the first dated announcement it can support.
            label = labels["opus"]
            claim = f"{OPUS} 于 2025-11-24 发布"
            return json.dumps(
                {
                    "answer_markdown": f"{claim} [{label}]。",
                    "claims": [{"text": claim, "evidence_ids": [label]}],
                }
            ), TokenUsage()

        def quote(key: str) -> dict[str, str]:
            return {"evidence": labels[key], "quote": PAGES[key].text.splitlines()[-1]}

        if "已核实型号：" in user_prompt:
            if capability_unavailable:
                raise LlmUnavailableError("offline capability extraction unavailable")
            if omit_assessments:
                return '{"assessments":[]}', TokenUsage()
            return json.dumps(
                {
                    "assessments": [
                        {"model": model, **quote(key)}
                        for model, keys in (
                            (GEMINI, ("repost", "other_variant", "vendor", "lab")),
                            (OPUS, ("lab",)),
                        )
                        for key in keys
                        if key in labels
                    ]
                }
            ), TokenUsage()

        return json.dumps(
            {
                "releases": [
                    {"model": model, "release": quote(key)}
                    for key, model in RELEASES.items()
                    if key in labels
                ]
            }
        ), TokenUsage()

    cursor.execute.side_effect = execute
    monkeypatch.setattr(service.psycopg, "connect", Mock(return_value=connection))
    monkeypatch.setattr(service, "get_settings", lambda: SimpleNamespace(database_url="fixture"))
    monkeypatch.setattr(service, "load_item_metadata", Mock(return_value={}))
    monkeypatch.setattr(
        service,
        "load_chunk_facts",
        Mock(
            side_effect=lambda _, keys: {
                key: ChunkFacts(key, key, None, key, PAGES[key].tier) for key in keys
            }
        ),
    )
    monkeypatch.setattr(service, "expand_parent", Mock(return_value=None))
    monkeypatch.setattr(
        service,
        "load_chunk_excerpts",
        Mock(
            side_effect=lambda _, ids: {key: PAGES[key].text for key in ids},
        ),
    )
    monkeypatch.setattr(service, "_record_answer_usage", Mock())
    monkeypatch.setattr(
        service,
        "_from_cache",
        AsyncMock(
            return_value=(None, service._CacheState(key="brief", fingerprint="brief")),
        ),
    )
    monkeypatch.setattr(
        service,
        "dense_search",
        Mock(
            side_effect=lambda _, _vector, *, window, **_kw: hits(ranked(queries[-1]), window),
        ),
    )
    monkeypatch.setattr(
        service,
        "sparse_search",
        Mock(
            side_effect=lambda _, query, *, window, **_kw: hits(ranked(query), window),
        ),
    )
    monkeypatch.setattr(
        service,
        "temporal_search",
        Mock(
            side_effect=lambda _, *, window, content_type, official_only, **_kw: hits(
                [
                    key
                    for key, page in PAGES.items()
                    if page.content_type == (content_type or "model_release")
                    and (not official_only or page.group == "official" and page.has_published_at)
                ],
                window,
            ),
        ),
    )
    monkeypatch.setattr(
        service,
        "named_capability_search",
        Mock(
            side_effect=lambda _, *, models, window: {
                model: (
                    ["repost", "other_variant", "vendor", "lab"]
                    if model == GEMINI
                    else ["crashtral_capability"]
                    if model == "Crashtral"
                    else ["lab"]
                )
                for model in models
            },
        ),
    )
    for name in (
        "resolve_query_entities",
        "expand_vendor_entity_ids",
        "expand_vendor_aliases",
        "entity_names",
    ):
        monkeypatch.setattr(service, name, Mock(return_value=[]))
    if baseline:
        monkeypatch.setattr(service, "brief_queries", lambda _: None)

    generator = AsyncMock(side_effect=summarize)
    answer = await service.answer_question(
        QUESTION,
        asked_at=ASKED_AT,
        window_override=DATES,
        embedder=Mock(embed=AsyncMock(side_effect=embed)),
        llm=Mock(model_name="fixture", model_config_version=1, summarize=generator),
        reranker=None,
        persist=False,
    )
    return answer, queries, generator


async def test_same_question_separates_release_and_capability_recall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as old:
        baseline, old_queries, _ = await replay(old, baseline=True)
    answer, queries, generator = await replay(monkeypatch)

    assert old_queries == [QUESTION]
    assert baseline.citations and "lab" not in {c.chunk_id for c in baseline.citations}
    assert len(queries) == 1 and "官方模型发布公告" in queries[0]
    assert generator.await_count == 2
    assert service.temporal_search.call_args.kwargs["official_only"] is True
    assert set(service.named_capability_search.call_args.kwargs["models"]) == {OPUS, GEMINI}
    assert service.temporal_search.call_args.kwargs["content_type"] == "model_release"
    assert service.temporal_search.call_count == 1
    assert not answer.refused
    assert answer.plan and answer.plan.time_range
    assert answer.plan.time_range.end.isoformat() == "2025-11-25T00:00:00+08:00"
    assert all(
        call.kwargs["window"] == (answer.plan.time_range.start, answer.plan.time_range.end)
        for call in service.sparse_search.call_args_list
    )
    markdown = answer.answer_markdown
    assert "### Anthropic" in markdown and "### Google" in markdown
    assert f"**{OPUS}** · 发布于 2025-11-24" in markdown
    assert f"**{GEMINI}** · 发布于 2025-11-18" in markdown
    assert "厂商自报" in markdown and "独立评测" in markdown
    assert "18" in markdown and "29" not in markdown
    assert "GLM-5.4" not in markdown
    assert f"**{GEMINI}** · 发布于 2025-11-19" not in markdown
    assert "缺少该型号的直接能力证据" in markdown
    assert f"{OPUS} 缺少独立评测原文。" in answer.limitations
    assert any("同口径" in note for note in answer.limitations)

    citations = {c.chunk_id: c for c in answer.citations}
    assert set(citations) == {"opus", "gemini", "vendor", "lab"}
    for key, citation in citations.items():
        assert citation.canonical_url == PAGES[key].url
        assert citation.excerpt == PAGES[key].text
        assert f"[{citation.number}]" in markdown


async def test_shared_independent_test_is_distinguished_from_separate_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        PAGES,
        "lab",
        Page(
            "Test Lab",
            day(24),
            "We tested Gemini 3 Pro and Claude Opus 4.5 on the same 30 coding tasks. "
            "Gemini 3 Pro passed 18 and Claude Opus 4.5 passed 20.",
            "https://example.test/shared-test",
            group="media_en",
            content_type="research",
        ),
    )
    answer, _, _ = await replay(monkeypatch)
    assert not answer.refused
    assert answer.answer_markdown.count("独立评测") == 2
    assert not any("同口径" in note or "缺少独立评测" in note for note in answer.limitations)
    assert any(c.canonical_url == "https://example.test/shared-test" for c in answer.citations)


async def test_missing_or_unavailable_capability_keeps_verified_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer, _, _ = await replay(monkeypatch, capability_unavailable=True)
    assert not answer.refused
    assert {c.chunk_id for c in answer.citations} == {"opus", "gemini"}
    assert answer.answer_markdown.count("缺少该型号的直接能力证据") == 2
    assert answer.metrics["model_brief"]["capability"]["degraded"] == ["generation"]


async def test_official_sentence_is_retained_when_assessment_draft_is_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    monkeypatch.setitem(
        PAGES,
        "vendor",
        replace(
            PAGES["vendor"],
            text="- Gemini 3 Pro achieves 80% accuracy on our benchmark.",
        ),
    )
    answer, _, _ = await replay(monkeypatch, omit_assessments=True)
    assert not answer.refused
    assert "厂商自报 · Gemini 3 Pro achieves 80%" in answer.answer_markdown
    assert "独立评测 ·" not in answer.answer_markdown
    assert any(c.canonical_url == PAGES["vendor"].url for c in answer.citations)


@pytest.mark.parametrize("proposed_model", ["Crashtral", CRASHTRAL, None])
async def test_official_preview_keeps_full_name_and_skips_unneeded_generation(
    monkeypatch: pytest.MonkeyPatch, proposed_model: str | None
) -> None:
    url = "https://mistral.ai/news/mistral-crash-dynamics"
    monkeypatch.setitem(
        PAGES,
        "crashtral",
        Page(
            "Mistral AI",
            day(24),
            "Today we're announcing Mistral Crash Dynamics, aka Crashtral, our first physics "
            "foundation model. Crashtral is available as an early preview. "
            "Weights will be released later.\nCrashtral is available as an early preview.",
            url,
        ),
    )
    monkeypatch.setitem(
        PAGES,
        "crashtral_capability",
        Page(
            "Mistral AI",
            day(24),
            "Crashtral predicts structural deformation in seconds and supports crash simulations.",
            url,
            content_type="research",
        ),
    )
    excluded = tuple(RELEASES)
    if proposed_model:
        monkeypatch.setitem(RELEASES, "crashtral", proposed_model)
    answer, _, generator = await replay(monkeypatch, excluded=excluded)

    assert not answer.refused
    assert generator.await_count == 1
    assert service.named_capability_search.call_args.kwargs["models"] == [CRASHTRAL, "Crashtral"]
    assert answer.answer_markdown.count("发布于") == 1
    assert f"**{CRASHTRAL}** · 发布于 2025-11-24（预览" in answer.answer_markdown
    assert "厂商自报 · Crashtral predicts" in answer.answer_markdown
    assert f"{CRASHTRAL} 缺少独立评测原文。" in answer.limitations
    assert {c.canonical_url for c in answer.citations} == {url}


async def test_alias_in_prospective_announcement_cannot_supply_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        PAGES,
        "future_alias",
        Page(
            "Vendor F",
            day(24),
            "Today we're announcing New Model, aka Model F, will be released next month.",
            "https://example.test/future-alias",
        ),
    )
    answer, _, _ = await replay(monkeypatch, excluded=tuple(RELEASES))
    assert answer.refused and not answer.citations


async def test_without_valid_release_refuses_even_with_benchmarks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer, _, _ = await replay(monkeypatch, excluded=("opus", "gemini"))
    assert answer.refused and answer.citations == []
    assert "模型发布" in (answer.refusal_reason or "")
    service.named_capability_search.assert_not_called()


@pytest.mark.parametrize(
    "question",
    [
        "最近各家厂商发布了哪些模型，能力怎么样？",
        QUESTION,
    ],
)
def test_routes_compound_questions(question: str) -> None:
    assert brief_queries(question)


@pytest.mark.parametrize(
    "question",
    [
        "各家发布了哪些具备推理能力的模型？",
        "最近各家厂商发布了哪些模型？",
        "DeepSeek 最近发布了哪些模型，能力怎么样？",
        "OpenAI Java SDK v4.119.0 有哪些更新？",
    ],
)
def test_preserves_existing_routes(question: str) -> None:
    assert brief_queries(question) is None


async def test_brief_has_an_isolated_exact_cache_without_embedding_the_original(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "cache_client", Mock())
    monkeypatch.setattr(service, "get_answer", AsyncMock(return_value=None))
    monkeypatch.setattr(service, "record", AsyncMock())
    monkeypatch.setattr(service, "corpus_fingerprint", Mock(return_value="frozen"))
    plan = service.build_plan(QUESTION, asked_at=ASKED_AT, window_override=DATES)
    embedder = Mock(embed=AsyncMock())

    replayed, cache = await service._from_cache(
        Mock(),
        QUESTION,
        embedder=embedder,
        asked_at=ASKED_AT,
        report=AsyncMock(),
        window_override=DATES,
        brief_plan=plan,
    )
    assert replayed is None
    assert not cache.allow_semantic
    assert cache.fingerprint.endswith("|" + service.COMPOSITE_BRIEF_VERSION)
    embedder.embed.assert_not_awaited()
