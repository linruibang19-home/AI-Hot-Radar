"""Replay a same-URL tariff change through PostgreSQL and saved answers."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

import psycopg
import yaml
from replay_deepseek_tariff_ingestion import (
    FIXTURES,
    PAGES,
    QUESTION,
    FrozenFetch,
    ReplayProviders,
    passage_rates,
    verify_answer,
)
from run_frozen_rag import ROOT, disposable_postgres, migrations, seed

from ahr.config import get_settings  # noqa: E402
from ahr.ingestion.models import SourceConfig, SourceCursor  # noqa: E402
from ahr.ingestion.pipeline import ingest_source  # noqa: E402
from ahr.ingestion.registry import sync_sources  # noqa: E402
from ahr.ingestion.repository import save_cursor  # noqa: E402
from ahr.processing.pipeline import chunk_current_revisions  # noqa: E402
from ahr.rag import service  # noqa: E402
from ahr.rag.cache import corpus_fingerprint, deepseek_tariff_fingerprint  # noqa: E402
from ahr.rag.current_pricing import _quote  # noqa: E402
from ahr.rag.sentence_support import cited_sentences  # noqa: E402

ADJUSTMENTS = {"en": ("USD", "$0.006", "$0.007"), "zh-cn": ("CNY", "0.04元", "0.05元")}


class MemoryCache:
    """Only the wire I/O is faked. Use the actual cache keys and JSON encoding."""

    def __init__(self):
        self.entries = {}

    async def get(self, key):
        return self.entries.get(key)

    async def set(self, key, value, *, ex):
        self.entries[key] = value

    async def hincrby(self, *args):
        return 0


class RevisionProviders(ReplayProviders):
    stale_price: str | None = None

    async def summarize(self, *, user_prompt, **kwargs):
        raw, usage = await super().summarize(user_prompt=user_prompt, **kwargs)
        if not self.stale_price or "候选答案 JSON：" in user_prompt:
            return raw, usage
        draft = json.loads(raw)
        claim = next(
            row
            for row in draft["claims"]
            if (quote := _quote(row["text"]))
            and quote[0][:2] == ("deepseek-flash", "peak")
        )
        # Deliberately misstate the retired amount with the new official citation.
        wrong = f"deepseek-flash 高峰每百万 token 的缓存命中输入价为 {self.stale_price}"
        label = claim["evidence_ids"][0]
        draft["answer_markdown"] += f"\n{wrong} [{label}]。"
        draft["claims"].append({"text": wrong, "evidence_ids": [label]})
        return json.dumps(draft, ensure_ascii=False), usage


def revisions(connection, source_id):
    return connection.execute(
        """
        SELECT ci.id, ci.canonical_url, ci.current_revision_id, cr.id, cr.revision_no,
               rd.id, rd.body_sha256, encode(sha256(rd.body_bytes), 'hex'), rd.fetched_at
          FROM content_item ci
          JOIN content_revision cr ON cr.content_item_id=ci.id
          JOIN raw_document rd ON rd.id=cr.raw_document_id
         WHERE ci.source_id=%s
         ORDER BY cr.revision_no
        """,
        (source_id,),
    ).fetchall()


def verify_saved(connection, answer, revision):
    record = service.load_conversation(connection, answer.query_id)
    assert record is not None
    assert record["answerMarkdown"] == answer.answer_markdown
    assert [c["excerpt"] for c in record["citations"]] == [
        c.excerpt for c in answer.citations
    ]
    assert [c["url"] for c in record["citations"]] == [
        c.canonical_url for c in answer.citations
    ]
    lineage = connection.execute(
        """
        SELECT cr.id, cr.raw_document_id, rd.body_sha256
          FROM rag_citation c
          JOIN content_chunk ch ON ch.id=c.content_chunk_id
          JOIN content_revision cr ON cr.id=ch.content_revision_id
          JOIN raw_document rd ON rd.id=cr.raw_document_id
         WHERE c.rag_query_id=%s
         ORDER BY c.citation_no
        """,
        (answer.query_id,),
    ).fetchall()
    assert lineage == [(revision[3], revision[5], revision[6])] * len(answer.citations)
    return record


async def replay(connection, locale, directory):
    source = SourceConfig(
        id=f"deepseek-tariff-revision-{locale}",
        name=f"DeepSeek official tariff ({locale})",
        organization="DeepSeek",
        profile="docs_changelog",
        tier="primary",
        priority="P0",
        content_access="full_release_text",
        verification="page_confirmed",
        enabled=False,
        discovery_url=PAGES[locale],
    )
    sync_sources(connection, [source], config_version="isolated-tariff-revision-replay")
    connection.commit()
    fetcher = FrozenFetch(directory)
    fetcher.conditional = True
    providers = RevisionProviders()
    url = PAGES[locale]
    original_html = fetcher.pages[url]
    currency, old_price, new_price = ADJUSTMENTS[locale]
    old_cell = f"<td>{old_price}</td>".encode()
    assert original_html.count(old_cell) == 1, (locale, old_cell)
    current_html = original_html.replace(old_cell, f"<td>{new_price}</td>".encode(), 1)

    async def ingest():
        result = await ingest_source(source, fetcher, connection)
        assert not result.errors, result
        return result

    async def index(revision_id):
        rows = connection.execute(
            "SELECT id, body_text FROM content_chunk WHERE content_revision_id=%s ORDER BY ordinal",
            (revision_id,),
        ).fetchall()
        assert len(rows) == 2
        vectors = await providers.embed([text for _, text in rows])
        for (chunk_id, _), vector in zip(rows, vectors, strict=True):
            connection.execute(
                "UPDATE content_chunk SET embedding=%s::vector, embedding_model=%s WHERE id=%s",
                (str(vector), providers.model_name, chunk_id),
            )
        connection.commit()
        return {
            key: price for _, text in rows for key, price in passage_rates(text).items()
        }

    async def ask():
        return await service.answer_question(
            QUESTION,
            llm=providers,
            embedder=providers,
            reranker=providers,
            persist=True,
        )

    assert (await ingest()).fulltext == 1
    [old_revision] = revisions(connection, source.id)
    assert (
        old_revision[6] == old_revision[7] == hashlib.sha256(original_html).hexdigest()
    )
    assert chunk_current_revisions(connection, limit=10) == (1, 2)
    old_rates = await index(old_revision[3])

    historical = yaml.safe_load(
        (
            ROOT
            / "data/golden/frozen-citations/2026-12-09-deepseek-current-pricing.yaml"
        ).read_text(encoding="utf-8")
    )["passages"]["historical-price"]
    vectors = await providers.embed([historical["text"]])
    seed(
        connection,
        {"historical-price": historical},
        datetime.now(UTC),
        vectors,
        providers.model_name,
    )

    [old_fingerprint, old_corpus] = [
        deepseek_tariff_fingerprint(connection),
        corpus_fingerprint(connection, freshness_required=True),
    ]
    first = await ask()
    verify_answer(first, locale, old_rates)
    first_saved = verify_saved(connection, first, old_revision)
    assert (await ask()).metrics["cache"]["outcome"] == "exact"
    connection.commit()

    fetcher.pages[url] = current_html
    assert (await ingest()).fulltext == 1
    before_replays = revisions(connection, source.id)
    old_after, current = before_replays
    assert current[:2] == old_revision[:2] == old_after[:2]
    assert old_after[3:] == old_revision[3:]
    assert (old_after[4], current[4]) == (1, 2)
    assert current[2] == old_after[2] == current[3] != old_revision[3]
    assert current[5] != old_revision[5]
    assert current[6] == current[7] == hashlib.sha256(current_html).hexdigest()
    assert corpus_fingerprint(connection, freshness_required=True) == old_corpus
    revision_fingerprint = deepseek_tariff_fingerprint(connection)
    assert revision_fingerprint != old_fingerprint
    pending_cache, _ = await service._from_cache(
        connection,
        QUESTION,
        embedder=providers,
        asked_at=datetime.now(UTC),
        report=AsyncMock(),
    )
    assert (
        pending_cache is None
    )  # Old answer already cached, new embedding not created yet.

    assert (await ingest()).discovered == 0  # Current ETag matches, so HTTP 304.
    fetcher.conditional = False
    assert (await ingest()).discovered == 0  # Same HTML with HTTP 200.
    save_cursor(connection, source.id, SourceCursor())
    connection.commit()
    assert (await ingest()).discovered == 1  # Database uniqueness with an empty cursor.
    fetcher.pages[url] = original_html
    assert (await ingest()).discovered == 1  # Older frozen body delivered again.
    fetcher.pages[url] = current_html
    assert (await ingest()).discovered == 1
    assert revisions(connection, source.id) == before_replays
    [page_hash] = connection.execute(
        "SELECT attributes->>'page_hash' FROM content_item WHERE source_id=%s",
        (source.id,),
    ).fetchone()
    assert page_hash == current[6]
    assert (
        connection.execute(
            "SELECT count(*) FROM raw_document WHERE source_id=%s", (source.id,)
        ).fetchone()[0]
        == 2
    )
    assert chunk_current_revisions(connection, limit=10) == (1, 2)
    assert chunk_current_revisions(connection, limit=10) == (0, 0)
    chunk_fingerprint = deepseek_tariff_fingerprint(connection)
    assert chunk_fingerprint not in (old_fingerprint, revision_fingerprint)
    new_rates = await index(current[3])
    assert deepseek_tariff_fingerprint(connection) not in (
        chunk_fingerprint,
        old_fingerprint,
    )
    rate_key = ("deepseek-flash", "peak", currency, "cached_input")
    assert old_rates[rate_key] == Decimal(old_price.strip("$元"))
    assert new_rates == old_rates | {rate_key: Decimal(new_price.strip("$元"))}

    providers.stale_price = old_price
    latest = await ask()
    verify_answer(latest, locale, new_rates)
    assert latest.metrics["cache"]["outcome"] == "miss"
    assert latest.metrics["current_pricing"]["rejected_sentences"] == 2
    assert old_price not in latest.answer_markdown
    assert new_price.strip("$元") in latest.answer_markdown
    assert all(
        old_price not in sentence.text
        for sentence in cited_sentences(latest.answer_markdown)
    )
    verify_saved(connection, latest, current)
    assert verify_saved(connection, first, old_revision) == first_saved
    assert (await ask()).metrics["cache"]["outcome"] == "exact"
    print(
        f"{locale}: +1 revision, replay +0, 12 updated rates, original saved citations intact"
    )


def main(directory: Path) -> None:
    os.environ["APP_ENV"] = "local"
    for locale in PAGES:
        with disposable_postgres() as conninfo:
            os.environ["DATABASE_URL"] = conninfo
            get_settings.cache_clear()
            with psycopg.connect(conninfo) as connection:
                migrations(connection)
                cache = MemoryCache()
                with patch.object(service, "cache_client", return_value=cache):
                    asyncio.run(replay(connection, locale, directory))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--html-dir", type=Path, default=FIXTURES)
    main(parser.parse_args().html_dir)
