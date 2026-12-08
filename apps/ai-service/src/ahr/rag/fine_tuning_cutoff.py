"""Resolve the self-serve fine-tuning cutoff from OpenAI's original notices."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Literal

from ahr.rag.answer import Evidence
from ahr.rag.planner import RetrievalPlan

CutoffScope = Literal["current", "before_correction"]

_SUBJECT = re.compile(r"(?:自助微调|self[- ]serve fine[- ]tuning)", re.IGNORECASE)
_CUTOFF = re.compile(
    r"截止(?:日(?:期)?|时间)(?:是|为)?\s*(?:哪(?:一)?天|几号|什么|何时|多少)"
    r"|(?:哪(?:一)?天|什么时候|何时)截止"
    r"|\b(?:when|what)\b[^?]{0,90}\b(?:cutoff|deadline)\b",
    re.IGNORECASE,
)
_BEFORE = re.compile(
    r"(?:更正|调整|改期)(?:之)?前|原定|before (?:the )?(?:correction|change)|originally",
    re.IGNORECASE,
)
_NOW = re.compile(r"现在|当前|目前|现行|\b(?:current(?:ly)?|right now|now)\b", re.IGNORECASE)
_OFFICIAL = re.compile(r"https://(?:developers\.|platform\.)?openai\.com/", re.IGNORECASE)
_DATE = r"[a-z]{3,9} \d{1,2}, \d{4}"
_CORRECTION = re.compile(
    rf"previously announced (?P<old>{_DATE}), as the cutoff for creating new "
    r"self-serve fine-tuning jobs\.\s+"
    rf"we(?:['’]re| are) moving that cutoff (?:up )?to (?P<new>{_DATE})\b",
    re.IGNORECASE,
)
_NOTICE = re.compile(
    rf"^\s*\|?\s*(?P<date>{_DATE})\s*\|\s*"
    r"(?:(?P<all>Starting on this date, no organization can create new self-serve fine-tuning jobs)"
    r"|Active existing customers will no longer be able to create new fine-tuning jobs "
    r"on this date)",
    re.IGNORECASE | re.MULTILINE,
)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


@dataclass(frozen=True)
class FineTuningCutoff:
    deadline: date
    evidence: Evidence


def cutoff_scope(question: str, plan: RetrievalPlan) -> CutoffScope | None:
    """Recognize one requested perspective without changing the search window."""
    if (
        "openai" not in question.casefold()
        or not _SUBJECT.search(question)
        or not _CUTOFF.search(question)
    ):
        return None
    if _BEFORE.search(question):
        return "before_correction"
    if _NOW.search(question) and plan.time_range and not plan.time_range.explicit:
        return "current"
    return None


def _read_date(text: str) -> date | None:
    month, day, year = text.split()
    try:
        return date(int(year), _MONTHS.index(month[:3].casefold()) + 1, int(day.rstrip(",")))
    except ValueError:
        return None


def resolve_cutoff(scope: CutoffScope, passages: list[Evidence]) -> FineTuningCutoff | None:
    direct: list[FineTuningCutoff] = []
    current: list[FineTuningCutoff] = []
    corrections: dict[tuple[date, date], FineTuningCutoff] = {}
    for item in passages:
        official = bool(_OFFICIAL.match(item.canonical_url))
        if item.source_tier != "primary" or (
            not official and "openai" not in item.source_name.casefold()
        ):
            continue
        text = item.text.replace("**", "")
        for match in _NOTICE.finditer(text):
            if stated_date := _read_date(match["date"]):
                claim = FineTuningCutoff(stated_date, item)
                direct.append(claim)
                if official and match["all"]:
                    current.append(claim)
        if official:
            for match in _CORRECTION.finditer(" ".join(text.split())):
                previous = _read_date(match["old"])
                replacement = _read_date(match["new"])
                if previous and replacement and previous != replacement:
                    corrections.setdefault(
                        (previous, replacement), FineTuningCutoff(replacement, item)
                    )

    dates = {notice.deadline for notice in direct}
    if len(corrections) != 1:
        if not corrections and scope == "current" and len(dates) == 1 and current:
            return current[0]
        return None

    (previous, replacement), correction = next(iter(corrections.items()))
    if not dates <= {previous, replacement}:
        return None
    if scope == "current":
        return correction

    corrected_at = correction.evidence.published_at or correction.evidence.observed_at
    for notice in direct:
        noticed_at = notice.evidence.published_at or notice.evidence.observed_at
        if (
            notice.deadline == previous
            and noticed_at
            and corrected_at
            and noticed_at < corrected_at
        ):
            return notice
    return None
