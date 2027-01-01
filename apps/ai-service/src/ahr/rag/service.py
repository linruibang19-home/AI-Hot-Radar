"""End-to-end question answering: plan → retrieve → rerank → generate → verify.

The retrieval configuration is the one the evaluation selected, not a fresh
guess: weighted RRF over dense + sparse + temporal (when a window exists), with
the same time window also used as a hard relevance filter (B3), reordered by
the cross-encoder over 40 candidates (B4). Those choices have
numbers behind them — B4 measured MRR 0.8574 and nDCG@10 0.8162 against B1's
0.7630 / 0.7381 — and changing them here without re-running the golden set would
silently discard that evidence.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import psycopg
from psycopg.types.json import Json

from ahr import tracing
from ahr.config import get_settings
from ahr.observability import current_request_id
from ahr.processing.llm import LlmClient, LlmUnavailableError, TokenUsage
from ahr.processing.llm_standby import StandbyPurpose, standby_for
from ahr.rag.anchor import Siblings, choose_anchors, sentences_by_citation, visible_siblings
from ahr.rag.answer import (
    ANSWER_PROMPT_VERSION,
    MAX_EVIDENCE,
    MAX_PARENT_CHARS,
    NUMERIC_AUDIT_SYSTEM_PROMPT,
    NUMERIC_REPAIR_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
    Answer,
    Citation,
    Evidence,
    apply_numeric_edits,
    bind_citations,
    build_numeric_audit_prompt,
    build_user_prompt,
    check_invariants,
    drop_citations,
    drop_uncited_sentences,
    has_unsafe_percentage_currency_mix,
    load_evidence,
    needs_numeric_relation_audit,
    parse_model_output,
    parse_numeric_audit_output,
    public_evidence_text,
    summarise_considered,
)
from ahr.rag.cache import (
    ANSWER_PIPELINE_VERSION,
    answer_key,
    corpus_fingerprint,
    deepseek_tariff_fingerprint,
    get_answer,
    get_embedding,
    put_answer,
    put_embedding,
    record,
    semantic_lookup,
    semantic_remember,
)
from ahr.rag.cache import client as cache_client
from ahr.rag.citation_checks import check_citation_targets
from ahr.rag.conversation import Turn, remember, resolve_entity_followup, rewrite, turns_for
from ahr.rag.current_pricing import (
    CURRENT_PRICING_PROMPT,
    PRICE_GAP,
    contains_price_amount,
    current_deepseek_pricing,
    official_tariff,
    reject_current_price_citations,
    strip_incidental_price_tail,
)
from ahr.rag.dated_notices import notice_question, resolve_notice
from ahr.rag.dimensions import Candidate, apply_dimensions
from ahr.rag.embeddings import EmbeddingClient
from ahr.rag.excerpts import focus_excerpt, numeric_targets
from ahr.rag.folding import MAX_PER_STORY, fold_by_story, load_chunk_facts, main_source_first
from ahr.rag.fusion import apply_boosts, reciprocal_rank_fusion
from ahr.rag.incremental import AnswerStream, JsonStringExtractor
from ahr.rag.meta import answer_meta, looks_like_meta
from ahr.rag.model_brief import (
    BRIEF_SYSTEM_PROMPT,
    CAPABILITY_SYSTEM_PROMPT,
    COMPOSITE_BRIEF_VERSION,
    brief_queries,
    capability_for_extraction,
    load_publishers,
    prepare_evidence,
    render_brief,
    select_named_capabilities,
    select_release_passages,
    verify_releases,
)
from ahr.rag.parent import expand_many
from ahr.rag.planner import (
    DISPLAY_TIMEZONE,
    RetrievalPlan,
    TimeRange,
    is_daily_brief,
    plan_from_dict,
    range_from_dates,
)
from ahr.rag.planner import plan as build_plan
from ahr.rag.release_evidence import release_candidates, requested_release_version
from ahr.rag.rerank import DEFAULT_TOP_N, RerankClient, RerankUnavailableError
from ahr.rag.retrieval import (
    EXCERPT_CHARS,
    KEYWORD_FTS_TOP_K,
    TEMPORAL_SQL_TOP_K,
    VECTOR_PASSAGE_TOP_K,
    ChunkHit,
    dense_search,
    entity_names,
    expand_vendor_aliases,
    expand_vendor_entity_ids,
    load_chunk_excerpts,
    load_chunk_texts,
    load_item_metadata,
    named_capability_search,
    resolve_query_entities,
    sparse_search,
    temporal_search,
)
from ahr.rag.router import DEFAULT_CANDIDATES
from ahr.rag.router import choose as choose_route
from ahr.rag.safety import credential_labels
from ahr.rag.support import (
    SUPPORT_THRESHOLD,
    is_weak_retrieval,
    score_citations,
    summarise,
    unsupported_numbers,
)
from ahr.rag.temporal import Scored, apply_temporal_fit
from ahr.rag.trace import (
    DROPPED_BUDGET,
    DROPPED_DOCUMENT_CAP,
    DROPPED_ENTITY_SCOPE,
    DROPPED_SOURCE_CAP,
    DROPPED_STORY_FOLD,
    EVIDENCE_UNCITED,
    RetrievalTrace,
)
from ahr.rag.trace import load as load_trace
from ahr.rag.trace import persist as persist_trace

logger = logging.getLogger(__name__)

# §7 lets one story keep a main source plus two corroborating ones; a single
# publisher gets the same allowance across *different* stories. Three is
# enough for "llama.cpp shipped these versions" to still be answerable from
# llama.cpp, and not enough for one publisher to fill a ten-slot budget.
MAX_PER_SOURCE = 3
FOLLOWUP_EVIDENCE_MISSING = "检索范围内没有找到该实体的原文证据"
GENERATION_UNAVAILABLE = "生成服务暂时不可用，请重试。"
DAILY_BRIEF_EVIDENCE_MISSING = "检索范围内没有找到带发布时间的原文"
DAILY_BRIEF_PROMPT_VERSION = f"{ANSWER_PROMPT_VERSION}-daily-brief-v1"
DAILY_BRIEF_PROMPT = (
    "将检索范围内的关键 AI 动态整理成至多五条简报。同一事件只列一次，"
    "每条附原文编号。事件可少于五条，勿用未核实内容凑数。"
)

# Kept as the default depth; the per-question choice lives in `router.py`.
RERANK_CANDIDATES = DEFAULT_CANDIDATES

# Called as each stage completes, so a caller can report progress while the
# query is still running. Optional: nothing in the pipeline depends on it, and
# the evaluation runs pass nothing.
StageReporter = Callable[[str, dict[str, Any]], Awaitable[None]]

# Called with each piece of the answer as it becomes safe to display. Also
# optional, and for the same reason: the evaluation harness wants the finished
# answer and nothing else.
DeltaReporter = Callable[[str], Awaitable[None]]


def add_stage_event(name: str, elapsed_ms: int, detail: dict[str, Any]) -> None:
    """Record one stage on the current span, if tracing is on."""
    if not tracing.enabled():
        return
    try:
        from opentelemetry import trace as otel

        current = otel.get_current_span()
        attributes = {
            f"ahr.{k}": v for k, v in detail.items() if isinstance(v, (str, int, float, bool))
        }
        current.add_event(f"stage.{name}", {**attributes, "ahr.ms": elapsed_ms})
    except Exception:
        logger.warning("could not record retrieval stage")


async def _db_read[T](connection: Any, read: Callable[[], T]) -> T:
    """Let SSE and other requests run during a synchronous PostgreSQL read.

    Each caller waits for its own read on the existing transaction. Never
    close/rollback the connection while a thread still owns its cursor.
    """
    cancelled = threading.Event()

    def run() -> T:
        if cancelled.is_set():  # Cancelled while waiting for a worker slot.
            raise asyncio.CancelledError
        return read()

    worker = asyncio.create_task(asyncio.to_thread(run))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        cancelled.set()

        # asyncio cancellation alone cannot stop a libpq call. A cancel request
        # is best effort and must finish before this connection can be reused.
        async def drain() -> None:
            if not worker.done():
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(connection.cancel_safe, timeout=2.0)
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await worker

        cleanup = asyncio.create_task(drain())
        while not cleanup.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(cleanup)
        raise


async def _noop_stage(name: str, detail: dict[str, Any]) -> None:
    return None


def _latest_window(turns: list[Turn]) -> TimeRange | None:
    """The range this conversation is currently looking at.

    Newest first, so a follow-up that widens the window sets the scope for the
    turns after it rather than being overruled by the opening question forever.
    A turn that resolved no window contributes nothing and is skipped rather
    than treated as 「all time」 — otherwise one undated follow-up would erase
    the conversation's scope for every turn after it.
    """
    for turn in reversed(turns):
        if not turn.window:
            continue
        start_text, end_text = turn.window
        try:
            if len(start_text) == len(end_text) == 10:
                first, last = date.fromisoformat(start_text), date.fromisoformat(end_text)
                if first <= last:
                    return range_from_dates(first, last)
                continue
            start, end = datetime.fromisoformat(start_text), datetime.fromisoformat(end_text)
        except (TypeError, ValueError):
            # A malformed stored range is not worth failing an answer over.
            continue
        if start.tzinfo is not None and end.tzinfo is not None and start < end:
            start, end = start.astimezone(DISPLAY_TIMEZONE), end.astimezone(DISPLAY_TIMEZONE)
            last_day = (end - timedelta(microseconds=1)).date()
            return TimeRange(start, end, explicit=True, label=f"{start:%Y-%m-%d} 至 {last_day}")
    return None


# A sentence that describes what the evidence does *not* contain. Anchored to
# the start so a factual assertion cannot be smuggled in front of one; the
# absence of a digit is the second guard, because 「证据里没提到 X，不过 X 是
# 70B」 is an assertion wearing a scope statement's opening words.
_SCOPE_RE = re.compile(
    # An optional 「根据/依据/从…」 preamble, then the evidence noun. Anchoring
    # straight at the noun missed 「根据现有证据，无法判断 A 和 B 是否一样。」 —
    # a textbook scope statement that fell through to the generic message. The
    # preamble is a closed set of prepositions, so nothing assertive fits in
    # front of it.
    # The preamble takes no filler: the evidence noun must follow it directly.
    # Allowing any words between them let 「根据我的知识，证据里没有提到…」 through
    # — a sentence whose opening states the exact thing this pipeline forbids.
    r"^(?:(?:根据|依据|按照|从)\s*)?"
    r"(?:检索(?:到)?的?(?:内容|结果)|现有证据|现有材料|证据|资料|语料)"
    r"[^。！？]*?(?:未|没有|不包含|缺少|无法判断|无法确认|无法回答)[^。！？]*[。！？]?$"
)
_ASSERTION_MARKERS = ("但", "不过", "然而", "实际上", "事实上")

# A digit that *starts* a token is a quantity; a digit inside one is part of a
# name. 「Mem0」「gemma-4」「v1.96.0-rc.1」 are what these questions are about,
# and rejecting every sentence containing a digit threw away most real scope
# statements to catch 「…，不过是 70B」. The lookbehind is the whole rule.
_QUANTITY_RE = re.compile(r"(?<![A-Za-z0-9.\-])\d")


def _scope_statement(dropped: list[str]) -> str | None:
    """The model's own account of what it could not find, when it is only that.

    Used as a refusal explanation, never as an answer: it is uncited by
    construction, so it must not reach the page as a claim. What it replaces is
    a generic sentence that told the reader strictly less than the system knew.

    A candidate is rejected outright if it carries any hedge word or digit —
    both are how a real assertion rides along inside a sentence that opens like
    a scope statement.
    """
    for sentence in dropped:
        text = sentence.strip()
        if not _SCOPE_RE.match(text):
            continue
        if any(marker in text for marker in _ASSERTION_MARKERS):
            continue
        if _QUANTITY_RE.search(text):
            continue
        return text
    return None


def _window_of(answer: Answer) -> tuple[str, str] | None:
    """This answer's resolved range, with its half-open bounds and timezone."""
    time_range = getattr(answer.plan, "time_range", None) if answer.plan else None
    if time_range is None:
        return None
    return (time_range.start.isoformat(), time_range.end.isoformat())


@contextlib.contextmanager
def _measure_call(timing_ms: dict[str, int], name: str) -> Iterator[None]:
    """Keep failed calls visible too, without double-counting stage totals."""
    started = time.monotonic()
    try:
        yield
    finally:
        timing_ms[name] = int((time.monotonic() - started) * 1000)


def _record_stage_tokens(metrics: dict[str, Any], name: str, usage: TokenUsage) -> None:
    """Snapshot before merging into the billable total. Omit unreported usage."""
    if usage.prompt_tokens or usage.completion_tokens or usage.cached_tokens:
        metrics.setdefault("stage_tokens", {})[name] = {
            "prompt": usage.prompt_tokens,
            "completion": usage.completion_tokens,
            "cached": usage.cached_tokens,
        }


async def _generate(
    llm: LlmClient,
    *,
    system_prompt: str,
    user_prompt: str,
    evidence: list[Evidence],
    on_delta: DeltaReporter | None,
    timing_ms: dict[str, int] | None = None,
) -> tuple[str, TokenUsage]:
    """Produce the model's raw response, streaming it out when someone is listening.

    Both paths return the same complete string, which is then parsed, bound and
    checked exactly as before. Streaming changes when the reader sees the answer,
    never what the server considers the answer to be — if the two could differ,
    the streamed copy would be an unverified second source of truth.
    """
    if on_delta is None:
        return await llm.summarize(
            system_prompt=system_prompt, user_prompt=user_prompt, json_mode=True
        )

    usage = TokenUsage()
    extractor = JsonStringExtractor("answer_markdown")
    stream = AnswerStream(evidence)
    raw: list[str] = []
    stream_started = time.monotonic()

    def record_first(key: str) -> None:
        if timing_ms is not None and key not in timing_ms:
            timing_ms[key] = int((time.monotonic() - stream_started) * 1000)

    async for piece in llm.stream_summarize(
        system_prompt=system_prompt, user_prompt=user_prompt, usage=usage, json_mode=True
    ):
        if piece.strip():
            record_first("generation_first_content")
        raw.append(piece)
        prose = extractor.feed(piece)
        if not prose:
            continue
        visible = stream.feed(prose)
        if visible:
            record_first("generation_first_draft")
            await on_delta(visible)

    tail = stream.finish()
    if tail:
        record_first("generation_first_draft")
        await on_delta(tail)

    return "".join(raw), usage


async def retrieve(
    connection: Any,
    question: str,
    *,
    embedder: EmbeddingClient,
    reranker: RerankClient | None,
    asked_at: datetime,
    on_stage: StageReporter | None = None,
    trace: RetrievalTrace | None = None,
    query_vector: list[float] | None = None,
    window_override: tuple[date, date] | None = None,
    inherited_window: TimeRange | None = None,
    time_question: str | None = None,
    followup_entity_id: str | None = None,
    required_release_version: str | None = None,
    corpus_cutoff: datetime | None = None,
    frozen_plan: RetrievalPlan | None = None,
    temporal_content_type: str | None = None,
    temporal_official_only: bool = False,
) -> tuple[list[ChunkHit], RetrievalPlan, dict[str, Any]]:
    """The B4 pipeline, returning hits, the frozen plan, and what happened.

    `trace` observes; it never decides. Every number it records is already
    computed here and discarded at the next hand-off — channel ranks disappear
    into RRF, and `FusedHit.channels` / `.boosts` are read by nothing.

    `corpus_cutoff` is for evaluation only: the corpus as it stood at that
    moment. It narrows what the channels can return and nothing else — the
    plan, and so the window the answer states, stay exactly what a reader
    would have got.
    """
    started = time.monotonic()
    stages: dict[str, int] = {}
    report = on_stage or _noop_stage

    async def mark(name: str, since: float, **detail: Any) -> None:
        stages[name] = int((time.monotonic() - since) * 1000)
        # The stages already announce themselves for the progress stream, so
        # the span events hang off that rather than wrapping each stage
        # separately — nine call sites would drift, one does not.
        add_stage_event(name, stages[name], detail)
        await report(name, {"ms": stages[name], **detail})

    step = time.monotonic()
    retrieval_plan = frozen_plan or build_plan(
        question,
        asked_at=asked_at,
        window_override=window_override,
        inherited_window=inherited_window,
        time_question=time_question,
        strict_inherited_window=followup_entity_id is not None,
    )
    await mark(
        "plan",
        step,
        query_type=retrieval_plan.query_type,
        time_range=(retrieval_plan.time_range.label if retrieval_plan.time_range else None),
    )

    window = None
    if retrieval_plan.time_range is not None:
        window = (retrieval_plan.time_range.start, retrieval_plan.time_range.end)
    filter_window = window if retrieval_plan.freshness_required else None
    temporal_window = window
    published_only = bool(
        retrieval_plan.time_range and retrieval_plan.time_range.basis == "published_time"
    )
    if corpus_cutoff is not None:
        filter_window = bound_to_cutoff(filter_window, corpus_cutoff)
        temporal_window = bound_to_cutoff(window, corpus_cutoff) if window else None

    # The caller may have embedded the question already — it has to, if it
    # wants to consult the semantic cache, which needs the vector to look
    # anything up. Re-embedding here would pay for the same vector twice.
    step = time.monotonic()
    vector = query_vector if query_vector is not None else (await embedder.embed([question]))[0]
    await mark("embed", step, cached=query_vector is not None)

    step = time.monotonic()
    dense = await _db_read(
        connection,
        lambda: dense_search(
            connection,
            vector,
            limit=VECTOR_PASSAGE_TOP_K,
            window=filter_window,
            published_only=published_only,
        ),
    )
    await mark("dense", step, found=len(dense))

    # Entities before the keyword channel, not after. They were resolved further
    # down for the §6 boosts alone, but the same resolution is what lets the
    # question 「智谱最近发布了什么」 also search for GLM and Zhipu — and keyword
    # retrieval is the channel that matches strings, so the expansion has to
    # reach it before it runs.
    def resolve_terms() -> tuple[frozenset[str], list[str], list[str]]:
        query_entities = (
            frozenset({followup_entity_id})
            if followup_entity_id
            else resolve_query_entities(connection, question)
        )
        family = expand_vendor_entity_ids(connection, query_entities)
        aliases = expand_vendor_aliases(connection, query_entities)
        return family, aliases, entity_names(connection, query_entities)

    query_family_entities, aliases, names = await _db_read(connection, resolve_terms)

    step = time.monotonic()
    sparse = await _db_read(
        connection,
        lambda: sparse_search(
            connection,
            question,
            limit=KEYWORD_FTS_TOP_K,
            window=filter_window,
            extra_terms=aliases,
            entity_terms=names + aliases,
            published_only=published_only,
        ),
    )
    await mark("sparse", step, found=len(sparse), aliases=len(aliases))

    channels: dict[str, list[ChunkHit]] = {"dense": dense, "sparse": sparse}
    if temporal_window is not None:
        step = time.monotonic()
        temporal = await _db_read(
            connection,
            lambda: temporal_search(
                connection,
                window=temporal_window,
                limit=TEMPORAL_SQL_TOP_K,
                content_type=temporal_content_type,
                official_only=temporal_official_only,
                entity_ids=query_family_entities,
                published_only=published_only,
            ),
        )
        temporal_channel = "entity_temporal" if query_family_entities else "temporal"
        channels[temporal_channel] = temporal
        await mark("temporal", step, found=len(temporal))
    if trace is not None:
        for name, rows in channels.items():
            trace.record_channel(name, rows)

    step = time.monotonic()
    fused = reciprocal_rank_fusion(channels)
    item_ids = sorted({h.content_item_id for h in fused})
    metadata = await _db_read(connection, lambda: load_item_metadata(connection, item_ids))
    if followup_entity_id:
        # An accepted official release can be tagged with its repository slug
        # or vendor rather than the SDK name used in the conversation. Only
        # an exact tag from a uniquely identified official repository in the
        # resolved date window can bypass the subject-id check.
        exact_release_ids: set[str] = set()
        if required_release_version and filter_window is not None and fused:
            start, end = filter_window
            in_window = [
                hit
                for hit in fused
                if (published := metadata.get(hit.content_item_id, {}).get("published_at"))
                is not None
                and start <= published < end
            ]
            chunk_ids = [hit.chunk_id for hit in in_window]
            facts = await _db_read(connection, lambda: load_chunk_facts(connection, chunk_ids))
            exact = release_candidates(question, required_release_version, in_window, facts)
            exact_release_ids = {hit.chunk_id for hit in exact or ()}
        excluded = {
            hit.chunk_id: DROPPED_ENTITY_SCOPE
            for hit in fused
            if hit.chunk_id not in exact_release_ids
            and followup_entity_id
            not in metadata.get(hit.content_item_id, {}).get("subject_entities", ())
        }
        fused = [hit for hit in fused if hit.chunk_id not in excluded]
        if trace is not None:
            trace.record_outcomes(excluded)
    fused = apply_boosts(
        fused,
        metadata,
        query_type=retrieval_plan.query_type,
        window=window,
        query_entities=query_family_entities,
    )
    await mark("fuse", step, found=len(fused), entities=len(query_family_entities))
    if trace is not None:
        trace.record_fusion(fused)

    hits = [
        ChunkHit(
            chunk_id=h.chunk_id,
            content_item_id=h.content_item_id,
            score=h.score,
            title=h.title,
            source_name=h.source_name,
            source_id=h.source_id,
            source_tier=h.source_tier,
            channels=h.channels,
        )
        for h in fused
    ]

    # How deep the cross-encoder goes is a routing decision, measured per
    # question type rather than fixed (B12). See `router.py` for why the two
    # obvious "skip the reranker" rules were rejected by the golden set.
    route = choose_route(retrieval_plan.query_type)

    degraded: list[str] = []
    # The cross-encoder's best absolute score, kept before `_rank_by_dimensions`
    # overwrites `.score` with the §6 composite. See `retrieval_confidence`.
    top_rerank: float | None = None
    step = time.monotonic()
    if reranker is not None and hits:
        candidates = hits[: route.rerank_candidates]
        texts = await _db_read(
            connection, lambda: load_chunk_texts(connection, [h.chunk_id for h in candidates])
        )
        documents = [texts.get(h.chunk_id, h.title) for h in candidates]
        try:
            scored = await reranker.rerank(question, documents, top_n=DEFAULT_TOP_N)
            top_rerank = max((score for _, score in scored), default=None)
            reordered = [
                ChunkHit(
                    chunk_id=candidates[i].chunk_id,
                    content_item_id=candidates[i].content_item_id,
                    score=score,
                    title=candidates[i].title,
                    source_name=candidates[i].source_name,
                    source_id=candidates[i].source_id,
                    source_tier=candidates[i].source_tier,
                    channels=candidates[i].channels,
                )
                for i, score in scored
            ]
            # §6's other three dimensions, applied to the cross-encoder's
            # output and *before* the tail is appended — exactly the order B7
            # and B9 measured. Applying them to the merged list would also
            # reorder the candidates the reranker never scored, which is not
            # the configuration either evaluation ran.
            reordered = _rank_by_dimensions(
                connection, reordered, question, query_type=retrieval_plan.query_type
            )
            reordered = _rank_by_recency(
                connection,
                reordered,
                window=window,
                freshness_required=retrieval_plan.freshness_required,
            )

            if trace is not None:
                trace.record_rerank(reordered)

            taken = {h.chunk_id for h in reordered}
            hits = reordered + [h for h in hits if h.chunk_id not in taken]
        except RerankUnavailableError as exc:
            # §5 requires degradation to be recorded rather than silent. A dead
            # reranker costs ranking quality; it must not cost the answer.
            logger.warning("rerank unavailable, using fused order: %s", exc)
            degraded.append("rerank")
    elif reranker is None:
        degraded.append("rerank")
    await mark(
        "rerank",
        step,
        degraded=bool(degraded),
        candidates=route.rerank_candidates,
        top_score=round(top_rerank, 4) if top_rerank is not None else None,
    )

    if trace is not None:
        trace.record_final(hits)

    metrics = {
        "route": route.as_metrics(),
        "channels": {name: len(rows) for name, rows in channels.items()},
        # The names the question was expanded to, so the reader can see the
        # system read 智谱 as also meaning GLM rather than guess why an
        # unrelated-looking document was cited.
        "aliases": aliases,
        "fused": len(fused),
        # The cross-encoder's best absolute score for this question. Recorded,
        # not acted on — see `support.is_weak_retrieval` for why this codebase
        # makes a signal earn a gate on the golden set first.
        #
        # Why it is worth recording at all: nothing upstream of generation has
        # an absolute quality bar. Dense and sparse are `ORDER BY … LIMIT n`,
        # RRF fuses on rank and discards the scores, and `apply_boosts`
        # min-max-normalises what is left, so the worst hit in every result set
        # becomes 0.0 and the best becomes 1.0 whether or not either is any
        # good. Ten passages come back for every question; when the corpus
        # holds nothing, they are the ten least-bad.
        #
        # Measured over 15 traced questions annotated on 2026-08-30, this is
        # the one number that survives that flattening. Below 0.15 it caught 4
        # of 6 unanswerable questions with 0 of 9 answerable ones misfired,
        # while top-1 dense similarity sat at 0.53–0.61 for the unanswerable
        # and 0.55–0.77 for the answerable — overlapping, so the cheap channel
        # cannot carry this. n=15 is a hypothesis, not a threshold.
        "retrieval_confidence": round(top_rerank, 4) if top_rerank is not None else None,
        "degraded": degraded,
        "retrieval_ms": int((time.monotonic() - started) * 1000),
        "stages_ms": stages,
    }
    return hits, retrieval_plan, metrics


def _rank_by_dimensions(
    connection: Any,
    hits: list[ChunkHit],
    question: str,
    *,
    query_type: str,
) -> list[ChunkHit]:
    """B9: §6's `directness` and `source_fit` over the reranked passages.

    Measured against B7 on the golden set: MRR 0.8645 -> 0.8731, `timeline`
    MRR +4.5pt, `explainer` Recall@10 +3.3pt, nothing worse than -0.0007.
    """
    metadata = load_item_metadata(connection, sorted({h.content_item_id for h in hits}))
    candidates = [
        Candidate(
            key=hit.chunk_id,
            relevance=hit.score,
            title=hit.title,
            source_tier=(
                str(tier)
                if (tier := metadata.get(hit.content_item_id, {}).get("source_tier"))
                else None
            ),
        )
        for hit in hits
    ]
    order = apply_dimensions(candidates, question=question, query_type=query_type)
    by_id = {hit.chunk_id: hit for hit in hits}
    return [by_id[key] for key in order if key in by_id]


def _rank_by_recency(
    connection: Any,
    hits: list[ChunkHit],
    *,
    window: tuple[datetime, datetime] | None,
    freshness_required: bool,
) -> list[ChunkHit]:
    """B7: blend relevance with recency, for time-scoped questions only.

    A cross-encoder has no way to know that this morning's release beats an
    equally relevant one from three weeks ago. Measured at `recent_updates`
    MRR 0.6484 -> 0.7522, with the other five categories identical rank for
    rank — `freshness_required` keeps it entirely out of their way.
    """
    if not freshness_required:
        return hits

    metadata = load_item_metadata(connection, sorted({h.content_item_id for h in hits}))
    scored = [
        Scored(
            key=hit.chunk_id,
            relevance=hit.score,
            published_at=metadata.get(hit.content_item_id, {}).get("published_at"),
        )
        for hit in hits
    ]
    order = apply_temporal_fit(scored, window=window, freshness_required=True)
    by_id = {hit.chunk_id: hit for hit in hits}
    return [by_id[key] for key in order if key in by_id]


def select_evidence(
    connection: Any,
    hits: list[ChunkHit],
    *,
    question: str = "",
    required_release_version: str | None = None,
    per_item: int = 2,
    per_source: int = MAX_PER_SOURCE,
    limit: int = MAX_EVIDENCE,
    trace: RetrievalTrace | None = None,
    daily_brief: bool = False,
) -> tuple[list[str], dict[str, Any]]:
    """Turn a ranking into an evidence set: cap per document and per source, then fold events.

    Three different redundancies, so three rules. They are not variants of each
    other and none subsumes the rest:

    * **per document** — one long release note filling every slot with its own
      paragraphs;
    * **per source** — one prolific publisher filling them with *different*
      documents;
    * **story folding** — one *event* filling them with three outlets' coverage.

    The per-source rule is the newest and was found by measurement, not design.
    Asked "最近 llama.cpp 发布了哪些版本", the answer cited **10 passages from 10
    documents, all from llama.cpp Releases** — a source holding 4.01% of the
    corpus took 100% of the evidence. Each release is its own `content_item` and
    its own story, so the document cap and the fold both passed it through: 81
    separate items means the document cap alone permits 162 passages from one
    publisher.

    An answer built from one publisher is not corroborated, however many
    documents it quotes. That is the same argument story folding already makes
    about outlets covering one event, applied one level up.

    `trace` records *which* rule removed each passage. From the finished answer
    they look identical and they mean different things — over-represented
    document, over-represented publisher, over-represented event.
    """
    # Facts up front now, because the source cap needs `source_id` *while*
    # capping rather than after it. Bounded to a multiple of the budget: the
    # ranking below this depth cannot reach the evidence set anyway.
    if daily_brief:
        per_item = 1
        limit = min(limit, 5)
    pool = [hit for hit in hits[: limit * 6]]
    facts = load_chunk_facts(connection, [hit.chunk_id for hit in pool])
    version = required_release_version or requested_release_version(question)
    release = release_candidates(question, version, pool, facts) if version else None
    if required_release_version and release is None:
        # A version resolved from the conversation needs positive official
        # evidence. Unmatched repositories must not re-open the general pool.
        release = []
    if release is not None:
        pool = release

    capped: list[str] = []
    seen: dict[str, int] = {}
    by_source: dict[str, int] = {}
    outcomes: dict[str, str] = {}
    for hit in pool:
        count = seen.get(hit.content_item_id, 0)
        if count >= per_item:
            outcomes[hit.chunk_id] = DROPPED_DOCUMENT_CAP
            continue

        fact = facts.get(hit.chunk_id)
        # An unknown source is never capped: missing metadata must not decide
        # what the reader sees, and it would silently favour whatever happens to
        # be joined successfully.
        if fact is not None and "entity_temporal" not in hit.channels:
            taken = by_source.get(fact.source_id, 0)
            if taken >= per_source:
                outcomes[hit.chunk_id] = DROPPED_SOURCE_CAP
                continue
            by_source[fact.source_id] = taken + 1

        seen[hit.content_item_id] = count + 1
        capped.append(hit.chunk_id)
        # Fold from a wider pool than the budget: passages dropped as duplicate
        # coverage have to be replaced by the next distinct thing, not simply
        # leave the evidence set short.
        if len(capped) >= limit * 3:
            break

    fold_reasons: dict[str, str] = {}
    folded = fold_by_story(
        capped,
        facts,
        limit=limit,
        reasons=fold_reasons,
        story_limit=1 if daily_brief else MAX_PER_STORY,
    )
    ordered = main_source_first(folded, facts)

    if trace is not None:
        for chunk_id in folded:
            outcomes[chunk_id] = EVIDENCE_UNCITED
        for chunk_id, why in fold_reasons.items():
            outcomes[chunk_id] = DROPPED_BUDGET if why == "budget" else DROPPED_STORY_FOLD
        trace.record_outcomes(outcomes)

    stats: dict[str, Any] = {
        "candidates": len(capped),
        "after_story_folding": len(folded),
        "stories_folded": len(capped) - len(folded),
        # How many publishers the answer can possibly draw on. One is not a
        # failure — most releases genuinely have a single announcer — but it is
        # the difference between a corroborated answer and one outlet's word,
        # and the reader is shown it rather than left to count the cards.
        "distinct_sources": len({facts[c].source_id for c in ordered if c in facts}),
        "source_capped": sum(1 for why in outcomes.values() if why == DROPPED_SOURCE_CAP),
    }
    if release is not None:
        stats["requested_release_version"] = version
        stats["release_evidence_missing"] = not ordered
    return ordered, stats


@dataclass
class _CacheState:
    """What the cache lookup learned, carried into the uncached path.

    The vector especially: a semantic miss has still embedded the question, and
    discarding it would make every miss pay for the same vector twice.
    """

    key: str
    fingerprint: str
    vector: list[float] | None = None
    embedding_hit: bool = False
    allow_semantic: bool = True

    def as_metrics(self) -> dict[str, Any]:
        return {
            "outcome": "miss",
            "embedding": "hit" if self.embedding_hit else "miss",
            "fingerprint": self.fingerprint[:8],
        }


def _citation_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _replay(payload: dict[str, Any], *, outcome: str, similarity: float | None) -> Answer:
    """Rebuild an `Answer` from a cached payload.

    Citations are rehydrated into real `Citation` objects rather than passed
    through as dicts, so a cached answer serialises through exactly the same
    `as_dict` as a fresh one. A second serialisation path is how the cached copy
    would start to differ from the live one without anybody noticing.

    `queryId` is kept from the original: a cache hit *is* that answer, and its
    permalink already holds the trace and the citations that explain it.
    """
    citations = [
        Citation(
            number=int(row.get("number", index + 1)),
            chunk_id=str(row.get("chunkId", "")),
            content_item_id=str(row.get("itemId", "")),
            claim_text=public_evidence_text(str(row.get("claim") or "")),
            title=str(row.get("title") or ""),
            source_name=str(row.get("sourceName") or ""),
            canonical_url=str(row.get("url") or ""),
            published_at=_citation_timestamp(row.get("publishedAt")),
            observed_at=_citation_timestamp(row.get("observedAt")),
            source_tier=str(row.get("sourceTier") or "secondary"),
            story_slug=row.get("storySlug"),
            independent_sources=int(row.get("independentSources") or 1),
            support_score=row.get("supportScore"),
            excerpt=str(row.get("excerpt") or ""),
        )
        for index, row in enumerate(payload.get("citations") or [])
    ]

    answer = Answer(
        question=str(payload.get("question", "")),
        answer_markdown=public_evidence_text(str(payload.get("answerMarkdown", ""))),
        citations=citations,
        limitations=[public_evidence_text(str(x)) for x in payload.get("limitations") or []],
        refused=False,
        # Rehydrated, not dropped: without it the page loses the query type and
        # the resolved time window, which are exactly what shows a reader that
        # "最近" became a real interval.
        plan=plan_from_dict(payload.get("plan")),
        model=payload.get("model"),
        metrics={
            **(payload.get("metrics") or {}),
            "cache": {"outcome": outcome, "similarity": similarity},
        },
        considered=list(payload.get("considered") or []),
    )
    answer.query_id = payload.get("queryId")
    # The published dates are dropped on the way through JSON; the permalink
    # carries the authoritative copy, and a wrong date is worse than none.
    return answer


async def _from_cache(
    connection: Any,
    question: str,
    *,
    embedder: EmbeddingClient,
    asked_at: datetime,
    report: StageReporter,
    bypass: bool = False,
    window_override: tuple[date, date] | None = None,
    inherited_window: TimeRange | None = None,
    time_question: str | None = None,
    followup_entity_id: str | None = None,
    required_release_version: str | None = None,
    brief_plan: RetrievalPlan | None = None,
) -> tuple[Answer | None, _CacheState]:
    """Serve from cache when it is safe to, and report why when it is not.

    Two layers, in cost order. The exact key is checked before any provider is
    touched at all; the semantic near-match needs the question embedded, so it
    comes after that one call and still saves rerank and generation — 81% of a
    query by the latency run's measurement.

    Every failure path returns a miss. A cache that can break the feature is
    worse than no cache, so nothing here raises.
    """
    plan = brief_plan or build_plan(
        question,
        asked_at=asked_at,
        window_override=window_override,
        inherited_window=inherited_window,
        time_question=time_question,
        strict_inherited_window=followup_entity_id is not None,
    )
    current_pricing = current_deepseek_pricing(question)
    corpus = await _db_read(
        connection,
        lambda: corpus_fingerprint(
            connection, freshness_required=plan.freshness_required or current_pricing
        ),
    )
    window = plan.time_range
    scope = (
        f"{window.start.isoformat()}/{window.end.isoformat()}/{plan.freshness_required}"
        if window
        else "unbounded"
    )
    # Both cache paths share the same scope. Semantic similarity between
    # questions cannot make two different time intervals interchangeable.
    # The semantic index also excludes answers cached under an older gate.
    fingerprint = f"{corpus}|{ANSWER_PROMPT_VERSION}|{ANSWER_PIPELINE_VERSION}|time-v1:{scope}"
    if window and window.basis == "published_time":
        fingerprint += f"|published_time:{DAILY_BRIEF_PROMPT_VERSION}"
    if notice := notice_question(question, plan):
        fingerprint += f"|dated-notice:{notice.subject}:{notice.perspective}"
    if current_pricing:
        fingerprint += f"|deepseek-current-price:{deepseek_tariff_fingerprint(connection)}"
    if brief_plan is not None:
        fingerprint += f"|{COMPOSITE_BRIEF_VERSION}"
    if followup_entity_id:
        fingerprint += f"|subject:{followup_entity_id}"
    if required_release_version:
        fingerprint += f"|required-release-v2:{required_release_version}"
    key = answer_key(
        question,
        fingerprint=fingerprint,
        prompt_version=ANSWER_PROMPT_VERSION,
    )
    state = _CacheState(
        key=key,
        fingerprint=fingerprint,
        allow_semantic=(
            not current_pricing
            and brief_plan is None
            and required_release_version is None
            and requested_release_version(question) is None
        ),
    )
    client = cache_client()

    step = time.monotonic()
    stored = None if bypass else await get_answer(client, key)
    if stored is not None:
        await record(client, "exact")
        await report("cache", {"ms": int((time.monotonic() - step) * 1000), "outcome": "exact"})
        return _replay(stored, outcome="exact", similarity=None), state

    if brief_plan is not None:
        # Embedding the composite question would be wasted: each branch has its own query.
        await record(client, "miss")
        return None, state

    # Layer 2 needs the vector, so the embedding happens here rather than inside
    # `retrieve`, and is handed onward so it is only paid for once.
    vector = await get_embedding(client, embedder.model_name, question)
    state.embedding_hit = vector is not None
    if vector is None:
        try:
            vector = (await embedder.embed([question]))[0]
        except Exception as exc:  # noqa: BLE001 - let `retrieve` raise it properly
            logger.warning("cache pre-embed failed, falling through: %s", exc)
            await record(client, "embed_miss")
            return None, state
        await put_embedding(client, embedder.model_name, question, vector)
        await record(client, "embed_miss")
    else:
        await record(client, "embed_hit")

    state.vector = vector

    # Nearby version numbers can be nearly identical embeddings.
    near = (
        await semantic_lookup(client, vector, fingerprint=fingerprint)
        if state.allow_semantic and not bypass
        else None
    )
    if near is not None:
        neighbour, similarity = near
        stored = await get_answer(client, neighbour)
        if stored is not None:
            await record(client, "semantic")
            await report(
                "cache",
                {
                    "ms": int((time.monotonic() - step) * 1000),
                    "outcome": "semantic",
                    "similarity": round(similarity, 4),
                },
            )
            return _replay(stored, outcome="semantic", similarity=round(similarity, 4)), state

    await record(client, "miss")
    return None, state


async def _store_in_cache(answer: Answer, state: _CacheState) -> None:
    """Remember a fresh answer, and index its question for near-matching.

    `put_answer` also guards against storing refusals.
    """
    client = cache_client()
    await put_answer(client, state.key, answer.as_dict())
    if state.allow_semantic and state.vector is not None and not answer.refused:
        await semantic_remember(client, state.vector, key=state.key, fingerprint=state.fingerprint)


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def bound_to_cutoff(
    window: tuple[datetime, datetime] | None, cutoff: datetime
) -> tuple[datetime, datetime]:
    """Cap a channel window at `cutoff`; no window becomes everything up to it.

    The generation evaluation answered golden questions asked on 2026-08-03 from
    whatever the corpus held on the day it ran: RAG-GOLD-080 cited a release
    published on 08-12. Two runs then differed by corpus as much as by code,
    and nothing in the report said which. Retrieval evaluation has frozen its
    corpus this way (`eval.runner.snapshot_window`) since B3.
    """
    if window is None:
        return (_EPOCH, cutoff)
    return (window[0], min(window[1], cutoff))


def _mark_generation_failure(
    metrics: dict[str, Any], exc: LlmUnavailableError, started: float
) -> None:
    metrics["refusal_cause"] = "generation_unavailable"
    metrics["generation_failure"] = {"stage": "generate", "reason": exc.reason}
    metrics["stages_ms"]["generate"] = int((time.monotonic() - started) * 1000)
    logger.warning("generation failed (%s)", exc.reason)


def _audit_candidate(
    reply: dict[str, Any] | None, draft: dict[str, Any], evidence: list[Evidence] | None = None
) -> tuple[dict[str, Any] | None, str]:
    """What an audit reply proposes to publish, and whether it was a verdict or a rewrite.

    An `ok` verdict proposes the draft itself. It is then checked exactly as a
    rewrite would be, so agreeing with an unsafe draft fails the same way as
    writing one — the verdict saves output, never the invariant (ADR-0036).
    """
    if reply is not None and reply.get("verdict") == "repair":
        return None, "repair"
    if reply is not None and reply.get("verdict") == "ok":
        return draft, "ok"
    if reply is not None and reply.get("verdict") == "edit":
        return apply_numeric_edits(draft, reply["edits"], evidence or []), "edited"
    return reply, "rewritten"


def _numeric_audit_rejection(audited: dict[str, Any] | None) -> str | None:
    """Why an audit reply cannot replace the draft, or None when it can (ADR-0023/0034)."""
    if audited is None:
        return "unparseable"
    if has_unsafe_percentage_currency_mix(str(audited.get("answer_markdown") or "")):
        return "unsafe_mix"
    return None


def _finish(result: Answer, started: float, trace: RetrievalTrace) -> None:
    """Measure this execution up to the decision, including verification, before saving it."""
    metrics = result.metrics
    cache = metrics.get("cache", {}).get("outcome")
    cause = metrics.get("refusal_cause")
    if cache in ("exact", "semantic"):
        status, reason = "cached", cache
        # A replay keeps the original citations and evidence provenance. Neither
        # its timings nor its token counts belong to this execution.
        for key in (
            "retrieval_ms",
            "stages_ms",
            "timing_ms",
            "stage_tokens",
            "prompt_tokens",
            "completion_tokens",
            "cached_tokens",
        ):
            metrics.pop(key, None)
        if isinstance(metrics.get("numeric_audit"), dict):
            metrics["numeric_audit"] = {
                k: v for k, v in metrics["numeric_audit"].items() if k != "ms"
            }
    elif result.kind == "clarification":
        status, reason = "clarified", "ambiguous_reference"
    elif cause == "generation_unavailable":
        status, reason = "failed", cause
    elif result.refused:
        status, reason = "refused", cause or "insufficient_evidence"
    else:
        status, reason = "answered", "corpus_stats" if result.kind == "corpus_stats" else "verified"

    metrics["execution"] = {
        "status": status,
        "reason": reason,
        "candidate_count": len(trace.candidates),
    }
    metrics["total_ms"] = int((time.monotonic() - started) * 1000)
    # Retrieval emits its own events. Only include measured post-retrieval
    # durations, with no model output, questions or passages in span attributes.
    for stage in ("select", "parent", "generate", "numeric_audit", "support"):
        elapsed = metrics.get("stages_ms", {}).get(stage)
        if isinstance(elapsed, int):
            add_stage_event(stage, elapsed, {})


async def answer_question(
    question: str,
    *,
    embedder: EmbeddingClient,
    reranker: RerankClient | None,
    llm: LlmClient,
    asked_at: datetime | None = None,
    persist: bool = True,
    on_stage: StageReporter | None = None,
    on_delta: DeltaReporter | None = None,
    bypass_cache: bool = False,
    window_override: tuple[date, date] | None = None,
    conversation_id: str | None = None,
    corpus_cutoff: datetime | None = None,
    allow_paid_standby: bool = False,
) -> Answer:
    """Answer one question, or refuse, and record what was cited.

    `on_delta`, when supplied, receives the answer as it is generated. What it
    receives is already resolved — invented citation numbers are gone and the
    real ones carry their final reading-order number — and nothing reaches it
    until the answer is guaranteed not to become a refusal. See
    `incremental.py`; the verified result still arrives in full at the end.
    """
    moment = asked_at or datetime.now(UTC)
    started = time.monotonic()
    report = on_stage or _noop_stage
    trace = RetrievalTrace()
    await report("prepare", {"started": True})
    if on_stage is not None:
        # An unbounded SSE queue does not yield on put. Let its consumer
        # send the initial frame before opening the synchronous connection.
        await asyncio.sleep(0)
    standby = StandbyPurpose.ANSWER if allow_paid_standby else None

    with (
        tracing.span("rag.answer", question_chars=len(question)),
        psycopg.connect(get_settings().database_url) as connection,
    ):
        # Two cache layers, consulted at the two points where they can save the
        # most: the exact key before anything external is called at all, and the
        # semantic near-match after embedding but before rerank and generation —
        # which together are 81% of a query (ADR-0017).
        # A follow-up becomes a standalone question before anything reads it.
        # Retrieval runs before generation, so resolving 「它呢」 in the generation
        # prompt would leave the retriever searching a query with no content
        # words — the sparse channel drops it entirely and the dense channel
        # matches nothing in particular.
        #
        # The question the reader typed is kept as `asked`; only retrieval sees
        # the rewrite. Storing the rewrite as *the* question would show a reader
        # their own history containing a sentence they never wrote, and would
        # leave nothing to compare against when an answer looks wrong. The
        # rewritten form still reaches the next turn's transcript, through
        # `retrieval_plan.question`.
        asked = question
        rewritten: str | None = None
        turns: list[Turn] = []
        followup_entity_id: str | None = None
        required_release_version: str | None = None
        # The range this conversation is already looking at. The newest turn
        # that resolved one wins, so a follow-up that widens the window sets
        # the scope for the turns after it rather than being overruled by the
        # first question forever.
        inherited_window: TimeRange | None = None
        if conversation_id:
            turns = await turns_for(connection, conversation_id)
            inherited_window = _latest_window(turns)
            daily_request = is_daily_brief(question)
            followup = (
                None if daily_request else resolve_entity_followup(connection, question, turns)
            )
            if followup and followup.clarification:
                result = Answer(
                    question=asked,
                    answer_markdown=followup.clarification,
                    citations=[],
                    kind="clarification",
                    plan=build_plan(
                        asked,
                        asked_at=moment,
                        window_override=window_override,
                        inherited_window=inherited_window,
                    ),
                    metrics={"route": "clarification"},
                    asked_at=moment,
                    conversation_id=conversation_id,
                )
                _finish(result, started, trace)
                if persist:
                    _persist(connection, result)
                    await _extend_thread(result, turns, conversation_id)
                return result
            standalone = question
            if followup and followup.entity:
                standalone = followup.question
                followup_entity_id = followup.entity.entity_id
                required_release_version = followup.release_version
            elif not daily_request:
                standalone, _ = await rewrite(llm, question, turns)
            if standalone != question:
                rewritten = standalone
                question = standalone

        # Before the cache and before retrieval. A question about the site is
        # not a question the index can answer, and retrieval always returns a
        # top-k — so without this branch 「现在有什么信源？」 came back as four
        # llama.cpp release notes summarised into a confident wrong answer.
        #
        # Guarded by the absence of a corpus entity: 「有哪些信源」 is about the
        # site, 「OpenAI 有哪些信源」 is about OpenAI. Reusing the resolver the
        # boosts already use, rather than inventing a second idea of what names
        # a thing.
        if looks_like_meta(question) and not resolve_query_entities(connection, question):
            body, limitations = answer_meta(connection)
            result = Answer(
                question=question,
                answer_markdown=body,
                citations=[],
                limitations=limitations,
                # Not a refusal: `refused` means the corpus could not support an
                # answer, and this one is fully supported by something that is
                # not the corpus.
                refused=False,
                kind="corpus_stats",
                plan=build_plan(question, asked_at=moment),
                metrics={"route": "corpus_stats"},
                asked_at=moment,
                conversation_id=conversation_id,
            )
            _finish(result, started, trace)
            if persist:
                _persist(connection, result)
                await _extend_thread(result, turns, conversation_id)
            return result

        queries = brief_queries(question) if followup_entity_id is None else None
        brief_plan = (
            build_plan(
                question,
                asked_at=moment,
                window_override=window_override,
                inherited_window=inherited_window,
                time_question=asked,
            )
            if queries
            else None
        )
        if brief_plan is not None:
            brief_plan = (
                replace(brief_plan, freshness_required=True)
                if brief_plan.time_range is not None
                else None
            )

        cache_started = time.monotonic()
        cached, cache_state = await _from_cache(
            connection,
            question,
            embedder=embedder,
            asked_at=moment,
            report=report,
            bypass=bypass_cache,
            window_override=window_override,
            inherited_window=inherited_window,
            time_question=asked,
            followup_entity_id=followup_entity_id,
            required_release_version=required_release_version,
            brief_plan=brief_plan,
        )
        # Lookup may prepare the query vector even on bypass. Measure this turn
        # only and keep the existing miss/hit semantics for latency consumers.
        cache_metrics = (
            cached.metrics.setdefault("cache", {})
            if cached is not None
            else cache_state.as_metrics()
        )
        cache_metrics["bypassed"] = bypass_cache
        cache_metrics["lookup_ms"] = int((time.monotonic() - cache_started) * 1000)
        if cached is not None:
            # A cache hit is still a turn. It used to return here untouched,
            # which meant a follow-up served from cache never reached
            # `rag_query` under this thread — so it vanished on reload, and the
            # *next* follow-up was rewritten against a transcript with a hole
            # in it. The saving the cache exists for is the three provider round
            # trips, not the row that records what was asked.
            cached.question = asked
            cached.asked_at = moment
            cached.rewritten_question = rewritten
            cached.conversation_id = conversation_id
            # The plan travels with the cached answer and carries the question
            # it was built from — which, on a semantic near-match, is somebody
            # else's wording. `load_turns` reads exactly this field to build the
            # next rewrite's transcript, so leaving it would thread a sentence
            # this reader never wrote into their own conversation.
            if cached.plan is not None:
                cached.plan = replace(cached.plan, question=question, asked_at=moment)
            _finish(cached, started, trace)
            if persist:
                # The answer being replayed keeps its own permalink reachable:
                # that row owns the retrieval trace, and this turn has none of
                # its own because no retrieval ran.
                replayed = cached.query_id
                if replayed:
                    cached.metrics.setdefault("cache", {})["replayOf"] = replayed
                    # …but the reader still gets to see it. A replayed answer
                    # was the hole in the explanation: 126 of 231 stored
                    # queries had no trace of their own, and a cache hit is
                    # exactly when "where did this come from?" is hardest to
                    # answer, because nothing visible happened. The rows belong
                    # to the original retrieval and are labelled as such by
                    # `cache.replayOf` sitting beside them.
                _persist(connection, cached)
                if replayed:
                    cached.trace = _read_trace(connection, str(replayed))
                await _extend_thread(cached, turns, conversation_id)
            return cached

        # These are offsets and sub-stage durations, not extra work to be
        # summed with stages_ms in the operations dashboard.
        timing_ms = {"before_retrieval": int((time.monotonic() - started) * 1000)}
        await report("retrieve", {"started": True})
        if queries and brief_plan is not None and brief_plan.time_range is not None:
            result = await _answer_model_brief(
                connection,
                queries=queries,
                plan=brief_plan,
                window=brief_plan.time_range,
                embedder=embedder,
                reranker=reranker,
                llm=llm,
                report=report,
                trace=trace,
                corpus_cutoff=corpus_cutoff,
                standby=standby,
                persist=persist,
            )
            result.question = asked
            result.rewritten_question = rewritten
            result.conversation_id = conversation_id
            result.metrics["cache"] = cache_metrics
            _finish(result, started, trace)
            if persist:
                await _save_answer(
                    connection,
                    result,
                    trace,
                    cache_state,
                    turns,
                    conversation_id,
                    cited_hits=[citation.chunk_id for citation in result.citations],
                )
            return result

        hits, retrieval_plan, metrics = await retrieve(
            connection,
            question,
            embedder=embedder,
            reranker=reranker,
            asked_at=moment,
            on_stage=on_stage,
            trace=trace,
            query_vector=cache_state.vector,
            window_override=window_override,
            inherited_window=inherited_window,
            time_question=asked,
            followup_entity_id=followup_entity_id,
            required_release_version=required_release_version,
            corpus_cutoff=corpus_cutoff,
        )
        metrics["cache"] = cache_metrics
        metrics["timing_ms"] = timing_ms
        step = time.monotonic()
        daily_brief = bool(
            retrieval_plan.time_range and retrieval_plan.time_range.basis == "published_time"
        )
        prompt_version = DAILY_BRIEF_PROMPT_VERSION if daily_brief else ANSWER_PROMPT_VERSION
        current_pricing = current_deepseek_pricing(question)
        selected_notice = None
        notice = notice_question(question, retrieval_plan)
        if notice:
            # Resolve conflicting notices before story folding can hide a revision.
            candidates = load_evidence(
                connection, [hit.chunk_id for hit in hits], limit=MAX_EVIDENCE * 6
            )
            selected_notice = resolve_notice(notice, candidates)
            metrics["dated_notice"] = {
                "subject": notice.subject,
                "scope": notice.perspective,
                "resolved": selected_notice is not None,
            }
            hits = [
                hit
                for hit in hits
                if selected_notice and hit.chunk_id == selected_notice.evidence.chunk_id
            ]
        chunk_ids, selection_stats = select_evidence(
            connection,
            hits,
            question=question,
            required_release_version=required_release_version,
            trace=trace,
            daily_brief=daily_brief,
        )
        metrics["selection"] = selection_stats
        evidence = (
            [selected_notice.evidence] if selected_notice else load_evidence(connection, chunk_ids)
        )
        metrics["stages_ms"]["select"] = int((time.monotonic() - step) * 1000)
        await report(
            "select",
            {
                "ms": metrics["stages_ms"]["select"],
                "evidence": len(evidence),
                "stories_folded": selection_stats.get("stories_folded", 0),
            },
        )

        # B5: each cited passage is generated from its parent block, while the
        # citation still points at the passage itself. The reader checks a
        # paragraph; the model reads enough of the document to be right about it.
        step = time.monotonic()
        tiers: dict[str, int] = {}
        siblings: dict[str, Siblings] = {}
        original_chunks = {item.chunk_id: item.text for item in evidence}
        # Never expand an exact notice or collapse tariff and version labels.
        expandable = [
            item.chunk_id
            for item in evidence
            if selected_notice is None and not (current_pricing and official_tariff(item))
        ]
        blocks = expand_many(connection, expandable) if expandable else {}
        for item in evidence:
            parent = blocks.get(item.chunk_id)
            if parent is None:
                continue
            tiers[parent.tier] = tiers.get(parent.tier, 0) + 1
            item.text = parent.text[:MAX_PARENT_CHARS]
            visible = visible_siblings(parent, max_chars=MAX_PARENT_CHARS)
            if visible is not None:
                siblings[item.chunk_id] = visible
        metrics["parent_tiers"] = tiers
        metrics["stages_ms"]["parent"] = int((time.monotonic() - step) * 1000)
        await report("parent", {"ms": metrics["stages_ms"]["parent"], "tiers": tiers})

        if not evidence:
            no_official_release = selection_stats.get("release_evidence_missing")
            if notice:
                metrics["refusal_cause"] = "dated_notice_unresolved"
                refusal = f"证据不足，无法确认所问时间的{notice.label}"
                limitations = []
            elif no_official_release:
                metrics["refusal_cause"] = "missing_exact_release_evidence"
                refusal = "缺少目标版本的官方证据"
                limitations = [
                    f"本次检索未找到 {selection_stats['requested_release_version']} 的官方发布说明"
                ]
            elif followup_entity_id:
                metrics["refusal_cause"] = "missing_followup_entity_evidence"
                refusal = FOLLOWUP_EVIDENCE_MISSING
                limitations = []
            elif daily_brief:
                metrics["refusal_cause"] = "missing_daily_brief_evidence"
                refusal = DAILY_BRIEF_EVIDENCE_MISSING
                limitations = []
            else:
                metrics["refusal_cause"] = "no_evidence"
                refusal = "检索为空"
                limitations = ["检索没有返回任何内容"]
            if current_pricing:
                limitations.append(PRICE_GAP)
            result = Answer(
                question=asked,
                answer_markdown="",
                citations=[],
                limitations=limitations,
                refused=True,
                refusal_reason=refusal,
                conversation_id=conversation_id,
                rewritten_question=rewritten,
                plan=retrieval_plan,
                metrics=metrics,
                asked_at=moment,
            )
            _finish(result, started, trace)
            if persist:
                await _save_answer(
                    connection, result, trace, cache_state, turns, conversation_id, cited_hits=[]
                )
            return result

        step = time.monotonic()
        await report("generate", {"ms": 0, "started": True})
        try:
            if selected_notice and notice:
                label = selected_notice.evidence.label
                date_scope = "更正前原定为" if notice.perspective == "before_correction" else "是"
                claim = f"{notice.label}{date_scope} {selected_notice.deadline.isoformat()}"
                raw = json.dumps(
                    {
                        "answer_markdown": f"{claim} [{label}]。",
                        "claims": [{"text": claim, "evidence_ids": [label]}],
                    },
                    ensure_ascii=False,
                )
                usage = TokenUsage()
            else:
                system_prompt = SYSTEM_PROMPT
                if current_pricing:
                    system_prompt += "\n\n" + CURRENT_PRICING_PROMPT
                if daily_brief:
                    system_prompt += "\n\n" + DAILY_BRIEF_PROMPT
                with standby_for(standby):
                    raw, usage = await _generate(
                        llm,
                        system_prompt=system_prompt,
                        user_prompt=build_user_prompt(question, evidence, retrieval_plan),
                        evidence=evidence,
                        on_delta=None if current_pricing else on_delta,
                        timing_ms=timing_ms,
                    )
        except LlmUnavailableError as exc:
            _mark_generation_failure(metrics, exc, step)
            metrics["prompt_version"] = prompt_version
            result = Answer(
                question=asked,
                answer_markdown="",
                citations=[],
                refused=True,
                refusal_reason=GENERATION_UNAVAILABLE,
                conversation_id=conversation_id,
                rewritten_question=rewritten,
                plan=retrieval_plan,
                metrics=metrics,
                asked_at=moment,
            )
            _finish(result, started, trace)
            if persist:
                await _save_answer(
                    connection, result, trace, cache_state, turns, conversation_id, cited_hits=[]
                )
            return result

        metrics["stages_ms"]["generate"] = int((time.monotonic() - step) * 1000)

        _record_stage_tokens(metrics, "generate", usage)
        await report("generate", {"finished": True, "ms": metrics["stages_ms"]["generate"]})
        parsed = parse_model_output(raw)
        numeric_audit = {"triggered": False, "status": "skipped", "ms": 0}
        candidate_markdown = str(parsed.get("answer_markdown") or "")
        if selected_notice is None and needs_numeric_relation_audit(candidate_markdown):
            numeric_audit["triggered"] = True
            await report("numeric_audit", {"started": True})
            audit_started = time.monotonic()
            try:
                window = retrieval_plan.time_range
                audit_prompt = build_numeric_audit_prompt(
                    question,
                    parsed,
                    evidence,
                    time_scope=str(window.calendar()["text"]) if window else None,
                )
                with standby_for(standby), _measure_call(timing_ms, "numeric_first"):
                    audited_raw, audited_usage = await llm.summarize(
                        system_prompt=NUMERIC_AUDIT_SYSTEM_PROMPT,
                        user_prompt=audit_prompt,
                        json_mode=True,
                        temperature=0.0,
                    )
                _record_stage_tokens(metrics, "numeric_first", audited_usage)
                numeric_audit["attempts"] = 1
                usage.merge(audited_usage)

                audited, verdict = _audit_candidate(
                    parse_numeric_audit_output(audited_raw), parsed, evidence
                )
                first_failure = _numeric_audit_rejection(audited)
                if audited is not None and first_failure is None:
                    numeric_audit["status"] = "passed"
                    numeric_audit["verdict"] = verdict
                    parsed = audited
                else:
                    # Recorded because the two failures need opposite fixes: an
                    # unparseable reply is a transport/prompt problem, an unsafe
                    # mix is the invariant doing its job (or being too strict,
                    # which is how 2026-09-23 refused a correct price answer).
                    disputed = verdict in ("repair", "edited")
                    reason = {"repair": "repair_requested", "edited": "edit_rejected"}.get(
                        verdict, first_failure or "unparseable"
                    )
                    failures = [reason]
                    numeric_audit["failures"] = failures
                    await report("numeric_audit", {"started": True, "attempt": 2})
                    with standby_for(standby), _measure_call(timing_ms, "numeric_repair"):
                        repair_raw, repair_usage = await llm.summarize(
                            system_prompt=NUMERIC_REPAIR_SYSTEM_PROMPT,
                            user_prompt=(
                                f"{audit_prompt}\n\n上次审计需要修正，原因 {failures[0]}。"
                                "请只修复一次：百分比陈述与两组货币值"
                                "必须分句，且输出完整严格 JSON。"
                            ),
                            json_mode=True,
                            temperature=0.0,
                        )
                    _record_stage_tokens(metrics, "numeric_repair", repair_usage)
                    numeric_audit["attempts"] = 2
                    usage.merge(repair_usage)

                    repaired, verdict = _audit_candidate(
                        parse_numeric_audit_output(repair_raw), parsed, evidence
                    )
                    second_failure = _numeric_audit_rejection(repaired)
                    if disputed and repaired is not None:
                        revised = str(repaired.get("answer_markdown") or "")
                        if verdict == "ok" or re.sub(r"[\s*`]+", "", revised) == re.sub(
                            r"[\s*`]+", "", candidate_markdown
                        ):
                            second_failure = "unresolved_repair"
                    if repaired is not None and second_failure is None:
                        numeric_audit["status"] = "repaired"
                        numeric_audit["verdict"] = verdict
                        parsed = repaired
                    else:
                        failures.append(second_failure or "unparseable")
                        numeric_audit["status"] = "invalid_fail_closed"
                        parsed = {
                            "answer_markdown": "",
                            "claims": [],
                            "limitations": [
                                "数值关系审计两次均未返回安全的单位/分母结构，"
                                "未发布高风险数字比较。"
                            ],
                        }
                # `passed` only means the audit reply was well-formed; the reply
                # always replaces the draft. Whether it actually altered anything
                # was never recorded, so "has the audit ever corrected an answer"
                # could not be answered from production data.
                numeric_audit["changed"] = (
                    str(parsed.get("answer_markdown") or "") != candidate_markdown
                )
            except LlmUnavailableError as exc:
                logger.warning("numeric relation audit unavailable: %s", exc)
                numeric_audit["status"] = "unavailable_fail_closed"
                parsed = {
                    "answer_markdown": "",
                    "claims": [],
                    "limitations": ["数值关系审计服务不可用，未发布高风险数字比较。"],
                }
            numeric_audit["ms"] = int((time.monotonic() - audit_started) * 1000)
            metrics["stages_ms"]["numeric_audit"] = numeric_audit["ms"]
        await report("numeric_audit", numeric_audit)
        metrics["numeric_audit"] = numeric_audit
        await report("support", {"started": True})

        text, citations, dangling, limitations = bind_citations(
            str(parsed.get("answer_markdown") or ""),
            list(parsed.get("claims") or []),
            evidence,
            limitations=[str(x) for x in (parsed.get("limitations") or [])],
        )
        if current_pricing:
            text = strip_incidental_price_tail(text)
            limitations = [note for note in limitations if not contains_price_amount(note)]
            sentences_by_chunk = sentences_by_citation(text, citations)
            for citation in citations:
                if supporting_text := sentences_by_chunk.get(citation.chunk_id):
                    citation.claim_text = supporting_text[0]

        # §10 layer ③, and the first version of it that decides anything.
        #
        # The score has been computed, stored and badged since T2-4 while
        # changing nothing: an answer could show a source the cross-encoder
        # scored 0.000 next to one it scored 0.998, both rendered identically as
        # "来源". Measured live, 11.11% of scored citations sit below the
        # threshold. `AHR-QSO-700` §8 asks for zero such defects, so the
        # citation is now removed rather than displayed.
        #
        # Remove even the last below-threshold citation. The publication gate
        # below turns an answer with no supported claim left into a refusal.
        step = time.monotonic()
        # Anchor selection rides the same round trip: it needs only the
        # sentences each citation backs and the siblings, and applying it waits
        # until every gate below has decided which citations survive.
        scores, anchors = await asyncio.gather(
            score_citations(
                reranker,
                citations,
                {e.chunk_id: e.text for e in evidence},
            ),
            choose_anchors(
                reranker,
                sentences_by_citation(text, citations),
                siblings,
                threshold=SUPPORT_THRESHOLD,
            ),
        )
        for citation in citations:
            citation.support_score = scores.get(citation.chunk_id)

        weak = unsupported_numbers(citations)
        all_citations_unsupported = bool(citations) and len(weak) == len(citations)
        if weak:
            text, citations, limitations = drop_citations(text, citations, limitations, drop=weak)
            limitations.append(
                f"有 {len(weak)} 条引用未通过支持度校验"
                "（交叉编码器判定证据不支持所配论断），已从答案中移除。"
            )
            metrics["support_dropped"] = len(weak)
        weak_retrieval = is_weak_retrieval(len(weak), len(citations))
        metrics["weak_retrieval"] = weak_retrieval

        rejected = check_citation_targets(
            question, text, citations, original_chunks, siblings, anchors
        )
        if current_pricing:
            price_rejected, price_verified = reject_current_price_citations(
                text, citations, original_chunks, siblings, anchors, rejected
            )
            for sentence, numbers in price_rejected.items():
                rejected.setdefault(sentence, set()).update(numbers)
            metrics["current_pricing"] = {
                "verified": price_verified,
                "rejected_sentences": len(price_rejected),
            }
            if price_rejected:
                limitations.append("已排除缺少对应官方价目的报价。")
            if not price_verified:
                limitations.append(PRICE_GAP)
        rejected_numbers = set().union(*rejected.values())
        affected_chunks = {c.chunk_id for c in citations if c.number in rejected_numbers}
        if rejected:
            metrics["citation_pairs_rejected"] = sum(map(len, rejected.values()))
            limitations.append("已移除无法支持句中版本、接口路径或计价单位的引用。")

        # Last publication transform, after every operation that can remove a
        # citation. Running this before support gating left a real hole: a
        # sentence was grounded at the first check, its only weak citation was
        # then dropped, and the now-uncited sentence reached the page.
        text, uncited_dropped, dropped_sentences = drop_uncited_sentences(
            text, rejected_citations=rejected
        )
        if uncited_dropped or rejected:
            referenced = {int(value) for value in re.findall(r"\[(\d+)\]", text)}
            orphaned = {
                citation.number for citation in citations if citation.number not in referenced
            }
            text, citations, limitations = drop_citations(
                text, citations, limitations, drop=orphaned
            )
        if affected_chunks:
            backing = sentences_by_citation(text, citations)
            for citation in citations:
                if citation.chunk_id in affected_chunks:
                    citation.claim_text = backing[citation.chunk_id][0]
                    citation.support_score = None
        if uncited_dropped:
            limitations.append(f"有 {uncited_dropped} 句事实陈述未标注可验证引用，已从答案中移除。")
            metrics["uncited_sentences_dropped"] = uncited_dropped

        refused = not text or not citations
        refusal_reason = None
        if refused:
            # No grounded claim survived. Saying so is the required behaviour,
            # not a fallback: §10 forbids letting the model fill the gap from
            # general knowledge.
            refusal_reason = "检索到的内容不足以回答这个问题"
            # …unless the model already said something more precise.
            #
            # Rule 3 asks it to write 「检索到的内容里没有提到 X」 rather than
            # speculate, and it does. That sentence is a statement about the
            # *absence* of evidence, so it cannot carry a `[n]` — nothing
            # supports the claim that nothing supports a claim — and
            # `drop_uncited_sentences` removes it. The answer then empties and
            # the reader gets a generic sentence in place of the specific one
            # the model had written for them.
            #
            # It stays a refusal: nothing grounded survived, and publishing the
            # scope statement as an answer would put an uncited sentence on the
            # page. Only the explanation changes, which is the part that was
            # needlessly worse than what the system knew.
            scope = _scope_statement(dropped_sentences)
            if scope and not citations:
                refusal_reason = scope
            # *Which* of the three ways this happens, recorded separately.
            #
            # The sentence above is the same whether the model declined to
            # answer, whether the support gate removed every citation, or
            # whether `drop_uncited_sentences` deleted the last surviving
            # sentence — three unrelated mechanisms wearing one label. Telling
            # them apart from a finished evaluation report was impossible, so a
            # regression that moved `over_refusal_rate` by 2.56pt had to be
            # bisected against git history to find out which stage caused it.
            #
            # A refusal reported without its mechanism is a failure the next
            # person also has to re-derive.
            #
            # Ordered upstream-first, and that ordering is the whole
            # correctness of this label. The support gate runs *before*
            # `drop_uncited_sentences`, so removing every citation mechanically
            # makes every sentence uncited a moment later. Checking the later
            # stage first reported `all_sentences_uncited` for refusals whose
            # actual cause was the support threshold — a diagnostic that points
            # at the stage which merely observed the damage.
            metrics["refusal_cause"] = (
                "all_citations_unsupported"
                if all_citations_unsupported
                else "citation_target_mismatch"
                if rejected
                else "all_sentences_uncited"
                if uncited_dropped and not text
                else "model_declined"
            )
            # What was deleted, so the next question — *why* was it uncited —
            # is answerable from the report too. Bounded: three sentences is
            # enough to see the shape, and this rides in a metrics blob stored
            # on every query.
            if dropped_sentences:
                metrics["uncited_examples"] = [s[:160] for s in dropped_sentences[:3]]

        metrics["stages_ms"]["support"] = int((time.monotonic() - step) * 1000)
        metrics["support"] = summarise(scores, len(citations))
        await report("support", {"ms": metrics["stages_ms"]["support"], **metrics["support"]})

        violations = check_invariants(text, citations, evidence, refused=refused)
        if violations:
            logger.warning("answer failed invariants: %s", violations)
            refused = True
            refusal_reason = "回答未通过引用校验"
            metrics["refusal_cause"] = "invariant_violation"
            text = ""
            citations = []
            limitations = [*limitations, *violations]

        publication_text = "\n".join(
            [
                text,
                *limitations,
                *(citation.claim_text for citation in citations),
                *(citation.title for citation in citations),
                *(item.title for item in evidence),
            ]
        )
        credential_kinds = credential_labels(publication_text)
        credential_blocked = bool(credential_kinds)
        metrics["security"] = {
            "credential_output_blocked": credential_blocked,
            "credential_kinds": list(credential_kinds),
        }
        if credential_blocked:
            # Labels are safe to record; the matched value is deliberately not
            # returned, persisted or logged.
            logger.warning("RAG answer blocked by credential output policy: %s", credential_kinds)
            refused = True
            refusal_reason = "回答触发敏感凭据输出保护"
            metrics["refusal_cause"] = "credential_policy"
            text = ""
            citations = []
            limitations = ["候选答案包含疑似访问凭据，已阻止发布。"]

        if dangling:
            limitations.append(f"模型引用了不存在的证据编号：{', '.join(dangling)}")

        # The passage each surviving citation points at, verbatim, so the reader
        # can check the claim against the source rather than against the model's
        # own restatement of it. Read after every gate above has had its say —
        # `check_invariants` and the credential policy can both empty the list,
        # and loading text for citations about to be discarded is a query for
        # nothing.
        # Each surviving citation now points at the sibling that says its claim
        # where the hit does not (`rag.anchor`). After the gates, because
        # `check_invariants` rightly insists every citation is a passage the
        # model was given; before the excerpt, because the excerpt is what the
        # move is for. The trace still marks the hits: those are what retrieval
        # found and the model read.
        cited_hits = [c.chunk_id for c in citations]
        for citation in citations:
            citation.chunk_id = anchors.get(citation.chunk_id, citation.chunk_id)
        metrics["anchors_moved"] = sum(
            1 for c, hit in zip(citations, cited_hits, strict=True) if c.chunk_id != hit
        )

        if citations:
            excerpts = load_chunk_excerpts(
                connection, [citation.chunk_id for citation in citations]
            )
            targets = numeric_targets(text) if blocks and not current_pricing else {}
            for citation, hit in zip(citations, cited_hits, strict=True):
                citation.excerpt = focus_excerpt(
                    blocks[hit].text if hit in blocks else "",
                    targets.get(citation.number, ()),
                    excerpts.get(citation.chunk_id, ""),
                )

        metrics.update(
            {
                "evidence": len(evidence),
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "cached_tokens": usage.cached_tokens,
                "prompt_version": None if selected_notice else prompt_version,
                "model_config_version": usage.model.version
                if usage.model
                else None
                if selected_notice
                else llm.model_config_version,
                "thinking_enabled": False,
            }
        )

        # Into `llm_usage` as well, which is the table that answers "what has
        # the model cost". Answering was the one operation missing from it:
        # enrichment and recommendations were recorded from the start, while
        # the RAG path — the only one exposed to the public internet, and the
        # expensive one per call — reported its tokens solely into this query's
        # own metrics blob. Any spend report built from `llm_usage` was
        # therefore quietly excluding the thing most worth watching.
        if selected_notice is None:
            _record_answer_usage(
                connection, client=llm, usage=usage, serving=persist, prompt_version=prompt_version
            )

        result = Answer(
            question=asked,
            answer_markdown=text,
            citations=citations,
            limitations=limitations,
            refused=refused,
            refusal_reason=refusal_reason,
            weak_retrieval=weak_retrieval,
            conversation_id=conversation_id,
            rewritten_question=rewritten,
            plan=retrieval_plan,
            model=None
            if selected_notice
            else (usage.model.name if usage.model else llm.model_name),
            metrics=metrics,
            asked_at=moment,
            considered=[] if credential_blocked else summarise_considered(evidence),
        )
        _finish(result, started, trace)
        if persist:
            await _save_answer(
                connection,
                result,
                trace,
                cache_state,
                turns,
                conversation_id,
                cited_hits=cited_hits,
            )
        return result


def _read_trace(connection: Any, query_id: str) -> list[dict[str, Any]]:
    try:
        return load_trace(connection, query_id)
    except Exception:
        with contextlib.suppress(Exception):
            connection.rollback()
        logger.warning("retrieval trace unavailable")
        return []


async def _save_answer(
    connection: Any,
    result: Answer,
    trace: RetrievalTrace,
    cache_state: _CacheState,
    turns: list[Turn],
    conversation_id: str | None,
    *,
    cited_hits: list[str],
) -> None:
    _persist(connection, result)
    try:
        if trace.candidates:
            trace.mark_cited(cited_hits)
            persist_trace(connection, uuid.UUID(str(result.query_id)), trace)
            connection.commit()
            result.trace = _read_trace(connection, str(result.query_id))
    except Exception:  # the answer is already committed
        with contextlib.suppress(Exception):
            connection.rollback()
        logger.warning("retrieval trace not stored")

    if result.metrics.get("refusal_cause") == "generation_unavailable":
        return

    # The cache carries the permalink, so only cache a persisted answer.
    if not result.refused:
        await _store_in_cache(result, cache_state)
    await _extend_thread(result, turns, conversation_id)


async def _answer_model_brief(
    connection: Any,
    *,
    queries: tuple[str, str],
    plan: RetrievalPlan,
    window: TimeRange,
    embedder: EmbeddingClient,
    reranker: RerankClient | None,
    llm: LlmClient,
    report: StageReporter,
    trace: RetrievalTrace,
    corpus_cutoff: datetime | None,
    standby: StandbyPurpose | None,
    persist: bool,
) -> Answer:
    release_hits, _, metrics = await retrieve(
        connection,
        queries[0],
        embedder=embedder,
        reranker=reranker,
        asked_at=plan.asked_at,
        frozen_plan=plan,
        temporal_content_type="model_release",
        temporal_official_only=True,
        corpus_cutoff=corpus_cutoff,
        on_stage=report,
        trace=trace,
    )
    started = time.monotonic()
    publishers = load_publishers(connection, sorted({hit.content_item_id for hit in release_hits}))
    release_ids = select_release_passages(release_hits, publishers)
    release_evidence = prepare_evidence(
        load_evidence(connection, release_ids, limit=len(release_ids)), [], window
    )
    evidence = release_evidence
    metrics["stages_ms"]["select"] = int((time.monotonic() - started) * 1000)
    await report(
        "select", {"ms": metrics["stages_ms"]["select"], "evidence": len(evidence.passages)}
    )
    branch: dict[str, dict[str, Any]] = {
        "release": {
            "query": queries[0],
            "channels": metrics["channels"],
            "evidence": len(evidence.releases),
        },
        "capability": {"models": [], "evidence": 0},
    }
    metrics["model_brief"] = branch
    result = Answer(
        question=plan.question,
        answer_markdown="",
        citations=[],
        plan=plan,
        asked_at=plan.asked_at,
        metrics=metrics,
        refused=True,
    )
    if not evidence.releases:
        result.refusal_reason = "检索范围内缺少厂商发布原文"
        metrics["refusal_cause"] = "missing_model_release_evidence"
        return result

    started = time.monotonic()
    await report("generate", {"ms": 0, "started": True})
    try:
        with standby_for(standby):
            raw, usage = await llm.summarize(
                system_prompt=BRIEF_SYSTEM_PROMPT,
                user_prompt=evidence.prompt(plan.question, plan),
                json_mode=True,
            )
    except LlmUnavailableError as exc:
        result.refusal_reason = GENERATION_UNAVAILABLE
        metrics["prompt_version"] = COMPOSITE_BRIEF_VERSION
        _mark_generation_failure(metrics, exc, started)
        return result

    generation_ms = int((time.monotonic() - started) * 1000)
    releases = verify_releases(raw, evidence, publishers, window)
    branch["release"]["verified"] = len(releases)
    capability_raw = ""
    if releases:
        models = list(dict.fromkeys(item.model for item in releases))
        capability_window = (window.start, window.end)
        if corpus_cutoff is not None:
            capability_window = bound_to_cutoff(capability_window, corpus_cutoff)
        started = time.monotonic()
        names = list(dict.fromkeys(name for item in releases for name in item.names))
        await report("capability_search", {"started": True})
        by_model = named_capability_search(connection, models=names, window=capability_window)
        ids = list(dict.fromkeys(chunk for matches in by_model.values() for chunk in matches))
        candidates = load_evidence(connection, ids, limit=len(ids))
        publishers.update(
            load_publishers(
                connection,
                sorted(
                    {
                        item.content_item_id
                        for item in candidates
                        if item.content_item_id not in publishers
                    }
                ),
            )
        )
        selected = select_named_capabilities(by_model, candidates, releases, publishers)
        evidence = prepare_evidence(release_evidence.passages, selected, window)
        extraction = capability_for_extraction(releases, evidence, publishers)
        elapsed = int((time.monotonic() - started) * 1000)
        metrics["retrieval_ms"] += elapsed
        metrics["stages_ms"]["capability_retrieval"] = elapsed
        branch["capability"] = {
            "models": models,
            "unique_candidates": len(ids),
            "evidence": len(evidence.capabilities),
            "extraction_evidence": len(extraction.capabilities),
        }
        trace.record_final([item for item in candidates if item.chunk_id not in trace.candidates])
        if extraction.capabilities:
            await report("generate", {"started": True})
            started = time.monotonic()
            try:
                with standby_for(standby):
                    capability_raw, capability_usage = await llm.summarize(
                        system_prompt=CAPABILITY_SYSTEM_PROMPT,
                        user_prompt=(
                            "已核实型号："
                            + json.dumps([item.names for item in releases], ensure_ascii=False)
                            + "\n"
                            + extraction.prompt(queries[1], plan, capabilities_only=True)
                        ),
                        json_mode=True,
                    )
                usage.merge(capability_usage)
            except LlmUnavailableError:
                branch["capability"]["degraded"] = ["generation"]
                logger.warning("model brief capability extraction unavailable")
            generation_ms += int((time.monotonic() - started) * 1000)

    trace.record_outcomes({item.chunk_id: EVIDENCE_UNCITED for item in evidence.passages})
    metrics["evidence"] = len(evidence.passages)
    metrics["selection"] = {
        "distinct_sources": len({item.source_name for item in evidence.passages}),
    }
    metrics["stages_ms"]["generate"] = generation_ms
    metrics.update(
        prompt_version=COMPOSITE_BRIEF_VERSION,
        prompt_tokens=usage.prompt_tokens,
        completion_tokens=usage.completion_tokens,
        cached_tokens=usage.cached_tokens,
        model_config_version=usage.model.version if usage.model else llm.model_config_version,
    )
    result.model = usage.model.name if usage.model else llm.model_name
    _record_answer_usage(
        connection,
        client=llm,
        usage=usage,
        serving=persist,
        prompt_version=COMPOSITE_BRIEF_VERSION,
    )

    await report("generate", {"finished": True, "ms": generation_ms})
    await report("support", {"started": True})
    markdown, claims, limitations = render_brief(releases, capability_raw, evidence, publishers)
    text, citations, _, limitations = bind_citations(
        markdown, claims, evidence.passages, limitations
    )
    cited_chunks = {citation.chunk_id for citation in citations}
    credential_kinds = credential_labels(
        "\n".join(
            [
                text,
                *limitations,
                *(item.title for item in evidence.passages),
                *(
                    item.text[:EXCERPT_CHARS]
                    for item in evidence.passages
                    if item.chunk_id in cited_chunks
                ),
            ]
        )
    )
    metrics["security"] = {
        "credential_output_blocked": bool(credential_kinds),
        "credential_kinds": list(credential_kinds),
    }
    if credential_kinds:
        result.refusal_reason = "回答触发敏感凭据输出保护"
        metrics["refusal_cause"] = "credential_policy"
        return result

    result.considered = summarise_considered(evidence.passages)
    result.limitations = limitations
    if (
        not text
        or not citations
        or check_invariants(text, citations, evidence.passages, refused=False)
    ):
        result.refusal_reason = "缺少可核实的模型发布证据"
        metrics["refusal_cause"] = "missing_verified_model_release"
        return result

    excerpts = load_chunk_excerpts(connection, [citation.chunk_id for citation in citations])
    for citation in citations:
        citation.excerpt = excerpts.get(citation.chunk_id, "")
    result.answer_markdown = text
    result.citations = citations
    result.refused = False
    return result


HISTORY_LIMIT = 20


# One query serves both the history list and a single permalink. They must
# agree: a conversation that renders one way in the list and another way at its
# own URL is two features telling the reader different things about one answer.
# An f-string so the excerpt length is the one constant `load_chunk_excerpts`
# uses. Two literals that agree today are two literals that disagree after one
# of them is tuned, and this pair would drift silently: the live answer and its
# own permalink would quote the same passage at two different lengths.
_CONVERSATION_SELECT = f"""
    SELECT q.id::text, q.question, q.answer_markdown, q.status,
           q.retrieval_plan, q.metrics, q.completed_at, q.limitations,
           q.conversation_id::text,
           COALESCE(
               json_agg(
                   json_build_object(
                       'number', c.citation_no,
                       '_anchor', ch.id::text,
                       'claim', c.claim_text,
                       'itemId', ci.id::text,
                       'title', COALESCE(ci.zh_title, ci.title),
                       'sourceName', s.name,
                       'url', ci.canonical_url,
                       'publishedAt', ci.published_at,
                       'observedAt', ci.observed_at,
                       'sourceTier', s.source_tier,
                       'storySlug', st.slug,
                       'independentSources', COALESCE(st.independent_source_count, 1),
                       'supportScore', c.support_score,
                       -- Verbatim, and not through `build_embedding_text`: the
                       -- header that composes is right for ranking and wrong
                       -- for a reader checking a quote against its source.
                       'excerpt', trim(left(ch.body_text, {EXCERPT_CHARS}))
                   )
                   ORDER BY c.citation_no
               ) FILTER (WHERE c.citation_no IS NOT NULL),
               '[]'
           )
      FROM rag_query q
      LEFT JOIN rag_citation c ON c.rag_query_id = q.id
      LEFT JOIN content_chunk ch ON ch.id = c.content_chunk_id
      LEFT JOIN content_revision cr ON cr.id = ch.content_revision_id
      LEFT JOIN content_item ci ON ci.id = cr.content_item_id
      LEFT JOIN source s ON s.id = ci.source_id
      LEFT JOIN story st ON st.id = ci.story_id
"""


def _read_answers(connection: Any, rows: list[tuple[Any, ...]]) -> list[dict[str, Any]]:
    """Batch numeric excerpts for old and new rows without storing a second copy of the text."""
    answers = [_as_conversation(row) for row in rows]
    pending = []
    for row, answer in zip(rows, answers, strict=True):
        if (
            answer["refused"]
            or not answer["metrics"].get("parent_tiers")
            or answer["metrics"].get("current_pricing")
        ):
            continue
        targets = numeric_targets(answer["answerMarkdown"])
        for stored, citation in zip(row[9] or [], answer["citations"], strict=True):
            key = stored.get("_anchor")
            groups = targets.get(citation["number"])
            if key and groups:
                pending.append((key, citation, groups))
    parents = expand_many(connection, list(dict.fromkeys(key for key, _, _ in pending)))
    for key, citation, groups in pending:
        if key in parents:
            citation["excerpt"] = focus_excerpt(parents[key].text, groups, citation["excerpt"])
    return answers


def _as_conversation(row: tuple[Any, ...]) -> dict[str, Any]:
    plan = row[4] or {}
    if plan.get("time_range"):
        saved_plan = plan_from_dict(plan)
        if saved_plan and saved_plan.time_range:
            plan = {
                **plan,
                "time_range": {**plan["time_range"], "calendar": saved_plan.time_range.calendar()},
            }
    # What retrieval actually searched for. Equal to the typed question unless a
    # follow-up was rewritten, which makes the comparison the whole derivation —
    # no column is needed, because `retrieval_plan.question` has been recording
    # the issued form since the planner shipped.
    issued = str(plan.get("question") or "")
    metrics = dict(row[5] or {})
    metrics.pop("request_id", None)
    refused = row[3] in {"REFUSED", "FAILED"}
    refusal = "检索到的内容不足以回答这个问题" if refused else None
    if refused and metrics.get("refusal_cause") == "missing_followup_entity_evidence":
        refusal = FOLLOWUP_EVIDENCE_MISSING
    if refused and metrics.get("refusal_cause") == "missing_daily_brief_evidence":
        refusal = DAILY_BRIEF_EVIDENCE_MISSING
    if metrics.get("refusal_cause") == "generation_unavailable":
        refusal = GENERATION_UNAVAILABLE
    citations = []
    for item in row[9] or []:
        public = dict(item)
        public.pop("_anchor", None)
        if isinstance(public.get("claim"), str):
            public["claim"] = public_evidence_text(public["claim"])
        if credential_labels(public.get("excerpt") or ""):
            public["excerpt"] = ""
        citations.append(public)
    return {
        "queryId": row[0],
        "question": row[1],
        # Legacy refusals can still carry an unverified draft in storage.
        "answerMarkdown": "" if refused else public_evidence_text(row[2] or ""),
        "refused": refused,
        "refusalReason": refusal,
        # V015. Before that column existed this was hard-coded to `[]`, so a
        # permalink showed the answer with its qualifications stripped off —
        # a more confident version of what was actually said.
        "limitations": [public_evidence_text(note) for note in (row[7] or [])],
        "plan": plan,
        "metrics": metrics,
        "kind": "clarification" if metrics.get("route") == "clarification" else "rag",
        "askedAt": plan.get("asked_at") or (row[6].isoformat() if row[6] else None),
        # The thread this turn belongs to. Absent until now, which is why a
        # shared answer was a dead end: the page could render it and had no way
        # to let the reader keep asking from there.
        "conversationId": row[8],
        "rewrittenQuestion": issued if issued and issued != row[1] else None,
        "citations": citations,
        # Not persisted: `considered` is a retrieval-time view, and storing
        # it would duplicate rows that already exist as content_item.
        "considered": [],
    }


def load_history(connection: Any, limit: int = HISTORY_LIMIT) -> list[dict[str, Any]]:
    """Recent conversations, newest first, in the shape the client already renders.

    Reconstructed from `rag_query` and `rag_citation` rather than from a second
    store: those rows are the record of what was said and what it was based on,
    written in the same transaction as the answer. Reading them back is the
    whole feature — the data has been accumulating since the first query.

    Deliberately global rather than per-user: there are no accounts until M5.
    That is a real limitation and is stated on the page, not hidden.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            _CONVERSATION_SELECT
            + """
             WHERE q.status <> 'FAILED'
             GROUP BY q.id
             ORDER BY q.completed_at DESC NULLS LAST
             LIMIT %s
            """,
            (limit,),
        )
        rows = cursor.fetchall()

    return _read_answers(connection, rows)


def load_conversation(connection: Any, query_id: str) -> dict[str, Any] | None:
    """One conversation by id, or None.

    This is what makes an answer addressable. Every answer has been written to
    `rag_query` since the feature shipped and the id has been returned to the
    client all along, but with no route that read it back the id pointed at
    nothing — an answer could be produced and never referred to again.
    """
    try:
        identifier = uuid.UUID(str(query_id))
    except (ValueError, AttributeError, TypeError):
        # A malformed id is a 404, not a 500: the path segment is user input.
        return None

    with connection.cursor() as cursor:
        cursor.execute(
            _CONVERSATION_SELECT + " WHERE q.id = %s GROUP BY q.id",
            (identifier,),
        )
        row = cursor.fetchone()

    if row is None:
        return None

    conversation = _read_answers(connection, [row])[0]
    # Only the permalink carries the trace. The history list renders twenty
    # conversations and would pull forty candidate rows for each of them to
    # show something none of them displays.
    conversation["trace"] = _read_trace(connection, str(query_id))
    return conversation


def _record_answer_usage(
    connection: Any,
    *,
    client: LlmClient,
    usage: TokenUsage,
    serving: bool,
    prompt_version: str = ANSWER_PROMPT_VERSION,
) -> None:
    """Record one answer's provider-reported token usage (AHR-QSO-700 §5).

    `content_item_id` is null: an answer is about the corpus rather than about
    one item, and inventing an attribution would corrupt per-item cost figures.

    **Evaluation runs are recorded under a different operation.** They call the
    same generator with the same prompt and cost exactly as much, so they must
    be recorded — but they are not what the site cost to run, and folding them
    together makes the spend report unreadable in the direction that flatters
    it. Measured before this split: 416 `rag_answer` rows against 159 questions
    anyone actually asked, so **62% of the "RAG answer generation" line was
    evaluation** presented as production. Same family as the evaluation that was
    reading its own cache (§3.23 ①) — a measurement contaminated by the thing
    measuring it.

    `serving` follows `persist`: the only caller that does not persist is the
    evaluation harness, because its answers are not shown to anyone.
    """
    operation = "rag_answer" if serving else "rag_answer_eval"
    with connection.cursor() as cursor:
        for model, row, row_succeeded in usage.rows(client, succeeded=True):
            cursor.execute(
                """
                INSERT INTO llm_usage (
                    id, content_item_id, operation, model, prompt_version,
                    prompt_tokens, completion_tokens, cached_tokens,
                    attempts, succeeded, latency_ms, model_config_version,
                    input_cny_per_million, cached_input_cny_per_million,
                    output_cny_per_million
                ) VALUES (%s, NULL, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                          %s, %s, %s, %s)
                """,
                (
                    uuid.uuid4(),
                    operation,
                    model.name,
                    prompt_version,
                    row.prompt_tokens,
                    row.completion_tokens,
                    row.cached_tokens,
                    max(row.attempts, 1),
                    row_succeeded,
                    row.latency_ms,
                    model.version,
                    *model.prices,
                ),
            )


async def _extend_thread(answer: Answer, prior: list[Turn], conversation_id: str | None) -> None:
    """Add the turn that just completed to the thread's cached transcript.

    Only the two things a rewrite may see: the question as retrieval issued it,
    and the titles of what was cited. `AHR-RAG-400` §11 forbids treating a
    previous answer as a fact, and a cache is exactly where that rule would get
    quietly broken — so the answer text is not stored, and there is nothing here
    for a later turn to launder into a query.
    """
    if not conversation_id:
        return
    issued = answer.plan.question if answer.plan else answer.question
    await remember(
        conversation_id,
        prior,
        Turn(
            question=issued,
            cited_titles=tuple(c.title for c in answer.citations[:3] if c.title),
            window=_window_of(answer),
        ),
    )


# How many threads the conversation list shows. Same bound as `HISTORY_LIMIT`
# and for the same reason; kept separate because one counts turns and the other
# counts conversations, and they stopped meaning the same thing.
THREAD_LIMIT = 20


def load_recent_threads(connection: Any, limit: int = THREAD_LIMIT) -> list[dict[str, Any]]:
    """Recent conversations, newest first, one row each.

    The history list used to be flat turns, which is what a single-shot question
    box has. In a thread that reads as duplication — 「那它的性能表现怎么样」 three
    times over, each detached from the question it was following up on — and it
    offers nothing to reopen, because the thing worth reopening is the
    conversation rather than one line of it.

    Titled by the *first* question of the thread: that is the one the reader
    typed in full, before pronouns started standing in for it.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT conversation_id::text,
                   (array_agg(question ORDER BY completed_at ASC NULLS LAST))[1],
                   count(*),
                   max(completed_at)
              FROM rag_query
             WHERE conversation_id IS NOT NULL
             GROUP BY conversation_id
             ORDER BY max(completed_at) DESC NULLS LAST
             LIMIT %s
            """,
            (limit,),
        )
        rows = cursor.fetchall()

    return [
        {
            "conversationId": row[0],
            "title": row[1] or "",
            "turns": int(row[2]),
            "lastAskedAt": row[3].isoformat() if row[3] else None,
        }
        for row in rows
    ]


def load_thread(connection: Any, conversation_id: str) -> list[dict[str, Any]]:
    """Every turn of one thread, oldest first, in the shape the client renders.

    Named apart from `load_conversation`, which loads a single turn by its own
    id for the permalink page. The two read the same rows through the same
    projection and answer different questions; giving them one name shadowed the
    older one and broke four of its tests.

    `load_history` returns the site's recent questions across all threads; this
    returns one thread in order. They are different questions and were being
    answered by the same route, which is why a reload dropped the conversation
    and left the reader looking at strangers' questions instead of their own.

    Reuses `_as_conversation`, so a turn read back here and a turn read back
    from a permalink cannot drift into rendering differently.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            _CONVERSATION_SELECT
            + """
             WHERE q.conversation_id = %s::uuid
             GROUP BY q.id
             ORDER BY q.completed_at ASC NULLS LAST
            """,
            (conversation_id,),
        )
        rows = cursor.fetchall()
    return _read_answers(connection, rows)


def _persist(connection: Any, answer: Answer) -> None:
    """Record the query and its citations (V001 `rag_query` / `rag_citation`).

    Writes the id back onto the answer so the client can address it later.
    """
    query_id = uuid.uuid4()
    answer.query_id = str(query_id)
    # Only the stored copy links to the relay. Keep request ids out of answer
    # payloads, shared caches and public history. Non-HTTP runs have no id.
    stored = dict(answer.metrics)
    with contextlib.suppress(ValueError):
        stored["request_id"] = str(uuid.UUID(current_request_id()))
    failed = answer.metrics.get("refusal_cause") == "generation_unavailable"
    status = "FAILED" if failed else "REFUSED" if answer.refused else "ANSWERED"
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO rag_query (id, conversation_id, question, retrieval_plan,
                                   answer_markdown, status, model_meta, metrics,
                                   limitations, completed_at)
            VALUES (%s, %s::uuid, %s, %s::jsonb, %s, %s, %s::jsonb, %s::jsonb,
                    %s::jsonb, now())
            """,
            (
                query_id,
                None if failed else answer.conversation_id,
                answer.question,
                Json(answer.plan.as_dict() if answer.plan else {}),
                answer.answer_markdown,
                status,
                Json(
                    {
                        "model": answer.model,
                        "prompt_version": answer.metrics.get("prompt_version")
                        or ANSWER_PROMPT_VERSION,
                        "model_config_version": answer.metrics.get("model_config_version"),
                        "thinking_enabled": answer.metrics.get("thinking_enabled", False),
                    }
                ),
                Json(stored),
                Json(answer.limitations),
            ),
        )
        if answer.citations:
            cursor.executemany(
                """
                INSERT INTO rag_citation (rag_query_id, citation_no, content_chunk_id,
                                          claim_text, support_score)
                VALUES (%s, %s, %s::uuid, %s, %s)
                """,
                [
                    (
                        query_id,
                        c.number,
                        c.chunk_id,
                        c.claim_text,
                        c.support_score,
                    )
                    for c in answer.citations
                ],
            )
    connection.commit()
