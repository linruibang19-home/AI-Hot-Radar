"""Read the configured routes and recent production answer evidence."""

from __future__ import annotations

from datetime import datetime
from math import ceil
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel

from ahr.processing.llm import LlmClient
from ahr.rag.ops import latency_slo, slo_minimum_samples

WINDOW_DAYS = 30

MODEL_OPERATIONS_SQL = """
WITH snapshot AS (SELECT statement_timestamp() AS as_of),
     measurements AS (
         SELECT id, status, completed_at,
                CASE WHEN jsonb_typeof(model_meta -> 'model') = 'string'
                     THEN nullif(btrim(model_meta ->> 'model'), '') END AS model,
                CASE WHEN jsonb_typeof(model_meta -> 'model_config_version') = 'number'
                     THEN model_meta ->> 'model_config_version' END AS config_version,
                metrics -> 'cache' ->> 'outcome' AS cache_outcome,
                metrics #> '{cache,bypassed}' AS bypassed,
                CASE WHEN jsonb_typeof(metrics -> 'stages_ms' -> 'generate') = 'number'
                     THEN (metrics -> 'stages_ms' ->> 'generate')::numeric >= 0
                     ELSE false END AS has_generation,
                CASE WHEN jsonb_typeof(metrics -> 'total_ms') = 'number'
                      AND metrics -> 'cache' ->> 'outcome' = 'miss'
                     THEN (metrics ->> 'total_ms')::numeric END AS elapsed_ms
           FROM rag_query, snapshot
          WHERE completed_at > as_of - make_interval(days => %s)
            AND completed_at <= as_of
     ),
     observed AS (
         SELECT measurements.*,
                CASE
                  WHEN cache_outcome IN ('exact', 'semantic') AND status = 'ANSWERED'
                       AND bypassed = 'false'::jsonb THEN cache_outcome
                  WHEN cache_outcome = 'miss' AND bypassed = 'false'::jsonb THEN 'miss'
                  WHEN cache_outcome = 'miss' AND bypassed = 'true'::jsonb THEN 'refresh'
                  WHEN cache_outcome IN ('exact', 'semantic', 'miss') AND bypassed IS NULL
                       THEN 'legacy'
                  ELSE 'unknown'
                END AS mode
           FROM measurements
     ),
     cache_counts AS (
         SELECT jsonb_object_agg(mode, n) AS counts
           FROM (SELECT mode, count(*) AS n FROM observed GROUP BY mode) grouped
     ),
     recent AS (
         SELECT id, completed_at, mode, status, cache_outcome
           FROM observed ORDER BY completed_at DESC, id DESC LIMIT 12
     ),
     trace_rows AS (
         SELECT jsonb_agg(jsonb_build_object(
                  'queryId', CASE WHEN r.status IN ('ANSWERED','REFUSED') THEN r.id END,
                  'completedAt', r.completed_at, 'mode', r.mode,
                  'outcome', r.cache_outcome, 'status', r.status,
                  'execution', q.metrics #>> '{execution,status}',
                  'candidates', q.metrics #> '{execution,candidate_count}',
                  'total', q.metrics -> 'total_ms', 'lookup', q.metrics #> '{cache,lookup_ms}',
                  'retrieval', q.metrics -> 'retrieval_ms', 'stages', q.metrics -> 'stages_ms',
                  'originId', original.id
                ) ORDER BY r.completed_at DESC, r.id DESC) AS traces
           FROM recent r JOIN rag_query q ON q.id = r.id
           LEFT JOIN rag_query original
             ON original.id = CASE WHEN r.cache_outcome IN ('exact','semantic')
                    AND q.metrics #>> '{cache,replayOf}' ~*
                        '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                    THEN (q.metrics #>> '{cache,replayOf}')::uuid END
            AND original.id <> r.id AND original.status = 'ANSWERED'
            AND original.completed_at <= r.completed_at
            AND original.metrics #>> '{cache,outcome}' = 'miss'
            AND EXISTS (SELECT 1 FROM rag_trace t WHERE t.rag_query_id = original.id)
     ),
     latency AS (
         SELECT count(*) AS samples,
                percentile_cont(0.50) WITHIN GROUP (ORDER BY elapsed_ms) AS median_ms,
                percentile_cont(0.95) WITHIN GROUP (ORDER BY elapsed_ms) AS p95_ms
           FROM observed
          WHERE elapsed_ms >= 0 AND status IN ('ANSWERED', 'REFUSED', 'FAILED')
     ),
     generated AS (
         SELECT model, completed_at, config_version FROM observed
          WHERE status = 'ANSWERED' AND cache_outcome = 'miss' AND has_generation
            AND model IS NOT NULL
          ORDER BY completed_at DESC, id DESC LIMIT 1
     ),
     replayed AS (
         SELECT model, completed_at FROM observed
          WHERE status = 'ANSWERED' AND cache_outcome IN ('exact', 'semantic')
          ORDER BY completed_at DESC, id DESC LIMIT 1
     )
SELECT snapshot.as_of, generated.model, generated.completed_at, generated.config_version,
       replayed.model, replayed.completed_at, latency.samples, latency.median_ms, latency.p95_ms,
       cache_counts.counts, trace_rows.traces
  FROM snapshot CROSS JOIN latency CROSS JOIN cache_counts CROSS JOIN trace_rows
  LEFT JOIN generated ON true
  LEFT JOIN replayed ON true
"""


class GeneratedAnswer(BaseModel):
    model: str
    completedAt: datetime
    route: Literal["primary", "standby", "unconfirmed"]


class CachedAnswer(BaseModel):
    originalModel: str | None
    completedAt: datetime


class AnswerLatency(BaseModel):
    samples: int
    p50Ms: int | None
    p95Ms: int | None
    sloP95Ms: int
    minimumSamples: int


class CacheCounts(BaseModel):
    exact: int = 0
    semantic: int = 0
    miss: int = 0
    refresh: int = 0
    legacy: int = 0
    unknown: int = 0


class AttemptTrace(BaseModel):
    queryId: UUID | None
    originId: UUID | None
    completedAt: datetime
    mode: Literal["exact", "semantic", "miss", "refresh", "legacy", "unknown"]
    status: Literal["answered", "refused", "failed", "clarified", "cached", "unknown"]
    candidates: int | None
    totalMs: int | None
    stages: dict[str, int]


_STAGES = (
    "plan",
    "embed",
    "dense",
    "sparse",
    "temporal",
    "fuse",
    "rerank",
    "select",
    "parent",
    "generate",
    "numeric_audit",
    "support",
)


def _count(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value < 2**53 else None


def _trace(row: dict[str, Any]) -> AttemptTrace:
    # A historic hit remains identifiable even when its cohort has no reliable
    # denominator. Never attribute the original generation to this replay.
    mode = row["mode"]
    if mode == "legacy" and row["outcome"] in ("exact", "semantic") and row["status"] == "ANSWERED":
        mode = row["outcome"]
    hit = mode in ("exact", "semantic")
    values = {"lookup": row["lookup"]}
    if not hit:
        values["retrieval"] = row["retrieval"]
        if isinstance(row["stages"], dict):
            values.update({key: row["stages"].get(key) for key in _STAGES})
    status = row["status"].lower()
    if hit:
        status = "cached"
    elif row["execution"] == "clarified":
        status = "clarified"
    elif status not in ("answered", "refused", "failed"):
        status = "unknown"
    return AttemptTrace(
        queryId=row["queryId"],
        originId=row["originId"] if hit else None,
        completedAt=row["completedAt"],
        mode=mode,
        status=status,
        candidates=_count(row["candidates"]),
        totalMs=_count(row["total"]),
        stages={key: ms for key, value in values.items() if (ms := _count(value)) is not None},
    )


class ModelOperations(BaseModel):
    asOf: datetime
    windowDays: int = WINDOW_DAYS
    primaryModel: str | None
    standbyModel: str | None
    standbyDailyLimit: int | None
    generated: GeneratedAnswer | None
    cached: CachedAnswer | None
    latency: AnswerLatency
    cacheCounts: CacheCounts
    traces: list[AttemptTrace]


def model_operations_summary(
    connection: Any, llm: LlmClient | None, *, standby_limit: int
) -> ModelOperations:
    primary = llm.model_name if llm else None
    standby = llm.standby_model_name if llm else None
    version = llm.model_config_version if llm else None
    with connection.cursor() as cursor:
        cursor.execute(MODEL_OPERATIONS_SQL, (WINDOW_DAYS,))
        (
            as_of,
            model,
            completed,
            config_version,
            cached_model,
            cached_at,
            samples,
            p50,
            p95,
            counts,
            traces,
        ) = cursor.fetchone()

    generated = None
    if model is not None:
        route: Literal["primary", "standby", "unconfirmed"] = "unconfirmed"
        if version is not None and config_version == str(version):
            if model == primary:
                route = "primary"
            elif model == standby:
                route = "standby"
        generated = GeneratedAnswer(model=model, completedAt=completed, route=route)

    return ModelOperations(
        asOf=as_of,
        primaryModel=primary,
        standbyModel=standby,
        standbyDailyLimit=standby_limit if standby else None,
        cacheCounts=CacheCounts.model_validate(counts or {}),
        traces=[_trace(row) for row in traces or []],
        generated=generated,
        cached=CachedAnswer(originalModel=cached_model, completedAt=cached_at)
        if cached_at
        else None,
        latency=AnswerLatency(
            samples=samples,
            p50Ms=int(p50) if p50 is not None else None,
            p95Ms=ceil(p95) if p95 is not None else None,
            sloP95Ms=latency_slo("total"),
            minimumSamples=slo_minimum_samples(),
        ),
    )
