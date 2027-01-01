"""Find short, verifiable numeric excerpts without changing citation anchors (ADR-0062)."""

from __future__ import annotations

import re
from collections.abc import Iterable

from ahr.rag.answer import MAX_PARENT_CHARS
from ahr.rag.retrieval import EXCERPT_CHARS
from ahr.rag.safety import credential_labels
from ahr.rag.sentence_support import cited_sentences

# Match complete quantities, not substrings of versions, dates, percentages or prices.
_WORDS = {
    word: str(n)
    for n, word in enumerate(
        [
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
        ],
        start=1,
    )
}
_AMOUNT = re.compile(
    r"(?<![a-z0-9_.,+\-−$￥¥])(?!(?:\d+\.\d+)[ \t]*[个项次])"
    rf"(\d+(?:\.\d+)?|\b(?:{'|'.join(_WORDS)})\b)[ \t]*"
    r"(分钟|毫秒|秒|小时|倍|个|项|次|%|％|×|minutes?\b|seconds?\b|hours?\b|x\b"
    r"|times (?:as fast|as slow|faster|slower)\b)",
    re.I,
)
_UNITS = {
    "％": "%",
    "×": "倍",
    "x": "倍",
    "minute": "分钟",
    "second": "秒",
    "hour": "小时",
}
# An English comparison may omit the repeated unit, e.g. "two minutes per
# task, down from 11". Require a comparison and punctuation, not another unit.
_IMPLIED = re.compile(
    r"(?: per (?:task|run))?(?:,? (?:down|up) from| to) (?:about |around |roughly )?"
    r"(\d+(?:\.\d+)?)(?=[,.;!?](?!\d)|$)",
    re.I,
)
_JOIN = " … "
_PAIR_BUDGET = EXCERPT_CHARS - len(_JOIN)


def _unit(match: re.Match[str]) -> str:
    unit = match[2].lower().removesuffix("s")
    return "倍" if unit.startswith("times ") else _UNITS.get(unit, unit)


def _key(match: re.Match[str]) -> str:
    return _WORDS.get(match[1].lower(), match[1]) + _unit(match)


def _quantities(text: str) -> Iterable[tuple[str, int, int]]:
    for match in _AMOUNT.finditer(text):
        yield _key(match), match.start(), match.end()
        if _unit(match) in ("分钟", "秒", "小时") and (other := _IMPLIED.match(text, match.end())):
            yield other[1] + _unit(match), other.start(1), other.end(1)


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
    for key, left, end in _quantities(text):
        if key not in group:
            continue
        latest[key] = (left, end)
        if len(latest) != len(group):
            continue
        start = min(span[0] for span in latest.values())
        if end - start <= EXCERPT_CHARS - 12 and "\n\n" not in text[start:end]:
            found.append((start, end))
    # Repeated pairs can describe different subjects. Never guess which one.
    return found[0] if len(found) == 1 else None


def _window(text: str, start: int, end: int, width: int) -> str:
    left = max(0, min((start + end - width) // 2, len(text) - width))
    right = left + width
    # Prefer a complete sentence if it fits.
    for separator in ("。", "\n", "！", "？", ". ", "! ", "? "):
        boundary = text.rfind(separator, left, start)
        if boundary >= 0:
            left = boundary + len(separator)
    if left and re.fullmatch(r"[a-zA-Z]{2}", text[left - 1 : left + 1]):
        space = text.find(" ", left, start)
        left = space + 1 if space >= 0 else start
    stop = re.search(r"[。！？\n]|[.!?](?=\s)", text[end:right])
    if stop:
        right = end + stop.end()
    elif right < len(text) and (comma := text.find(", ", end, right)) >= 0:
        right = comma
    elif re.fullmatch(r"[a-zA-Z]{2}", text[right - 1 : right + 1]):
        right = max(end, text.rfind(" ", end, right))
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
        # Preserve long English comparisons without starving the shorter window.
        first, last = spans[0], max(spans, key=lambda span: span[1])
        least = first[1] - first[0] + 12
        most = _PAIR_BUDGET - (last[1] - last[0] + 12)
        if least > most:
            return default
        width = min(most, max(least + 16, _PAIR_BUDGET // 2))
        excerpt = _window(text, *first, width) + _JOIN + _window(text, *last, _PAIR_BUDGET - width)
    return default if credential_labels(excerpt) else excerpt
