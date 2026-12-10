"""Read the configured routes and recent production answer evidence."""

from __future__ import annotations

from datetime import datetime
from math import ceil
from typing import Any, Literal

from pydantic import BaseModel

from ahr.processing.llm import LlmClient
from ahr.rag.ops import latency_slo, slo_minimum_samples

WINDOW_DAYS = 30

MODEL_OPERATIONS_SQL = """
WITH snapshot AS (SELECT statement_timestamp() AS as_of),
     observed AS (
         SELECT id, status, completed_at,
                CASE WHEN jsonb_typeof(model_meta -> 'model') = 'string'
                     THEN nullif(btrim(model_meta ->> 'model'), '') END AS model,
                CASE WHEN jsonb_typeof(model_meta -> 'model_config_version') = 'number'
                     THEN model_meta ->> 'model_config_version' END AS config_version,
                metrics -> 'cache' ->> 'outcome' AS cache_outcome,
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
       replayed.model, replayed.completed_at, latency.samples, latency.median_ms, latency.p95_ms
  FROM snapshot CROSS JOIN latency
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


class ModelOperations(BaseModel):
    asOf: datetime
    windowDays: int = WINDOW_DAYS
    primaryModel: str | None
    standbyModel: str | None
    standbyDailyLimit: int | None
    generated: GeneratedAnswer | None
    cached: CachedAnswer | None
    latency: AnswerLatency


def model_operations_summary(
    connection: Any, llm: LlmClient | None, *, standby_limit: int
) -> ModelOperations:
    primary = llm.model_name if llm else None
    standby = llm.standby_model_name if llm else None
    version = llm.model_config_version if llm else None
    with connection.cursor() as cursor:
        cursor.execute(MODEL_OPERATIONS_SQL, (WINDOW_DAYS,))
        as_of, model, completed, config_version, cached_model, cached_at, samples, p50, p95 = (
            cursor.fetchone()
        )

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
