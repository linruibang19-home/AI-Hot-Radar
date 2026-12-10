"""What the system costs and how long it takes, from live rows (T1-3).

Both numbers already existed and neither was reachable. `llm_usage` holds
provider-reported token counts — not estimates from character counts — and
`rag_query.metrics` holds a per-stage timing breakdown for every question ever
asked. One had a CLI subcommand; the other had nothing.

**Money is an estimate and says so.** The provider reports tokens, not currency,
so a price table converts. Rates live in configuration rather than in this file
because they are a contract term that changes without any code changing, and a
number hard-coded here would keep looking authoritative long after it stopped
being true. Everything derived from them is labelled as an estimate.

**Latency is measured, not estimated.** `total_ms` and `stages_ms` are wall
clock from the request that produced them, so the percentiles here are the real
distribution rather than the 24-question sample the offline latency run used.
"""

from __future__ import annotations

import os
from typing import Any

# Yuan per million tokens. Deliberately overridable: these are contract terms.
#
# The defaults are placeholders and are almost certainly not your rates — set
# LLM_PRICE_* from the provider's current price list before quoting any figure
# from this page.
DEFAULT_RATES = {
    "input": 2.0,
    "cached_input": 0.5,
    "output": 8.0,
}

# Milliseconds. These are publication SLOs, not provider SDK timeouts. The
# former says when the product is unhealthy; the latter bounds one attempt.
DEFAULT_LATENCY_SLOS = {
    "total": 30_000,
    "embed": 5_000,
    "rerank": 10_000,
    "generate": 15_000,
    "numeric_audit": 15_000,
    "support": 10_000,
}
DEFAULT_SLO_MIN_SAMPLES = 20


def _bounded_env_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    try:
        value = int(os.environ.get(name, "") or default)
    except ValueError:
        return default
    return value if minimum <= value <= maximum else default


def latency_slo(stage: str) -> int:
    default = DEFAULT_LATENCY_SLOS.get(stage, 10_000)
    name = f"RAG_SLO_{stage.upper()}_P95_MS"
    return _bounded_env_int(name, default, minimum=100, maximum=300_000)


def slo_minimum_samples() -> int:
    return _bounded_env_int(
        "RAG_SLO_MIN_SAMPLES", DEFAULT_SLO_MIN_SAMPLES, minimum=1, maximum=10_000
    )


def slo_status(samples: int, p95_ms: int, threshold_ms: int) -> str:
    if samples < slo_minimum_samples():
        return "insufficient_data"
    return "ok" if p95_ms <= threshold_ms else "breached"


def rates() -> dict[str, float]:
    def _rate(name: str, fallback: float) -> float:
        try:
            return float(os.environ.get(f"LLM_PRICE_{name.upper()}", "") or fallback)
        except ValueError:
            return fallback

    return {name: _rate(name, value) for name, value in DEFAULT_RATES.items()}


def _cost(prompt: int, completion: int, cached: int, table: dict[str, float]) -> float:
    """Cached prompt tokens bill at the cheaper rate and are *part of* prompt.

    Providers report `prompt_tokens` inclusive of the cached ones, so charging
    both at full rate would double-count the cache and make it look like it cost
    money instead of saving it.
    """
    fresh = max(prompt - cached, 0)
    return (
        fresh * table["input"] + cached * table["cached_input"] + completion * table["output"]
    ) / 1_000_000


def cost_summary(connection: Any, *, days: int = 30) -> dict[str, Any]:
    """Spend by operation, from provider-reported tokens."""
    table = rates()
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT operation, model, count(*), sum(prompt_tokens), sum(completion_tokens),
                   sum(cached_tokens), count(*) FILTER (WHERE NOT succeeded),
                   round(avg(latency_ms)), input_cny_per_million,
                   cached_input_cny_per_million, output_cny_per_million
              FROM llm_usage
             WHERE created_at > now() - (%s || ' days')::interval
             GROUP BY operation, model, input_cny_per_million,
                      cached_input_cny_per_million, output_cny_per_million
             ORDER BY sum(prompt_tokens) + sum(completion_tokens) DESC
            """,
            (days,),
        )
        rows = cursor.fetchall()

    operations = []
    total = 0.0
    serving = 0.0
    evaluation = 0.0
    snapshot_calls = 0
    for row in rows:
        prompt, completion, cached = int(row[3] or 0), int(row[4] or 0), int(row[5] or 0)
        has_snapshot = all(value is not None for value in row[8:11])
        row_rates = (
            {
                "input": float(row[8]),
                "cached_input": float(row[9]),
                "output": float(row[10]),
            }
            if has_snapshot
            else table
        )
        estimate = _cost(prompt, completion, cached, row_rates)
        total += estimate
        # Evaluation is not what the product costs to run. The page already
        # said so in prose — 「离线 RAG 评测与线上问答分开统计，不再把测试预算
        # 算成用户流量」 — above a headline that summed both anyway: ¥46.63 of
        # which ¥19.11 was test runs. A total nobody can act on is worse than
        # two numbers that mean different things.
        if str(row[0]).endswith("_eval"):
            evaluation += estimate
        else:
            serving += estimate
        if has_snapshot:
            snapshot_calls += int(row[2])
        operations.append(
            {
                "operation": row[0],
                "model": row[1],
                "calls": int(row[2]),
                "promptTokens": prompt,
                "completionTokens": completion,
                "cachedTokens": cached,
                "failed": int(row[6] or 0),
                "avgLatencyMs": int(row[7] or 0),
                "estimatedCny": round(estimate, 4),
                "cnyPerCall": round(estimate / row[2], 5) if row[2] else 0,
                "rates": row_rates,
                "rateSource": "model_snapshot" if has_snapshot else "legacy_fallback",
            }
        )

    return {
        "days": days,
        "rates": table,
        "ratesAreEstimates": True,
        "snapshotCalls": snapshot_calls,
        "legacyCalls": sum(item["calls"] for item in operations) - snapshot_calls,
        "operations": operations,
        "totalEstimatedCny": round(total, 4),
        # What the product cost to serve, and what measuring it cost, apart.
        "servingCny": round(serving, 4),
        "evaluationCny": round(evaluation, 4),
    }


def latency_summary(connection: Any, *, days: int = 30) -> dict[str, Any]:
    """Percentiles and the stage breakdown, over every question actually asked.

    `percentile_cont` over the stored metrics rather than a fresh benchmark: a
    benchmark measures the questions someone chose to benchmark, and these are
    the questions people asked.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT count(*),
                   percentile_cont(0.50) WITHIN GROUP (ORDER BY (metrics->>'total_ms')::numeric),
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY (metrics->>'total_ms')::numeric),
                   percentile_cont(0.99) WITHIN GROUP (ORDER BY (metrics->>'total_ms')::numeric),
                   max((metrics->>'total_ms')::numeric),
                   count(*) FILTER (WHERE status = 'REFUSED')
              FROM rag_query
             WHERE completed_at > now() - (%s || ' days')::interval
               AND metrics ? 'total_ms'
            """,
            (days,),
        )
        row = cursor.fetchone() or (0, None, None, None, None, 0)

        # Stage medians, one row per stage. Kept separate from the totals query
        # because a stage can be absent — `rerank` is missing whenever the
        # reranker was unavailable, and averaging its absence as zero would
        # report a speed-up that never happened.
        # No percent signs anywhere in the SQL below, including its comments.
        # psycopg scans the entire query string for placeholders before it ever
        # reaches Postgres, so a `%` inside a `--` comment is still parsed — and
        # `122.7%` raised "only '%s', '%b', '%t' are allowed as placeholders".
        # The first attempt to document that fact re-triggered it, by quoting
        # the offending characters inside the same string.
        cursor.execute(
            """
            SELECT stage.key,
                   count(*),
                   percentile_cont(0.50) WITHIN GROUP (ORDER BY stage.value::numeric),
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY stage.value::numeric),
                   percentile_cont(0.99) WITHIN GROUP (ORDER BY stage.value::numeric),
                   -- The share is computed per request and then taken at the
                   -- median, not as one median divided by another. Dividing
                   -- medians compares populations: `support` is timed on the 36
                   -- requests that had citations to score, `generate` on all
                   -- 151, and stage_p50 / total_p50 silently treats those as
                   -- fractions of one whole. Measured, they summed to 1.227.
                   percentile_cont(0.50) WITHIN GROUP (
                       ORDER BY stage.value::numeric
                                / NULLIF((q.metrics->>'total_ms')::numeric, 0)
                   )
              FROM rag_query q,
                   jsonb_each_text(q.metrics->'stages_ms') AS stage
             WHERE q.completed_at > now() - (%s || ' days')::interval
               AND q.metrics ? 'total_ms'
             GROUP BY stage.key
             ORDER BY 3 DESC
            """,
            (days,),
        )
        stage_rows = cursor.fetchall()

    total_queries = int(row[0] or 0)
    p50 = int(row[1] or 0)
    stages = [
        {
            "stage": name,
            "samples": int(count),
            "p50Ms": int(median or 0),
            "p95Ms": int(p95 or 0),
            "p99Ms": int(p99 or 0),
            "sloP95Ms": latency_slo(str(name)),
            "sloStatus": slo_status(int(count), int(p95 or 0), latency_slo(str(name))),
            # "In the median request, this stage was N% of it" — a statement
            # about one request, true on its own, rather than a slice of a pie
            # that was never one pie.
            "shareOfP50": round(float(share), 4) if share is not None else 0.0,
        }
        for name, count, median, p95, p99, share in stage_rows
    ]

    total_slo = latency_slo("total")
    total_p95 = int(row[2] or 0)

    return {
        "days": days,
        "queries": total_queries,
        "p50Ms": p50,
        "p95Ms": total_p95,
        "p99Ms": int(row[3] or 0),
        "maxMs": int(row[4] or 0),
        "sloP95Ms": total_slo,
        "sloStatus": slo_status(total_queries, total_p95, total_slo),
        "refused": int(row[5] or 0),
        "refusalRate": round(int(row[5] or 0) / total_queries, 4) if total_queries else 0.0,
        "stages": stages,
    }


def retrieval_summary(connection: Any, *, days: int = 30) -> dict[str, Any]:
    """What retrieval actually did, aggregated over real questions.

    The golden set cannot answer this and never will. It is 90 questions chosen
    in advance to cover six categories; this is every question anyone actually
    asked, which is a different population and the only one that says whether
    the design holds outside the cases it was designed against.

    Three things are worth aggregating, and they are the three the offline
    evaluation is structurally blind to:

    * **Which channel found the evidence that got cited.** The argument for
      hybrid retrieval rests on one anecdote — the NVFP4 question, dense #14 and
      keyword #1 — and an anecdote is not a rate. Counting `sparse_only` across
      real traffic turns "hybrid is necessary" from a story into a number, and
      would just as honestly report a small one.
    * **Why candidates were dropped.** "Same document over quota", "folded into
      one story" and "budget full" are different decisions, and their relative
      frequency says which stage is doing the work.
    * **How deep the cited evidence sat before reranking.** If everything cited
      was already top-3 after fusion, the cross-encoder is not earning its 28%
      of the latency budget.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT count(DISTINCT t.rag_query_id), count(*)
              FROM rag_trace t
              JOIN rag_query q ON q.id = t.rag_query_id
             WHERE q.created_at >= now() - make_interval(days => %s)
            """,
            (days,),
        )
        scale = cursor.fetchone() or (0, 0)

        cursor.execute(
            """
            SELECT t.outcome, count(*)
              FROM rag_trace t
              JOIN rag_query q ON q.id = t.rag_query_id
             WHERE q.created_at >= now() - make_interval(days => %s)
             GROUP BY t.outcome
             ORDER BY count(*) DESC
            """,
            (days,),
        )
        outcomes = [{"outcome": row[0], "count": int(row[1])} for row in cursor.fetchall()]

        # Channel attribution, over cited evidence only. A passage no one cited
        # says nothing about whether the channel that found it mattered.
        cursor.execute(
            """
            SELECT CASE
                       WHEN t.dense_rank IS NOT NULL AND t.sparse_rank IS NOT NULL THEN 'both'
                       WHEN t.sparse_rank IS NOT NULL THEN 'sparse_only'
                       WHEN t.dense_rank IS NOT NULL THEN 'dense_only'
                       ELSE 'unknown'
                   END AS channel,
                   count(*)
              FROM rag_trace t
              JOIN rag_query q ON q.id = t.rag_query_id
             WHERE q.created_at >= now() - make_interval(days => %s)
               AND t.outcome = 'cited'
             GROUP BY 1
            """,
            (days,),
        )
        channels = {row[0]: int(row[1]) for row in cursor.fetchall()}

        # Where the cited passages sat after fusion, before the cross-encoder
        # reordered them. A median near 1 would mean reranking changes nothing.
        cursor.execute(
            """
            SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY t.fused_rank),
                   max(t.fused_rank),
                   count(*) FILTER (WHERE t.fused_rank > 10)
              FROM rag_trace t
              JOIN rag_query q ON q.id = t.rag_query_id
             WHERE q.created_at >= now() - make_interval(days => %s)
               AND t.outcome = 'cited' AND t.fused_rank IS NOT NULL
            """,
            (days,),
        )
        depth = cursor.fetchone() or (None, None, 0)

    cited = sum(channels.values())
    return {
        "days": days,
        "queries": int(scale[0]),
        "candidates": int(scale[1]),
        "outcomes": outcomes,
        "citedByChannel": channels,
        # The headline: how often the keyword channel was the only one that
        # found a passage the answer went on to cite.
        "sparseOnlyShare": round(channels.get("sparse_only", 0) / cited, 4) if cited else None,
        "citedFusedRankMedian": float(depth[0]) if depth[0] is not None else None,
        "citedFusedRankMax": int(depth[1]) if depth[1] is not None else None,
        "citedBeyondTop10": int(depth[2] or 0),
    }


def live_quality_summary(connection: Any, *, days: int = 30) -> dict[str, Any]:
    """The release gate's own metrics, recomputed over questions people asked.

    The gate runs two of these against 90 questions chosen in advance: the rate
    at which an answerable question is refused, and the share of citations that
    clear the entailment threshold. Both are reported on `/eval` as the reason
    a build may ship. Neither was ever measured on real traffic, so a
    regression that only shows up on questions nobody thought to write down had
    nothing watching for it.

    The same two numbers, over a different population, and deliberately not
    merged with the golden-set figures anywhere: the golden set is fixed so
    rounds are comparable, and real traffic is not comparable to anything —
    today's questions are not last week's. Read together they say whether the
    fixed set still resembles what the system is asked. Read as one number they
    would say nothing at all.

    `SUPPORT_THRESHOLD` is imported rather than repeated. A page that calls a
    citation supported must mean the threshold the evaluation counted against;
    two constants that agree today are two constants that can disagree later.
    """
    from ahr.rag.support import SUPPORT_THRESHOLD

    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT count(*),
                   count(*) FILTER (WHERE status = 'REFUSED'),
                   -- Both halves are needed. `IS DISTINCT FROM 'miss'` alone
                   -- is true when the key is absent, which counted every
                   -- answer written before cache metrics existed as a replay:
                   -- 130 of 241 rather than the actual 4. An unrecorded cache
                   -- outcome is unknown, not a hit.
                   count(*) FILTER (
                       WHERE status = 'ANSWERED'
                         AND metrics -> 'cache' ->> 'outcome' IS NOT NULL
                         AND metrics -> 'cache' ->> 'outcome' <> 'miss'
                   )
              FROM rag_query
             WHERE created_at >= now() - make_interval(days => %s)
               AND status IN ('ANSWERED', 'REFUSED')
            """,
            (days,),
        )
        queries = cursor.fetchone() or (0, 0, 0)

        # An answer with no citation is not a refusal and not a failure the
        # gate measures, but it is the one shape that looks like a normal
        # answer while carrying nothing checkable.
        cursor.execute(
            """
            SELECT count(*)
              FROM rag_query q
             WHERE q.created_at >= now() - make_interval(days => %s)
               AND q.status = 'ANSWERED'
               AND NOT EXISTS (SELECT 1 FROM rag_citation c WHERE c.rag_query_id = q.id)
            """,
            (days,),
        )
        uncited = (cursor.fetchone() or (0,))[0]

        cursor.execute(
            """
            SELECT count(*) FILTER (WHERE c.support_score IS NOT NULL),
                   count(*) FILTER (WHERE c.support_score >= %s),
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY c.support_score)
              FROM rag_citation c
              JOIN rag_query q ON q.id = c.rag_query_id
             WHERE q.created_at >= now() - make_interval(days => %s)
            """,
            (SUPPORT_THRESHOLD, days),
        )
        support = cursor.fetchone() or (0, 0, None)

        # Which model actually wrote the answers. `/eval` publishes a snapshot
        # naming the model a round was measured on, and nothing checked that
        # against the model serving — so the page went on vouching for
        # `deepseek-chat` while `deepseek-v4-flash` answered every question.
        # A gate that certifies a configuration nobody runs certifies nothing.
        #
        # Ordered by recency, not by volume. "Which model is serving" is a
        # question about now, and the busiest model over 30 days is a question
        # about the past: an evaluation sweep leaves hundreds of calls behind,
        # so the model being replaced outvotes its replacement for as long as
        # the window is wide. Measured while writing this — 469 calls on the
        # old model against 22 on the one actually configured.
        cursor.execute(
            """
            SELECT model, count(*), max(created_at)
              FROM llm_usage
             WHERE operation = 'rag_answer'
               AND created_at >= now() - make_interval(days => %s)
             GROUP BY model
             ORDER BY max(created_at) DESC
            """,
            (days,),
        )
        serving = [
            {"model": row[0], "calls": int(row[1]), "lastUsed": row[2].isoformat()}
            for row in cursor.fetchall()
        ]

    total, refused, replayed = (int(queries[0]), int(queries[1]), int(queries[2]))
    scored, supported = int(support[0]), int(support[1])

    return {
        "days": days,
        "supportThreshold": SUPPORT_THRESHOLD,
        "queries": total,
        "refused": refused,
        # Not named `over_refusal_rate`: the gate's version counts refusals of
        # questions annotated answerable, and nothing annotates live traffic.
        # Some of these refusals are correct. Calling it the same thing would
        # invite a comparison the data does not support.
        "refusalRate": round(refused / total, 4) if total else None,
        "answeredWithoutCitation": int(uncited),
        "replayedFromCache": replayed,
        "citations": scored,
        "supported": supported,
        "supportRate": round(supported / scored, 4) if scored else None,
        "supportMedian": round(float(support[2]), 4) if support[2] is not None else None,
        "servingModels": serving,
        # The one that wrote the most recent answer, for comparison against the
        # model the published snapshot was measured on.
        "servingModel": serving[0]["model"] if serving else None,
    }


def corpus_summary(connection: Any) -> dict[str, Any]:
    """What the answers are drawn from, so the numbers above have a scale."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT (SELECT count(*) FROM content_item),
                   (SELECT count(*) FROM content_chunk WHERE is_active),
                   (SELECT count(*) FROM content_chunk
                     WHERE is_active AND embedding IS NOT NULL),
                   (SELECT count(*) FROM source WHERE runtime_state = 'ACTIVE'),
                   (SELECT count(*) FROM rag_citation),
                   (SELECT count(*) FROM story WHERE independent_source_count > 1)
            """
        )
        row = cursor.fetchone() or (0, 0, 0, 0, 0, 0)

    return {
        "items": int(row[0]),
        "chunks": int(row[1]),
        "embedded": int(row[2]),
        "activeSources": int(row[3]),
        "citations": int(row[4]),
        "multiSourceStories": int(row[5]),
    }
