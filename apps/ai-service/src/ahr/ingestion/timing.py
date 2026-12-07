"""Exclusive crawl stage markers, enabled only in the scheduler's worker."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic
from typing import Literal

type Stage = Literal["other", "download", "parse"]
type StageObserver = Callable[[Stage, float], None]

_observer: ContextVar[StageObserver | None] = ContextVar("crawl_stage_observer", default=None)
_stage: ContextVar[Stage] = ContextVar("crawl_stage", default="other")


@contextmanager
def observe_stages(observer: StageObserver) -> Iterator[None]:
    token = _observer.set(observer)
    try:
        yield
    finally:
        _observer.reset(token)


@contextmanager
def crawl_stage(stage: Stage) -> Iterator[None]:
    observer = _observer.get()
    previous = _stage.get()
    if observer is None or stage == previous:
        yield
        return
    token = _stage.set(stage)
    try:
        observer(stage, monotonic())
        yield
    finally:
        _stage.reset(token)
        observer(previous, monotonic())
