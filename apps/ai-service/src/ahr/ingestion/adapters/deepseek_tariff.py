"""Keep DeepSeek's merged model-tariff table as citable Markdown."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any

from trafilatura.utils import load_html

from ahr.ingestion.errors import ParseFailedError
from ahr.ingestion.http import FetchResult
from ahr.ingestion.models import DiscoveredDocument, DiscoveryBatch, SourceConfig, SourceCursor
from ahr.ingestion.urls import canonicalize_url
from ahr.source_urls import deepseek_tariff_locale


@dataclass(frozen=True)
class TableLabels:
    anchor: str
    models: str
    versions: str
    pricing: str
    roles: tuple[str, ...]
    periods: tuple[str, str]
    amount: re.Pattern[str]


_LABELS = {
    "en": TableLabels(
        "model-details",
        "MODEL",
        "MODEL VERSION",
        "PRICING",
        ("1M INPUT TOKENS (CACHE HIT)", "1M INPUT TOKENS (CACHE MISS)", "1M OUTPUT TOKENS"),
        ("OFF-PEAK", "PEAK"),
        re.compile(r"\$\d+(?:\.\d+)?"),
    ),
    "zh-cn": TableLabels(
        "模型细节",
        "模型",
        "模型版本",
        "价格",
        ("百万tokens输入（缓存命中）", "百万tokens输入（缓存未命中）", "百万tokens输出"),
        ("空闲时段", "高峰时段"),
        re.compile(r"\d+(?:\.\d+)?元"),
    ),
}
_MODEL = re.compile(r"deepseek-[a-z0-9][a-z0-9.-]*", re.IGNORECASE)


def _text(element: Any) -> str:
    # Superscript footnote links annotate the label, not the model or amount.
    parts = element.xpath(".//text()[not(ancestor::sup)]")
    return " ".join("".join(parts).replace("\u200b", "").split())


def _cells(row: Any) -> list[Any]:
    return list(row.xpath("./th|./td"))


def extract_tariff(html: bytes, locale: str) -> tuple[str, str, str]:
    """Return the real heading anchor and both exact table sections.

    The first table uses three leading columns, with a six-row price group
    and two-row billing categories. Reject an incomplete or changed layout;
    a partially read grid must never masquerade as a current tariff.
    """
    labels = _LABELS[locale]
    root = load_html(html)
    if root is None:
        raise ParseFailedError("invalid DeepSeek tariff HTML")
    heads = root.xpath("//main//h2[@id=$anchor]", anchor=labels.anchor)
    if len(heads) != 1 or not (tables := heads[0].xpath("following::table[1]")):
        raise ParseFailedError("DeepSeek model tariff table missing")

    rows = [_cells(row) for row in tables[0].xpath("./tr|./thead/tr|./tbody/tr")]
    named_rows = {_text(cells[0]): cells for cells in rows if cells}
    model_cells = named_rows.get(labels.models, [])
    version_cells = named_rows.get(labels.versions, [])
    if len(model_cells) != 3 or len(version_cells) != 3:
        raise ParseFailedError("DeepSeek model or version columns missing")
    models, versions = [
        [_text(cell) for cell in cells[1:]] for cells in (model_cells, version_cells)
    ]
    if len(set(models)) != 2 or any(not _MODEL.fullmatch(s) for s in [*models, *versions]):
        raise ParseFailedError("invalid DeepSeek model or version labels")

    groups = [i for i, cells in enumerate(rows) if cells and _text(cells[0]) == labels.pricing]
    if len(groups) != 1:
        raise ParseFailedError("DeepSeek model price group missing or duplicated")
    start = groups[0]
    if rows[start][0].get("rowspan") != "6" or len(rows[start : start + 6]) != 6:
        raise ParseFailedError("incomplete DeepSeek model price group")
    tariff = ["|".join([labels.models, *models])]
    for group, role in enumerate(labels.roles):
        first, second = rows[start + 2 * group : start + 2 * group + 2]
        leading = first[1:] if group == 0 else first
        if len(leading) != 4 or len(second) != 3 or leading[0].get("rowspan") != "2":
            raise ParseFailedError("invalid DeepSeek billing row span")
        first_values = [_text(cell) for cell in leading]
        second_values = [_text(cell) for cell in second]
        if (
            first_values[0].replace(" ", "") != role.replace(" ", "")
            or (first_values[1], second_values[0]) != labels.periods
            or any(
                not labels.amount.fullmatch(value)
                for value in first_values[-2:] + second_values[-2:]
            )
        ):
            raise ParseFailedError("invalid DeepSeek role, peak period or currency")
        # An empty label on the second row represents the original rowspan.
        tariff.extend(["|".join(first_values), "|".join(second_values)])

    model_rows = "\n".join(
        [
            f"{labels.models}|{labels.versions}",
            *("|".join(pair) for pair in zip(models, versions, strict=True)),
        ]
    )
    title = _text(heads[0])
    notes = tables[0].xpath("following::p[starts-with(normalize-space(.), '(2)')][1]")
    if not notes or not re.search(r"\b\d{1,2}:\d{2}\b", _text(notes[0])):
        raise ParseFailedError("DeepSeek peak schedule missing")
    body = (
        f"## {labels.versions}\n\n{model_rows}\n\n{_text(notes[0])}\n\n"
        f"## {labels.pricing}\n\n" + "\n".join(tariff)
    )
    return labels.anchor, title, body


def discover_tariff(
    source: SourceConfig, response: FetchResult, cursor: SourceCursor, locale: str
) -> DiscoveryBatch:
    if deepseek_tariff_locale(response.final_url) != locale:
        raise ParseFailedError("DeepSeek tariff redirected outside the requested locale")
    anchor, title, body = extract_tariff(response.body, locale)
    digest = hashlib.sha256(body.encode()).hexdigest()
    page_hash = hashlib.sha256(response.body).hexdigest()
    previous = (cursor.extra or {}).get("section_hashes", [])
    items = []
    if digest not in previous:
        items.append(
            DiscoveredDocument(
                external_id=f"{source.id}#{anchor}",
                candidate_url=f"{canonicalize_url(response.final_url)}#{anchor}",
                title_hint=title,
                body_markdown=body,
                requires_fetch=False,
                attributes={"section_hash": digest, "page_hash": page_hash},
            )
        )
    return DiscoveryBatch(
        items=items,
        next_cursor=SourceCursor(
            etag=response.etag,
            last_modified=response.last_modified,
            newest_entry_time=cursor.newest_entry_time,
            extra={"page_hash": page_hash, "section_hashes": [digest]},
        ),
        http_status=response.status_code,
        empty_reason="NO_CHANGED_SECTIONS" if not items else None,
        fetched_page=response,
    )
