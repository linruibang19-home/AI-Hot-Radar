from __future__ import annotations

import asyncio
import base64
import multiprocessing
import os
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch
from uuid import UUID, uuid4

import httpx
import pytest

from ahr.ingestion import scheduler
from ahr.ingestion.http import HttpFetcher
from ahr.ingestion.models import DiscoveredDocument, SourceConfig
from ahr.ingestion.repository import abort_crawl_run
from ahr.ingestion.source_worker import CrawlBudget, CrawlJob, CrawlResult, SourceWorker


def _source(name: str) -> SourceConfig:
    return SourceConfig(
        id=name,
        name=name,
        organization="test",
        profile="arxiv_feed_paper",
        tier="primary",
        priority="P1",
        content_access="full_paper",
        verification="protocol_guaranteed",
        enabled=True,
    )


async def _replay_arxiv(job: CrawlJob) -> CrawlResult:
    # Import inside the worker, as in production. All HTTP is mock transport;
    # the scheduler supervisor is the real spawned process/reap path.
    from ahr.ingestion.adapters.arxiv import ArxivPaperAdapter

    pdf = base64.b64decode(
        (Path(__file__).parent / "fixtures" / "arxiv_paper.pdf.b64").read_bytes()
    )

    async def reply(request: httpx.Request) -> httpx.Response:
        if job.source.id == "stall-download":
            await asyncio.sleep(30)
        await asyncio.sleep(0.015)
        if request.url.path.startswith("/html/"):
            return httpx.Response(404)
        return httpx.Response(200, content=pdf, headers={"content-type": "application/pdf"})

    def stuck_parser(*args: object, **kwargs: object) -> None:
        # A non-cooperative native parser cannot be stopped by asyncio cancellation.
        time.sleep(30)
        raise AssertionError("stuck parser was not stopped")

    item = DiscoveredDocument("2608.01234", "https://arxiv.org/abs/2608.01234")
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client,
        HttpFetcher(client=client, validate_target=lambda *_: None) as fetcher,
    ):
        adapter = ArxivPaperAdapter(fetcher, rate_limit_seconds=0)
        if job.source.id == "stall-parse":
            with patch("ahr.ingestion.adapters.arxiv._extract_pdf", stuck_parser):
                await adapter.acquire(item, source_id=job.source.id)
            raise AssertionError("unexpected parse completion")
        acquired = await adapter.acquire(item, source_id=job.source.id)
        assert acquired.extraction.document.extractor == "arxiv_pdf_pymupdf"
        return CrawlResult(persisted=1)


@pytest.mark.asyncio
async def test_timeout_during_download_and_blocking_parse_does_not_stop_tick(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    sources = [_source(name) for name in ("stall-download", "stall-parse", "works-next")]
    conn = Mock()
    runs: dict[UUID, str] = {}
    aborted: dict[str, tuple[str, str]] = {}
    failed: list[str] = []
    rescheduled: list[tuple[str, int]] = []

    @contextmanager
    def connect(*args: object, **kwargs: object) -> Iterator[Mock]:
        yield conn

    def start(connection: Mock, source_id: str, *, trigger: str) -> UUID:
        assert trigger == "scheduled"
        run_id = uuid4()
        runs[run_id] = source_id
        return run_id

    def abort(connection: Mock, run_id: UUID, *, error_code: str, error_detail: str) -> bool:
        aborted[runs[run_id]] = (error_code, error_detail)
        return True

    def failure(connection: Mock, source_id: str, *, retryable: bool, **kwargs: str) -> str:
        assert retryable
        failed.append(source_id)
        return "ACTIVE"

    monkeypatch.setattr(scheduler.psycopg, "connect", connect)
    monkeypatch.setattr(scheduler, "_claim_due_sources", lambda *args: sources)
    monkeypatch.setattr(scheduler, "start_crawl_run", start)
    monkeypatch.setattr(scheduler, "abort_crawl_run", abort)
    monkeypatch.setattr(scheduler, "record_source_failure", failure)
    monkeypatch.setattr(scheduler, "_failure_count", lambda connection, sid: int(sid in failed))
    monkeypatch.setattr(
        scheduler,
        "_reschedule",
        lambda connection, source, *, failures: rescheduled.append((source.id, failures)),
    )
    caplog.set_level("INFO", logger=scheduler.__name__)
    before = {p.pid for p in multiprocessing.active_children()}
    with SourceWorker(_replay_arxiv) as worker:
        result = await asyncio.wait_for(
            scheduler.run_tick(worker=worker, source_timeout=2.5), timeout=15
        )

    assert result == scheduler.TickResult(claimed=3, succeeded=1, failed=2, persisted=1)
    assert {p.pid for p in multiprocessing.active_children()} <= before
    assert set(aborted) == {"stall-download", "stall-parse"}
    assert aborted["stall-download"] == (
        "SOURCE_TIMEOUT",
        "Scheduled crawl exceeded 2.5s (stage=download)",
    )
    assert aborted["stall-parse"] == (
        "SOURCE_TIMEOUT",
        "Scheduled crawl exceeded 2.5s (stage=parse)",
    )
    assert rescheduled == [("stall-download", 1), ("stall-parse", 1), ("works-next", 0)]
    messages = [r.getMessage() for r in caplog.records if "source_crawl " in r.getMessage()]
    assert len(messages) == 3
    for message in messages:
        assert "https://" not in message
        assert any(f"trace_id={run_id.hex}" in message for run_id in runs)
    parsed = re.search(r"download_ms=(\d+) parse_ms=(\d+)", messages[1])
    assert parsed is not None
    assert int(parsed[1]) > 0 and int(parsed[2]) > 0


async def _exit_once(job: CrawlJob) -> CrawlResult:
    if job.source.id == "crashes":
        os._exit(7)  # simulate a native process exit without a Python exception
    return CrawlResult(persisted=os.getpid())


@pytest.mark.asyncio
async def test_worker_exit_is_reaped_and_replacement_is_reused() -> None:
    with SourceWorker(_exit_once) as worker:
        first = await worker.run(
            CrawlJob(_source("crashes"), uuid4(), 1), CrawlBudget(time.monotonic(), 5)
        )
        assert first.error_code == "SOURCE_WORKER_EXIT"
        second = await worker.run(
            CrawlJob(_source("ok"), uuid4(), 1), CrawlBudget(time.monotonic(), 5)
        )
        third = await worker.run(
            CrawlJob(_source("ok-again"), uuid4(), 1), CrawlBudget(time.monotonic(), 5)
        )
        assert second == third
        assert second.persisted > 0 and second.error_code is None


def test_stage_accounting_is_exclusive_and_capped_at_deadline() -> None:
    budget = CrawlBudget(100, 9)
    budget.change("parse", 101)
    budget.change("download", 103)
    budget.change("parse", 106)
    budget.change("other", 113)
    assert (budget.ms("other"), budget.ms("download"), budget.ms("parse")) == (1000, 3000, 5000)


def test_timeout_cleanup_cannot_overwrite_a_finished_crawl() -> None:
    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.rowcount = 0  # another transaction committed a result just before the deadline
    run_id = uuid4()
    assert not abort_crawl_run(
        connection, run_id, error_code="SOURCE_TIMEOUT", error_detail="safe detail"
    )
    sql, params = cursor.execute.call_args.args
    assert "status = 'FAILED'" in sql
    assert "AND status = 'RUNNING'" in sql
    assert params == ("SOURCE_TIMEOUT", "safe detail", run_id)
