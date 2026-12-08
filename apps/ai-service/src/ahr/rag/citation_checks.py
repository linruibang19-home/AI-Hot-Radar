"""Check verifiable details at the final citation anchor."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from ahr.rag.anchor import Siblings
from ahr.rag.answer import Citation
from ahr.rag.price_units import (
    PriceRate,
    PriceRoleAmount,
    amounts_after_unit_check,
    explicit_usd_rate,
    supported_price_roles,
)
from ahr.rag.release_evidence import github_release_version, release_versions
from ahr.rag.sentence_support import cited_sentences

_SEGMENT = r"[A-Za-z0-9_-]+"
_PATH = (
    rf"(?<![A-Za-z0-9_./-])(?:/(?:{_SEGMENT}/)*{_SEGMENT}|(?:{_SEGMENT}/)+{_SEGMENT})"
    r"(?![A-Za-z0-9_/-]|\.[A-Za-z0-9])"
)
_ENDPOINT = r"(?:接口|端点|\bendpoints?\b)"
_ENDPOINT_PATH = re.compile(
    rf"{_ENDPOINT}\s*(?:为|是|[：:])?\s*({_PATH})"
    rf"|({_PATH})\s*{_ENDPOINT}",
    re.IGNORECASE,
)
_PASSAGE_PATH = re.compile(_PATH)
_API_VERSION_PREFIX = re.compile(r"^v[0-9]+/")


@dataclass(frozen=True)
class CitationRequirement:
    sentence: tuple[int, int]
    version: str | None
    paths: set[str]
    rate: PriceRate | None


@dataclass(frozen=True)
class PassageCoverage:
    paths: set[str]
    amounts: frozenset[Decimal]
    price_roles: frozenset[PriceRoleAmount]


def _passage_coverage(
    passage: str, requirements: list[CitationRequirement], original_rate: PriceRate | None
) -> dict[tuple[int, int], PassageCoverage]:
    """Return the checked details that one anchor can contribute."""
    versions = release_versions(passage)
    paths = {path.lstrip("/") for path in _PASSAGE_PATH.findall(passage)}
    paths |= {_API_VERSION_PREFIX.sub("", path) for path in paths}
    covered = {}
    for requirement in requirements:
        if requirement.version and requirement.version not in versions:
            continue
        matching_paths = requirement.paths & paths
        amounts = (
            amounts_after_unit_check(requirement.rate, original_rate)
            if requirement.rate and original_rate
            else frozenset()
        )
        price_roles = (
            supported_price_roles(requirement.rate, original_rate)
            if requirement.rate and original_rate
            else frozenset()
        )
        if (
            matching_paths
            or amounts
            or (not requirement.paths and (not requirement.rate or original_rate is None))
        ):
            covered[requirement.sentence] = PassageCoverage(matching_paths, amounts, price_roles)
    return covered


def check_citation_targets(
    question: str,
    answer_markdown: str,
    citations: list[Citation],
    originals: dict[str, str],
    siblings: dict[str, Siblings],
    anchors: dict[str, str],
) -> dict[tuple[int, int], set[int]]:
    """Improve same-parent anchors and return the invalid sentence–citation pairs.

    Scores still order candidate anchors. Check verifiable details here;
    multiple citations may contribute different paths to one sentence.
    """
    question_versions = release_versions(question)
    by_number = {citation.number: citation for citation in citations}
    checks: dict[int, list[CitationRequirement]] = defaultdict(list)
    path_requirements: dict[tuple[int, int], tuple[set[str], tuple[int, ...]]] = {}
    price_requirements: dict[tuple[int, int], tuple[PriceRate, tuple[int, ...]]] = {}
    for sentence in cited_sentences(answer_markdown):
        versions = release_versions(sentence.text)
        version = (
            next(iter(versions)) if len(versions) == 1 and versions == question_versions else None
        )
        plain = sentence.text.replace("**", "").replace("__", "").replace("`", "")
        paths = {(left or right).lstrip("/") for left, right in _ENDPOINT_PATH.findall(plain)}
        rate = explicit_usd_rate(plain)
        if paths:
            path_requirements[sentence.key] = (paths, sentence.numbers)
        if rate:
            price_requirements[sentence.key] = (rate, sentence.numbers)
        for number in sentence.numbers:
            if number not in by_number:
                continue
            citation = by_number[number]
            tag = (
                github_release_version(citation.canonical_url)
                if version and citation.source_tier == "primary"
                else None
            )
            required_version = version if tag and tag != version else None
            if required_version or paths or rate:
                checks[number].append(
                    CitationRequirement(sentence.key, required_version, paths, rate)
                )

    rejected: dict[tuple[int, int], set[int]] = defaultdict(set)
    covered_paths: dict[tuple[int, int], set[str]] = defaultdict(set)
    covered_amounts: dict[tuple[int, int], set[Decimal]] = defaultdict(set)
    covered_roles: dict[tuple[int, int], set[PriceRoleAmount]] = defaultdict(set)
    citations_without_role: dict[tuple[int, int], set[int]] = defaultdict(set)
    sentences_with_price_evidence: set[tuple[int, int]] = set()
    sentences_with_role_evidence: set[tuple[int, int]] = set()
    for number, requirements in checks.items():
        hit = by_number[number].chunk_id
        block = siblings.get(hit)
        candidates = {hit: originals[hit]}
        if block:
            candidates.update(zip(block.chunk_ids, block.texts, strict=True))
        preferred = anchors.get(hit, hit)
        best: dict[tuple[int, int], PassageCoverage] = {}
        best_rank = (-1, -1, -1)
        price_sentences = {requirement.sentence for requirement in requirements if requirement.rate}
        for candidate in dict.fromkeys((preferred, *candidates)):
            passage = candidates[candidate]
            original_rate = explicit_usd_rate(passage) if price_sentences else None
            if original_rate:
                sentences_with_price_evidence.update(price_sentences)
                if original_rate.role_amounts:
                    sentences_with_role_evidence.update(price_sentences)
            covered = _passage_coverage(passage, requirements, original_rate)
            newly_covered = sum(
                len(coverage.paths - covered_paths[key])
                + len(coverage.amounts - covered_amounts[key])
                for key, coverage in covered.items()
            )
            newly_covered_roles = sum(
                len(coverage.price_roles - covered_roles[key]) for key, coverage in covered.items()
            )
            rank = (newly_covered_roles, len(covered), newly_covered)
            if rank > best_rank:
                best, best_rank = covered, rank
                anchors[hit] = candidate
        for requirement in requirements:
            if requirement.sentence not in best:
                rejected[requirement.sentence].add(number)
        for key, coverage in best.items():
            covered_paths[key].update(coverage.paths)
            covered_amounts[key].update(coverage.amounts)
            covered_roles[key].update(coverage.price_roles)
            if not coverage.paths and not coverage.price_roles:
                citations_without_role[key].add(number)
    for key, (required, numbers) in path_requirements.items():
        if not required <= covered_paths[key]:
            rejected[key].update(numbers)
    for key, (rate, numbers) in price_requirements.items():
        if key in sentences_with_price_evidence and not rate.amounts <= covered_amounts[key]:
            rejected[key].update(numbers)
        if not rate.role_amounts or key not in sentences_with_role_evidence:
            continue
        if not rate.role_amounts <= covered_roles[key]:
            rejected[key].update(numbers)
        elif (
            rate.amounts == {amount for _, amount in rate.role_amounts}
            and citations_without_role[key]
        ):
            rejected[key].update(citations_without_role[key])
    return dict(rejected)
