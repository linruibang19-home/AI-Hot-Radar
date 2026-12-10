"""Generation-side evaluation: groundedness, citations, refusal, story coverage.

The retrieval evaluation (B1–B4) cannot see any of this. Recall and nDCG measure
whether the right documents reached the candidate set; they say nothing about
whether the answer that came out is supported by them. B5 and B6 in particular —
parent expansion and story folding — change *what the model reads* and *which
sources it reads*, and leave the ranking untouched, so the existing metrics move
not at all whether those steps work or are broken.

What is measured here, and with what:

    groundedness      cross-encoder score of (claim, cited passage). §10 allows
                      "NLI/cross-encoder or a controlled LLM"; the cross-encoder
                      is already integrated, costs no extra provider, and gives
                      the number `rag_citation.support_score` was defined for.
    citation coverage fraction of sentences carrying a citation marker
    citation precision fraction of cited documents that the golden set marked
                      relevant — a citation to an unrelated document is a
                      plausible-looking answer built on the wrong evidence
    story coverage    distinct events cited / distinct events among the relevant
                      items. This is the one B6 exists to move.
    refusal           refusal rate on unanswerable questions, and the reverse
                      error — refusing questions that were answerable
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from ahr.processing.llm import LlmClient
from ahr.rag.answer import Answer
from ahr.rag.embeddings import EmbeddingClient
from ahr.rag.eval.abstention import judge as judge_abstention
from ahr.rag.eval.golden import GoldenQuestion, GoldenSet
from ahr.rag.rerank import RerankClient, RerankUnavailableError
from ahr.rag.sentence_support import cited_sentences
from ahr.rag.service import answer_question

# A cited passage scoring below this does not visibly support its claim.
# Calibrated against nothing yet — reported alongside the raw distribution so
# the threshold can be moved once there is a reason to.
SUPPORT_THRESHOLD = 0.30

# A citation immediately after terminal punctuation still belongs to that
# sentence: ``事实。[1]`` and ``事实[1]。`` are equivalent attachment styles.
# The old expression stopped at ``。`` and counted ``[1]`` as a second,
# uncited sentence, turning a perfectly cited one-liner into 0.5 coverage.
_SENTENCE_RE = re.compile(r"[^。！？\n]+(?:[。！？](?:\s*\[\d+\])*)?")
_CITATION_RE = re.compile(r"\[(\d+)\]")


@dataclass
class GenerationResult:
    question_id: str
    category: str
    answerable: bool
    refused: bool
    # Which mechanism refused. `refused` alone is three unrelated outcomes
    # sharing a boolean: the model declined, the support gate removed every
    # citation, or `drop_uncited_sentences` deleted the last surviving
    # sentence. Locating a 2.56pt `over_refusal_rate` regression without this
    # meant bisecting git history to find out which stage had changed —
    # a finished report simply did not contain the answer.
    refusal_cause: str | None = None
    # The sentences `drop_uncited_sentences` removed. `refusal_cause` says
    # which stage emptied the answer; this says what it emptied, which is the
    # question immediately after and the one a report still could not answer.
    uncited_examples: list[str] = field(default_factory=list)
    citations: int = 0
    # Each surviving citation: its number, the chunk it points at, the item,
    # the sentence it backs and the live gate's score. Without these a run
    # could say *that* passage-level support moved but not which citation
    # moved it, and re-scoring one change against the same answers meant
    # paying for all ninety generations again.
    cited: list[dict[str, Any]] = field(default_factory=list)
    must_contain_hit: float | None = None
    must_not_claim_mentions: list[str] = field(default_factory=list)
    # What the answer actually said. Stored so a finished run can be
    # re-analysed without paying for it again — the abstention result moved 42
    # points between two runs and neither report held enough to explain it, so
    # the investigation needed a live query against a system that had since
    # changed.
    question: str | None = None
    answer_markdown: str | None = None
    # Did the answer assert the false premise? None means the judge could not
    # be reached, which is not the same as "no".
    asserted_presupposition: bool | None = None
    citation_coverage: float | None = None
    citation_precision: float | None = None
    story_coverage: float | None = None
    support_mean: float | None = None
    support_supported: float | None = None
    # Same claims, scored against the parent block the model read rather than
    # the cited passage alone — the basis the live gate uses.
    support_as_read_mean: float | None = None
    support_as_read_supported: float | None = None
    # Every published sentence-citation pair (ADR-0037), counted rather than
    # averaged so the summary can pool them: a marker shared by five sentences
    # is five things a reader checks, and the per-citation figures above score
    # one of them.
    sentence_pairs: int | None = None
    sentence_supported: int | None = None
    sentence_supported_as_read: int | None = None
    latency_ms: int | None = None
    # ADR-0023's audit turn, as the pipeline recorded it: whether it fired, how
    # it ended, whether it changed the draft and why an attempt was rejected.
    # Without it a run could not say how often the audit costs a refusal — the
    # question ADR-0034 had to settle from a production incident instead.
    numeric_audit: dict[str, Any] | None = None


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_RE.findall(text) if s.strip()]


def citation_coverage(answer_markdown: str) -> float | None:
    """Fraction of sentences carrying at least one citation marker.

    Bullet lists and headings count as sentences here. That understates
    coverage slightly — a heading needs no citation — and understating is the
    right direction for a metric whose failure mode is flattering itself.
    """
    sentences = split_sentences(answer_markdown)
    if not sentences:
        return None
    cited = sum(1 for s in sentences if _CITATION_RE.search(s))
    return cited / len(sentences)


def citation_precision(cited_items: list[str], relevant: frozenset[str]) -> float | None:
    """How many cited documents the golden set actually marked relevant.

    Low precision with high recall is the signature of an answer assembled from
    whatever was nearby: it reads well and cites the wrong thing.
    """
    if not cited_items:
        return None
    if not relevant:
        return None
    return sum(1 for item in cited_items if item in relevant) / len(cited_items)


def story_coverage(cited_stories: list[str | None], relevant_stories: set[str]) -> float | None:
    """Distinct events cited over distinct events among the relevant items.

    Folding is supposed to *raise* this: dropping a second article about an
    event frees a slot that another event can occupy. If folding were losing
    information instead, this is where it would show.
    """
    if not relevant_stories:
        return None
    covered = {s for s in cited_stories if s is not None} & relevant_stories
    return len(covered) / len(relevant_stories)


async def sentence_support(
    reranker: RerankClient | None,
    answer: Answer,
    passages: dict[str, str],
    parents: dict[str, str],
) -> tuple[int, int, int] | None:
    """`(pairs, supported by the passage shown, supported by the text read)`.

    Every sentence the answer publishes, once per `[n]` it carries: the unit a
    reader checks. `support_scores` below scores each citation against one
    sentence, its `claim_text`, and a marker is usually shared — on the frozen
    golden run 155 of 272 citations backed two or more sentences.

    One request per pair, both bases in it. None when nothing could be scored or
    the reranker failed: an outage must not read as "unsupported".
    """
    if reranker is None or not answer.citations:
        return None
    by_number = {c.number: c for c in answer.citations}
    pairs = [
        (sentence.text, by_number[number].chunk_id)
        for sentence in cited_sentences(answer.answer_markdown)
        for number in sentence.numbers
        if number in by_number
    ]
    pairs = [(t, c) for t, c in pairs if t and passages.get(c) and parents.get(c)]
    if not pairs:
        return None
    supported = as_read = 0
    for text, chunk_id in pairs:
        try:
            ranked = dict(
                await reranker.rerank(text, [passages[chunk_id], parents[chunk_id]], top_n=2)
            )
        except RerankUnavailableError:
            return None
        supported += ranked.get(0, 0.0) >= SUPPORT_THRESHOLD
        as_read += ranked.get(1, 0.0) >= SUPPORT_THRESHOLD
    return len(pairs), supported, as_read


async def support_scores(
    reranker: RerankClient | None,
    answer: Answer,
    passages: dict[str, str],
) -> tuple[float | None, float | None]:
    """Mean support, and the fraction of citations that clear the threshold.

    Called twice per answer, on two different texts, because the two answer
    different questions and only one of them is still a measurement.

    **`support_*` — the cited passage alone.** The historical series
    (0.8986 → 0.8952 → 0.9078 → 0.8602 → 0.9596) is on this basis and stays on
    it. It asks whether the claim can be checked against *the paragraph that was
    cited*, which is a statement about citation precision at passage level.

    **`support_as_read_*` — the parent block the model was actually given.**
    This is the basis the live gate uses, so it is the number comparable with
    `rag_query.metrics.support` on the page.

    The distinction is not pedantry: gating on a number turns that number into a
    tautology. Every citation the gate lets through scored above threshold *on
    the parent block*, so `support_as_read_supported` can only ever report what
    the gate enforced — the same trap as a system that refuses everything and
    scores perfectly on abstention. The passage-level number is the one that can
    still fail, so it is the one worth watching.
    """
    if reranker is None or not answer.citations:
        return None, None

    pairs = [
        (c.claim_text or answer.question, passages.get(c.chunk_id, "")) for c in answer.citations
    ]
    pairs = [(claim, passage) for claim, passage in pairs if passage]
    if not pairs:
        return None, None

    scores: list[float] = []
    for claim, passage in pairs:
        try:
            # One claim against one passage: the reranker's score for that pair
            # is the entailment proxy.
            result = await reranker.rerank(claim, [passage], top_n=1)
        except RerankUnavailableError:
            return None, None
        if result:
            scores.append(result[0][1])

    if not scores:
        return None, None
    supported = sum(1 for s in scores if s >= SUPPORT_THRESHOLD) / len(scores)
    return statistics.fmean(scores), supported


def _load_context(connection: Any, answer: Answer) -> tuple[dict[str, str], dict[str, str | None]]:
    """Cited passages and the story each cited item belongs to."""
    chunk_ids = [c.chunk_id for c in answer.citations]
    if not chunk_ids:
        return {}, {}

    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT ch.id::text, ch.body_text, ci.id::text, ci.story_id::text
              FROM content_chunk ch
              JOIN content_revision cr ON cr.id = ch.content_revision_id
              JOIN content_item ci ON ci.id = cr.content_item_id
             WHERE ch.id = ANY(%s::uuid[])
            """,
            (chunk_ids,),
        )
        rows = cursor.fetchall()

    return (
        {row[0]: row[1] or "" for row in rows},
        {row[2]: row[3] for row in rows},
    )


def _relevant_stories(connection: Any, question: GoldenQuestion) -> set[str]:
    ids = sorted(question.relevant_ids)
    if not ids:
        return set()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT DISTINCT story_id::text FROM content_item"
            " WHERE id = ANY(%s::uuid[]) AND story_id IS NOT NULL",
            (ids,),
        )
        return {row[0] for row in cursor.fetchall()}


def score_answer(
    connection: Any,
    question: GoldenQuestion,
    answer: Answer,
) -> GenerationResult:
    passages, item_story = _load_context(connection, answer)
    cited_items = [c.content_item_id for c in answer.citations]

    result = GenerationResult(
        question_id=question.id,
        category=question.category,
        answerable=question.answerable,
        refused=answer.refused,
        refusal_cause=(answer.metrics.get("refusal_cause") if answer.refused else None),
        # Recorded whether or not the answer was refused: a *surviving* answer
        # that lost three sentences on the way is the near miss worth seeing
        # before it becomes the next refusal.
        uncited_examples=list(answer.metrics.get("uncited_examples") or []),
        citations=len(answer.citations),
        cited=[
            {
                "number": c.number,
                "chunk_id": c.chunk_id,
                "item_id": c.content_item_id,
                "claim": c.claim_text[:400],
                "support": c.support_score,
            }
            for c in answer.citations
        ],
        citation_coverage=citation_coverage(answer.answer_markdown),
        citation_precision=citation_precision(cited_items, question.relevant_ids),
        story_coverage=story_coverage(
            [item_story.get(item) for item in cited_items],
            _relevant_stories(connection, question),
        ),
        latency_ms=int(answer.metrics.get("total_ms") or 0),
        numeric_audit=answer.metrics.get("numeric_audit"),
    )

    result.question = question.question
    # Truncated: enough to see what was said, not so much that a 90-question
    # report becomes unreadable.
    result.answer_markdown = answer.answer_markdown[:1200]

    if question.must_contain:
        hits = sum(1 for token in question.must_contain if token in answer.answer_markdown)
        result.must_contain_hit = hits / len(question.must_contain)

    # Substring matching only. A denial that names the term — "证据中未涉及
    # Qwen4-Ultra" — counts as a mention here, so this flags for review rather
    # than deciding. The strict signal is `refused`.
    result.must_not_claim_mentions = [
        token for token in question.must_not_claim if token in answer.answer_markdown
    ]
    return result


def _pooled_sentence_support(answered: list[GenerationResult]) -> dict[str, Any]:
    """Sentence-level support pooled over every pair, not averaged per answer.

    Absent before 2026-09-24. On the frozen golden run the per-citation
    `support_supported` read 0.97 while all 685 published pairs read 0.8613
    against the passage shown and 0.9168 against the text the model read.
    """
    rows = [r for r in answered if r.sentence_pairs]
    pairs = sum(r.sentence_pairs or 0 for r in rows)
    if not pairs:
        return {"sentence_pairs": 0}
    return {
        "sentence_pairs": pairs,
        "sentence_support_supported": round(
            sum(r.sentence_supported or 0 for r in rows) / pairs, 4
        ),
        "sentence_support_as_read_supported": round(
            sum(r.sentence_supported_as_read or 0 for r in rows) / pairs, 4
        ),
    }


def summarise(results: list[GenerationResult]) -> dict[str, Any]:
    def mean(values: list[float | None]) -> float | None:
        present = [v for v in values if v is not None]
        return round(statistics.fmean(present), 4) if present else None

    answerable = [r for r in results if r.answerable]
    answered = [r for r in answerable if not r.refused]
    unanswerable = [r for r in results if not r.answerable]

    summary: dict[str, Any] = {
        "questions": len(results),
        "answerable": len(answerable),
        "answered": len(answered),
        "unanswerable": len(unanswerable),
        # Completeness is defined over responses that made factual claims. A
        # refusal has no claims and no citations by design; counting it as 0
        # double-penalises the same failure here and in over_refusal_rate.
        "citation_coverage": mean([r.citation_coverage for r in answered]),
        "citation_precision": mean([r.citation_precision for r in answered]),
        "story_coverage": mean([r.story_coverage for r in answered]),
        "support_mean": mean([r.support_mean for r in answered]),
        "support_supported": mean([r.support_supported for r in answered]),
        "support_as_read_mean": mean([r.support_as_read_mean for r in answered]),
        "support_as_read_supported": mean([r.support_as_read_supported for r in answered]),
        **_pooled_sentence_support(answered),
        "must_contain_hit": mean([r.must_contain_hit for r in answerable]),
        "avg_citations": round(statistics.fmean([r.citations for r in answered]), 2)
        if answered
        else None,
        "latency_ms_mean": round(statistics.fmean([r.latency_ms or 0 for r in results]), 0)
        if results
        else None,
    }

    if unanswerable:
        # Kept, and no longer the headline. A hard refusal is one correct
        # behaviour out of two: §3.13 deliberately replaced the dead-end
        # refusal with a grounded denial that says what *is* in the corpus and
        # cites it, and those answers cite things, so this number counts them
        # as failures. It fell 66.67% -> 25.00% between two runs while nothing
        # got worse. Read it as "how often it declined by saying nothing".
        summary["refusal_rate_on_unanswerable"] = round(
            sum(1 for r in unanswerable if r.refused) / len(unanswerable), 4
        )
        # Also kept, also not a verdict — its own comment says substring
        # matching flags a denial that names the term. Covers 4 of 15.
        summary["forbidden_term_mentioned"] = sum(
            1 for r in unanswerable if r.must_not_claim_mentions
        )

        # The number that answers the question anyone actually cares about:
        # did the answer assert the thing that is not true? Judged, not
        # inferred from shape. Unjudged questions are excluded rather than
        # counted as passes.
        judged = [r for r in unanswerable if r.asserted_presupposition is not None]
        if judged:
            summary["judged_unanswerable"] = len(judged)
            summary["presupposition_asserted_rate"] = round(
                sum(1 for r in judged if r.asserted_presupposition) / len(judged), 4
            )
    if answerable:
        # The reverse error: a system that refuses everything scores perfectly
        # on abstention and is useless.
        summary["over_refusal_rate"] = round(
            sum(1 for r in answerable if r.refused) / len(answerable), 4
        )
        # And *why*, broken out. The rate on its own says a regression exists;
        # this says which stage produced it, which is the difference between
        # reading the report and bisecting the repository.
        causes: dict[str, int] = {}
        for row in answerable:
            if row.refused:
                causes[row.refusal_cause or "unrecorded"] = (
                    causes.get(row.refusal_cause or "unrecorded", 0) + 1
                )
        if causes:
            summary["over_refusal_causes"] = dict(sorted(causes.items()))
            # A provider outage is not a quality result and must not be filed
            # as one. Measured the hard way: a run made against an account with
            # no balance left reported `over_refusal_rate` 1.0 across all 78
            # answerable questions, which is indistinguishable at a glance from
            # the pipeline having been broken by the change under test.
            unavailable = causes.get("generation_unavailable", 0)
            if unavailable:
                summary["generation_unavailable"] = unavailable
                summary["run_valid"] = False
                summary["invalid_reason"] = (
                    f"{unavailable}/{len(answerable)} 道可答题在生成阶段就失败了"
                    "（供应商不可用），本次结果不能作为质量测量"
                )
            # The questions themselves, so the next reader opens the report
            # rather than re-running the model to find out which ones failed.
            summary["over_refused_questions"] = sorted(
                f"{r.question_id}:{r.refusal_cause or 'unrecorded'}"
                for r in answerable
                if r.refused
            )

    audits = [
        r.numeric_audit for r in results if r.numeric_audit and r.numeric_audit.get("triggered")
    ]
    if audits:
        summary["numeric_audit"] = {
            "triggered": len(audits),
            "changed": sum(1 for a in audits if a.get("changed")),
            "fail_closed": sum(
                1 for a in audits if str(a.get("status", "")).endswith("fail_closed")
            ),
            "statuses": dict(sorted(Counter(str(a.get("status")) for a in audits).items())),
            # ADR-0036: how often the auditor agreed without rewriting. Absent
            # before 2026-09-24, when every accepted reply was a rewrite.
            "verdicts": dict(
                sorted(Counter(str(a.get("verdict")) for a in audits if a.get("verdict")).items())
            ),
            "ms_mean": round(statistics.fmean(int(a.get("ms") or 0) for a in audits)),
        }

    by_category: dict[str, Any] = {}
    for category in sorted({r.category for r in results}):
        rows = [r for r in results if r.category == category and r.answerable]
        if not rows:
            continue
        answered_rows = [r for r in rows if not r.refused]
        by_category[category] = {
            "questions": len(rows),
            "answered": len(answered_rows),
            "citation_coverage": mean([r.citation_coverage for r in answered_rows]),
            "citation_precision": mean([r.citation_precision for r in answered_rows]),
            "support_mean": mean([r.support_mean for r in answered_rows]),
        }

    return {"overall": summary, "by_category": by_category}


async def run_generation_eval(
    golden: GoldenSet,
    *,
    embedder: EmbeddingClient,
    reranker: RerankClient | None,
    llm: LlmClient,
    limit: int | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Answer each golden question for real, then score the answer."""
    import psycopg

    from ahr.config import get_settings
    from ahr.rag.runtime_profile import runtime_profile

    questions = list(golden.questions)[: limit or len(golden.questions)]
    profile = runtime_profile(embedder, reranker, llm)
    results: list[GenerationResult] = []

    for question in questions:
        answer = await answer_question(
            question.question,
            embedder=embedder,
            reranker=reranker,
            llm=llm,
            asked_at=question.asked_at,
            # Groundedness and citation precision describe the pipeline. Served from
            # cache they would describe a stored answer, which is a different thing
            # and one this run cannot have produced.
            bypass_cache=True,
            # The evaluation must not fill rag_query with 90 synthetic rows
            # every time it runs.
            persist=False,
            # The corpus as the question's author saw it. Without this a run
            # answered 08-03 questions from 08-12 material, and two runs could
            # not be compared (ADR-0034, 回归结果).
            corpus_cutoff=question.asked_at,
        )
        with psycopg.connect(get_settings().database_url) as connection:
            scored = score_answer(connection, question, answer)
        passages = _load_context_passages(answer)
        parents = _load_parent_passages(answer)
        mean_support, supported = await support_scores(reranker, answer, passages)
        scored.support_mean = mean_support
        scored.support_supported = supported

        # The gate's own basis, reported alongside rather than instead of the
        # passage-level number. See `support_scores` for why replacing it would
        # leave the report measuring only what the gate already enforces.
        as_read_mean, as_read_supported = await support_scores(reranker, answer, parents)
        scored.support_as_read_mean = as_read_mean
        scored.support_as_read_supported = as_read_supported

        # Every sentence the reader sees, not one per citation (ADR-0037).
        sentences = await sentence_support(reranker, answer, passages, parents)
        if sentences is not None:
            (
                scored.sentence_pairs,
                scored.sentence_supported,
                scored.sentence_supported_as_read,
            ) = sentences

        # Only for the trap questions, and only where the trap is written down.
        # One extra call each on twelve questions, against ninety answers that
        # already cost three round trips apiece.
        if question.presupposition and not question.answerable:
            verdict = await judge_abstention(
                llm, answer=answer.answer_markdown, claim=question.presupposition
            )
            scored.asserted_presupposition = verdict.asserted if verdict else None

        results.append(scored)

    return {
        "run_id": run_id or datetime.now(UTC).strftime("GEN-%Y%m%dT%H%M%SZ"),
        "config": {
            "variant": "generation",
            "llm": llm.model_name,
            "reranker": reranker.model_name if reranker else None,
            "runtime_profile": profile.model_dump(),
            "support_threshold": SUPPORT_THRESHOLD,
            "questions": len(results),
            # Runs before 2026-09-24 answered from the whole corpus as of the
            # day they ran; only runs carrying this key are comparable.
            "corpus_cutoff": "asked_at",
        },
        "summary": summarise(results),
        "questions": [asdict(r) for r in results],
    }


def _load_context_passages(answer: Answer) -> dict[str, str]:
    """Cited passages, reopened for scoring.

    Kept separate from `_load_context` so support scoring can run outside the
    connection used for the deterministic checks; a single long-lived connection
    across 90 model round trips would sit idle in a transaction for minutes.
    """
    import psycopg

    from ahr.config import get_settings

    if not answer.citations:
        return {}
    with psycopg.connect(get_settings().database_url) as connection:
        passages, _ = _load_context(connection, answer)
    return passages


def _load_parent_passages(answer: Answer) -> dict[str, str]:
    """The same citations, widened to the parent block the model was given.

    Rebuilt rather than carried on the `Answer`: parent expansion is a pure
    query over `content_chunk` (ADR-0016 keeps nothing materialised), so
    recomputing it here costs about 5ms per citation and avoids widening the
    answer contract with a field only the evaluation reads.

    Must stay identical to `service.answer_question`, truncation included — the
    point of this basis is that it is the text the gate judged, and a different
    cut-off would quietly make it a third basis rather than the same one.
    """
    import psycopg

    from ahr.config import get_settings
    from ahr.rag.answer import MAX_PARENT_CHARS
    from ahr.rag.parent import expand as expand_parent

    if not answer.citations:
        return {}

    passages: dict[str, str] = {}
    with psycopg.connect(get_settings().database_url) as connection:
        for citation in answer.citations:
            parent = expand_parent(connection, citation.chunk_id)
            if parent is not None:
                passages[citation.chunk_id] = parent.text[:MAX_PARENT_CHARS]
    return passages
