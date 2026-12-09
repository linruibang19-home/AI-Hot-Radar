"""Replay the two official price tables before and after passage splitting."""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from test_rag_current_pricing import CNY_RATES, USD_RATES

from ahr.ingestion.adapters.changelog import DocsChangelogAdapter
from ahr.ingestion.adapters.deepseek_tariff import extract_tariff
from ahr.ingestion.errors import ParseFailedError
from ahr.ingestion.fulltext_gate import Decision, ExtractedDocument, evaluate
from ahr.ingestion.http import FetchResult
from ahr.ingestion.models import SourceConfig
from ahr.processing.chunking import chunk_document
from ahr.rag.current_pricing import _table_rows
from ahr.rag.retrieval import EXCERPT_CHARS

FIXTURES = Path(__file__).parent / "fixtures/deepseek_tariff"
PAGES = {
    "en": "https://api-docs.deepseek.com/quick_start/pricing/",
    "zh-cn": "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/",
}


@pytest.mark.parametrize(
    ("locale", "anchor", "currency", "rates", "peak_starts"),
    [
        ("en", "model-details", "USD", USD_RATES, ("01:00", "06:00")),
        ("zh-cn", "模型细节", "CNY", CNY_RATES, ("9:00", "14:00")),
    ],
)
async def test_tariff_capture_survives_fulltext_and_excerpt(
    locale: str,
    anchor: str,
    currency: str,
    rates: list[tuple[str, str, tuple[str, str, str]]],
    peak_starts: tuple[str, str],
) -> None:
    url = PAGES[locale]
    body = (FIXTURES / f"{locale}.html").read_bytes()
    response = FetchResult(url, url, 200, {"content-type": "text/html", "etag": '"frozen"'}, body)
    fetcher = Mock(fetch=AsyncMock(return_value=response))
    adapter = DocsChangelogAdapter(fetcher)
    source = SourceConfig(
        f"replay-{locale}",
        "DeepSeek",
        "DeepSeek",
        "docs_changelog",
        "primary",
        "P0",
        "full_release_text",
        "page_confirmed",
        False,
        discovery_url=url,
    )
    batch = await adapter.discover(source)
    assert batch.fetched_page is response
    [item] = batch.items
    assert item.published_at_hint is None
    assert item.candidate_url == f"{url.rstrip('/')}#{anchor}"
    markdown = item.body_markdown or ""
    gate = evaluate(
        ExtractedDocument(markdown, item.title_hint, item.candidate_url, None, source.id),
        is_release=True,
    )
    assert gate.decision is Decision.ACCEPTED
    assert all(start in markdown for start in peak_starts)
    chunks = chunk_document(markdown)
    assert any(
        "DeepSeek-V4.1-Flash-1017" in chunk.text and "DeepSeek-V4-Pro-0813" in chunk.text
        for chunk in chunks
    )
    actual = {
        (model, period, rate_currency, role): amount
        for chunk in chunks
        for (model, period, rate_currency), rate in _table_rows(chunk.text[:EXCERPT_CHARS])
        for role, amount in rate.role_amounts
    }
    expected = {
        (model, "peak" if period == "高峰" else "off_peak", currency, role): Decimal(
            re.sub(r"[^0-9.]", "", value)
        )
        for model, period, values in rates
        for role, value in zip(("cached_input", "input", "output"), values, strict=True)
    }
    assert actual == expected
    assert batch.next_cursor is not None
    committed = adapter.cursor_for_committed(
        batch.next_cursor, batch=batch, committed=[item.external_id], previous=None
    )
    replay = await adapter.discover(source, committed)
    assert replay.items == []
    assert replay.empty_reason == "NO_CHANGED_SECTIONS"
    assert fetcher.fetch.await_args.kwargs["etag"] == '"frozen"'


@pytest.mark.parametrize("locale", PAGES)
def test_incomplete_tariff_fails_closed(locale: str) -> None:
    html = (FIXTURES / f"{locale}.html").read_bytes()
    with pytest.raises(ParseFailedError, match="incomplete DeepSeek model price group"):
        extract_tariff(html.replace(b'rowspan="6"', b'rowspan="5"'), locale)
