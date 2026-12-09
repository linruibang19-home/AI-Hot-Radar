"""RAG publication replay with frozen official passages and hand-checked anchors."""

from __future__ import annotations

import json
from collections import Counter
from itertools import permutations
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
import yaml

from ahr.processing.llm import TokenUsage
from ahr.rag import service
from ahr.rag.planner import plan
from ahr.rag.retrieval import ChunkHit
from ahr.rag.sentence_support import cited_sentences

FIXTURE = Path(__file__).resolve().parents[3] / "data/golden/frozen-citations/2026-12-08.yaml"
SUITE = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
PASSAGES = SUITE["passages"]
CASES = SUITE["cases"]
PRICE_ROLES = yaml.safe_load(FIXTURE.with_name("2026-12-08-price-roles.yaml").read_text("utf-8"))
PRICE_PASSAGES = PASSAGES | PRICE_ROLES["passages"]


def test_frozen_cases_are_balanced_and_refer_to_available_original_passages() -> None:
    assert len({case["id"] for case in CASES}) == len(CASES)
    counts = Counter((case["category"], bool(case["expected_passages"])) for case in CASES)
    assert counts == {
        (category, answerable): 2
        for category in ("joint", "unit", "bilingual")
        for answerable in (True, False)
    }
    pairs = Counter((case["pair"], bool(case["expected_passages"])) for case in CASES)
    assert set(pairs.values()) == {1} and len(pairs) == len(CASES)
    assert {p for pair, _ in pairs for p in ((pair, True), (pair, False))} == set(pairs)
    for case in CASES:
        assert case["retrieved"] and set(case["retrieved"]) <= PASSAGES.keys()
        assert set(case["expected_passages"]) <= set(case["retrieved"])


async def replay(
    monkeypatch: pytest.MonkeyPatch, case: dict, passages: dict = PASSAGES
) -> service.Answer:
    passage_ids = case["retrieved"]
    asked_at = SUITE["asked_at"]
    question = case["question"]
    connection = MagicMock()
    connection.__enter__.return_value = connection
    cursor = connection.cursor.return_value.__enter__.return_value

    def execute(sql: str, parameters: tuple) -> None:
        rows = [(key, passages[key]) for key in parameters[-1]]
        if "left(body_text" in sql:
            cursor.fetchall.return_value = [(key, row["text"]) for key, row in rows]
        elif "s.repository" in sql:
            cursor.fetchall.return_value = [
                (key, key, None, row["url"], row.get("source_tier", "primary"), None, row["url"])
                for key, row in rows
            ]
        else:
            assert "ch.body_text" in sql
            cursor.fetchall.return_value = [
                (
                    key,
                    key,
                    row["text"],
                    row["title"],
                    row["title"],
                    row.get("source_tier", "primary"),
                    row.get("published_at"),
                    row["url"],
                    None,
                    1,
                    asked_at,
                )
                for key, row in rows
            ]

    cursor.execute.side_effect = execute
    monkeypatch.setattr(service.psycopg, "connect", Mock(return_value=connection))
    monkeypatch.setattr(service, "get_settings", lambda: SimpleNamespace(database_url="fixture"))
    monkeypatch.setattr(service, "_record_answer_usage", Mock())
    monkeypatch.setattr(service, "expand_parent", Mock(return_value=None))
    monkeypatch.setattr(
        service,
        "_from_cache",
        AsyncMock(return_value=(None, service._CacheState(key="frozen", fingerprint=SUITE["id"]))),
    )
    hits = [
        ChunkHit(
            key,
            key,
            1.0,
            passages[key]["title"],
            "Frozen evidence",
            key,
            passages[key].get("source_tier", "primary"),
        )
        for key in passage_ids
    ]
    monkeypatch.setattr(
        service,
        "retrieve",
        AsyncMock(return_value=(hits, plan(question, asked_at=asked_at), {"stages_ms": {}})),
    )

    async def summarize(*, user_prompt: str, **_kwargs) -> tuple[str, TokenUsage]:
        for key, row in passages.items():
            excerpt = json.dumps(row["text"], ensure_ascii=False)[1:-1]
            assert (excerpt in user_prompt) is (key in passage_ids)
        # Freeze an overconfident judge too. This exercises the server's
        # deterministic checks even when every model signal says "supported".
        if "候选答案 JSON：" in user_prompt:
            return '{"verdict":"ok"}', TokenUsage()
        drafts = case.get("drafts") or [(case["draft"], passage_ids)]
        claims = []
        lines = []
        for claim, cited_passages in drafts:
            ids = [f"E{passage_ids.index(key) + 1}" for key in cited_passages]
            markers = "".join(f"[{label}]" for label in ids)
            claims.append({"text": claim, "evidence_ids": ids})
            lines.append(f"{claim} {markers}。")
        return (
            json.dumps(
                {"answer_markdown": "\n".join(lines), "claims": claims},
                ensure_ascii=False,
            ),
            TokenUsage(),
        )

    async def rank(_query: str, documents: list[str], *, top_n: int):
        return [(index, 0.95) for index in range(min(top_n, len(documents)))]

    return await service.answer_question(
        question,
        embedder=Mock(),
        reranker=Mock(rerank=AsyncMock(side_effect=rank)),
        llm=Mock(
            model_name="offline-fixture",
            model_config_version=1,
            summarize=AsyncMock(side_effect=summarize),
        ),
        asked_at=asked_at,
        persist=False,
    )


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
async def test_frozen_publication(case: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    answer = await replay(monkeypatch, case)
    expected = set(case["expected_passages"])
    citations = {citation.number: citation for citation in answer.citations}
    supported = [
        (
            sentence.text.rstrip("。"),
            {citations[number].chunk_id for number in sentence.numbers},
        )
        for sentence in cited_sentences(answer.answer_markdown)
    ]
    missed_block = (not expected and (not answer.refused or bool(answer.citations))) or any(
        claim != case["draft"] or passages != expected for claim, passages in supported
    )
    false_refusal = bool(expected) and answer.refused
    missing_claim = bool(expected) and not supported
    result = {
        "case_id": case["id"],
        "missed_block": missed_block,
        "false_refusal": false_refusal,
        "missing_claim": missing_claim,
        "refusal_cause": answer.metrics.get("refusal_cause"),
        "cited_passages": [citation.chunk_id for citation in answer.citations],
    }
    print(json.dumps(result, ensure_ascii=False))
    assert not missed_block and not false_refusal and not missing_claim, result
    if not expected:
        assert not answer.answer_markdown and answer.refusal_reason
    for citation in answer.citations:
        assert citation.canonical_url == PASSAGES[citation.chunk_id]["url"]
        assert citation.excerpt == PASSAGES[citation.chunk_id]["text"]


PRICE_CASE = next(case for case in PRICE_ROLES["cases"] if case["id"] == "PRICE-ROLES-ALL")
ROLE_PASSAGES = PRICE_CASE["expected_passages"]
INPUT, CACHED, OUTPUT = ROLE_PASSAGES
TABLE = "gpt41-price-table"
# A header and the GPT-4.1 row projected from the official launch table.
PRICE_PASSAGES[TABLE] = {
    **PASSAGES[INPUT],
    "text": "(Prices are per 1M tokens) | Input | Cached input | Output\n"
    "gpt-4.1 | $2.00 | $0.50 | $8.00",
}
OFFICIAL_AMOUNTS = tuple(
    PRICE_CASE["expected_claims"][role] for role in ("input", "cached_input", "output")
)


def price_list(amounts: tuple[str, ...]) -> str:
    input_amount, cached_amount, output_amount = amounts
    return (
        f"GPT-4.1 每百万 token 的普通输入价为 ${input_amount}，"
        f"缓存输入价为 ${cached_amount}，输出价为 ${output_amount}"
    )


@pytest.mark.parametrize("amounts", tuple(permutations(OFFICIAL_AMOUNTS)))
async def test_same_unit_price_role_permutations(
    amounts: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = price_list(amounts)
    expected = [(draft, ROLE_PASSAGES)] if amounts == OFFICIAL_AMOUNTS else []
    await check_price_publication(monkeypatch, [(draft, ROLE_PASSAGES)], expected)


@pytest.mark.parametrize(
    ("drafts", "kept"),
    [
        ([("GPT-4.1 output costs $8.00 per million tokens", [OUTPUT])], [(0, [OUTPUT])]),
        (
            [("$0.50 指的是 GPT-4.1 的缓存输入价格（每 100 万 token），而不是输出价格", [CACHED])],
            [(0, [CACHED])],
        ),
        ([("$0.50 指的是 GPT-4.1 的输出价格（每 100 万 token）", [CACHED])], []),
        ([("GPT-4.1 每百万输出 token 为 $0.50", [CACHED])], []),
        ([(price_list(OFFICIAL_AMOUNTS), [TABLE])], [(0, [TABLE])]),
        ([(price_list(("8.00", "0.50", "2.00")), [TABLE])], []),
        ([("GPT-4.1 每百万 token 的输出价为 $8.00", [CACHED, OUTPUT])], [(0, [OUTPUT])]),
        ([("GPT-4.1 每百万 token 的输出价为 $0.50", [CACHED])], []),
        ([("GPT-4.1 每百万 token 的输出价为 $8.00", [CACHED])], []),
        (
            [
                ("GPT-4.1 每百万 token 的普通输入价为 $2.00", [INPUT]),
                ("GPT-4.1 每百万 token 的缓存输入价为 $8.00", [CACHED]),
                ("GPT-4.1 每百万 token 的输出价为 $0.50", [OUTPUT]),
            ],
            [(0, [INPUT])],
        ),
    ],
    ids=[
        "english-correct",
        "zh-price-first-correction",
        "zh-price-first-wrong-role",
        "zh-role-in-unit-wrong",
        "official-table-correct",
        "official-table-swapped",
        "drop-unrelated-price-citation",
        "wrong-role-and-value",
        "correct-value-wrong-citation",
        "keep-supported-sentence",
    ],
)
async def test_same_unit_price_role_citations(
    drafts: list[tuple[str, list[str]]],
    kept: list[tuple[int, list[str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await check_price_publication(
        monkeypatch, drafts, [(drafts[index][0], ids) for index, ids in kept]
    )


async def check_price_publication(
    monkeypatch: pytest.MonkeyPatch,
    drafts: list[tuple[str, list[str]]],
    expected: list[tuple[str, list[str]]],
) -> None:
    retrieved = [TABLE] if any(TABLE in ids for _, ids in drafts) else ROLE_PASSAGES
    answer = await replay(
        monkeypatch,
        {"question": PRICE_CASE["question"], "retrieved": retrieved, "drafts": drafts},
        PRICE_PASSAGES,
    )
    citations = {citation.number: citation for citation in answer.citations}
    actual = [
        (
            sentence.text.rstrip("。"),
            frozenset(citations[number].chunk_id for number in sentence.numbers),
        )
        for sentence in cited_sentences(answer.answer_markdown)
    ]
    expected_pairs = [(claim, frozenset(ids)) for claim, ids in expected]
    missed_block = any(pair not in expected_pairs for pair in actual)
    false_refusal = bool(expected) and answer.refused
    missing_claim = any(pair not in actual for pair in expected_pairs)
    result = {
        "missed_block": missed_block,
        "false_refusal": false_refusal,
        "missing_claim": missing_claim,
        "refused": answer.refused,
        "cited_passages": [citation.chunk_id for citation in answer.citations],
    }
    print(json.dumps(result, ensure_ascii=False))
    assert not missed_block and not false_refusal and not missing_claim, result
    assert answer.refused is (not expected)
    if not expected:
        assert not answer.answer_markdown and not answer.citations
    for citation in answer.citations:
        assert citation.canonical_url == PRICE_PASSAGES[citation.chunk_id]["url"]
        assert citation.excerpt == PRICE_PASSAGES[citation.chunk_id]["text"]
