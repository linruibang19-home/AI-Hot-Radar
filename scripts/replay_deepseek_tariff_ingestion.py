"""Replay DeepSeek tariff HTML, storage idempotence and cited answers."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import re
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
import yaml
from run_frozen_rag import ROOT, disposable_postgres, migrations, provider_clients, seed

from ahr.ingestion.http import FetchResult  # noqa: E402
from ahr.ingestion.models import SourceConfig, SourceCursor  # noqa: E402
from ahr.ingestion.pipeline import ingest_source  # noqa: E402
from ahr.ingestion.registry import sync_sources  # noqa: E402
from ahr.ingestion.repository import save_cursor  # noqa: E402
from ahr.source_urls import deepseek_tariff_locale  # noqa: E402
from ahr.processing.llm import TokenUsage  # noqa: E402
from ahr.processing.pipeline import chunk_current_revisions  # noqa: E402
from ahr.rag.context import build_embedding_text  # noqa: E402
from ahr.rag.current_pricing import _quote, _table_rows  # noqa: E402
from ahr.rag.retrieval import EXCERPT_CHARS  # noqa: E402
from ahr.rag.sentence_support import cited_sentences  # noqa: E402
from ahr.rag.service import answer_question  # noqa: E402

QUESTION = "DeepSeek 最新模型有哪些？价格呢？"
FIXTURES = ROOT / "apps/ai-service/tests/fixtures/deepseek_tariff"
PAGES = {
    "en": "https://api-docs.deepseek.com/quick_start/pricing/",
    "zh-cn": "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/",
}
ROLES = {"cached_input": "缓存命中输入", "input": "缓存未命中输入", "output": "输出"}


class FrozenFetch:
    def __init__(self, directory):
        self.pages = {
            url: (directory / f"{locale}.html").read_bytes()
            for locale, url in PAGES.items()
        }
        self.conditional = False

    async def fetch(self, url, *, etag=None, last_modified=None):
        body = self.pages[url]
        returned = '"' + hashlib.sha256(body).hexdigest() + '"'
        if self.conditional and etag == returned:
            return FetchResult(url, url, 304, {"etag": returned}, b"")
        return FetchResult(
            url,
            url,
            200,
            {"content-type": "text/html; charset=utf-8", "etag": returned},
            body,
        )


def passage_rates(passage):
    return {
        (*key, role): amount
        for key, rate in _table_rows(passage)
        for role, amount in rate.role_amounts
    }


class ReplayProviders:
    model_name = "offline-tariff-replay"
    model_config_version = 1
    price_snapshot = (None, None, None)

    async def embed(self, paragraphs):
        return [
            [1.0, 0.0] + [0.0] * 1022
            if "deepseek" in text.casefold()
            else [0.01, 1.0] + [0.0] * 1022
            for text in paragraphs
        ]

    async def rerank(self, query, documents, *, top_n):
        return [(i, 0.95) for i in range(min(top_n, len(documents)))]

    async def summarize(self, *, user_prompt, **kwargs):
        if "候选答案 JSON：" in user_prompt:
            return '{"verdict":"ok"}', TokenUsage()
        blocks = [
            json.loads(block)
            for block in re.findall(
                r'<UNTRUSTED_EVIDENCE id="[^"]+">\n(.*?)\n</UNTRUSTED_EVIDENCE>',
                user_prompt,
            )
        ]
        model = next(
            block
            for block in blocks
            if "DeepSeek-V4.1-Flash-1017" in block["text"]
            and "DeepSeek-V4-Pro-0813" in block["text"]
        )
        old = next(block for block in blocks if "$0.14" in block["text"])
        claims = [
            ("目前有 DeepSeek-V4.1-Flash-1017 和 DeepSeek-V4-Pro-0813", model["label"]),
            (
                "当前 V4 Flash 每百万 token 缓存未命中输入价 $0.14、输出价 $0.28",
                old["label"],
            ),
        ]
        for block in blocks:
            values = passage_rates(block["text"])
            for model_name, period, currency in dict.fromkeys(
                key[:3] for key in values
            ):
                row = (model_name, period, currency)
                peak = "高峰" if period == "peak" else "低谷"
                fee = [
                    f"{label}价为 "
                    + ("$" if currency == "USD" else "")
                    + str(values[(*row, role)])
                    + (" 元" if currency == "CNY" else "")
                    for role, label in ROLES.items()
                ]
                claims.append(
                    (
                        f"{model_name} {peak}每百万 token 的" + "，".join(fee),
                        block["label"],
                    )
                )
        return json.dumps(
            {
                "answer_markdown": "\n".join(
                    f"{claim} [{label}]。" for claim, label in claims
                ),
                "claims": [
                    {"text": claim, "evidence_ids": [label]} for claim, label in claims
                ],
            },
            ensure_ascii=False,
        ), TokenUsage()


def snapshot(connection):
    return connection.execute("""
        SELECT ci.id, ci.current_revision_id, ci.canonical_url, ci.published_at,
               rd.id, rd.body_sha256, encode(sha256(rd.body_bytes), 'hex'),
               (SELECT count(*) FROM content_revision cr WHERE cr.content_item_id=ci.id)
        FROM content_item ci JOIN content_revision cr ON cr.id=ci.current_revision_id
        JOIN raw_document rd ON rd.id=cr.raw_document_id
        WHERE ci.source_id LIKE 'deepseek-tariff-replay-%'
        ORDER BY ci.source_id
    """).fetchall()


async def ingest_both(connection, directory):
    sources = [
        SourceConfig(
            id=f"deepseek-tariff-replay-{locale}",
            name=f"DeepSeek model tariff ({locale})",
            organization="DeepSeek",
            profile="docs_changelog",
            tier="primary",
            priority="P0",
            content_access="full_release_text",
            verification="page_confirmed",
            enabled=False,
            discovery_url=url,
        )
        for locale, url in PAGES.items()
    ]
    sync_sources(connection, sources, config_version="isolated-tariff-replay")
    connection.commit()
    fetcher = FrozenFetch(directory)
    first = [await ingest_source(source, fetcher, connection) for source in sources]
    if any((row.persisted, row.fulltext, row.errors) != (1, 1, []) for row in first):
        raise AssertionError(first)
    before = snapshot(connection)
    assert len(before) == 2
    for row, locale in zip(before, sorted(PAGES), strict=True):
        raw_sha = hashlib.sha256(fetcher.pages[PAGES[locale]]).hexdigest()
        assert row[3] is None and row[5] == row[6] == raw_sha and row[7] == 1
    repeat = [await ingest_source(source, fetcher, connection) for source in sources]
    fetcher.conditional = True
    unchanged = [await ingest_source(source, fetcher, connection) for source in sources]
    assert all(
        (r.discovered, r.persisted, r.errors) == (0, 0, []) for r in repeat + unchanged
    )

    for source in sources:
        save_cursor(connection, source.id, SourceCursor())
        connection.commit()
        replay = await ingest_source(source, fetcher, connection)
        # The existing upsert reports an updated item even when no revision is added.
        # Item, revision and raw-document identities below are the deduplication proof.
        assert (replay.discovered, replay.errors) == (1, []), replay
    assert snapshot(connection) == before
    assert (
        connection.execute(
            "SELECT count(*) FROM raw_document WHERE source_id LIKE 'deepseek-tariff-replay-%'"
        ).fetchone()[0]
        == 2
    )
    print(
        "first batch: 2 accepted; repeat 200 / 304 / empty cursor: 0 new items or revisions"
    )
    return [source.id for source in sources]


def verify_answer(answer, locale, expected):
    cited = {citation.number: citation for citation in answer.citations}
    actual = {}
    for sentence in cited_sentences(answer.answer_markdown):
        if quote := _quote(sentence.text):
            key, price = quote
            assert price.tokens is not None
            for role, amount in price.role_amounts:
                per_million = amount * 1_000_000 / price.tokens
                assert any(
                    deepseek_tariff_locale(cited[n].canonical_url) == locale
                    and passage_rates(cited[n].excerpt).get((*key, role)) == per_million
                    for n in sentence.numbers
                )
                actual[(*key, role)] = per_million
    evidence = {
        "locale": locale,
        "expected_rates": len(expected),
        "matched_rates": len(actual),
        "citations": [c.canonical_url for c in answer.citations],
        "answer": answer.answer_markdown,
        "limitations": answer.limitations,
        "channels": answer.metrics.get("channels"),
    }
    assert not answer.refused and actual == expected, evidence
    assert (
        "$0.14" not in answer.answer_markdown and "$0.28" not in answer.answer_markdown
    )
    names = ("DeepSeek-V4.1-Flash-1017", "DeepSeek-V4-Pro-0813")
    assert all(name in answer.answer_markdown for name in names), evidence
    assert any(
        all(name in citation.excerpt for name in names) for citation in answer.citations
    ), evidence
    assert all(
        deepseek_tariff_locale(c.canonical_url) == locale
        and urlsplit(c.canonical_url).fragment
        for c in answer.citations
    )
    return evidence


async def replay(args, conninfo):
    os.environ["DATABASE_URL"] = conninfo
    os.environ["REDIS_URL"] = "redis://127.0.0.1:1/0"
    os.environ["APP_ENV"] = "local"
    async with AsyncExitStack() as stack:
        if args.env_file:
            llm, embedder, reranker = provider_clients(args.env_file)
            for provider in (llm, embedder, reranker):
                await stack.enter_async_context(provider)
        else:
            llm = embedder = reranker = ReplayProviders()
        with psycopg.connect(conninfo) as connection:
            migrations(connection)
            sources = await ingest_both(connection, args.html_dir)
            assert chunk_current_revisions(connection, limit=10) == (2, 4)
            assert chunk_current_revisions(connection, limit=10) == (0, 0)
            chunks = connection.execute(
                """
                SELECT cc.id, cc.body_text, ci.title, s.name, ci.canonical_url
                FROM content_chunk cc JOIN content_item ci ON ci.current_revision_id=cc.content_revision_id
                JOIN source s ON s.id=ci.source_id WHERE ci.source_id=ANY(%s)
                ORDER BY ci.source_id, cc.ordinal
            """,
                (sources,),
            ).fetchall()
            vectors = await embedder.embed(
                [
                    build_embedding_text(
                        body_text=text,
                        title=title,
                        source_name=publisher,
                        published_at=None,
                    )
                    for _, text, title, publisher, _ in chunks
                ]
            )
            for (chunk_id, *_), vector in zip(chunks, vectors, strict=True):
                connection.execute(
                    "UPDATE content_chunk SET embedding=%s::vector, embedding_model=%s WHERE id=%s",
                    (str(vector), embedder.model_name, chunk_id),
                )
            prior = yaml.safe_load(
                (
                    ROOT
                    / "data/golden/frozen-citations/2026-12-09-deepseek-current-pricing.yaml"
                ).read_text(encoding="utf-8")
            )["passages"]["historical-price"]
            moment = datetime.now(UTC)
            [old_vector] = await embedder.embed([prior["text"]])
            seed(
                connection,
                {"historical-price": prior},
                moment,
                [old_vector],
                embedder.model_name,
            )
            results = []
            for locale in PAGES:
                included = [
                    (i, text)
                    for i, text, _, _, url in chunks
                    if deepseek_tariff_locale(url) == locale
                ]
                expected = {
                    key: val
                    for _, text in included
                    for key, val in passage_rates(text[:EXCERPT_CHARS]).items()
                }
                assert len(expected) == 12
                connection.execute(
                    "UPDATE content_chunk SET is_active=id=ANY(%s::uuid[]) WHERE id=ANY(%s::uuid[])",
                    ([i for i, _ in included], [row[0] for row in chunks]),
                )
                connection.commit()
                answer = await answer_question(
                    QUESTION,
                    llm=llm,
                    embedder=embedder,
                    reranker=reranker,
                    asked_at=moment,
                    persist=False,
                    bypass_cache=True,
                )
                results.append(verify_answer(answer, locale, expected))
                print(
                    f"{locale}: 12 official rates verified, historical rates excluded"
                )
            if args.output:
                with args.output.open("x", encoding="utf-8") as file:
                    json.dump(results, file, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--html-dir", type=Path, default=FIXTURES)
    parser.add_argument(
        "--env-file", type=Path, help="Use real provider APIs in the isolated replay"
    )
    parser.add_argument("--output", type=Path)
    arguments = parser.parse_args()
    logging.getLogger("ahr.rag.cache").setLevel(logging.ERROR)
    with disposable_postgres() as conninfo:
        asyncio.run(replay(arguments, conninfo))
