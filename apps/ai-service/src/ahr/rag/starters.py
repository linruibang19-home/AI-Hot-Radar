"""Read-only starter questions from recently published, searchable originals."""

import re
from datetime import UTC, date, datetime, time, timedelta, timezone
from typing import NamedTuple

import psycopg

from ahr.config import get_settings

_BEIJING = timezone(timedelta(hours=8))

# The existence check deliberately follows the *current* revision. A discovery
# summary, an old embedding or an unpublished item cannot seed a question.
_QUERY = """
    SELECT ci.id::text, ci.story_id::text, ci.title, ci.zh_title,
           ci.content_type, s.name, ci.published_at
      FROM content_item ci
      JOIN source s ON s.id = ci.source_id
      JOIN content_revision cr ON cr.id = ci.current_revision_id AND cr.content_item_id = ci.id
     WHERE ci.published_at >= %s AND ci.published_at < %s AND ci.published_at <= now()
       AND ci.duplicate_of_id IS NULL AND ci.enrichment_state = 'ENRICHED'
       AND s.configured_enabled AND s.public_render <> 'no_public_content'
       AND ci.public_render <> 'no_public_content'
       AND cr.quality_decision = 'ACCEPTED' AND btrim(cr.body_text) <> ''
       AND EXISTS (SELECT 1 FROM content_chunk ch
                    WHERE ch.content_revision_id = cr.id AND ch.is_active
                      AND ch.embedding IS NOT NULL)
     ORDER BY ci.published_at DESC, ci.id DESC
     LIMIT 100
"""

_TEMPLATES = {
    "model_release": ("模型发布", "有哪些能力和使用限制"),
    "product_release": ("产品动态", "有哪些值得关注的变化"),
    "api_update": ("接口更新", "对开发者有哪些影响"),
    "open_source": ("开源进展", "有哪些关键更新"),
    "research": ("研究前沿", "主要发现和局限是什么"),
    "security": ("安全观察", "影响范围和应对措施是什么"),
    "policy": ("政策观察", "有哪些具体要求"),
    "business": ("行业动态", "有哪些已披露的细节"),
}


class Original(NamedTuple):
    item: str
    story: str | None
    title: str
    translated: str | None
    kind: str | None
    source: str
    published: datetime


def select_starters(rows: list[Original]) -> list[dict[str, str]]:
    """Prefer fresh, distinct stories, then spread sources and topics within a batch."""
    stories: set[str] = set()
    titles: set[str] = set()
    candidates = []
    for row in rows:
        title = " ".join((row.translated or "").split()).strip("《》？?。")
        if not 3 <= len(title) <= 100:
            title = " ".join(row.title.split()).strip("《》？?。")
        key = re.sub(r"[\W_]+", "", title.casefold())
        story = row.story or row.item
        if story in stories or key in titles or not key or not 3 <= len(title) <= 100:
            continue
        stories.add(story)
        titles.add(key)
        category, topic = _TEMPLATES.get(row.kind or "", ("最新报道", "原文提到了哪些要点"))
        candidates.append(
            {
                "question": f"「{title}」{topic}？",
                "category": category,
                "source": row.source,
                "publishedOn": row.published.astimezone(_BEIJING).date().isoformat(),
            }
        )

    result: list[dict[str, str]] = []
    while candidates and len(result) < 12:
        batch = result[len(result) // 4 * 4 :]
        index = min(
            range(len(candidates)),
            key=lambda i: (
                any(x["source"] == candidates[i]["source"] for x in batch),
                any(x["category"] == candidates[i]["category"] for x in batch),
            ),
        )
        result.append(candidates.pop(index))
    return result


def recent_starters(start: date | None, end: date | None) -> list[dict[str, str]]:
    today = datetime.now(UTC).astimezone(_BEIJING).date()
    lower = datetime.combine(start or today - timedelta(days=6), time.min, _BEIJING)
    upper = datetime.combine(min(end or today, today) + timedelta(days=1), time.min, _BEIJING)
    if lower >= upper:
        return []
    with psycopg.connect(
        get_settings().database_url,
        connect_timeout=2,
        options="-c statement_timeout=2000 -c default_transaction_read_only=on",
    ) as connection:
        rows = connection.execute(_QUERY, (lower, upper)).fetchall()
    return select_starters([Original(*row) for row in rows])
