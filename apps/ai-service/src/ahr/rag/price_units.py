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
_SCALE = "|".join(re.escape(word) for word in _SCALES)
_PER_TOKEN = re.compile(
    rf"(?:\bper\s+|每\s*)(?:(?P<scale>{_SCALE})\s*)?tokens?\b",
    re.IGNORECASE | re.ASCII,
)
_PER_REQUEST = re.compile(r"\bper\s+(?:request|call)\b|(?:每次|单次)(?:请求|调用)", re.IGNORECASE)
_USD = re.compile(r"(?<![A-Za-z])(?:\$|\bUSD\s+)\s*(\d+(?:,\d{3})*(?:\.\d+)?)")


@dataclass(frozen=True)
class PriceRate:
    tokens: int | None  # None means per request.
    amounts: frozenset[Decimal]


def explicit_usd_rate(text: str) -> PriceRate | None:
    """Read one unambiguous basis and the displayed USD amounts."""
    plain = text.replace("**", "").replace("`", "")
    amounts = frozenset(Decimal(value.replace(",", "")) for value in _USD.findall(plain))
    if not amounts:
        return None
    scales: set[int | None] = {
        _SCALES[scale.casefold()] if scale else 1 for scale in _PER_TOKEN.findall(plain)
    }
    if _PER_REQUEST.search(plain):
        scales.add(None)
    if len(scales) != 1:
        return None
    return PriceRate(next(iter(scales)), amounts)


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
