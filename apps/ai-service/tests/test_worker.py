"""Downstream pipeline worker.

The worker spends money (enrichment, reasons and reports are all LLM calls) and
writes to shared tables, so the parts worth testing offline are the guards: what
it refuses to redo, and what order it runs in.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest

from ahr.processing import worker
from ahr.processing.llm import StandbyDeferredError
from ahr.processing.llm_standby import StandbyPurpose, standby_purpose
from ahr.processing.worker import (
    ADVISORY_LOCK_KEY,
    DAILY_CUTOFF_HOUR,
    _period_keys,
    _report_is_stale,
    _try_lock,
)
from ahr.rag.planner import DISPLAY_TIMEZONE


class _Cursor:
    def __init__(self, answers: list[Any]) -> None:
        self.answers = answers
        self.queries: list[str] = []
        self.params: list[tuple[object, ...]] = []

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> None:
        self.queries.append(sql)
        self.params.append(params)

    def fetchone(self) -> Any:
        return self.answers.pop(0)


class _Connection:
    def __init__(self, answers: list[Any]) -> None:
        self.cursor_obj = _Cursor(answers)

    def cursor(self) -> _Cursor:
        return self.cursor_obj


# --- report freshness -----------------------------------------------------


def test_missing_report_is_stale() -> None:
    """Nothing generated yet, so there is something to do."""
    assert _report_is_stale(_Connection([None]), "daily", "2026-08-02") is True


def test_report_older_than_the_newest_selection_is_stale() -> None:
    generated = datetime(2026, 8, 2, 10, 0)
    newest_selection = datetime(2026, 8, 2, 18, 0)
    connection = _Connection([(generated,), (newest_selection,)])
    assert _report_is_stale(connection, "daily", "2026-08-02") is True


def test_report_newer_than_every_selection_is_left_alone() -> None:
    """A fixed interval would otherwise pay for an identical digest every tick."""
    generated = datetime(2026, 8, 2, 18, 0)
    newest_selection = datetime(2026, 8, 2, 10, 0)
    connection = _Connection([(generated,), (newest_selection,)])
    assert _report_is_stale(connection, "daily", "2026-08-02") is False


def test_no_selections_at_all_is_not_stale() -> None:
    """An empty shortlist must not trigger an endless regeneration loop."""
    generated = datetime(2026, 8, 2, 18, 0)
    connection = _Connection([(generated,), (None,)])
    assert _report_is_stale(connection, "daily", "2026-08-02") is False


def test_freshness_only_looks_at_the_edition_s_own_window() -> None:
    """The regression that cost 57% of generation spend.

    An unscoped `max(created_at)` made one selection landing today rewrite
    yesterday's daily as well, every pipeline pass, forever. The window has to
    reach the query or nothing stops that.
    """
    connection = _Connection([(datetime(2026, 8, 2, 18, 0),), (None,)])
    _report_is_stale(connection, "daily", "2026-08-02")

    freshness_sql, freshness_params = (
        connection.cursor_obj.queries[1],
        connection.cursor_obj.params[1],
    )
    assert "selected_for_date BETWEEN" in freshness_sql
    assert freshness_params == (date(2026, 8, 2), date(2026, 8, 2))


@pytest.mark.parametrize(
    ("period", "key", "start", "end"),
    [
        ("weekly", "2026-W31", date(2026, 7, 27), date(2026, 8, 2)),
        ("monthly", "2026-08", date(2026, 8, 1), date(2026, 8, 31)),
    ],
)
def test_freshness_window_matches_the_period(period: str, key: str, start: date, end: date) -> None:
    """The window must be the same one `build_report` selects items with."""
    connection = _Connection([(datetime(2026, 8, 2, 18, 0),), (None,)])
    _report_is_stale(connection, period, key)
    assert connection.cursor_obj.params[1] == (start, end)


def test_a_withdrawal_inside_the_window_makes_the_report_stale() -> None:
    """Withdrawing an item changes which items the digest covers.

    `created_at` alone cannot see this: the row was created before the report
    and only its `withdrawn_at` moved, so the query has to consider both.
    """
    connection = _Connection([(datetime(2026, 8, 2, 12, 0),), (datetime(2026, 8, 2, 17, 0),)])
    assert _report_is_stale(connection, "daily", "2026-08-02") is True
    assert "withdrawn_at" in connection.cursor_obj.queries[1]


# --- period selection -----------------------------------------------------


def _at(year: int, month: int, day: int, hour: int) -> datetime:
    """A wall-clock moment in the display timezone."""
    return datetime(year, month, day, hour, 0, tzinfo=DISPLAY_TIMEZONE)


def test_todays_daily_is_withheld_until_the_evening_cutoff() -> None:
    """A digest of a day still running is a digest of half a day.

    The pipeline passes every 15 minutes, so today's report was rewritten all
    day on whatever had arrived: at noon it summarised a morning and called it
    the day. Before the cutoff the site shows yesterday's, which is complete.
    """
    daily = [key for period, key in _period_keys(_at(2026, 8, 3, 12)) if period == "daily"]
    assert daily == ["2026-08-02"]


def test_todays_daily_appears_once_the_cutoff_passes() -> None:
    daily = [
        key for period, key in _period_keys(_at(2026, 8, 3, DAILY_CUTOFF_HOUR)) if period == "daily"
    ]
    assert daily == ["2026-08-03", "2026-08-02"]


def test_the_day_is_the_local_day_not_the_utc_day() -> None:
    """02:00 Beijing is 18:00 UTC the previous day.

    Deriving the date from `datetime.now(UTC)` refreshed the wrong day's digest
    for the whole Beijing morning.
    """
    keys = _period_keys(_at(2026, 8, 3, 2))
    daily = [key for period, key in keys if period == "daily"]
    assert daily == ["2026-08-02"]


def test_weekly_and_monthly_cover_the_period_in_progress() -> None:
    """These are explicitly running summaries; a reader looking at 本周 during
    the week expects the week so far, not an empty page."""
    keys = dict((p, k) for p, k in _period_keys(_at(2026, 8, 3, 22)))
    assert keys["monthly"] == "2026-08"
    assert keys["weekly"].startswith("2026-W")


def test_daily_key_rolls_across_a_month_boundary() -> None:
    daily = [key for period, key in _period_keys(_at(2026, 8, 1, 22)) if period == "daily"]
    assert daily == ["2026-08-01", "2026-07-31"]


def test_daily_key_rolls_across_a_year_boundary() -> None:
    daily = [key for period, key in _period_keys(_at(2026, 1, 1, 22)) if period == "daily"]
    assert daily == ["2026-01-01", "2025-12-31"]


def test_every_period_key_pair_is_distinct() -> None:
    """Duplicates would make the pass regenerate the same report twice."""
    keys = _period_keys(_at(2026, 8, 3, 22))
    assert len(keys) == len(set(keys))


def test_weekly_key_uses_iso_week_numbering() -> None:
    """ISO weeks so the boundary is unambiguous; 2026-01-01 falls in week 1."""
    keys = dict(_period_keys(_at(2026, 1, 5, 22)))
    year, week = keys["weekly"].split("-W")
    assert 1 <= int(week) <= 53
    assert len(week) == 2


def test_all_three_periods_are_covered() -> None:
    assert {p for p, _ in _period_keys(_at(2026, 8, 3, 22))} == {"daily", "weekly", "monthly"}


# --- concurrency ----------------------------------------------------------


def test_lock_is_taken_when_free() -> None:
    assert _try_lock(_Connection([(True,)])) is True


def test_lock_refused_when_a_pass_is_already_running() -> None:
    """A pass can outlast its interval — enriching a backlog takes minutes — and
    two overlapping passes would double-charge the model for the same items."""
    assert _try_lock(_Connection([(False,)])) is False


def test_lock_key_is_stable() -> None:
    """Changing this between deploys would let two versions run concurrently."""
    assert ADVISORY_LOCK_KEY == 0x41485231


# --- stage ordering -------------------------------------------------------


def test_clustering_runs_before_selection() -> None:
    """select-v2 reads story.independent_source_count, so selecting first would
    score every item as uncorroborated and silently undo the M3 fix."""
    import inspect

    from ahr.processing import worker

    source = inspect.getsource(worker.run_once)
    assert source.index("recluster(") < source.index("select_for_days(")


def test_reasons_run_after_selection() -> None:
    """Reasons are written per selection_record row, so there is nothing to
    write until selection has run."""
    import inspect

    from ahr.processing import worker

    source = inspect.getsource(worker.run_once)
    assert source.index("select_for_days(") < source.index("backfill_reasons(")


@pytest.mark.parametrize("delta_hours", [-1, 0, 1])
def test_staleness_boundary_is_strict(delta_hours: int) -> None:
    """Equal timestamps count as fresh: regenerating on a tie would loop."""
    generated = datetime(2026, 8, 2, 12, 0)
    newest = generated + timedelta(hours=delta_hours)
    expected = delta_hours > 0
    connection = _Connection([(generated,), (newest,)])
    assert _report_is_stale(connection, "daily", "2026-08-02") is expected


# --- a fallback digest must not become permanent -------------------------------


def test_a_fallback_digest_is_retried_when_a_model_is_available() -> None:
    """2026-09-12/13/20 kept the template sentence because nothing new arrived.

    The row is `(generated_at, model_name IS NULL)`; no newer selection exists,
    so freshness alone would leave the fallback in place for good.
    """
    connection = _Connection(
        [(datetime(2026, 9, 21, 12, 0), True), (datetime(2026, 9, 20, 18, 0),)]
    )
    assert _report_is_stale(connection, "daily", "2026-09-20", retry_fallback=True) is True


def test_a_fallback_digest_is_left_alone_without_a_model() -> None:
    """With the provider down a rebuild would produce the same digest every pass."""
    connection = _Connection(
        [(datetime(2026, 9, 21, 12, 0), True), (datetime(2026, 9, 20, 18, 0),)]
    )
    assert _report_is_stale(connection, "daily", "2026-09-20", retry_fallback=False) is False


def test_a_model_written_digest_is_not_retried() -> None:
    connection = _Connection(
        [(datetime(2026, 9, 21, 12, 0), False), (datetime(2026, 9, 20, 18, 0),)]
    )
    assert _report_is_stale(connection, "daily", "2026-09-20", retry_fallback=True) is False


@pytest.mark.asyncio
async def test_only_unpublished_due_daily_can_spend_standby(monkeypatch):
    periods = [
        ("daily", "2026-12-07"),
        ("daily", "2026-12-06"),
        ("weekly", "2026-W50"),
        ("monthly", "2026-12"),
    ]
    monkeypatch.setattr(worker, "_period_keys", lambda _now: periods)
    monkeypatch.setattr(worker, "_report_is_stale", lambda *args, **kwargs: True)
    monkeypatch.setattr(worker, "_has_settled_daily", lambda _conn, key: key == "2026-12-06")
    connection = MagicMock()
    monkeypatch.setattr(worker.psycopg, "connect", lambda _dsn: connection)
    client = object()
    calls = []
    saved = []

    async def build(_connection, period, key, *, client=None, defer_on_standby=False):
        calls.append((period, key, standby_purpose()))
        if client is not None:
            assert defer_on_standby
            raise StandbyDeferredError("test budget exhausted")
        return (period, key)

    result = await worker._refresh_reports(
        client,
        build,
        lambda _connection, report: saved.append(report),
        lambda _connection: {"published": 0, "review_required": 0},
    )
    assert calls == [
        ("daily", "2026-12-07", StandbyPurpose.DAILY_REPORT),
        ("daily", "2026-12-07", None),
        ("daily", "2026-12-06", None),
        ("weekly", "2026-W50", None),
        ("monthly", "2026-12", None),
    ]
    assert saved == [("daily", "2026-12-07")]
    assert result["daily:2026-12-07"] == "written"
    assert all(
        result[key] == "standby_deferred"
        for key in ("daily:2026-12-06", "weekly:2026-W50", "monthly:2026-12")
    )
