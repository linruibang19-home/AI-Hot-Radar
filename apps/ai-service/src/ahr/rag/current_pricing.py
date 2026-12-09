"""Validate DeepSeek's current model rates against the cited official tariff."""

from __future__ import annotations

import re
from collections.abc import Iterable
from decimal import Decimal
from urllib.parse import urlsplit

from ahr.rag.anchor import Siblings
from ahr.rag.answer import Citation
from ahr.rag.price_units import PriceRate, explicit_usd_rate, supported_price_roles
from ahr.rag.sentence_support import cited_sentences

_PRICE = re.compile(
    r"价格|价目|单价|定价|报价|费率|计费|降价|涨价|\bpric(?:e[ds]?|ing)\b|\btariffs?\b", re.I
)
_MONEY = re.compile(
    r"(?:[$¥￥]|\b(?:USD|CNY|RMB)\s+)\s*(?P<prefix>\d+(?:\.\d+)?)"
    r"|(?P<suffix>\d+(?:\.\d+)?)\s*(?:美元|人民币|元|\b(?:USD|CNY|RMB)\b)",
    re.I,
)
_HISTORICAL = re.compile(
    r"历史|当时|曾经|以前|旧版|发布时|首发|\bhistorical\b|\bat launch\b|\bused to\b"
    r"|\b20\d\d(?:[-/]\d{1,2}(?:[-/]\d{1,2})?|\s*年\s*\d{1,2}\s*月)",
    re.I,
)
_PRESENT = re.compile(r"最新|目前|现在|现行|当前|\b(?:current|latest|today)\b", re.I)
_PERIOD = re.compile(
    r"(?P<off_peak>空闲(?:时段)?|低谷(?:时段)?|\boff[- ]peak\b)|(?P<peak>高峰(?:时段)?|\bpeak\b)",
    re.I,
)
_MODEL = re.compile(r"(?<![a-z\d-])deepseek-[a-z\d][a-z\d.-]*[a-z\d](?![a-z\d-])", re.I)
_MILLION_TOKENS = re.compile(
    r"(?:\b1\s*m\b|\bmillion\b|百万)\s*(?:input\s+|output\s+)?tokens?(?![a-z])", re.I
)
_IMPLICIT_RATE = re.compile(
    r"(?:每\s*(?:百万|千|100\s*万|1\s*[mk])|\bper\s+(?:million|thousand|1\s*[mk]))"
    r"\s*(?:(?:输入|输出|input|output)\s*)?tokens?(?![a-z])[^。！？\n]{0,60}?\d+\.\d+",
    re.I,
)
_PRICING_PATHS = {"/quick_start/pricing", "/zh-cn/quick_start/pricing"}
PRICE_GAP = "本站证据中缺少可核验的 DeepSeek 官方现行模型价目，无法确认当前 API token 费率。"
CURRENT_PRICING_PROMPT = (
    "这个问题询问 DeepSeek 模型的现行 API 费率。先独立列出有证据的模型及版本，每句紧跟引用。"
    "如有官方模型价目，每一行写明 API 模型名、峰谷时段、每百万 token 的币种与计价类别，"
    "并引用该行原文。旧版报价、新闻转述、相对降幅、单项任务费用和 Search/Fetch 按次计费"
    "不能回答模型现价。缺价目时保留有引用的模型信息，在 limitations 说无法确认现价。"
)

# Keep the price-only phrase separate when an otherwise grounded model fact
# ends with an incidental reference to unchanged pricing.
_MODEL_PRICE_TAIL = re.compile(
    r"[，；,;]\s*(?:(?:API\s*调用方式与)?价格(?:与[^，；。！？\n\[]+)?(?:保持不变|相同|未变)"
    r"|(?:二者|两者|两款模型)(?:均|都)?采用峰谷分时(?:定价|计费))"
    r"(?=\s*\[(?:E)?\d+\])",
    re.I,
)

PriceKey = tuple[str, str, str]  # API model, billing period, currency


def current_deepseek_pricing(question: str) -> bool:
    lowered = question.casefold()
    return (
        "deepseek" in lowered
        and bool(_PRICE.search(question))
        and (not _HISTORICAL.search(question) or bool(_PRESENT.search(question)))
        and not (
            re.search(r"\b(?:search|fetch)\b|联网搜索|网页抓取|搜索\s*api", lowered)
            and not re.search(r"模型|\b(?:models?|tokens?)\b", lowered)
        )
    )


def strip_incidental_price_tail(markdown: str) -> str:
    return _MODEL_PRICE_TAIL.sub("", markdown)


def price_claim(text: str) -> bool:
    return bool(
        _PRICE.search(text)
        or _MONEY.search(text)
        or _IMPLICIT_RATE.search(text)
        or re.search(r"[€£]", text)
    )


def contains_price_amount(text: str) -> bool:
    return bool(_MONEY.search(text))


def _currency(match: re.Match[str]) -> str:
    return "USD" if re.search(r"[\u0024]|USD|美元", match[0], re.I) else "CNY"


def _quote(text: str) -> tuple[PriceKey, PriceRate] | None:
    models = set(_MODEL.findall(text.casefold()))
    periods = {match.lastgroup for match in _PERIOD.finditer(text)}
    plain = text.replace("**", "").replace("__", "").replace("`", "")
    amounts = list(_MONEY.finditer(plain))
    currencies = {_currency(match) for match in amounts}
    if len(models) != 1 or len(periods) != 1 or len(currencies) != 1 or re.search(r"[%％]", text):
        return None
    rate = explicit_usd_rate(_MONEY.sub(lambda m: "$" + (m["prefix"] or m["suffix"]), plain))
    if (
        rate is None
        or rate.tokens is None
        or len(rate.role_amounts) != len(amounts)
        or rate.amounts != {n for _, n in rate.role_amounts}
    ):
        return None
    period = next(iter(periods))
    assert period is not None
    return (next(iter(models)), period, next(iter(currencies))), rate


def _table_rows(text: str) -> Iterable[tuple[PriceKey, PriceRate]]:
    """Read model columns and the six token-price rows of the public tariff."""
    models: list[str] = []
    role: str | None = None
    for line in text.splitlines():
        if "|" not in line:
            if line.strip():
                models = []
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if cells[0].strip("* ").casefold() in {"model", "模型"}:
            models = _MODEL.findall(line.casefold())
            role = None
            continue
        period = _PERIOD.search(line)
        if not models or not period or len(cells) <= len(models):
            continue
        labels = " ".join(cells[: -len(models)]).casefold()
        if _MILLION_TOKENS.search(labels):
            if re.search(r"cache\s+miss|缓存未命中", labels):
                role = "input"
            elif re.search(r"cache\s+hit|缓存命中", labels):
                role = "cached_input"
            elif re.search(r"output|输出", labels):
                role = "output"
            else:
                role = None
        elif _PERIOD.sub("", labels).strip():
            role = None
        if not role:
            continue
        assert period.lastgroup is not None
        for model, cell in zip(models, cells[-len(models) :], strict=True):
            if match := _MONEY.fullmatch(cell):
                amount = Decimal(match["prefix"] or match["suffix"])
                yield (
                    (model, period.lastgroup, _currency(match)),
                    PriceRate(1_000_000, frozenset({amount}), frozenset({(role, amount)})),
                )


def _official_tariff(citation: Citation) -> bool:
    try:
        url = urlsplit(citation.canonical_url)
    except ValueError:
        return False
    return (
        citation.source_tier == "primary"
        and url.scheme == "https"
        and url.netloc == "api-docs.deepseek.com"
        and url.path.rstrip("/") in _PRICING_PATHS
    )


def reject_current_price_citations(
    markdown: str,
    citations: list[Citation],
    originals: dict[str, str],
    siblings: dict[str, Siblings],
    anchors: dict[str, str],
    already_rejected: dict[tuple[int, int], set[int]],
) -> tuple[dict[tuple[int, int], set[int]], bool]:
    """Price claims need matching model, period, currency, unit and role."""
    tariffs = {}
    for citation in citations:
        if not _official_tariff(citation):
            continue
        hit = citation.chunk_id
        anchor = anchors.get(hit, hit)
        passage = originals[hit]
        if anchor != hit and (block := siblings.get(hit)):
            passage = dict(zip(block.chunk_ids, block.texts, strict=True))[anchor]
        tariffs[citation.number] = [
            *_table_rows(passage),
            *(quote for line in passage.splitlines() if (quote := _quote(line)) is not None),
        ]

    rejected: dict[tuple[int, int], set[int]] = {}
    verified = False
    for sentence in cited_sentences(markdown):
        if not price_claim(sentence.text):
            continue
        quote = _quote(sentence.text)
        matching: set[int] = set()
        if quote:
            key, rate = quote
            for number in sentence.numbers:
                if number in already_rejected.get(sentence.key, set()):
                    continue
                pairs = {
                    pair
                    for other_key, original in tariffs.get(number, [])
                    if key == other_key
                    for pair in supported_price_roles(rate, original)
                }
                if rate.role_amounts <= pairs:
                    matching.add(number)
        verified |= bool(matching)
        if invalid := set(sentence.numbers) - matching:
            rejected[sentence.key] = invalid
    return rejected, verified
