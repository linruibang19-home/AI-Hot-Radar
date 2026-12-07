"""Authorize and count outbound requests to the paid generation standby."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from enum import StrEnum

import psycopg

logger = logging.getLogger(__name__)


class StandbyPurpose(StrEnum):
    ANSWER = "answer"
    DAILY_REPORT = "daily_report"


_purpose: ContextVar[StandbyPurpose | None] = ContextVar("standby_purpose", default=None)


@contextmanager
def standby_for(purpose: StandbyPurpose | None) -> Iterator[None]:
    token = _purpose.set(purpose)
    try:
        yield
    finally:
        _purpose.reset(token)


def standby_purpose() -> StandbyPurpose | None:
    return _purpose.get()


class StandbyBudget:
    """Apply the same daily ceiling in all processes, including after a restart."""

    def __init__(self, database_url: str, *, answer_limit: int, report_limit: int) -> None:
        self._database_url = database_url
        self._limits = {
            StandbyPurpose.ANSWER: answer_limit,
            StandbyPurpose.DAILY_REPORT: report_limit,
        }

    async def reserve(self, purpose: StandbyPurpose) -> bool:
        limit = self._limits[purpose]
        if not self._database_url or limit <= 0:
            return False
        try:
            async with (
                await psycopg.AsyncConnection.connect(
                    self._database_url,
                    autocommit=True,
                    connect_timeout=3,
                    options="-c statement_timeout=2500 -c lock_timeout=1500",
                ) as connection,
                connection.cursor() as cursor,
            ):
                await cursor.execute(
                    "SELECT try_reserve_llm_standby_request(%s, %s)", (purpose.value, limit)
                )
                row = await cursor.fetchone()
                return bool(row and row[0])
        except psycopg.Error as exc:
            logger.warning("standby budget unavailable: %s", type(exc).__name__)
            return False
