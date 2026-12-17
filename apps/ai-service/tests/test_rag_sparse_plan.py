"""The keyword channel takes the GIN index first and joins afterwards.

Production, 2026-09-24 (v0.1.30, 42k chunks): with the tsquery match inside the
join list, the planner estimated the item-revision join at 1 row where 7,521 came
back, and chose a nested loop that fetched every chunk of every revision to test
the match on it — 48,521 pages read, 13.4 s for 「MXFP4 量化是什么？」. Locally the
whole table is cached and the same query took 0.15 s, so no local run showed it.
"""

from __future__ import annotations

from typing import Any

from ahr.rag import retrieval


class _Cursor:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> None:
        self.log.append(sql)

    def fetchone(self) -> tuple[Any, ...]:
        return (1000,)

    def fetchall(self) -> list[tuple[Any, ...]]:
        if self.log[-1].lstrip().startswith("WITH terms AS"):
            return [("mxfp4", 105)]
        return []


class _Connection:
    def __init__(self) -> None:
        self.log: list[str] = []

    def cursor(self) -> _Cursor:
        return _Cursor(self.log)


def _sparse_queries() -> list[str]:
    connection = _Connection()
    retrieval.sparse_search(connection, "MXFP4 量化是什么？")
    return connection.log


def test_the_match_is_materialised_before_any_join() -> None:
    sql = _sparse_queries()[-1]
    assert "matched AS MATERIALIZED" in sql
    match_at = sql.index("search_vector @@ term.query")
    assert "WITH ORDINALITY" in sql
    assert "sum(term.idf ORDER BY term.ord)" in sql
    assert match_at < sql.index("eligible AS MATERIALIZED") < sql.index("JOIN content_revision")
    assert "ci.current_revision_id = ch.content_revision_id" in sql
    assert "cr.content_item_id = ch.item_id" in sql
    assert sql.index("cr.content_item_id = ch.item_id") < sql.index("LIMIT %s")
    assert "ORDER BY ch.rank DESC, ch.id" in sql


def test_the_joins_read_from_the_materialised_match() -> None:
    """Joining `content_chunk` again would hand the planner the old choice back."""
    sql = _sparse_queries()[-1]
    assert "FROM matched ch" in sql
    assert "JOIN content_chunk" not in sql.split("FROM matched ch", 1)[1]


def test_sparse_search_counts_active_chunks_once() -> None:
    queries = _sparse_queries()
    assert sum(sql.startswith("SELECT count(*) FROM content_chunk") for sql in queries) == 1
