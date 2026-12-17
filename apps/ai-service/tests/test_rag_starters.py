from datetime import UTC, date, datetime, timedelta
from unittest.mock import Mock

import psycopg
import pytest
from fastapi import HTTPException

from ahr.rag import api, starters
from ahr.rag.starters import Original, select_starters

WHEN = datetime(2026, 12, 16, 18, tzinfo=UTC)


def item(i: int, source: str = "A", kind: str = "research") -> Original:
    return Original(str(i), str(i), f"Research {i}", None, kind, source, WHEN)


def test_spreads_sources_and_deduplicates_before_capping() -> None:
    rows = [
        item(1),
        item(2),
        item(3, "B"),
        item(4, "C", "api_update"),
        item(5)._replace(story="1"),
        item(6)._replace(title="Research 2!"),
    ]
    picks = select_starters(rows)
    assert [p["source"] for p in picks] == ["A", "C", "B", "A"]
    assert picks[0]["publishedOn"] == "2026-12-17"
    assert picks[1]["category"] == "接口更新"
    assert len(select_starters([item(i) for i in range(200)])) == 12
    assert select_starters([item(1)._replace(title="  ")]) == []


def test_read_only_current_searchable_originals(monkeypatch: pytest.MonkeyPatch) -> None:
    db = Mock()
    db.execute.return_value.fetchall.return_value = [tuple(item(1))]
    connect = Mock()
    connect.return_value.__enter__ = Mock(return_value=db)
    connect.return_value.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setattr(starters, "get_settings", lambda: Mock(database_url="offline"))
    day = date(2023, 1, 2)
    assert api.starters(day, day)["starters"] == select_starters([item(1)])
    sql, (start, end) = db.execute.call_args.args
    assert start.date() == day and start.utcoffset() == timedelta(hours=8)
    assert end - start == timedelta(days=1)
    assert "default_transaction_read_only=on" in connect.call_args.kwargs["options"]
    for clause in (
        "ci.current_revision_id",
        "cr.quality_decision = 'ACCEPTED'",
        "cr.body_text",
        "ch.is_active",
        "ch.embedding IS NOT NULL",
        "ci.published_at <= now()",
        "ci.duplicate_of_id IS NULL",
        "LIMIT 100",
    ):
        assert clause in sql
    db.execute.return_value.fetchall.return_value = []
    assert api.starters() == {"starters": []}
    start, end = db.execute.call_args.args[1]
    assert end - start == timedelta(days=7)
    connect.side_effect = psycopg.OperationalError("private database details")
    with pytest.raises(HTTPException) as error:
        api.starters()
    assert error.value.status_code == 503 and "private" not in error.value.detail


def test_invalid_window_rejected() -> None:
    with pytest.raises(HTTPException) as error:
        api.starters(date(2023, 1, 2), date(2023, 1, 1))
    assert error.value.status_code == 422
