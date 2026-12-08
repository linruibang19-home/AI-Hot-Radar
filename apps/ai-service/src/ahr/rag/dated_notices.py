"""Resolve dates for verified official announcements before story folding."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Literal

from ahr.rag.answer import Evidence
from ahr.rag.planner import RetrievalPlan

NoticeSubject = Literal["openai_fine_tuning", "github_runner_enforcement"]
NoticePerspective = Literal["current", "before_correction"]

_FINE_TUNING = re.compile(r"(?:自助微调|self[- ]serve fine[- ]tuning)", re.IGNORECASE)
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
_OPENAI_OFFICIAL = re.compile(r"https://(?:developers\.|platform\.)?openai\.com/", re.IGNORECASE)
_DATE = r"[a-z]{3,9} \d{1,2}, \d{4}"
_OPENAI_CORRECTION = re.compile(
    rf"previously announced (?P<old>{_DATE}), as the cutoff for creating new "
    r"self-serve fine-tuning jobs\.\s+"
    rf"we(?:['’]re| are) moving that cutoff (?:up )?to (?P<new>{_DATE})\b",
    re.IGNORECASE,
)
_OPENAI_NOTICE = re.compile(
    rf"^\s*\|?\s*(?P<date>{_DATE})\s*\|\s*"
    r"(?:(?P<all>Starting on this date, no organization can create new self-serve fine-tuning jobs)"
    r"|Active existing customers will no longer be able to create new fine-tuning jobs "
    r"on this date)",
    re.IGNORECASE | re.MULTILINE,
)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_RUNNER = re.compile(r"自托管|self[- ]hosted", re.IGNORECASE)
_MINIMUM = re.compile(r"最低版本|minimum version", re.IGNORECASE)
_ENFORCEMENT_DATE = re.compile(
    r"(?:哪(?:一)?天|何时|什么时候)全面(?:强制)?(?:执行|实施|生效)"
    r"|全面(?:强制)?(?:执行|实施|生效)(?:日期|日|时间|是哪(?:一)?天|是何时)"
    r"|\b(?:when|what)\b[^?]{0,120}\b(?:full enforcement|enforcement date)\b",
    re.IGNORECASE,
)
_RESIDENCY = re.compile(r"\bdata residency\b|数据驻留|数据常驻", re.IGNORECASE)
_GITHUB_ARTICLE = re.compile(
    r"https://(?:github\.blog|blog\.github\.com)/changelog/\d{4}-\d{2}-\d{2}-"
    r"(?P<slug>[^/?#]+)(?:[/?#]|$)",
    re.IGNORECASE,
)
_RUNNER_ORIGINAL = "github-actions-minimum-version-enforcement-timeline-for-self-hosted-runners"
_RUNNER_REVISION = "self-hosted-runner-version-enforcement-date-has-moved"
_RUNNER_ORIGINAL_DATE = re.compile(
    rf"GitHub Enterprise Cloud:\s*Full enforcement begins (?P<date>{_DATE})\b", re.IGNORECASE
)
_RUNNER_CURRENT_DATE = re.compile(
    rf"full enforcement now begins (?:[a-z]+,\s*)?(?P<date>{_DATE})\b", re.IGNORECASE
)
_REPLACES_ANNOUNCEMENT = re.compile(
    r"\.\s+This is instead of the date that was previously announced\.", re.IGNORECASE
)
_SUBJECT_LABELS = {
    "openai_fine_tuning": "OpenAI 自助微调的新建任务截止日",
    "github_runner_enforcement": "GitHub Enterprise Cloud 自托管 runner 最低版本要求的全面执行日期",
}


@dataclass(frozen=True)
class NoticeQuestion:
    subject: NoticeSubject
    perspective: NoticePerspective

    @property
    def label(self) -> str:
        return _SUBJECT_LABELS[self.subject]


@dataclass(frozen=True)
class DatedNotice:
    deadline: date
    evidence: Evidence
    kind: Literal["original", "current", "correction"]
    replaces: date | None = None


def notice_question(question: str, plan: RetrievalPlan) -> NoticeQuestion | None:
    """Recognize one requested perspective without changing the search window."""
    text = question.casefold()
    subject: NoticeSubject
    if "openai" in text and _FINE_TUNING.search(question) and _CUTOFF.search(question):
        subject = "openai_fine_tuning"
    elif (
        "github enterprise cloud" in text
        and _RUNNER.search(question)
        and _MINIMUM.search(question)
        and _ENFORCEMENT_DATE.search(question)
        and not _RESIDENCY.search(question)
    ):
        subject = "github_runner_enforcement"
    else:
        return None
    if _BEFORE.search(question):
        return NoticeQuestion(subject, "before_correction")
    if _NOW.search(question) and plan.time_range and plan.time_range.end == plan.asked_at:
        return NoticeQuestion(subject, "current")
    return None


def _read_date(text: str) -> date | None:
    month, day, year = text.split()
    try:
        return date(int(year), _MONTHS.index(month[:3].casefold()) + 1, int(day.rstrip(",")))
    except ValueError:
        return None


def _fine_tuning_notices(item: Evidence) -> list[DatedNotice]:
    official = bool(_OPENAI_OFFICIAL.match(item.canonical_url))
    if not official and "openai" not in item.source_name.casefold():
        return []
    text = item.text.replace("**", "")
    notices = []
    for match in _OPENAI_NOTICE.finditer(text):
        if stated_date := _read_date(match["date"]):
            notices.append(
                DatedNotice(
                    stated_date, item, "current" if official and match["all"] else "original"
                )
            )
    if official:
        for match in _OPENAI_CORRECTION.finditer(" ".join(text.split())):
            previous = _read_date(match["old"])
            replacement = _read_date(match["new"])
            if previous and replacement and previous != replacement:
                notices.append(DatedNotice(replacement, item, "correction", replaces=previous))
    return notices


def _github_runner_notices(item: Evidence) -> list[DatedNotice]:
    article = _GITHUB_ARTICLE.match(item.canonical_url)
    if not article:
        return []
    text = " ".join(item.text.replace("**", "").split())
    slug = article["slug"].casefold()
    if slug == _RUNNER_ORIGINAL:
        return [
            DatedNotice(deadline, item, "original")
            for match in _RUNNER_ORIGINAL_DATE.finditer(text)
            if (deadline := _read_date(match["date"])) is not None
        ]
    if slug == _RUNNER_REVISION:
        return [
            DatedNotice(
                deadline,
                item,
                "correction" if _REPLACES_ANNOUNCEMENT.match(text, match.end()) else "current",
            )
            for match in _RUNNER_CURRENT_DATE.finditer(text)
            if (deadline := _read_date(match["date"])) is not None
        ]
    return []


def resolve_notice(question: NoticeQuestion, passages: list[Evidence]) -> DatedNotice | None:
    extract = (
        _fine_tuning_notices if question.subject == "openai_fine_tuning" else _github_runner_notices
    )
    notices = [
        notice for item in passages if item.source_tier == "primary" for notice in extract(item)
    ]
    corrections = {(n.replaces, n.deadline) for n in notices if n.kind == "correction"}
    if not corrections:
        if question.perspective == "current" and len({n.deadline for n in notices}) == 1:
            return next((n for n in notices if n.kind == "current"), None)
        return None
    if len(corrections) > 1:
        return None

    previous, replacement = next(iter(corrections))
    correction = next(n for n in notices if n.kind == "correction")
    corrected_at = correction.evidence.published_at or correction.evidence.observed_at
    original = [
        notice
        for notice in notices
        if notice.kind == "original"
        and notice.deadline != replacement
        and (noticed_at := notice.evidence.published_at or notice.evidence.observed_at)
        and corrected_at
        and noticed_at < corrected_at
    ]
    if previous is None:
        old_dates = {n.deadline for n in original}
        if len(old_dates) > 1:
            return None
        previous = next(iter(old_dates), None)
    if any(n.deadline not in {previous, replacement} for n in notices):
        return None
    if question.perspective == "current":
        return correction
    return next((n for n in original if n.deadline == previous), None)
