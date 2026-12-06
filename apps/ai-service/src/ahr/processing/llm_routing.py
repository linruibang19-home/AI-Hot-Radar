"""Coordinate short-lived pause and recovery of the primary generator."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from functools import lru_cache
from uuid import uuid4

from redis.asyncio import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

logger = logging.getLogger(__name__)

# A probe runs a real request. The lease is longer than its bounded transport budget.
_PROBE_SECONDS = 90
_STATE_SECONDS = 8 * 24 * 60 * 60

_ADMIT = """
if redis.call('EXISTS', KEYS[1]) == 0 then return 1 end
if redis.call('PTTL', KEYS[2]) > 0 then return 0 end
if redis.call('SET', KEYS[3], ARGV[1], 'NX', 'EX', ARGV[2]) then return 2 end
return 0
"""

_FINISH = """
local owns = ARGV[1] ~= '' and redis.call('GET', KEYS[3]) == ARGV[1]
if ARGV[1] ~= '' and not owns then return 0 end
local delay = tonumber(ARGV[2])
if delay > 0 then
    if delay * 1000 > redis.call('PTTL', KEYS[2]) then
        redis.call('SET', KEYS[2], '1', 'EX', delay)
    end
    redis.call('SET', KEYS[1], '1', 'EX', ARGV[3])
elseif owns and ARGV[4] == '1' then
    redis.call('DEL', KEYS[1], KEYS[2])
end
if owns then redis.call('DEL', KEYS[3]) end
return 1
"""


@dataclass(frozen=True)
class RouteChoice:
    primary: bool
    probe: str = ""


@dataclass
class _LocalCooldown:
    until: float = 0
    probe: str = ""
    probe_until: float = 0

    def admit(self, token: str) -> RouteChoice:
        now = time.monotonic()
        if self.until > now or self.probe_until > now:
            return RouteChoice(False)
        if not self.until:
            return RouteChoice(True)
        self.probe, self.probe_until = token, now + _PROBE_SECONDS
        return RouteChoice(True, token)

    def finish(self, choice: RouteChoice, delay: int, recovered: bool) -> None:
        owns = bool(choice.probe) and choice.probe == self.probe
        if delay:
            self.until = max(self.until, time.monotonic() + delay)
        elif owns and recovered:
            self.until = 0
        if owns:
            self.probe, self.probe_until = "", 0


@lru_cache(maxsize=16)
def _local_state(namespace: str) -> _LocalCooldown:
    return _LocalCooldown()


class GenerationCooldown:
    """Share cooldown across workers, and fall back to memory if Redis is unavailable."""

    def __init__(self, redis_url: str | None, *, namespace: str) -> None:
        prefix = f"llm:generation:{{{namespace}}}"
        self._state = f"{prefix}:recovering"
        self._hold = f"{prefix}:cooldown"
        self._probe = f"{prefix}:probe"
        self._local = _local_state(namespace)
        self._redis = (
            Redis.from_url(
                redis_url,
                protocol=2,
                socket_connect_timeout=0.25,
                socket_timeout=0.25,
                retry=Retry(NoBackoff(), 0),
            )
            if redis_url
            else None
        )

    async def choose(self) -> RouteChoice:
        token = uuid4().hex
        if self._redis is not None:
            try:
                answer = await self._redis.eval(
                    _ADMIT, 3, self._state, self._hold, self._probe, token, _PROBE_SECONDS
                )
                if answer == 2:
                    self._local.probe = token
                    self._local.probe_until = time.monotonic() + _PROBE_SECONDS
                    return RouteChoice(True, token)
                return RouteChoice(answer == 1)
            except RedisError:
                logger.debug("generation cooldown Redis unavailable")
        return self._local.admit(token)

    async def finish(self, choice: RouteChoice, *, delay: int = 0, recovered: bool = False) -> None:
        if not delay and not choice.probe:
            return
        self._local.finish(choice, delay, recovered)
        if self._redis is not None:
            try:
                await self._redis.eval(
                    _FINISH,
                    3,
                    self._state,
                    self._hold,
                    self._probe,
                    choice.probe,
                    delay,
                    _STATE_SECONDS,
                    int(recovered),
                )
            except RedisError:
                logger.debug("generation cooldown Redis update unavailable")

    async def aclose(self) -> None:
        if self._redis is not None:
            await self._redis.aclose()
