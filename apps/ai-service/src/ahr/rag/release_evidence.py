"""Keep official GitHub release evidence tied to the requested version."""

from __future__ import annotations

import re

from ahr.rag.folding import ChunkFacts
from ahr.rag.fusion import FusedHit
from ahr.rag.retrieval import ChunkHit

_VERSION = re.compile(
    r"(?<![a-z0-9_.+-])v?"
    r"((?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r"(?:-[a-z0-9-]+(?:\.[a-z0-9-]+)*)?(?:\+[a-z0-9-]+(?:\.[a-z0-9-]+)*)?)"
    r"(?![a-z0-9_+-]|\.[a-z0-9])",
    re.ASCII | re.IGNORECASE,
)
_RELEASE_DETAILS = re.compile(
    r"\b(?:change[ds]?|changelog|release notes?|what(?:'s| is) new|fixes|updates?)\b"
    r"|更新|发布说明|改动|变更|修复|新增",
    re.IGNORECASE,
)
_RANGE = re.compile(r"\b(?:since|after|before|between)\b|以来|之前|之后", re.IGNORECASE)
_WORD = re.compile(r"[a-z0-9]+")
_GITHUB_TAG = re.compile(
    r"https://github\.com/[^/?#]+/[^/?#]+/releases/tag/([^/?#]+)/?(?:[?#].*)?",
    re.IGNORECASE,
)


def release_versions(text: str) -> set[str]:
    return {match.group(1) for match in _VERSION.finditer(text)}


def github_release_version(canonical_url: str) -> str | None:
    tag = _GITHUB_TAG.fullmatch(canonical_url)
    version = _VERSION.fullmatch(tag.group(1)) if tag else None
    return version.group(1) if version else None


def single_release_version(question: str) -> str | None:
    """Return one explicit version, excluding questions about a range of releases."""
    if _RANGE.search(question):
        return None
    versions = release_versions(question)
    return next(iter(versions)) if len(versions) == 1 else None


def requested_release_version(question: str) -> str | None:
    """Recognize a request for one release's changes, including bare versions."""
    return single_release_version(question) if _RELEASE_DETAILS.search(question) else None


def release_candidates[ReleaseHit: (ChunkHit, FusedHit)](
    question: str, version: str, hits: list[ReleaseHit], facts: dict[str, ChunkFacts]
) -> list[ReleaseHit] | None:
    """Return the exact release's candidates, or None if its repository is ambiguous."""
    question_words = f" {' '.join(_WORD.findall(question.casefold()))} "
    repositories: set[str] = set()
    for hit in hits:
        fact = facts.get(hit.chunk_id)
        if fact is None or not fact.github_repository or fact.source_tier != "primary":
            continue
        repository = fact.github_repository.casefold()
        slug_words = " ".join(_WORD.findall(repository))
        source_words = _WORD.findall(hit.source_name.casefold())
        if source_words and source_words[-1] in {"release", "releases"}:
            source_words.pop()
        if (slug_words and f" {slug_words} " in question_words) or (
            len(source_words) >= 2 and f" {' '.join(source_words)} " in question_words
        ):
            repositories.add(repository)

    if len(repositories) != 1:
        return None
    repository = next(iter(repositories))
    prefix = f"https://github.com/{repository}/releases/tag/"
    selected = []
    for hit in hits:
        fact = facts.get(hit.chunk_id)
        if (
            fact is None
            or not fact.github_repository
            or fact.github_repository.casefold() != repository
            or fact.source_tier != "primary"
        ):
            continue
        url = fact.canonical_url.rstrip("/")
        if not url.casefold().startswith(prefix):
            continue
        match = _VERSION.fullmatch(url[len(prefix) :])
        if match and match.group(1) == version:
            selected.append(hit)
    return selected
