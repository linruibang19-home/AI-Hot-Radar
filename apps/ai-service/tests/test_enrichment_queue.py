"""Run the worker's scheduling SQL on fixtures, with no project or database server."""

from contextlib import closing
from sqlite3 import connect
from unittest.mock import MagicMock

import pytest

from ahr.processing.pipeline import _pending_items


@pytest.fixture
def pick():
    with closing(connect(":memory:")) as db:
        db.execute("PRAGMA temp_store=MEMORY")
        db.create_function("starts_with", 2, str.startswith)
        db.create_function("btrim", 1, str.strip)
        db.executescript("""
            CREATE TABLE content_item (
                id INTEGER PRIMARY KEY, title, source_id DEFAULT 1, source_tier,
                current_revision_id DEFAULT 1, enrichment_state DEFAULT 'PENDING',
                enrichment_error, duplicate_of_id, created_at, published_at, updated_at
            );
            CREATE TABLE content_revision (
                id INTEGER PRIMARY KEY, body_text, extraction_method, discovery_summary
            );
            INSERT INTO content_revision VALUES
                (1, 'body', 'html', NULL), (2, '', 'discovery_metadata', 'summary'),
                (3, '', 'discovery_metadata', '  ');
            CREATE TABLE source (id INTEGER PRIMARY KEY, name);
            INSERT INTO source VALUES (1, 'fixture');
        """)
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value

        def execute(sql, params):
            # Freeze the 24-hour cutoff. Preserve eligibility, ranking and LIMIT.
            sql = sql.replace("now() - interval '24 hours'", "100").replace("%s", "?")
            cursor.fetchall.return_value = db.execute(sql, params).fetchall()

        cursor.execute.side_effect = execute
        yield db, lambda n: [row[0] for row in _pending_items(connection, n)]


def test_oldest_first_and_then_three_recent_in_a_bounded_batch(pick):
    db, choose = pick
    db.executemany(
        "INSERT INTO content_item (id, created_at, published_at) VALUES (?, ?, ?)",
        [(1, 2, None), (2, 4, 21), (3, 6, None), *[(i, 101, i) for i in range(4, 12)]],
    )
    assert choose(0) == []
    assert choose(1) == [1]
    assert choose(8) == [1, 11, 10, 9, 2, 8, 7, 6]
    assert choose(60) == [1, 11, 10, 9, 2, 8, 7, 6, 3, 5, 4]
    db.execute("DELETE FROM content_item WHERE id > 3")
    assert choose(60) == [1, 2, 3]


def test_rejected_payload_waits_and_never_blocks_eligible_work(pick):
    db, choose = pick
    rejected = "provider rejected request: 400 (provider_rejected)"
    db.executemany(
        """INSERT INTO content_item
           (id, created_at, updated_at, enrichment_state, enrichment_error,
            current_revision_id, duplicate_of_id) VALUES (?, 1, ?, ?, ?, ?, ?)""",
        [
            (1, 110, "FAILED", rejected, 1, None),
            (2, 99, "FAILED", rejected, 1, None),
            (3, 108, "FAILED", "network", 1, None),
            (4, 100, "DEAD_LETTER", "schema", 1, None),
            (5, 100, "PENDING", None, 2, None),
            (6, 100, "PENDING", None, 3, None),
            (7, 100, "PENDING", None, 1, 5),
        ],
    )
    assert choose(60) == [3, 5, 2]
    db.execute("UPDATE content_item SET updated_at=100 WHERE id=1")
    assert choose(60) == [3, 5, 1, 2]
