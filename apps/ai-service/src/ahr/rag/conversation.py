"""Follow-up questions, by rewriting them into standalone ones (Phase C).

Asked 「它的参数量呢？」 the system answered 「没有单一模型被明确指定为"它"」 — correctly,
because nothing carried the previous turn. `rag_query.conversation_id` has existed
since V001 and was written by nothing; every question was its own session.

**Rewriting, not history-stuffing.** The obvious implementation is to prepend the
transcript to the generation prompt, and it is the wrong one here: retrieval
happens *before* generation, so a prompt-level fix leaves the retriever searching
for 「它的参数量呢」 — a query with no content words, which the sparse channel drops
entirely and the dense channel matches to nothing in particular. The answer would
be assembled from whatever came back. This is the standard solution for the same
reason Perplexity and ChatGPT Search use it: the follow-up becomes a standalone
query first, and everything downstream is unchanged.

**Old answers are not evidence, and the rewriter is where that could break.**
`AHR-RAG-400` §11 is explicit: facts are re-retrieved every turn and a previous
answer must never be treated as a new fact. So the rewriter is given the previous
*questions* and the *titles* of what was cited — document titles are corpus
facts with a source behind them — and never the model's own prose. An antecedent
that exists only inside a generated sentence is one this deliberately cannot
resolve; inventing it back would be laundering an unverified claim into the next
query.

**Failure is silent and cheap.** No prior turns, a provider wobble, an empty or
suspiciously long rewrite — all fall back to the question as typed. A follow-up
answered without context is a worse answer; a follow-up that errors is no answer.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from ahr.processing.llm import LlmClient, LlmUnavailableError
from ahr.rag.cache import client as cache_client
from ahr.rag.cache import get_transcript, put_transcript
from ahr.rag.release_evidence import release_versions, single_release_version
from ahr.rag.retrieval import EntityMention, entity_mentions

logger = logging.getLogger(__name__)

REWRITE_PROMPT_VERSION = "rag-rewrite-v1"

# §11: the recent transcript, not the whole session. Enough to resolve a
# pronoun, short enough that the rewrite stays cheap and cannot drift into
# summarising a conversation nobody asked it to summarise.
MAX_TURNS = 6

# A rewrite far longer than the question is not a rewrite. Seen in prompt
# testing: the model occasionally answers the question instead of restating it,
# and a paragraph reaching the retriever would search for the model's guess.
MAX_REWRITE_RATIO = 6
MAX_REWRITE_CHARS = 300

SYSTEM_PROMPT = """你把追问改写成一个可以独立检索的问题。

规则：
1. 把代词（它、他们、这个、那个）和省略的主语替换成前文提到的具体名字。
2. 只补充前文里出现过的名字，不要引入前文没有的任何信息。
3. 如果这个问题本身已经完整、不依赖前文，原样输出。
4. 保留原问题的时间表达；如果新问题带了新的时间词，以新的为准。
5. 只输出改写后的问题本身，不要解释，不要加引号。"""


@dataclass(frozen=True)
class Turn:
    """One earlier exchange, reduced to what may safely inform a rewrite."""

    question: str
    cited_titles: tuple[str, ...]
    # The range this turn resolved, as ISO timestamps. Carried so a follow-up
    # that names no time can stay inside the window the conversation already
    # announced, instead of silently widening to the whole corpus under a
    # heading that still says 08-22 至 08-29.
    window: tuple[str, str] | None = None


_ORDINAL = re.compile(r"前者|后者|第[一二12][个款家项]")
_SINGULAR = re.compile(r"(?<!其)它(?!们|俩)|[这那](?:个(?!月|星期|礼拜|季度)|[款家项种])(?!些)")
_ELLIPTIC_TIME = re.compile(r"^那(?:上|下|本|这|最近|过去|今|昨)")
_VERSION_REFERENCE = re.compile(r"[这那](?:一|个)?版(?:本)?|[该此]版本")
_COLLECTIVE = re.compile(r"它们|它俩|两者|二者|双方|两款|两家")


@dataclass(frozen=True)
class EntityFollowup:
    question: str
    entity: EntityMention | None = None
    clarification: str | None = None
    release_version: str | None = None


_CLARIFY_VERSION = "你指的是哪个产品和版本？请提供名称和版本号。"


def resolve_entity_followup(
    connection: Any, question: str, turns: list[Turn]
) -> EntityFollowup | None:
    """Resolve a specific release or a reference to one entity in a comparison."""
    version_refs = _VERSION_REFERENCE.findall(question)
    named = entity_mentions(connection, question) if version_refs else []
    needs_version = bool(version_refs and not named and not release_versions(question))
    for anchor in reversed(turns):
        candidates = entity_mentions(connection, anchor.question)
        if candidates or (needs_version and release_versions(anchor.question)):
            break
    else:
        if needs_version:
            return EntityFollowup(question, clarification=_CLARIFY_VERSION)
        return None

    if needs_version:
        if len(candidates) > 1:
            return _clarify_entity(question, candidates)
        version = single_release_version(anchor.question)
        if not candidates or not version or len(version_refs) != 1:
            return EntityFollowup(question, clarification=_CLARIFY_VERSION)
        entity = candidates[0]
        # The entity table may only know the vendor. Keep the full product
        # name as written next to the version, e.g. "OpenAI Java SDK v4.119.0".
        version_start = anchor.question.index(version)
        entity_start = anchor.question.lower().rfind(entity.name.lower(), 0, version_start)
        subject = (
            anchor.question[entity_start : version_start + len(version)]
            if entity_start >= 0
            else f"{entity.name} v{version}"
        )
        return EntityFollowup(
            _VERSION_REFERENCE.sub(lambda _: subject, question),
            entity=entity,
            release_version=version,
        )

    if len(candidates) < 2:
        return None

    if not version_refs:
        named = entity_mentions(connection, question)
    if named:
        if len(named) != 1 or named[0] not in candidates:
            return None
        entity = named[0]
        previous = turns[-1].question
        if anchor is not turns[-1] and question.strip(" ？?。").lower() == entity.name.lower():
            if _SINGULAR.search(previous):
                question = _SINGULAR.sub(lambda _: entity.name, previous)
            elif _ELLIPTIC_TIME.search(previous):
                question = f"{entity.name} {previous[1:]}"
        return EntityFollowup(question, entity=entity)

    ordinals = _ORDINAL.findall(question)
    if ordinals:
        positions = {0 if word == "前者" or word[1] in "一1" else 1 for word in ordinals}
        if len(positions) > 1:
            return None
        if len(candidates) == 2 or not {"前者", "后者"}.intersection(ordinals):
            entity = candidates[next(iter(positions))]
            return EntityFollowup(_ORDINAL.sub(lambda _: entity.name, question), entity=entity)

    if ordinals or (
        not _COLLECTIVE.search(question)
        and (_SINGULAR.search(question) or _ELLIPTIC_TIME.search(question))
    ):
        return _clarify_entity(question, candidates)
    return None


def _clarify_entity(question: str, candidates: list[EntityMention]) -> EntityFollowup:
    choices = "、".join(f"「{candidate.name}」" for candidate in candidates)
    return EntityFollowup(
        question, clarification=f"你指的是 {choices} 中的哪一个？请回复明确的名称。"
    )


def load_turns(connection: Any, conversation_id: str, *, limit: int = MAX_TURNS) -> list[Turn]:
    """Recent turns of this conversation, oldest first.

    Answer text is deliberately not selected. The titles come from
    `content_item`, so everything handed to the rewriter is something the corpus
    says rather than something the model said.

    The *rewritten* form of each earlier question is preferred where one exists
    (`retrieval_plan.question`), because that is the one carrying the resolved
    names. A chain of follow-ups — 「它呢」 then 「那它的价格呢」 — is only
    resolvable if the middle turn contributes the name rather than the pronoun
    it was typed as.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT COALESCE(q.retrieval_plan->>'question', q.question),
                   q.retrieval_plan->'time_range'->>'from',
                   q.retrieval_plan->'time_range'->>'to',
                   COALESCE(
                       array_agg(DISTINCT COALESCE(ci.zh_title, ci.title))
                           FILTER (WHERE ci.id IS NOT NULL),
                       '{}'
                   )
              FROM rag_query q
              LEFT JOIN rag_citation c ON c.rag_query_id = q.id
              LEFT JOIN content_chunk ch ON ch.id = c.content_chunk_id
              LEFT JOIN content_revision cr ON cr.id = ch.content_revision_id
              LEFT JOIN content_item ci ON ci.id = cr.content_item_id
             WHERE q.conversation_id = %s::uuid
             GROUP BY q.id, q.completed_at
             ORDER BY q.completed_at DESC NULLS LAST
             LIMIT %s
            """,
            (conversation_id, limit),
        )
        rows = cursor.fetchall()

    return [
        Turn(
            question=str(row[0]),
            cited_titles=tuple(str(t) for t in (row[3] or [])[:3]),
            window=(row[1], row[2]) if row[1] and row[2] else None,
        )
        for row in reversed(rows)
    ]


async def turns_for(connection: Any, conversation_id: str, *, limit: int = MAX_TURNS) -> list[Turn]:
    """The same turns as `load_turns`, through Redis when it has them.

    Every follow-up ran that five-table join to recover at most six short
    strings, on the request path, before retrieval could start. The transcript
    is the one piece of per-thread state that is read on every turn and changes
    exactly once per turn, which is what makes it worth a cache when the answer
    body is not.

    **Postgres stays the source of truth.** A cold or flushed Redis costs one
    query, never a wrong answer; the worst a stale entry can do is rewrite a
    pronoun against a transcript missing its newest line, which degrades to the
    question as typed. That is the same failure the rewriter already handles
    when the provider is down, so it needs no new behaviour — which is why the
    transcript is cacheable and the evidence behind an answer is not.
    """
    cached = await get_transcript(cache_client(), conversation_id)
    if cached is not None:
        return [
            Turn(
                question=str(row.get("question", "")),
                cited_titles=tuple(str(t) for t in row.get("citedTitles") or ()),
                window=(
                    (str(row["window"][0]), str(row["window"][1])) if row.get("window") else None
                ),
            )
            for row in cached
        ][-limit:]

    turns = load_turns(connection, conversation_id, limit=limit)
    await put_transcript(cache_client(), conversation_id, [_as_row(t) for t in turns])
    return turns


def _as_row(turn: Turn) -> dict[str, Any]:
    return {
        "question": turn.question,
        "citedTitles": list(turn.cited_titles),
        "window": list(turn.window) if turn.window else None,
    }


async def remember(
    conversation_id: str, prior: list[Turn], latest: Turn, *, limit: int = MAX_TURNS
) -> None:
    """Extend a thread's cached transcript with the turn that just completed.

    Called after the answer is committed, so the cache never claims a turn the
    database does not have. The reverse — database ahead of cache — is the safe
    direction: the next read finds a transcript one turn short, which is a
    slightly worse rewrite, not a wrong one.
    """
    await put_transcript(
        cache_client(), conversation_id, [_as_row(t) for t in (*prior, latest)][-limit:]
    )


def _transcript(turns: list[Turn]) -> str:
    lines: list[str] = []
    for index, turn in enumerate(turns, start=1):
        lines.append(f"第 {index} 轮提问：{turn.question}")
        if turn.cited_titles:
            lines.append(f"  当时引用的文档标题：{'；'.join(turn.cited_titles)}")
    return "\n".join(lines)


def _acceptable(question: str, rewritten: str) -> bool:
    """Whether the rewrite is a restatement rather than something else.

    A rewrite is supposed to be roughly the question with its pronouns filled
    in. Anything much longer is the model having answered instead, and letting
    that reach the retriever would search for its guess.
    """
    if not rewritten:
        return False
    if len(rewritten) > MAX_REWRITE_CHARS:
        return False
    return len(rewritten) <= max(MAX_REWRITE_CHARS, len(question) * MAX_REWRITE_RATIO)


async def rewrite(
    llm: LlmClient,
    question: str,
    turns: list[Turn],
) -> tuple[str, bool]:
    """Return a standalone question, and whether it was actually rewritten.

    The flag matters to the page: a reader whose follow-up was understood as
    something else needs to see what it became, the same way the resolved time
    window is shown rather than merely applied.
    """
    if not turns:
        return question, False

    try:
        raw, _usage = await llm.summarize(
            system_prompt=SYSTEM_PROMPT,
            user_prompt=f"{_transcript(turns)}\n\n本轮提问：{question}\n\n改写后的问题：",
        )
    except LlmUnavailableError as exc:
        logger.warning("rewrite unavailable, using the question as typed: %s", exc)
        return question, False

    rewritten = raw.strip().strip('"').strip("「」")
    if not _acceptable(question, rewritten):
        logger.warning("rewrite rejected (%d chars), using the question as typed", len(rewritten))
        return question, False

    return rewritten, rewritten != question
