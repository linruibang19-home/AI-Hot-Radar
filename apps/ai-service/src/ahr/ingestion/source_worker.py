"""One reusable, killable process for the scheduler's serial crawl jobs."""

from __future__ import annotations

import asyncio
import math
import multiprocessing
import os
from collections.abc import Awaitable, Callable
from contextlib import closing
from dataclasses import dataclass
from time import monotonic
from types import TracebackType
from typing import Protocol
from uuid import UUID

from ahr.ingestion.models import SourceConfig
from ahr.ingestion.timing import Stage, StageObserver, observe_stages


@dataclass(frozen=True)
class CrawlJob:
    source: SourceConfig
    run_id: UUID
    max_documents: int


@dataclass(frozen=True)
class CrawlResult:
    persisted: int = 0
    error_code: str | None = None


@dataclass(frozen=True)
class StageChange:
    stage: Stage
    at: float


class CrawlBudget:
    def __init__(self, start: float, timeout: float) -> None:
        self.start = start
        self.deadline = start + timeout
        self.at = start
        self.stage: Stage = "other"
        self.elapsed: dict[Stage, float] = {"other": 0.0, "download": 0.0, "parse": 0.0}

    def change(self, stage: Stage, at: float) -> None:
        at = max(self.at, min(at, self.deadline))
        self.elapsed[self.stage] += at - self.at
        self.at = at
        self.stage = stage

    def ms(self, stage: Stage) -> int:
        return round(self.elapsed[stage] * 1000)


type IngestJob = Callable[[CrawlJob], Awaitable[CrawlResult]]


class WorkerPipe(Protocol):
    # Windows uses PipeConnection; Unix uses Connection.
    def send(self, obj: object, /) -> None: ...
    def recv(self) -> object: ...
    def poll(self) -> bool: ...
    def close(self) -> None: ...


async def _ingest(job: CrawlJob) -> CrawlResult:
    # Keep the heavyweight parsing libraries out of the supervising process.
    import psycopg

    from ahr.config import get_settings
    from ahr.ingestion.http import HttpFetcher
    from ahr.ingestion.pipeline import ingest_source

    with psycopg.connect(get_settings().database_url, connect_timeout=5) as connection:
        async with HttpFetcher() as fetcher:
            result = await ingest_source(
                job.source,
                fetcher,
                connection,
                token=os.environ.get("GITHUB_TOKEN") or None,
                max_documents=job.max_documents,
                run_id=job.run_id,
            )
    return CrawlResult(result.persisted, result.error_code)


async def _execute(ingest: IngestJob, job: CrawlJob, report: StageObserver) -> CrawlResult:
    with observe_stages(report):
        return await ingest(job)


def _serve(pipe: WorkerPipe, ingest: IngestJob) -> None:
    def report(stage: Stage, at: float) -> None:
        pipe.send(StageChange(stage, at))

    with closing(pipe), asyncio.Runner() as runner:
        while True:
            try:
                job = pipe.recv()
            except EOFError:
                return
            if not isinstance(job, CrawlJob):
                return
            try:
                result = runner.run(_execute(ingest, job, report))
            except Exception:  # noqa: BLE001 - do not serialize raw errors or credentials
                result = CrawlResult(error_code="SOURCE_WORKER_ERROR")
            pipe.send(result)


class SourceWorker:
    """Owns at most one worker; a deadline also bounds synchronous native parsing."""

    def __init__(self, ingest: IngestJob = _ingest) -> None:
        self._ingest = ingest
        self._context = multiprocessing.get_context("spawn")
        self._pipe: WorkerPipe | None = None
        self._process: multiprocessing.process.BaseProcess | None = None

    def __enter__(self) -> SourceWorker:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.close(graceful=kind is None)

    def _start(self) -> WorkerPipe:
        if self._pipe is not None:
            return self._pipe
        # Never spawn another worker if the OS has not reaped an old one.
        if self._process is not None:
            self.close()
        parent, child = self._context.Pipe()
        process = self._context.Process(target=_serve, args=(child, self._ingest), daemon=True)
        try:
            process.start()
        except BaseException:
            parent.close()
            process.close()
            raise
        finally:
            child.close()
        self._process, self._pipe = process, parent
        return parent

    def close(self, *, graceful: bool = False) -> None:
        pipe, self._pipe = self._pipe, None
        process = self._process
        if pipe is not None:
            pipe.close()  # idle worker receives EOF and exits
        if process is None:
            return
        if graceful:
            process.join(timeout=0.25)
        if process.is_alive():
            process.kill()
        process.join(timeout=1.0)
        if process.is_alive():
            raise RuntimeError("scheduler crawl worker could not be reaped")
        process.close()
        self._process = None

    async def run(self, job: CrawlJob, budget: CrawlBudget) -> CrawlResult:
        try:
            pipe = self._start()
            pipe.send(job)
            while (remaining := budget.deadline - monotonic()) > 0:
                if not pipe.poll():
                    await asyncio.sleep(min(0.025, remaining))
                    continue
                event = pipe.recv()
                if isinstance(event, StageChange):
                    budget.change(event.stage, event.at)
                elif isinstance(event, CrawlResult):
                    return event
                else:
                    break
        except (EOFError, OSError):
            self.close()
            return CrawlResult(error_code="SOURCE_WORKER_EXIT")
        except BaseException:
            self.close()
            raise

        # Process termination closes its database connection and rolls back only
        # uncommitted writes. Do not let a timed-out job outlive this call.
        self.close()
        return CrawlResult(error_code="SOURCE_TIMEOUT")


def validate_timeout(seconds: float) -> None:
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("source timeout must be finite and positive")
