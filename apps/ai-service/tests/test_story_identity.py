"""TASK-OPS-004A. Pure identity tests and an opt-in PostgreSQL transaction replay."""

import os
from datetime import UTC, datetime, timedelta
from uuid import UUID

import psycopg
import pytest

from ahr.processing import story_repository as repo
from ahr.processing.story_identity import PreviousStory, match_stories

NOW = datetime(2026, 12, 12, tzinfo=UTC)
A, B, C, D, E, F = (UUID(int=i) for i in range(1, 7))


def test_split_follows_anchor_even_if_it_is_the_smaller_group():
    old = PreviousStory(E, A, NOW, frozenset([A, B, C]))
    assert match_stories([old], [frozenset([B, C]), frozenset([A])]) == ({1: old}, {})


def test_removed_anchor_uses_most_members_then_a_stable_tie_break():
    old = PreviousStory(E, A, NOW, frozenset([A, B, C, D]))
    assert match_stories([old], [frozenset([B]), frozenset([C, D])]) == ({1: old}, {})
    assert match_stories([old], [frozenset([D]), frozenset([C])]) == ({1: old}, {})
    assert match_stories([old], []) == ({}, {E: None})
    assert match_stories([], []) == ({}, {})


def test_merge_prefers_overlap_then_age_then_id_independent_of_iteration_order():
    first = PreviousStory(E, A, NOW, frozenset([A, B]))
    merged = [frozenset([A, B, C, D])]
    for second in (
        PreviousStory(F, C, NOW - timedelta(days=1), frozenset([C])),
        PreviousStory(F, C, NOW + timedelta(days=1), frozenset([C, D])),
        PreviousStory(F, C, NOW, frozenset([C, D])),
    ):
        for pair in ([first, second], [second, first]):
            assert match_stories(pair, merged) == ({0: first}, {F: C})


@pytest.fixture
def db():
    """Use only session-local copies of the migrated tables on a disposable host."""
    port = os.environ.get("AHR_STORY_TEST_PORT")
    if not port:
        pytest.skip("set AHR_STORY_TEST_PORT on a migrated loopback PostgreSQL test database")
    with (
        psycopg.connect(host="127.0.0.1", port=int(port), connect_timeout=4) as conn,
        conn.transaction(force_rollback=True),
    ):
        for table in (
            "source",
            "content_item",
            "story",
            "story_item",
            "item_entity",
            "item_topic",
            "cluster_suggestion",
        ):
            conn.execute(f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL)")
        conn.execute("SET LOCAL search_path = pg_temp, pg_catalog")
        yield conn


def test_concurrent_writer_fails_before_mutating_any_members(db):
    with (
        psycopg.connect(host="127.0.0.1", port=db.info.port, connect_timeout=4) as other,
        other.transaction(force_rollback=True),
    ):
        other.execute("SELECT pg_advisory_xact_lock(hashtext('ahr.story.recluster'))")
        with pytest.raises(RuntimeError, match="already running"):
            repo.recluster(db)
    assert repo.recluster(db)["stories"] == 0


def seed(db):
    for i, item in enumerate((A, B, C, D)):
        source = f"source-{i}"
        db.execute(
            """INSERT INTO source (id, name, organization, source_group, region, source_tier,
                   priority, profile, content_access, verification, config_version, discovery_url)
               VALUES (%s,%s,%s,'news','global','secondary','P1','rss','public','ok','1',%s)""",
            (source, source, source, f"https://example.org/{i}"),
        )
        db.execute(
            """INSERT INTO content_item (id, source_id, title, canonical_url, canonical_url_hash,
                   item_type, observed_at, source_tier)
               VALUES (%s,%s,%s,%s,%s,'news',now(),'secondary')""",
            (item, source, f"Radar SDK v{1 + i // 2}.0", f"https://example.org/{i}", item.hex),
        )
        db.execute("INSERT INTO item_entity (content_item_id,entity_id) VALUES (%s,%s)", (item, E))


def snapshot(db):
    return db.execute(
        """SELECT ci.id, s.id, s.slug, s.first_seen_at, si.added_at
             FROM content_item ci JOIN story s ON s.id = ci.story_id
             JOIN story_item si ON si.story_id=s.id AND si.content_item_id=ci.id
            ORDER BY ci.id"""
    ).fetchall()


def test_merge_and_resplit_keep_distinct_anchors_when_primary_changes(db):
    seed(db)
    assert repo.recluster(db)["stories"] == 2
    before = snapshot(db)
    assert len(before) == 4
    assert repo.recluster(db)["reused"] == 2
    assert snapshot(db) == before
    # First group wins by age. A new official source takes over as primary.
    db.execute("UPDATE story SET first_seen_at=now()-interval '1 day' WHERE id=%s", (before[0][1],))
    db.execute("UPDATE source SET source_tier='primary' WHERE id='source-2'")
    db.execute("UPDATE content_item SET title='Radar SDK v1.0'")
    assert repo.recluster(db)["retired"] == 1
    merged = snapshot(db)
    assert len(merged) == 4 and {r[2] for r in merged} == {before[0][2]}
    assert db.execute("SELECT primary_item_id FROM story WHERE status='PUBLISHED'").fetchone() == (
        C,
    )
    assert repo.recluster(db)["retired"] == 0
    db.execute("UPDATE content_item SET title='Radar SDK v2.0' WHERE id IN (%s,%s)", (C, D))
    assert repo.recluster(db)["stories"] == 2
    after = snapshot(db)
    assert after[0][1:3] == before[0][1:3] and after[2][1] != after[0][1]
    assert db.execute(
        """SELECT s.slug, ci.story_id FROM story s JOIN content_item ci ON ci.id=s.primary_item_id
            WHERE s.status='MERGED'"""
    ).fetchall() == [(before[2][2], after[2][1])]
    assert db.execute("SELECT count(*) FROM story_item").fetchone() == (4,)


def test_window_boundary_locked_and_expired_stories_are_preserved(db):
    seed(db)
    repo.recluster(db)
    before = snapshot(db)
    db.execute("UPDATE story SET locked_by_editor=true WHERE id=%s", (before[0][1],))
    db.execute("UPDATE content_item SET published_at=now()-interval '14 days' WHERE id=%s", (C,))
    db.execute("UPDATE content_item SET title='Another event' WHERE id IN (%s,%s)", (A, D))
    result = repo.recluster(db, days=14)
    assert result["locked_items"] == 2 and result["candidates"] == 0
    assert snapshot(db) == before
    db.execute("UPDATE content_item SET observed_at=now()-interval '31 days' WHERE id=%s", (D,))
    assert repo.recluster(db, days=14)["candidates"] == 0
    assert snapshot(db) == before


def test_failed_pass_rolls_back_and_duplicate_only_group_retires(db, monkeypatch):
    seed(db)
    repo.recluster(db)
    before = snapshot(db)
    db.execute("UPDATE content_item SET duplicate_of_id=%s WHERE id IN (%s,%s)", (A, C, D))

    def fail(*args):
        raise RuntimeError("interrupted")

    with monkeypatch.context() as local:
        local.setattr(repo, "_record_suggestions", fail)
        with pytest.raises(RuntimeError, match="interrupted"):
            repo.recluster(db)
    assert snapshot(db) == before
    assert repo.recluster(db)["retired"] == 1
    assert snapshot(db) == before[:2]
    assert db.execute("SELECT primary_item_id FROM story WHERE status='RETIRED'").fetchone() == (
        None,
    )
