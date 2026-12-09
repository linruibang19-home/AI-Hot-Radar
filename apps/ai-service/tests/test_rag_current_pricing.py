"""Offline acceptance of DeepSeek's current-model and tariff question."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
import yaml
from test_rag_frozen_citations import replay

from ahr.rag import service
from ahr.rag.current_pricing import PRICE_GAP, current_deepseek_pricing
from ahr.rag.sentence_support import cited_sentences

_FIXTURE = Path(__file__).resolve().parents[3] / "data/golden/frozen-citations"
_DATA = yaml.safe_load(
    (_FIXTURE / "2026-12-09-deepseek-current-pricing.yaml").read_text(encoding="utf-8")
)
QUESTION = "DeepSeek 最新模型有哪些？价格呢？"
MODELS = "current-models"
PRICING = "current-pricing"
HISTORICAL = "historical-price"
UPDATE = "october-update"
MODEL_LINE = "当前两款模型为 DeepSeek-V4.1-Flash-1017 和 DeepSeek-V4-Pro-0813"
OLD_QUOTE = "具体单价：V4 Flash 每百万 token 缓存未命中输入 $0.14、输出 $0.28"
UPDATE_LINE = "DeepSeek-V4.1-Flash-1017 已更新，API 调用方式与价格保持不变"
PASSAGES = _DATA["passages"]

# Row/column projection of the official zh-CN model tariff, including the
# continuation rows that inherit a billing category from the preceding row.
CN_TARIFF = {
    "title": "DeepSeek API 模型 & 价格",
    "url": "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/",
    "text": (
        "| 模型 | deepseek-flash | deepseek-v4-pro |\n"
        "| 价格 | 百万tokens输入（缓存命中） | 空闲时段 | 0.02元 | 0.15元 |\n"
        "| 高峰时段 | 0.04元 | 0.30元 |\n"
        "| 百万tokens输入（缓存未命中） | 空闲时段 | 1元 | 4.5元 |\n"
        "| 高峰时段 | 2元 | 9.0元 |\n"
        "| 百万tokens输出 | 空闲时段 | 4元 | 13.5元 |\n"
        "| 高峰时段 | 8元 | 27.0元 |"
    ),
}


def price_line(model: str, period: str, rates: tuple[str, str, str]) -> str:
    hit, miss, output = rates
    return (
        f"{model} {period}每百万 token 的缓存命中输入价为 {hit}，"
        f"缓存未命中输入价为 {miss}，输出价为 {output}"
    )


USD_RATES = [
    ("deepseek-flash", "高峰", ("$0.006", "$0.30", "$1.20")),
    ("deepseek-flash", "低谷", ("$0.003", "$0.15", "$0.60")),
    ("deepseek-v4-pro", "高峰", ("$0.044", "$1.32", "$3.96")),
    ("deepseek-v4-pro", "低谷", ("$0.022", "$0.66", "$1.98")),
]
CNY_RATES = [
    ("deepseek-flash", "高峰", ("0.04 元", "2 元", "8 元")),
    ("deepseek-flash", "低谷", ("0.02 元", "1 元", "4 元")),
    ("deepseek-v4-pro", "高峰", ("0.30 元", "9 元", "27 元")),
    ("deepseek-v4-pro", "低谷", ("0.15 元", "4.5 元", "13.5 元")),
]


@pytest.mark.parametrize("currency", [None, "USD", "CNY"], ids=["missing-price", "usd", "cny"])
async def test_current_rates_keep_only_supported_model_and_price_claims(
    monkeypatch: pytest.MonkeyPatch, currency: str | None
) -> None:
    passages = PASSAGES if currency != "CNY" else PASSAGES | {PRICING: CN_TARIFF}
    expected_rates = (
        [price_line(*row) for row in (CNY_RATES if currency == "CNY" else USD_RATES)]
        if currency
        else []
    )
    drafts = [
        (f"{MODEL_LINE}，二者均采用峰谷分时定价", [MODELS]),
        (UPDATE_LINE, [UPDATE]),
        (OLD_QUOTE, [HISTORICAL]),
        ("V4 Flash 每百万输入 token 0.14、输出 0.28", [HISTORICAL]),
    ]
    if currency:
        drafts.extend((line, [PRICING]) for line in expected_rates)
        chosen_rates = CNY_RATES if currency == "CNY" else USD_RATES
        model, period, (hit, miss, output) = chosen_rates[0]
        valid_rate_amounts = (hit, miss, output)
        lost_scope = [
            price_line(model, period, (miss, hit, output)),  # exchanged billing columns
            price_line(model, "低谷", valid_rate_amounts),  # exchanged billing periods
            price_line("deepseek-v4-pro", period, valid_rate_amounts),  # exchanged models
            price_line(model, period, valid_rate_amounts).replace("每百万 token", "每千 token"),
            "Search API 的当前价格是每千次 $0.75",
        ]
        drafts.extend((line, [PRICING]) for line in lost_scope)
        # An official model document plus the old price paragraph is not a
        # joint citation for a current rate.
        drafts.append((OLD_QUOTE, [PRICING, HISTORICAL]))
    case = {
        "question": QUESTION,
        "retrieved": _DATA["cases"]["with-pricing" if currency else "without-pricing"],
        "drafts": drafts,
    }
    answer = await replay(monkeypatch, case, passages)
    assert not answer.refused
    by_number = {citation.number: citation for citation in answer.citations}
    actual = {
        sentence.text.rstrip("。"): {by_number[number].chunk_id for number in sentence.numbers}
        for sentence in cited_sentences(answer.answer_markdown)
    }
    expected = {MODEL_LINE: {MODELS}, UPDATE_LINE.split("，")[0]: {UPDATE}}
    expected.update({line: {PRICING} for line in expected_rates})
    assert actual == expected
    assert (PRICE_GAP in answer.limitations) is (currency is None)
    assert answer.metrics["current_pricing"]["verified"] is bool(currency)
    assert all(
        "$0.14" not in c.claim_text and "$0.28" not in c.claim_text for c in answer.citations
    )
    for citation in answer.citations:
        assert citation.canonical_url == passages[citation.chunk_id]["url"]
        assert citation.excerpt == passages[citation.chunk_id]["text"].strip()


async def test_explicitly_historical_question_can_cite_old_rates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer = await replay(
        monkeypatch,
        {
            "question": "DeepSeek 旧版 V4 Flash 发布时的价格是多少？",
            "retrieved": [HISTORICAL],
            "draft": OLD_QUOTE,
        },
        PASSAGES,
    )
    assert not answer.refused
    assert "$0.14" in answer.answer_markdown
    assert answer.citations[0].chunk_id == HISTORICAL
    assert "current_pricing" not in answer.metrics


async def test_current_tariff_uses_fresh_corpus_and_separate_exact_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus = Mock(return_value="snapshot")
    lookup = AsyncMock(return_value=None)
    exact = AsyncMock(return_value=None)
    monkeypatch.setattr(service, "corpus_fingerprint", corpus)
    monkeypatch.setattr(service, "deepseek_tariff_fingerprint", Mock(return_value="tariff"))
    monkeypatch.setattr(service, "cache_client", Mock())
    monkeypatch.setattr(service, "get_answer", exact)
    monkeypatch.setattr(service, "get_embedding", AsyncMock(return_value=[0.1]))
    monkeypatch.setattr(service, "record", AsyncMock())
    monkeypatch.setattr(service, "semantic_lookup", lookup)
    arguments = dict(embedder=Mock(), asked_at=_DATA["asked_at"], report=AsyncMock())
    connection = Mock()
    _, current = await service._from_cache(connection, QUESTION, **arguments)
    corpus.assert_called_once_with(connection, freshness_required=True)
    lookup.assert_not_awaited()
    monkeypatch.setattr(service, "current_deepseek_pricing", lambda _: False)
    _, prior = await service._from_cache(connection, QUESTION, **arguments)
    assert current.key != prior.key
    lookup.assert_awaited_once()
    assert [call.args[1] for call in exact.await_args_list] == [current.key, prior.key]


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        (QUESTION, True),
        ("DeepSeek 搜索 API 的价格？", False),
        ("DeepSeek 2026 年 8 月的价格是多少？", False),
        ("DeepSeek 目前的报价和旧版有何差异？", True),
        ("OpenAI 最新模型和价格呢？", False),
    ],
)
def test_current_price_scope(question: str, expected: bool) -> None:
    assert current_deepseek_pricing(question) is expected
