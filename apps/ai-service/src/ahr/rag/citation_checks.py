"""Check release tags and literal API paths at the final citation anchor."""

from __future__ import annotations

import re
from collections import defaultdict

from ahr.rag.anchor import Siblings
from ahr.rag.answer import Citation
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


def check_citation_targets(
    question: str,
    answer_markdown: str,
    citations: list[Citation],
    originals: dict[str, str],
    siblings: dict[str, Siblings],
    anchors: dict[str, str],
) -> dict[tuple[int, int], set[int]]:
    """Improve same-parent anchors and return the invalid sentence–citation pairs.

    Scores still order candidate anchors. Here only an explicit tag or literal
    API path can invalidate a citation; general semantic support stays separate.
    """
    question_versions = release_versions(question)
    by_number = {citation.number: citation for citation in citations}
    checks: dict[int, list[tuple[tuple[int, int], str | None, set[str]]]] = defaultdict(list)
    for sentence in cited_sentences(answer_markdown):
        versions = release_versions(sentence.text)
        version = (
            next(iter(versions)) if len(versions) == 1 and versions == question_versions else None
        )
        plain = sentence.text.replace("**", "").replace("__", "").replace("`", "")
        paths = {(left or right).lstrip("/") for left, right in _ENDPOINT_PATH.findall(plain)}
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
            if required_version or paths:
                checks[number].append((sentence.key, required_version, paths))

    rejected: dict[tuple[int, int], set[int]] = defaultdict(set)
    for number, requirements in checks.items():
        hit = by_number[number].chunk_id
        block = siblings.get(hit)
        candidates = {hit: originals[hit]}
        if block:
            candidates.update(zip(block.chunk_ids, block.texts, strict=True))
        preferred = anchors.get(hit, hit)
        best_failures: list[tuple[int, int]] | None = None
        for candidate in dict.fromkeys((preferred, *candidates)):
            passage = candidates[candidate]
            passage_versions = release_versions(passage)
            passage_paths = {path.lstrip("/") for path in _PASSAGE_PATH.findall(passage)}
            passage_paths |= {_API_VERSION_PREFIX.sub("", path) for path in passage_paths}
            failures = [
                key
                for key, version, paths in requirements
                if (version and version not in passage_versions) or not paths <= passage_paths
            ]
            if best_failures is None or len(failures) < len(best_failures):
                best_failures = failures
                anchors[hit] = candidate
            if not failures:
                break
        for key in best_failures or ():
            rejected[key].add(number)
    return dict(rejected)
