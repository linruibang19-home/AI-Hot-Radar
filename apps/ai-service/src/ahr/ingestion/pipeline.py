"""Ingestion pipeline.

Runs the loop from AHR-INGEST-1000 §1 for one source:

    discover -> (fetch article when needed) -> extract -> gate -> persist

and advances the cursor only after everything commits.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, dataclass, field, replace
from typing import Any
from uuid import UUID

import psycopg

from ahr.config import get_settings
from ahr.ingestion.adapters.arxiv import ArxivPaperAdapter
from ahr.ingestion.adapters.changelog import DocsChangelogAdapter
from ahr.ingestion.adapters.github_releases import GitHubReleasesAdapter
from ahr.ingestion.adapters.github_repo import GitHubRepoActivityAdapter
from ahr.ingestion.adapters.listing import HtmlListingAdapter
from ahr.ingestion.adapters.public_api import PublicJsonApiAdapter
from ahr.ingestion.adapters.rss import RssAtomAdapter
from ahr.ingestion.article import ArticleExtraction, extract_article
from ahr.ingestion.errors import AccessRestrictedError, IngestionError
from ahr.ingestion.fulltext_gate import (
    DISCOVERY_METADATA,
    Decision,
    ExtractedDocument,
    GateResult,
    evaluate,
)
from ahr.ingestion.http import FetchResult, HttpConfig, HttpFetcher
from ahr.ingestion.models import DiscoveredDocument, SourceConfig
from ahr.ingestion.repository import (
    PersistStats,
    finish_crawl_run,
    load_cursor,
    persist_document,
    record_source_failure,
    save_cursor,
    start_crawl_run,
    update_source_state,
)
from ahr.ingestion.timing import crawl_stage

# How many documents to pull per source per run. Keeps a first sweep bounded
# while still satisfying the "latest 3" activation gate many times over.
DEFAULT_MAX_DOCUMENTS = 10


@dataclass
class SourceResult:
    source_id: str
    profile: str
    state: str
    discovered: int = 0
    persisted: int = 0
    fulltext: int = 0
    metadata_only: int = 0
    rejected: int = 0
    errors: list[str] = field(default_factory=list)
    error_code: str | None = None


def build_adapter(
    source: SourceConfig,
    fetcher: HttpFetcher,
    token: str | None,
    *,
    max_documents: int = DEFAULT_MAX_DOCUMENTS,
) -> Any:
    """Map a profile to its adapter. Returns None when unsupported."""
    match source.profile:
        case "github_release_api":
            return GitHubReleasesAdapter(fetcher, token=token, page_limit=1)
        case "github_repo_activity":
            return GitHubRepoActivityAdapter(fetcher, token=token)
        case "arxiv_feed_paper":
            return ArxivPaperAdapter(fetcher)
        case "rss_to_article" | "author_feed_to_article":
            return RssAtomAdapter(fetcher)
        case "docs_changelog":
            return DocsChangelogAdapter(fetcher)
        case "static_listing_to_article" | "dynamic_listing_to_article":
            return HtmlListingAdapter(fetcher, max_items=max_documents)
        case "public_json_api":
            return PublicJsonApiAdapter(fetcher)
        case _:
            return None


async def _acquire_fulltext(
    adapter: Any, source: SourceConfig, item: DiscoveredDocument, fetcher: HttpFetcher
) -> tuple[FetchResult, ArticleExtraction, str]:
    """Return response, extraction and the URL actually requested."""

    if isinstance(adapter, ArxivPaperAdapter):
        acquired = await adapter.acquire(item, source_id=source.id)
        return acquired.response, acquired.extraction, acquired.requested_url

    response = await fetcher.fetch(item.candidate_url)
    with crawl_stage("parse"):
        extraction = extract_article(
            response,
            source_id=source.id,
            title_hint=item.title_hint,
            published_hint=item.published_at_hint,
        )
    return response, extraction, item.candidate_url


def _keep_discovery_metadata(
    connection: Any,
    *,
    source: SourceConfig,
    item: DiscoveredDocument,
    refused: AccessRestrictedError,
    run_id: Any,
    stats: PersistStats,
) -> None:
    """Store what discovery proved when the article itself was refused (ADR-0013).

    `openai-news` discovered every OpenAI post from its feed and fetched none:
    each article answered 403, each item was rolled back, and the source held
    zero items for eight weeks while every run reported SUCCESS. The ADR had
    already decided to keep the metadata; nothing implemented it.

    The body stays empty. The feed's summary is kept only as
    `discovery_summary`, so the item can be listed and linked but is never
    chunked and never cited.
    """
    gate = GateResult(
        Decision.METADATA_ONLY,
        "ARTICLE_ACCESS_RESTRICTED",
        body_chars=0,
        paragraph_count=0,
        link_density=0.0,
    )
    persist_document(
        connection,
        source=source,
        item=item,
        body_text="",
        body_markdown=None,
        gate=gate,
        run_id=run_id,
        requested_url=item.candidate_url,
        http_status=refused.status_code,
        extractor=DISCOVERY_METADATA,
        stats=stats,
    )


def _state_from_evidence(connection: Any, source_id: str) -> str | None:
    """Re-derive a source's verdict from stored fulltext attempts.

    Reading `runtime_state` back would let one bad run pin a healthy source in a
    wrong state forever. The activation gate (AHR-SOURCE-900 §5) is about
    observed documents, so ask the evidence table instead.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT count(*) FILTER (WHERE decision = 'ACCEPTED'),
                   count(*) FILTER (WHERE decision = 'METADATA_ONLY')
              FROM fulltext_attempt
             WHERE source_id = %s
            """,
            (source_id,),
        )
        row = cursor.fetchone()

    if not row:
        return None
    accepted, metadata_only = int(row[0] or 0), int(row[1] or 0)
    if accepted >= 2:
        return "ACTIVE"
    if metadata_only:
        return "METADATA_ONLY"
    return None


async def ingest_source(
    source: SourceConfig,
    fetcher: HttpFetcher,
    connection: Any,
    *,
    token: str | None = None,
    max_documents: int = DEFAULT_MAX_DOCUMENTS,
    run_id: UUID | None = None,
) -> SourceResult:
    result = SourceResult(source_id=source.id, profile=source.profile, state="PROBING")

    adapter = build_adapter(source, fetcher, token, max_documents=max_documents)
    if adapter is None:
        result.state = "UNSUPPORTED_PROFILE"
        if run_id is not None:
            result.error_code = result.state
            finish_crawl_run(
                connection,
                run_id,
                status="FAILED",
                stats=PersistStats(),
                discovered=0,
                error_code=result.error_code,
            )
            connection.commit()
        return result

    cursor_state = load_cursor(connection, source.id)
    if run_id is None:
        run_id = start_crawl_run(connection, source.id)
        connection.commit()

    stats = PersistStats()
    try:
        # The nested HTTP spans are charged to download, not to discovery parsing.
        with crawl_stage("parse"):
            batch = await adapter.discover(source, cursor_state)
    except IngestionError as exc:
        result.error_code = exc.code
        result.errors.append(str(exc)[:160])
        finish_crawl_run(
            connection,
            run_id,
            status="FAILED",
            stats=stats,
            discovered=0,
            error_code=exc.code,
            error_detail=str(exc),
        )
        # The ladder in AHR-SOURCE-900 §5 decides the verdict. Quarantining here
        # on the first error — which is what this used to do — meant a single
        # DNS blip sidelined eighteen working first-party sources at once.
        result.state = record_source_failure(
            connection,
            source.id,
            error_code=exc.code,
            error_detail=str(exc),
            retryable=exc.retryable,
        )
        connection.commit()
        return result

    result.discovered = len(batch.items)

    committed_external_ids: list[str] = []
    for item in batch.items[:max_documents]:
        try:
            if item.requires_fetch:
                try:
                    response, extraction, requested_url = await _acquire_fulltext(
                        adapter, source, item, fetcher
                    )
                except AccessRestrictedError as refused:
                    if not source.keeps_metadata_when_refused:
                        raise
                    _keep_discovery_metadata(
                        connection,
                        source=source,
                        item=item,
                        refused=refused,
                        run_id=run_id,
                        stats=stats,
                    )
                    connection.commit()
                    committed_external_ids.append(item.external_id)
                    continue
                document = extraction.document
                if document.title and document.title != item.title_hint:
                    # Sitemap/listing discovery often has no anchor title. The
                    # article page does, and persistence resolves titles from
                    # the discovery object so carry that evidence forward.
                    item = replace(item, title_hint=document.title)
                gate = evaluate(document, is_release=source.is_release_like)
                persist_document(
                    connection,
                    source=source,
                    item=item,
                    body_text=document.body_text,
                    body_markdown=extraction.body_markdown,
                    gate=gate,
                    run_id=run_id,
                    raw_body=response.body,
                    requested_url=requested_url,
                    raw_content_type=response.headers.get("content-type"),
                    http_status=response.status_code,
                    response_headers=response.headers,
                    final_url=response.final_url,
                    extractor=document.extractor,
                    stats=stats,
                )
            else:
                body = item.body_markdown or ""
                page = batch.fetched_page
                extractor = "html_table" if page is not None else "api_body"
                document = ExtractedDocument(
                    body_text=body,
                    title=item.title_hint,
                    canonical_url=item.candidate_url,
                    published_at=item.published_at_hint,
                    source_id=source.id,
                    extractor=extractor,
                )
                gate = evaluate(document, is_release=True)
                persist_document(
                    connection,
                    source=source,
                    item=item,
                    body_text=body,
                    body_markdown=body,
                    gate=gate,
                    run_id=run_id,
                    raw_body=page.body if page is not None else None,
                    preserve_raw_snapshot=page is not None,
                    requested_url=page.url if page is not None else None,
                    final_url=page.final_url if page is not None else None,
                    response_headers=page.headers if page is not None else None,
                    raw_content_type=page.headers.get("content-type") if page is not None else None,
                    http_status=batch.http_status,
                    extractor=extractor,
                    stats=stats,
                )
            # Commit per document so one bad page cannot roll back a whole run.
            connection.commit()
            committed_external_ids.append(item.external_id)
        except IngestionError as exc:
            connection.rollback()
            result.errors.append(f"{exc.code}: {str(exc)[:80]}")
        except Exception as exc:  # noqa: BLE001 - one document must not kill the sweep
            connection.rollback()
            result.errors.append(f"{type(exc).__name__}: {str(exc)[:80]}")

    result.persisted = stats.inserted + stats.updated
    result.fulltext = stats.fulltext_accepted
    result.metadata_only = stats.metadata_only
    result.rejected = stats.rejected

    # "Nothing new since last run" is the steady state of a healthy source, not
    # a reason to demote it. Only an unexplained empty response is suspicious.
    healthy_empty = {
        "PUBLISHER_SKIP_DAY",
        "NO_NEW_RELEASES",
        "NO_NEW_ENTRIES",
        "NO_NEW_MODELS",
        "NO_CHANGED_SECTIONS",
        "NO_DOC_CHANGES",
        "NO_NEW_ARTICLES",
    }

    # The verdict is about the *source*, not about this one poll. The scheduler
    # runs every two minutes, so a healthy low-volume feed routinely returns one
    # new article or none — and judging it on that alone marked five working
    # sources DEGRADED and thirteen PROBING while every one of them had
    # `consecutive_failures = 0`, no error code, and a success minutes earlier.
    # `_state_from_evidence` already asks the right question; it was simply only
    # consulted in one branch.
    if stats.fulltext_accepted >= 2:
        result.state = "ACTIVE"
    elif stats.fulltext_accepted == 1:
        # One accepted document is a small poll, not a degradation. A source
        # that has cleared the gate before keeps the verdict it earned.
        result.state = _state_from_evidence(connection, source.id) or "PROBING"
    elif stats.metadata_only:
        result.state = "METADATA_ONLY"
    elif not batch.items:
        if batch.not_modified or batch.empty_reason in healthy_empty:
            # Preserve the verdict the source already earned.
            result.state = _state_from_evidence(connection, source.id) or "PROBING"
        else:
            result.state = "PROBING"
    elif stats.rejected:
        # Documents were fetched and the gate turned them down. That is a real
        # signal about the source — it has started serving pages the extractor
        # cannot read — and it stands on its own.
        result.state = "DEGRADED"
    else:
        # Items appeared in the feed but none reached the gate: every one was
        # already stored. That is what a healthy feed looks like when polled
        # more often than it publishes, and four sources with 11-16 accepted
        # documents each sat in DEGRADED because of it.
        result.state = _state_from_evidence(connection, source.id) or "PROBING"

    finish_crawl_run(
        connection,
        run_id,
        status="SUCCESS",
        stats=stats,
        discovered=result.discovered,
        http_status=batch.http_status,
    )
    # Cursor last: only content that actually committed is treated as seen.
    #
    # The rule is asked of the adapter rather than switched on its class here.
    # As an `isinstance(adapter, HtmlListingAdapter)` branch it held for exactly
    # one of the seven adapters, and `docs_changelog` — which also carries a
    # seen-set — quietly failed it: `discover` returns every section it parsed,
    # the loop above ingests `batch.items[:max_documents]`, and the cursor was
    # then saved with *all* of the hashes. DeepSeek's changelog parsed 21
    # sections, one was stored, and the other twenty went behind the cursor
    # permanently. Every poll since reported SUCCESS with 0 discovered.
    if batch.next_cursor and not batch.not_modified:
        next_cursor = batch.next_cursor
        narrow = getattr(adapter, "cursor_for_committed", None)
        if narrow is not None:
            next_cursor = narrow(
                next_cursor,
                batch=batch,
                committed=committed_external_ids,
                previous=cursor_state,
            )
        save_cursor(connection, source.id, next_cursor)
    update_source_state(connection, source.id, state=result.state)
    connection.commit()

    return result


def _load_sources(limit: int, profile: str | None, source_id: str | None) -> list[SourceConfig]:
    query = """
        SELECT id, name, organization, profile, source_tier, priority, content_access,
               verification, configured_enabled, discovery_url, repository, subject,
               homepage_url, region, source_group
          FROM source
         WHERE effective_enabled
    """
    params: list[Any] = []
    if profile:
        query += " AND profile = %s"
        params.append(profile)
    if source_id:
        query += " AND id = %s"
        params.append(source_id)
    query += " ORDER BY priority, id LIMIT %s"
    params.append(limit)

    with (
        psycopg.connect(get_settings().database_url) as connection,
        connection.cursor() as cursor,
    ):
        cursor.execute(query, params)
        rows = cursor.fetchall()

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


async def run_ingest(
    *,
    limit: int,
    profile: str | None,
    source_id: str | None,
    max_documents: int,
    output: str | None,
) -> int:
    import os
    from pathlib import Path

    sources = _load_sources(limit, profile, source_id)
    token = os.environ.get("GITHUB_TOKEN") or None

    results: list[SourceResult] = []
    with psycopg.connect(get_settings().database_url) as connection:
        async with HttpFetcher(HttpConfig()) as fetcher:
            for source in sources:
                results.append(
                    await ingest_source(
                        source, fetcher, connection, token=token, max_documents=max_documents
                    )
                )
                await asyncio.sleep(0.3)

    states: dict[str, int] = {}
    for item in results:
        states[item.state] = states.get(item.state, 0) + 1

    report = {
        "sources": len(results),
        "states": dict(sorted(states.items())),
        "persisted": sum(r.persisted for r in results),
        "fulltext": sum(r.fulltext for r in results),
        "metadata_only": sum(r.metadata_only for r in results),
        "rejected": sum(r.rejected for r in results),
        "detail": [asdict(r) for r in results],
    }

    if output:
        Path(output).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print(
        json.dumps({k: v for k, v in report.items() if k != "detail"}, indent=2, ensure_ascii=False)
    )
    return 0
