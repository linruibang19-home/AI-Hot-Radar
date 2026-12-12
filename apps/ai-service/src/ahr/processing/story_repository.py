"""Loading candidates and persisting Stories.

Kept apart from `story.py` so the scoring rules stay unit-testable without a
database, which is what AHR-QSO-700 §1 needs for the offline suite.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from ahr.processing.story import (
    CLUSTER_ALGORITHM_VERSION,
    Candidate,
    Cluster,
    PairScore,
    cluster,
    extract_versions,
    independent_sources,
    slugify,
    story_heat,
    tokenize,
)
from ahr.processing.story_identity import PreviousStory, match_stories

CANDIDATE_SQL = """
    SELECT ci.id,
           COALESCE(ci.zh_title, ci.title) AS title,
           ci.source_id,
           s.organization,
           s.source_tier,
           ci.content_type,
           COALESCE(ci.published_at, ci.observed_at) AS published_at,
           ci.quality_score,
           COALESCE(
               (SELECT array_agg(DISTINCT ie.entity_id::text)
                  FROM item_entity ie WHERE ie.content_item_id = ci.id),
               ARRAY[]::text[]
           ) AS entity_ids,
           COALESCE(
               (SELECT array_agg(DISTINCT it.topic_id::text)
                  FROM item_topic it WHERE it.content_item_id = ci.id),
               ARRAY[]::text[]
           ) AS topic_ids
      FROM content_item ci
      JOIN source s ON s.id = ci.source_id
     WHERE ci.duplicate_of_id IS NULL
       AND COALESCE(ci.published_at, ci.observed_at) > now() - (%s || ' days')::interval
     ORDER BY published_at DESC, ci.id
"""


def load_candidates(connection: Any, *, days: int) -> list[Candidate]:
    with connection.cursor() as cursor:
        cursor.execute(CANDIDATE_SQL, (days,))
        rows = cursor.fetchall()

    candidates: list[Candidate] = []
    for row in rows:
        title = row[1] or ""
        candidates.append(
            Candidate(
                item_id=uuid.UUID(str(row[0])),
                title=title,
                source_id=row[2],
                organization=row[3],
                source_tier=row[4] or "",
                content_type=row[5],
                published_at=row[6],
                quality_score=float(row[7]) if row[7] is not None else None,
                entity_ids=frozenset(row[8] or ()),
                topic_ids=frozenset(row[9] or ()),
                tokens=tokenize(title),
                versions=extract_versions(title),
            )
        )
    return candidates


def _active_stories(connection: Any, days: int) -> tuple[list[PreviousStory], set[uuid.UUID], int]:
    """Freeze a whole event when any member has aged out (ADR-0060)."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            WITH recent AS (
                SELECT id FROM content_item
                 WHERE COALESCE(published_at, observed_at) > now() - (%s || ' days')::interval
            ), membership AS (
                SELECT si.story_id, array_agg(si.content_item_id) AS members,
                       bool_and(r.id IS NOT NULL) AS complete
                  FROM story_item si LEFT JOIN recent r ON r.id = si.content_item_id
                 GROUP BY si.story_id HAVING bool_or(r.id IS NOT NULL)
            )
            SELECT s.id, COALESCE((s.attributes->>'identity_anchor_id')::uuid, s.primary_item_id),
                   s.first_seen_at, m.members,
                   s.locked_by_editor, s.status, m.complete
              FROM story s JOIN membership m ON m.story_id = s.id
             FOR UPDATE OF s
            """,
            (days,),
        )
        active = []
        protected: set[uuid.UUID] = set()
        locked = 0
        for sid, anchor, seen, members, is_locked, status, complete in cursor.fetchall():
            if is_locked:
                locked += len(members)
            if is_locked or status != "PUBLISHED" or not complete:
                protected.update(members)
            else:
                active.append(PreviousStory(sid, anchor, seen, frozenset(members)))
        return active, protected, locked


def _write_cluster(
    connection: Any, group: Cluster, now: datetime, previous: PreviousStory | None
) -> uuid.UUID:
    primary = group.primary()
    occurred = group.occurred_at()
    members = group.members
    sources = independent_sources(members)
    heat = story_heat(members, occurred, now)

    story_id = previous.id if previous else uuid.uuid4()
    ids = [m.item_id for m in members]
    with connection.cursor() as cursor:
        values = (
            primary.title,
            occurred,
            primary.item_id,
            heat,
            sources,
            len(members),
            CLUSTER_ALGORITHM_VERSION,
        )
        if previous:
            # Keep the original anchor even when a higher-ranked source joins.
            anchor = previous.anchor if previous.anchor in ids else primary.item_id
            cursor.execute(
                """
                UPDATE story SET title = %s, occurred_at = %s, primary_item_id = %s,
                       heat_score = %s, independent_source_count = %s, item_count = %s,
                       algorithm_version = %s, clustered_at = now(),
                       attributes = jsonb_set(attributes, '{identity_anchor_id}',
                                              to_jsonb(%s::uuid)),
                       last_updated_at = CASE WHEN %s OR title IS DISTINCT FROM %s
                            OR primary_item_id IS DISTINCT FROM %s THEN now()
                            ELSE last_updated_at END
                 WHERE id = %s
                """,
                (
                    *values,
                    anchor,
                    previous.members != set(ids),
                    primary.title,
                    primary.item_id,
                    story_id,
                ),
            )
        else:
            cursor.execute(
                """
                INSERT INTO story (
                    id, slug, title, occurred_at, primary_item_id, heat_score,
                    independent_source_count, item_count, algorithm_version,
                    first_seen_at, last_updated_at, status, clustered_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now(), now(), 'PUBLISHED', now())
                """,
                (story_id, slugify(primary.title, occurred), *values),
            )

        for member in members:
            score: PairScore | None = group.scores.get(member.item_id)
            cursor.execute(
                """
                INSERT INTO story_item (
                    story_id, content_item_id, relation_type, independent_source,
                    similarity_score, score_breakdown
                ) VALUES (%s, %s, %s, TRUE, %s, %s::jsonb)
                ON CONFLICT (story_id, content_item_id) DO UPDATE SET
                    relation_type = excluded.relation_type,
                    similarity_score = excluded.similarity_score,
                    score_breakdown = excluded.score_breakdown
                WHERE (story_item.relation_type, story_item.similarity_score,
                       story_item.score_breakdown) IS DISTINCT FROM
                      (excluded.relation_type, excluded.similarity_score, excluded.score_breakdown)
                """,
                (
                    story_id,
                    member.item_id,
                    "PRIMARY" if member.item_id == primary.item_id else "SUPPORTS",
                    score.total if score else None,
                    json.dumps(score.as_dict() if score else {}),
                ),
            )

        if not previous or previous.members != set(ids):
            cursor.execute(
                "UPDATE content_item SET story_id = %s WHERE id = ANY(%s) "
                "AND story_id IS DISTINCT FROM %s",
                (story_id, ids, story_id),
            )
    return story_id


def recluster(connection: Any, *, days: int = 14) -> dict[str, Any]:
    """Reconcile only active groups, in one transaction shared by CLI and worker."""
    with connection.transaction():
        return _reconcile(connection, days)


def _reconcile(connection: Any, days: int) -> dict[str, Any]:
    now = datetime.now(UTC)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(hashtext('ahr.story.recluster'))")
        if not cursor.fetchone()[0]:
            raise RuntimeError("Story reconciliation already running")
    previous, protected, locked = _active_stories(connection, days)
    candidates = [c for c in load_candidates(connection, days=days) if c.item_id not in protected]
    groups, suggestions = cluster(candidates)
    memberships = [frozenset(m.item_id for m in group.members) for group in groups]
    winners, retired = match_stories(previous, memberships)
    kept = {old.id: memberships[i] for i, old in winners.items()}

    with connection.cursor() as cursor:
        for old in previous:
            moved = list(old.members - kept.get(old.id, frozenset()))
            if moved:
                cursor.execute(
                    "DELETE FROM story_item WHERE story_id = %s AND content_item_id = ANY(%s)",
                    (old.id, moved),
                )
                cursor.execute(
                    "UPDATE content_item SET story_id = NULL WHERE story_id = %s AND id = ANY(%s)",
                    (old.id, moved),
                )
        for sid, anchor in retired.items():
            cursor.execute(
                """
                UPDATE story SET status = %s, primary_item_id = %s, item_count = 0,
                       independent_source_count = 0, heat_score = 0, last_updated_at = now()
                 WHERE id = %s
                """,
                ("MERGED" if anchor else "RETIRED", anchor, sid),
            )

    multi = 0
    for i, group in enumerate(groups):
        _write_cluster(connection, group, now, winners.get(i))
        if len(group.members) > 1:
            multi += 1

    recorded = _record_suggestions(connection, suggestions)
    return {
        "candidates": len(candidates),
        "locked_items": locked,
        "reused": len(winners),
        "retired": len(retired),
        "stories": len(groups),
        "multi_source_stories": multi,
        "suggestions": recorded,
        "algorithm": CLUSTER_ALGORITHM_VERSION,
    }


def _record_suggestions(
    connection: Any, suggestions: list[tuple[Candidate, Candidate, PairScore]]
) -> int:
    written = 0
    with connection.cursor() as cursor:
        for left, right, score in suggestions:
            # Normalise the pair order so the unique constraint actually
            # deduplicates; without this A/B and B/A are two rows.
            first, second = sorted([left.item_id, right.item_id], key=str)
            cursor.execute(
                """
                INSERT INTO cluster_suggestion (
                    id, left_item_id, right_item_id, score, score_breakdown,
                    reason, algorithm_version
                ) VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s)
                ON CONFLICT (left_item_id, right_item_id) DO NOTHING
                """,
                (
                    uuid.uuid4(),
                    first,
                    second,
                    round(score.total, 5),
                    json.dumps(score.as_dict()),
                    "score in review band",
                    CLUSTER_ALGORITHM_VERSION,
                ),
            )
            written += cursor.rowcount
    return written


def sync_item_heat(connection: Any) -> int:
    """Push story heat and source counts down onto their items.

    The feed and hot list read content_item, so without this the site would keep
    showing the pre-M3 approximation while the stories held the real numbers.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            """
            UPDATE content_item ci
               SET independent_source_count = s.independent_source_count,
                   hot_score = s.heat_score,
                   hot_scored_at = now()
              FROM story s
             WHERE ci.story_id = s.id
               AND (ci.independent_source_count, ci.hot_score)
                   IS DISTINCT FROM (s.independent_source_count, s.heat_score)
            """
        )
        updated = int(cursor.rowcount)
    connection.commit()
    return updated
