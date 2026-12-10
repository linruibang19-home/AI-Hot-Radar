"""Query planning: turn a question into a frozen RetrievalPlan.

AHR-RAG-400 §3 makes the plan an immutable execution contract — downstream
nodes may record a degradation but may not change what was asked.

Time resolution is the part that earns its keep. The B1 baseline measured
`recent_updates` as the weakest category by a wide margin (Recall@10 0.619,
MRR 0.468, with the first relevant document as far down as rank 17) for one
reason: **a dense vector carries no time**. "最近" contributes almost nothing to
an embedding, so the search degrades into "anything about this entity" and
returns articles from months ago. Resolving the phrase into an absolute range
is what makes the filter possible at all.

The timezone is not incidental either. Rendering the whole site in UTC once put
every afternoon story under the previous morning; the same mistake in a time
window would silently return the wrong days.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

DISPLAY_TIMEZONE = ZoneInfo("Asia/Shanghai")

# AHR-RAG-400 §3 defaults.
RECENT_DAYS = 7
UNSPECIFIED_DAYS = 30

QueryType = str

QUERY_TYPES = (
    "recent_updates",
    "timeline",
    "comparison",
    "fact_check",
    "explainer",
    "recommendation",
)


@dataclass(frozen=True)
class TimeRange:
    start: datetime
    end: datetime
    basis: str = "either"
    explicit: bool = False
    label: str = ""

    def calendar(self) -> dict[str, str | bool]:
        """Describe this half-open interval in the planner's calendar."""
        start = self.start if self.start.tzinfo else self.start.replace(tzinfo=DISPLAY_TIMEZONE)
        end = self.end if self.end.tzinfo else self.end.replace(tzinfo=DISPLAY_TIMEZONE)
        start, end = start.astimezone(DISPLAY_TIMEZONE), end.astimezone(DISPLAY_TIMEZONE)
        first_day = start.date()
        last_day = (end - timedelta(microseconds=1)).date()
        whole_days = start.time() == end.time() == time.min
        if whole_days:
            text = str(first_day) if first_day == last_day else f"{first_day} 至 {last_day}"
        else:
            text = f"{start:%Y-%m-%d %H:%M} 至 {end:%Y-%m-%d %H:%M}（截止时刻不含）"
        return {
            "from": first_day.isoformat(),
            "to": last_day.isoformat(),
            "text": text,
            "wholeDays": whole_days,
        }

    def as_dict(self) -> dict[str, object]:
        return {
            "from": self.start.isoformat(),
            "to": self.end.isoformat(),
            "basis": self.basis,
            "timezone": str(DISPLAY_TIMEZONE),
            "explicit": self.explicit,
            "label": self.label,
            "calendar": self.calendar(),
        }


@dataclass(frozen=True)
class RetrievalPlan:
    """Frozen after planning. Downstream may log degradation, not rewrite this."""

    question: str
    query_type: QueryType
    time_range: TimeRange | None
    asked_at: datetime
    freshness_required: bool = False
    notes: tuple[str, ...] = field(default=())

    def as_dict(self) -> dict[str, object]:
        return {
            "question": self.question,
            "query_type": self.query_type,
            "time_range": self.time_range.as_dict() if self.time_range else None,
            "asked_at": self.asked_at.isoformat(),
            "freshness_required": self.freshness_required,
            "notes": list(self.notes),
        }


def plan_from_dict(payload: dict[str, Any] | None) -> RetrievalPlan | None:
    """Rebuild a plan from its serialised form.

    Needed by the answer cache: a replayed answer has to carry the plan it was
    produced with, or the page loses the resolved time window and the question
    type — the two things that show a reader "最近" became a real interval. A
    cached answer should differ from a fresh one only in being marked as cached.

    Returns None on anything malformed rather than raising: this is reading back
    a cache entry, and a bad entry should degrade to "no plan shown", never to a
    failed request.
    """
    if not payload:
        return None
    try:
        window = payload.get("time_range")
        time_range = (
            TimeRange(
                start=datetime.fromisoformat(str(window["from"])),
                end=datetime.fromisoformat(str(window["to"])),
                basis=str(window.get("basis", "either")),
                explicit=bool(window.get("explicit", False)),
                label=str(window.get("label", "")),
            )
            if window
            else None
        )
        return RetrievalPlan(
            question=str(payload.get("question", "")),
            query_type=str(payload.get("query_type", "explainer")),
            time_range=time_range,
            asked_at=datetime.fromisoformat(str(payload["asked_at"])),
            freshness_required=bool(payload.get("freshness_required", False)),
            notes=tuple(str(n) for n in payload.get("notes") or ()),
        )
    except (KeyError, TypeError, ValueError):
        return None


# Ordered: the first match wins, so specific phrases precede general ones.
# "上周" has to be tested before "周" or it resolves to the current week.
_EXPLICIT_WINDOWS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"今天|今日|today"), "today"),
    (re.compile(r"昨天|昨日|yesterday"), "yesterday"),
    (re.compile(r"上周|上个星期|last week"), "last_week"),
    (re.compile(r"本周|这周|这个星期|this week"), "this_week"),
    (re.compile(r"上个?月|last month"), "last_month"),
    (re.compile(r"本月|这个月|this month"), "this_month"),
)

# Chinese numerals count as numbers. Requiring digits meant 「最近两周」 missed
# both numbered patterns and fell through to `_RECENT`, which answers every
# unqualified 「最近」 with seven days — so a two-week question was silently
# served one week of evidence and nothing said so.
_CN_DIGITS = {
    "零": 0,
    "一": 1,
    "两": 2,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_CN_NUMBER = r"[零一两二三四五六七八九十]{1,3}"


def _as_int(text: str) -> int | None:
    """Read an Arabic or a small Chinese numeral. Returns None for neither."""
    if text.isdigit():
        return int(text)
    if "十" in text:
        # 十 / 十五 / 二十 / 二十三 — beyond that a reader writes digits.
        tens, _, units = text.partition("十")
        value = (_CN_DIGITS.get(tens, 1) if tens else 1) * 10
        return value + (_CN_DIGITS.get(units, 0) if units else 0)
    total = 0
    for character in text:
        digit = _CN_DIGITS.get(character)
        if digit is None:
            return None
        total = total * 10 + digit
    return total or None


_SPAN_PREFIX = r"(?:过去|近|最近|last|past)"
_NUMBERED_DAYS = re.compile(rf"{_SPAN_PREFIX}\s*(\d{{1,3}}|{_CN_NUMBER})\s*(?:天|日|days?)")
_NUMBERED_WEEKS = re.compile(rf"{_SPAN_PREFIX}\s*(\d{{1,2}}|{_CN_NUMBER})\s*(?:周|星期|weeks?)")
_NAMED_DAY = re.compile(
    r"(?<![A-Za-z0-9_.-])(\d{4}-\d{2}-\d{2}|\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日)"
    r"\s*(?:当天|当日)"
)

# 「今天是几号」 asks what the date is. It is not a constraint on the content,
# and reading it as one narrowed the window to a single day: measured 2026-08-29,
# 「今天是几号？最近一周内 deepseek 有什么动态吗」 resolved to 今天, retrieved nothing
# and was refused, while the same question without the first clause answered
# from eight sources. Removed before any window is matched, so the rest of the
# sentence is read on its own.
_DATE_QUESTION = re.compile(
    r"今天是?(?:几号|几月几|什么日子|星期几|周几|哪一?天)"
    r"|今日是?(?:几号|什么日子)"
    r"|what(?:'s| is) (?:the )?(?:date|day)(?: today| is it)?"
)
# "现在/目前/当前" ask about the present as plainly as "最近" does, and were
# missing: 「现在有什么信源？」 resolved to no window at all, so the question was
# planned as an explainer, the time filter never ran and `temporal_fit` stayed
# off. Three downstream behaviours went wrong at once and nothing errored —
# measured live before this line existed.
_RECENT = re.compile(r"最近|近期|这几天|现在|目前|当前|如今|眼下|recent|lately|currently|right now")

_TYPE_PATTERNS: tuple[tuple[re.Pattern[str], QueryType], ...] = (
    (
        re.compile(
            r"时间线|先后|一步步|怎么发展|演进|从.*到.*发生|发布顺序|什么顺序|时间顺序|timeline"
        ),
        "timeline",
    ),
    (re.compile(r"相比|对比|区别|差距|哪个更|和.*比|vs\.?|versus"), "comparison"),
    (re.compile(r"为什么|怎么(实现|做到|工作|运作)|原理|是什么意思|如何实现"), "explainer"),
    (re.compile(r"最近|近期|本周|今天|昨天|这几天|有哪些新|新动作|更新了"), "recent_updates"),
    (
        re.compile(
            r"是多少|叫什么|几个|是谁|多少参数|真的吗|是否|确认|是哪个|是哪些|哪个模型|哪家"
        ),
        "fact_check",
    ),
    (re.compile(r"推荐|值得|该用|选哪个"), "recommendation"),
)


def _day_bounds(moment: datetime) -> tuple[datetime, datetime]:
    local = moment.astimezone(DISPLAY_TIMEZONE)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


def resolve_time_range(question: str, asked_at: datetime) -> TimeRange | None:
    """Absolute range for the question's time expression, in the display timezone.

    Returns None when the question carries no time sense at all — an explainer
    about how an architecture works should not be restricted to last week.

    A named calendar day is an exact constraint. Among relative expressions the
    widest wins, not the first one listed. The list is ordered so that 上周 is tested
    before 本周, and returning on the first hit quietly turned that ordering
    into a priority: 「今天是几号？最近一周内…」 matched 今天 and never reached
    最近, which is a one-day window over a corpus that publishes a few items a
    day — reliably empty, and the reader is told there is no evidence. Widening
    is the safe direction: an extra week of candidates goes through the same
    reranker, while a window that is too narrow removes the answer before
    anything can rank it.
    """
    local_now = asked_at.astimezone(DISPLAY_TIMEZONE)
    question = _DATE_QUESTION.sub(" ", question)
    if match := _NAMED_DAY.search(question):
        try:
            requested_day = date(*(int(part) for part in re.findall(r"\d+", match[1])))
            return range_from_dates(requested_day, requested_day)
        except (ValueError, OverflowError):
            pass

    candidates: list[TimeRange] = []
    for pattern, kind in _EXPLICIT_WINDOWS:
        if not pattern.search(question):
            continue
        found = _explicit_range(kind, local_now)
        if found is not None:
            candidates.append(found)

    if match := _NUMBERED_WEEKS.search(question):
        weeks = _as_int(match.group(1))
        if weeks:
            candidates.append(
                TimeRange(
                    local_now - timedelta(weeks=weeks),
                    local_now,
                    explicit=True,
                    label=f"最近 {weeks} 周",
                )
            )

    if match := _NUMBERED_DAYS.search(question):
        days = _as_int(match.group(1))
        if days:
            candidates.append(
                TimeRange(
                    local_now - timedelta(days=days),
                    local_now,
                    explicit=True,
                    label=f"最近 {days} 天",
                )
            )

    if candidates:
        # `max` keeps the first of equal spans, so a single match still resolves
        # exactly as it did before this function learned to collect them.
        return max(candidates, key=lambda window: window.end - window.start)

    if _RECENT.search(question):
        # §3: "最近" without a span means seven days, and the answer must say so.
        # The window is left implicit so the generator knows to state it.
        #
        # Reached only when nothing above named a span, because "最近" is the
        # absence of one. Collecting it alongside the others and taking the
        # widest made 「最近 3 天」 resolve to seven: the phrase matches both the
        # count and this fallback, and seven is wider than three. An explicit
        # count is the reader being precise, and widening it is not caution —
        # it is ignoring them.
        return TimeRange(
            local_now - timedelta(days=RECENT_DAYS),
            local_now,
            explicit=False,
            label=f"最近 {RECENT_DAYS} 天",
        )

    return None


def _explicit_range(kind: str, local_now: datetime) -> TimeRange | None:
    """The absolute window one named expression stands for."""
    if kind == "today":
        start, end = _day_bounds(local_now)
        return TimeRange(start, end, explicit=True, label="今天")
    if kind == "yesterday":
        start, end = _day_bounds(local_now - timedelta(days=1))
        return TimeRange(start, end, explicit=True, label="昨天")
    if kind in {"this_week", "last_week"}:
        midnight, _ = _day_bounds(local_now)
        week_start = midnight - timedelta(days=midnight.weekday())
        if kind == "last_week":
            return TimeRange(
                week_start - timedelta(days=7), week_start, explicit=True, label="上周"
            )
        return TimeRange(week_start, week_start + timedelta(days=7), explicit=True, label="本周")
    if kind in {"this_month", "last_month"}:
        midnight, _ = _day_bounds(local_now)
        month_start = midnight.replace(day=1)
        if kind == "last_month":
            previous_end = month_start
            previous_start = (month_start - timedelta(days=1)).replace(day=1)
            return TimeRange(previous_start, previous_end, explicit=True, label="上个月")
        next_month = (month_start + timedelta(days=32)).replace(day=1)
        return TimeRange(month_start, next_month, explicit=True, label="本月")
    return None


_DAILY_BRIEF = re.compile(
    r"(?:今天|今日)(?:有哪些|有什么)?ai(?:圈|行业)?"
    r"(?:(?:前沿|最新)?(?:动态|新闻|资讯)(?:有哪些|有什么)?|发生了什么)",
    re.I,
)


def is_daily_brief(question: str) -> bool:
    return bool(_DAILY_BRIEF.fullmatch(re.sub(r"\s+", "", question).rstrip("？?。")))


def classify(question: str) -> QueryType:
    for pattern, query_type in _TYPE_PATTERNS:
        if pattern.search(question):
            return query_type
    return "explainer"


def range_from_dates(start: date, end: date) -> TimeRange:
    """A pair of local dates as a half-open range covering both in full.

    Shared by the reader's date picker and the LLM planner so the two cannot
    disagree about whether the last day is included — an off-by-one here is
    invisible in the chip and changes which documents are retrievable.
    """
    return TimeRange(
        datetime.combine(start, time.min, tzinfo=DISPLAY_TIMEZONE),
        datetime.combine(end + timedelta(days=1), time.min, tzinfo=DISPLAY_TIMEZONE),
        explicit=True,
        label=f"{start.isoformat()} 至 {end.isoformat()}",
    )


def plan(
    question: str,
    *,
    asked_at: datetime | None = None,
    window_override: tuple[date, date] | None = None,
    inherited_window: TimeRange | None = None,
    time_question: str | None = None,
    strict_inherited_window: bool = False,
) -> RetrievalPlan:
    """Freeze a plan for this question.

    `window_override` is the reader correcting the range, and it is an *input*
    to planning rather than a downstream rewrite — §3 freezes the plan once
    made, and this happens before that.

    It exists because the resolved window was shown and not editable. The site
    already argued that a reader who sees the wrong week should be able to fix
    it instead of concluding the system is broken; what shipped let them see it
    and retype the whole question. That is the same shape as citation numbers
    being a guarantee with no path to it.

    `inherited_window` is the range an earlier turn of the same conversation
    resolved. A follow-up carries its subject forward — that is what the
    rewriter is for — and carried no time at all: 「最近有什么动态」 resolved a
    week, then 「那安全漏洞呢」 resolved nothing and searched the whole corpus
    under a conversation that had announced 08-22 至 08-29. The reader was
    shown one range and given results from another.

    The reader's dates and original wording take priority over the inherited
    range. That inherited range keeps its exact boundaries and the query type
    still decides whether to apply it as a hard filter.
    """
    moment = asked_at or datetime.now(UTC)
    if moment.tzinfo is None:
        raise ValueError("asked_at must be timezone-aware")

    daily_brief = is_daily_brief(question)
    query_type = "recent_updates" if daily_brief else classify(question)
    time_range = resolve_time_range(
        time_question if time_question is not None else question, moment
    )
    # A resolved window constrains evidence even when the question asks for
    # a single fact. The user's date and the query type are independent.
    freshness_required = time_range is not None or query_type in {
        "recent_updates",
        "timeline",
    }

    notes: list[str] = []
    if window_override is not None:
        time_range = range_from_dates(*window_override)
        if daily_brief:
            time_range = replace(time_range, basis="published_time")
        notes.append("时间范围由提问者指定")
        return RetrievalPlan(
            question=question,
            query_type=query_type,
            time_range=time_range,
            asked_at=moment,
            # An explicit range is a request to filter by it, whatever the
            # wording implies — otherwise correcting the window would change the
            # chip and leave retrieval untouched.
            freshness_required=True,
            notes=tuple(notes),
        )

    # Below an explicit range in the follow-up, above the query-type default:
    # a conversation that has already settled on a week should not have its
    # third turn silently widened to thirty days.
    if time_range is None and inherited_window is not None:
        time_range = replace(inherited_window, label=f"沿用对话 · {inherited_window.label}")
        freshness_required = freshness_required or strict_inherited_window
        notes.append("问题未含时间词，沿用本次对话已确定的时间范围")

    elif time_range and not time_range.explicit:
        notes.append(f"未给出时间跨度，按默认 {RECENT_DAYS} 天检索")
    if query_type == "recent_updates" and time_range is None:
        # "发生了什么" with no time word at all: §3 says 30 days.
        time_range = TimeRange(
            moment.astimezone(DISPLAY_TIMEZONE) - timedelta(days=UNSPECIFIED_DAYS),
            moment.astimezone(DISPLAY_TIMEZONE),
            explicit=False,
            label=f"最近 {UNSPECIFIED_DAYS} 天",
        )
        notes.append(f"问题未含时间词，按默认 {UNSPECIFIED_DAYS} 天检索")

    if daily_brief and time_range is not None:
        time_range = replace(time_range, basis="published_time")

    return RetrievalPlan(
        question=question,
        query_type=query_type,
        time_range=time_range,
        asked_at=moment,
        freshness_required=freshness_required,
        notes=tuple(notes),
    )
