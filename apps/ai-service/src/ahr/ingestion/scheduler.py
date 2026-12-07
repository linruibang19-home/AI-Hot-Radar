"""Ingestion scheduler.

Polls sources on their own cadence so the pipeline runs unattended, which is
what AHR-ROADMAP-800's "30 real sources running continuously for 24h" acceptance
requires.

Two safeguards matter here:

* `next_poll_at` is claimed with `FOR UPDATE SKIP LOCKED`, so running several
  workers never double-polls a source (AHR-INGEST-1000 §2).
* A failing source backs off exponentially instead of being retried every tick,
  so one broken host cannot dominate the schedule.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic
from typing import Any

import psycopg

from ahr.config import get_settings
from ahr.ingestion.models import SourceConfig
from ahr.ingestion.repository import abort_crawl_run, record_source_failure, start_crawl_run
from ahr.ingestion.retention import prune_outbox
from ahr.ingestion.source_worker import CrawlBudget, CrawlJob, SourceWorker, validate_timeout

logger = logging.getLogger(__name__)

# Priority drives cadence: P0 sources are the ones the product promises to be
# fresh about (AHR-KPI-007 targets p95 <= 20 minutes for P0 RSS).
POLL_INTERVALS = {"P0": 900, "P1": 3600, "P2": 10800}

MAX_BACKOFF_SECONDS = 6 * 3600
SOURCE_TIMEOUT_SECONDS = 120.0
INTERRUPTED_CRAWL_CODES = frozenset({"SOURCE_TIMEOUT", "SOURCE_WORKER_EXIT", "SOURCE_WORKER_ERROR"})


@dataclass
class TickResult:
    claimed: int = 0
    succeeded: int = 0
    failed: int = 0
    persisted: int = 0


def _claim_due_sources(connection: Any, limit: int) -> list[SourceConfig]:
    """Atomically claim sources whose next_poll_at has passed.

    SKIP LOCKED lets additional workers claim different rows instead of
    blocking, and the immediate next_poll_at bump means a crashed worker's
    source simply becomes due again rather than being lost.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            """
            WITH due AS (
                SELECT id FROM source
                 WHERE effective_enabled
                   AND runtime_state <> 'DISABLED'
                   AND (next_poll_at IS NULL OR next_poll_at <= now())
                 ORDER BY priority, next_poll_at NULLS FIRST
                 LIMIT %s
                 FOR UPDATE SKIP LOCKED
            )
            UPDATE source s
               SET next_poll_at = now() + (%s || ' seconds')::interval
              FROM due
             WHERE s.id = due.id
         RETURNING s.id, s.name, s.organization, s.profile, s.source_tier, s.priority,
                   s.content_access, s.verification, s.configured_enabled, s.discovery_url,
                   s.repository, s.subject, s.homepage_url, s.region, s.source_group
            """,
            (limit, POLL_INTERVALS["P2"]),
        )
        rows = cursor.fetchall()
    connection.commit()

    return [
        SourceConfig(
            id=r[0],
            name=r[1],
            organization=r[2],
            profile=r[3],
            tier=r[4],
            priority=r[5],
            content_access=r[6],
            verification=r[7],
            enabled=r[8],
            discovery_url=r[9],
            repository=r[10],
            subject=r[11],
            homepage_url=r[12],
            region=r[13],
            group=r[14],
        )
        for r in rows
    ]


def _reschedule(connection: Any, source: SourceConfig, *, failures: int) -> None:
    """Set the next poll time, backing off after repeated failures."""
    base = POLL_INTERVALS.get(source.priority, POLL_INTERVALS["P2"])
    if failures:
        base = min(base * (2**failures), MAX_BACKOFF_SECONDS)
    # Jitter prevents every source added in the same sweep from polling in lockstep.
    delay = int(base * random.uniform(0.85, 1.15))

    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE source SET next_poll_at = now() + (%s || ' seconds')::interval WHERE id = %s",
            (delay, source.id),
        )
    connection.commit()


def _failure_count(connection: Any, source_id: str) -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT consecutive_failures FROM source WHERE id = %s", (source_id,))
        row = cursor.fetchone()
    return int(row[0]) if row and row[0] else 0


async def run_tick(
    *,
    batch_size: int = 20,
    max_documents: int = 5,
    source_timeout: float = SOURCE_TIMEOUT_SECONDS,
    worker: SourceWorker | None = None,
) -> TickResult:
    """Poll every source that is currently due."""
    validate_timeout(source_timeout)
    result = TickResult()

    owner = contextlib.nullcontext(worker) if worker is not None else SourceWorker()
    with (
        owner as runner,
        psycopg.connect(get_settings().database_url, connect_timeout=5) as connection,
    ):
        sources = _claim_due_sources(connection, batch_size)
        result.claimed = len(sources)
        for source in sources:
            # Supervisor owns the audit row even if the worker never reaches its
            # first DB statement. The child only owns the crawl transaction(s).
            run_id = start_crawl_run(connection, source.id, trigger="scheduled")
            connection.commit()
            budget = CrawlBudget(monotonic(), source_timeout)
            outcome = await runner.run(CrawlJob(source, run_id, max_documents), budget)
            end = monotonic()
            last_stage = budget.stage
            budget.change("other", end)
            error_code = outcome.error_code
            logger.log(
                logging.WARNING if error_code else logging.INFO,
                "source_crawl source_id=%s trace_id=%s error_code=%s last_stage=%s "
                "total_ms=%d download_ms=%d parse_ms=%d",
                source.id,
                run_id.hex,
                error_code or "-",
                last_stage,
                round((end - budget.start) * 1000),
                budget.ms("download"),
                budget.ms("parse"),
            )
            result.persisted += outcome.persisted
            if error_code is None:
                result.succeeded += 1
            else:
                result.failed += 1
            if error_code is not None and error_code in INTERRUPTED_CRAWL_CODES:
                error_detail = (
                    f"Scheduled crawl exceeded {source_timeout:g}s (stage={last_stage})"
                    if error_code == "SOURCE_TIMEOUT"
                    else "Scheduled crawl worker did not complete"
                )
                interrupted = abort_crawl_run(
                    connection, run_id, error_code=error_code, error_detail=error_detail
                )
                if interrupted and error_code == "SOURCE_TIMEOUT":
                    record_source_failure(
                        connection,
                        source.id,
                        error_code=error_code,
                        error_detail=error_detail,
                        retryable=True,
                    )
            _reschedule(connection, source, failures=_failure_count(connection, source.id))
            await asyncio.sleep(0.2)

    return result


# Once a day is plenty for a 14-day window, and it keeps a cheap DELETE out of
# the two-minute polling path.
PRUNE_EVERY_TICKS = 720


async def run_forever(
    *, interval_seconds: int = 60, batch_size: int = 20, max_documents: int = 5
) -> None:
    """Run ticks until cancelled."""
    logger.info("scheduler started: interval=%ss batch=%s", interval_seconds, batch_size)
    ticks = 0
    with SourceWorker() as worker:
        while True:
            ticks += 1
            if ticks % PRUNE_EVERY_TICKS == 1:
                # Bounded growth belongs to this loop, not an external cron job.
                try:
                    with psycopg.connect(get_settings().database_url) as connection:
                        prune_outbox(connection)
                except Exception as exc:  # noqa: BLE001 - housekeeping must not stop ingestion
                    logger.warning("outbox prune failed: %s", exc)
            try:
                result = await run_tick(
                    batch_size=batch_size, max_documents=max_documents, worker=worker
                )
                if result.claimed:
                    logger.info(
                        "tick claimed=%s ok=%s failed=%s persisted=%s",
                        result.claimed,
                        result.succeeded,
                        result.failed,
                        result.persisted,
                    )
            except Exception as exc:  # noqa: BLE001 - the loop must survive a failed tick
                logger.exception("scheduler tick failed: %s", exc)
            await asyncio.sleep(interval_seconds)


def seed_poll_schedule(connection: Any) -> int:
    """Give every enabled source an initial next_poll_at, staggered.

    Without this the first tick would claim only `batch_size` sources and leave
    the rest with NULL, which orders unpredictably.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE source
               SET next_poll_at = now() + ((random() * 600) || ' seconds')::interval
             WHERE effective_enabled AND next_poll_at IS NULL
            """
        )
        count = cursor.rowcount
    connection.commit()
    return int(count)


def schedule_summary(connection: Any) -> dict[str, Any]:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT count(*) FILTER (WHERE next_poll_at IS NOT NULL),
                   count(*) FILTER (WHERE next_poll_at <= now()),
                   min(next_poll_at), max(next_poll_at)
              FROM source WHERE effective_enabled
            """
        )
        row = cursor.fetchone()

    now = datetime.now(UTC)
    return {
        "scheduled": int(row[0] or 0),
        "due_now": int(row[1] or 0),
        "next_due_in_seconds": int((row[2] - now).total_seconds()) if row[2] else None,
        "furthest_due_in_seconds": int((row[3] - now).total_seconds()) if row[3] else None,
    }
