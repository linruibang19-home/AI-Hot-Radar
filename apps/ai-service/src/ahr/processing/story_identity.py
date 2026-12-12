"""Allocate existing Story identities after clustering, without changing scores."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True)
class PreviousStory:
    id: UUID
    anchor: UUID | None
    first_seen: datetime
    members: frozenset[UUID]


def match_stories(
    previous: list[PreviousStory], groups: list[frozenset[UUID]]
) -> tuple[dict[int, PreviousStory], dict[UUID, UUID | None]]:
    """Each old identity can follow only one branch of a split.

    Return the winning row per new group and a surviving content anchor per
    displaced identity. An empty branch has no reliable redirect target.
    """
    owner = {item: i for i, members in enumerate(groups) for item in members}
    claims: dict[int, list[tuple[PreviousStory, int, UUID]]] = {}
    retired: dict[UUID, UUID | None] = {}
    for old in previous:
        overlap = Counter(owner[item] for item in old.members if item in owner)
        if not overlap:
            retired[old.id] = None
            continue
        if old.anchor is not None and old.anchor in old.members and old.anchor in owner:
            anchor = old.anchor
            target = owner[anchor]
        else:
            target = min(overlap, key=lambda i: (-overlap[i], min(groups[i])))
            anchor = min(old.members & groups[target])
        claims.setdefault(target, []).append((old, overlap[target], anchor))

    winners: dict[int, PreviousStory] = {}
    for target, candidates in claims.items():
        candidates.sort(key=lambda row: (-row[1], row[0].first_seen, row[0].id))
        winners[target] = candidates[0][0]
        for old, _, anchor in candidates[1:]:
            retired[old.id] = anchor
    return winners, retired
