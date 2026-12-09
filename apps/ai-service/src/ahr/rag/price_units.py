"""Recognize explicit USD rates in original passages and in answer text."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

_SCALES = {
    "million": 1_000_000,
    "1m": 1_000_000,
    "1,000,000": 1_000_000,
    "1000000": 1_000_000,
    "百万": 1_000_000,
    "100万": 1_000_000,
    "thousand": 1_000,
    "1k": 1_000,
    "1,000": 1_000,
    "1000": 1_000,
    "千": 1_000,
    "1": 1,
}
_SCALE = "|".join(r"100\s*万" if word == "100万" else re.escape(word) for word in _SCALES)
_CACHED_INPUT = (
    r"cached\s+input|cache[- ]hit\s+input|cache\s+reads?|缓存命中(?:的)?输入|缓存输入|缓存读取"
)
_INPUT = r"(?:(?:standard|uncached|cache[- ]miss)\s+)?input|(?:普通|非缓存|缓存未命中(?:的)?)?输入"
_OUTPUT = r"output|输出"
_ROLE = rf"(?P<cached_input>{_CACHED_INPUT})|(?P<input>{_INPUT})|(?P<output>{_OUTPUT})"
_ROLE_LABEL = re.compile(_ROLE, re.IGNORECASE)
_PER_TOKEN = re.compile(
    rf"(?:\bper\s+|每\s*)(?:(?P<scale>{_SCALE})\s*)?"
    rf"(?:(?:{_CACHED_INPUT}|{_INPUT}|{_OUTPUT})\s+)?tokens?\b",
    re.IGNORECASE | re.ASCII,
)
_PER_REQUEST = re.compile(r"\bper\s+(?:request|call)\b|(?:每次|单次)(?:请求|调用)", re.IGNORECASE)
_USD = re.compile(r"(?<![A-Za-z])(?:\$|\bUSD\s+)\s*(?P<amount>\d+(?:,\d{3})*(?:\.\d+)?)")
_ROLE_BEFORE_PRICE = re.compile(
    rf"(?<![a-z])(?:{_ROLE})(?![a-z])(?:[ \t]*tokens?\b)?"
    r"(?:[ \t]+(?:price|rate|costs?|is|at)\b|[ \t]*(?:价格|费用|价|为|是|[:：=]))*"
    rf"(?:[ \t]*\(?{_PER_TOKEN.pattern}\)?)?\s*{_USD.pattern}",
    re.IGNORECASE,
)
_PRICE_BEFORE_ROLE = re.compile(
    rf"{_USD.pattern}(?:[ \t]+{_PER_TOKEN.pattern})?"
    r"(?:[ \t]+(?:is|refers to)[ \t]+(?:the[ \t]+)?"
    r"|[ \t]*(?:指的是|指|是)[ \t]*(?:[A-Za-z0-9_.-]+[ \t]*的[ \t]*)?)"
    rf"(?:{_ROLE})(?![a-z])",
    re.IGNORECASE,
)
_ROLES = ("input", "cached_input", "output")

PriceRoleAmount = tuple[str, Decimal]


@dataclass(frozen=True)
class PriceRate:
    tokens: int | None  # None means per request.
    amounts: frozenset[Decimal]
    role_amounts: frozenset[PriceRoleAmount] = frozenset()


def _amount(value: str) -> Decimal:
    return Decimal(value.replace(",", ""))


def _role(match: re.Match[str]) -> str:
    return next(role for role in _ROLES if match[role] is not None)


def _table_role_amounts(text: str) -> frozenset[PriceRoleAmount]:
    """Read an unambiguous header and single priced row without mixing models."""
    rows = [line.strip().strip("|").split("|") for line in text.splitlines() if line.strip()]
    if len(rows) != 2:
        return frozenset()
    header, row = rows
    if len(row) < 2:
        return frozenset()
    # A one-column excerpt can omit the placeholder above its model name.
    if len(header) == 1 and len(row) == 2:
        header = ["", *header]
    if len(header) != len(row):
        return frozenset()
    labels = [_ROLE_LABEL.fullmatch(_PER_TOKEN.sub("", cell).strip(" ()\t")) for cell in header[1:]]
    prices = [_USD.fullmatch(cell.strip()) for cell in row[1:]]
    pairs = frozenset(
        (_role(label), _amount(price["amount"]))
        for label, price in zip(labels, prices, strict=True)
        if label is not None and price is not None
    )
    if len(pairs) == len(labels) == len({role for role, _ in pairs}):
        return pairs
    return frozenset()


def explicit_usd_rate(text: str) -> PriceRate | None:
    """Read one unambiguous basis and the displayed USD amounts."""
    plain = text.replace("**", "").replace("`", "")
    amounts = frozenset(_amount(value) for value in _USD.findall(plain))
    if not amounts:
        return None
    scales: set[int | None] = {
        _SCALES[re.sub(r"\s+", "", scale).casefold()] if scale else 1
        for scale in _PER_TOKEN.findall(plain)
    }
    if _PER_REQUEST.search(plain):
        scales.add(None)
    if len(scales) != 1:
        return None
    tokens = next(iter(scales))
    pairs: frozenset[PriceRoleAmount] = frozenset()
    if tokens is not None:
        pairs = _table_role_amounts(plain) or frozenset(
            (_role(match), _amount(match["amount"]))
            for pattern in (_ROLE_BEFORE_PRICE, _PRICE_BEFORE_ROLE)
            for match in pattern.finditer(plain)
        )
    return PriceRate(tokens, amounts, pairs)


def amounts_after_unit_check(claim: PriceRate, original: PriceRate) -> frozenset[Decimal]:
    """Keep the amounts that pass the unit check for this passage."""
    if claim.tokens == original.tokens:
        return claim.amounts
    if claim.tokens is None or original.tokens is None:
        return frozenset()
    original_amounts = {amount * claim.tokens for amount in original.amounts}
    return frozenset(
        amount for amount in claim.amounts if amount * original.tokens in original_amounts
    )


def supported_price_roles(claim: PriceRate, original: PriceRate) -> frozenset[PriceRoleAmount]:
    """Keep explicit billing roles proven by the original rate at its quoted scale."""
    if claim.tokens is None or original.tokens is None:
        return frozenset()
    original_amounts = {(role, amount * claim.tokens) for role, amount in original.role_amounts}
    return frozenset(
        (role, amount)
        for role, amount in claim.role_amounts
        if (role, amount * original.tokens) in original_amounts
    )
