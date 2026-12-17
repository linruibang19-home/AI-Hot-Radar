"""Find short, verifiable numeric excerpts without changing citation anchors (ADR-0062)."""

from __future__ import annotations

import re
from collections.abc import Iterable

from ahr.rag.answer import MAX_PARENT_CHARS
from ahr.rag.retrieval import EXCERPT_CHARS
from ahr.rag.safety import credential_labels
from ahr.rag.sentence_support import cited_sentences

# Match complete quantities, not substrings of versions, dates, percentages or prices.
_AMOUNT = re.compile(
    r"(?<![\d.,+\-−$￥¥])(?!(?:\d+\.\d+)\s*[个项次])(\d+(?:\.\d+)?)\s*"
    r"(分钟|毫秒|秒|小时|倍|个|项|次|%|％|×|minutes?\b|seconds?\b|hours?\b|x\b)",
    re.I,
)
_UNITS = {"％": "%", "×": "倍", "x": "倍", "minute": "分钟", "second": "秒", "hour": "小时"}
_JOIN = " … "
_WIDTH = (EXCERPT_CHARS - len(_JOIN)) // 2


def _key(match: re.Match[str]) -> str:
    unit = match[2].lower().removesuffix("s")
    return match[1] + _UNITS.get(unit, unit)


def numeric_targets(body: str) -> dict[int, list[frozenset[str]]]:
    """Only pairs in the same cited sentence can select another passage."""
    result: dict[int, list[frozenset[str]]] = {}
    for sentence in cited_sentences(body):
        values = frozenset(_key(m) for m in _AMOUNT.finditer(sentence.text.replace("**", "")))
        if len(values) >= 2:
            for number in sentence.numbers:
                result.setdefault(number, []).append(values)
    return result


def _focus(text: str, group: frozenset[str]) -> tuple[int, int] | None:
    # Never straddle two chunks or combine isolated numbers from distant paragraphs.
    found: list[tuple[int, int]] = []
    latest: dict[str, tuple[int, int]] = {}
    for match in _AMOUNT.finditer(text):
        key = _key(match)
        if key not in group:
            continue
        latest[key] = match.span()
        if len(latest) != len(group):
            continue
        start = min(span[0] for span in latest.values())
        if match.end() - start <= _WIDTH - 12 and "\n\n" not in text[start : match.end()]:
            found.append((start, match.end()))
    # Repeated pairs can describe different subjects. Never guess which one.
    return found[0] if len(found) == 1 else None


def _window(text: str, start: int, end: int, width: int) -> str:
    left = max(0, min((start + end - width) // 2, len(text) - width))
    right = left + width
    # Prefer a complete sentence if it fits.
    for separator in ("。", "\n", "！", "？"):
        left = max(left, text.rfind(separator, left, start) + 1)
    stop = re.search(r"[。！？\n]", text[end:right])
    if stop:
        right = end + stop.end()
    return text[left:right].strip()


def focus_excerpt(parent: str, groups: Iterable[frozenset[str]], default: str) -> str:
    """Return one or two verbatim slices of the actual, clipped generation input."""
    if credential_labels(default):
        default = ""
    text = parent[:MAX_PARENT_CHARS]
    if not text or text.strip() == default:
        return default
    spans = sorted({span for group in groups if (span := _focus(text, group))})
    if not spans or credential_labels(text):
        return default
    # Do not replace a useful original lead with a shorter copy of itself.
    if text.startswith(default) and all(end <= len(default) for _, end in spans):
        return default
    start, end = spans[0][0], max(s[1] for s in spans)
    if end - start <= EXCERPT_CHARS - 12 and "\n\n" not in text[start:end]:
        excerpt = _window(text, start, end, EXCERPT_CHARS)
    else:
        excerpt = _JOIN.join(_window(text, *span, _WIDTH) for span in (spans[0], spans[-1]))
    return default if credential_labels(excerpt) else excerpt
