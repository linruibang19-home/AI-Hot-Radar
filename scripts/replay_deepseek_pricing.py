"""Check whether the current-model answer changes when the official tariff is present."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
from decimal import Decimal
from pathlib import Path

import psycopg
import yaml
from run_frozen_rag import (
    FIXTURES,
    FREEZE,
    disposable_postgres,
    migrations,
    provider_clients,
    seed,
)

from ahr.rag.context import build_embedding_text  # noqa: E402
from ahr.rag.service import answer_question  # noqa: E402

FIXTURE = FIXTURES / "2026-12-09-deepseek-current-pricing.yaml"
PRICE_PATTERN = re.compile(
    r"(?:[$¥￥]\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*(?:美元|美金|元|USD))",
    re.IGNORECASE,
)


def amounts(text: str) -> set[Decimal]:
    return {Decimal(before or after) for before, after in PRICE_PATTERN.findall(text)}


async def run(env_file: Path, output: Path) -> int:
    fixture = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    controls = yaml.safe_load(FREEZE.read_text(encoding="utf-8"))["passages"]
    passages = controls | fixture["passages"]
    expected_prices = amounts(fixture["passages"]["current-pricing"]["text"])
    llm, embedder, reranker = provider_clients(env_file)
    report = {"question": fixture["question"], "model": llm.model_name, "rows": []}
    with disposable_postgres() as conninfo, psycopg.connect(conninfo) as connection:
        os.environ["DATABASE_URL"] = conninfo
        os.environ["REDIS_URL"] = "redis://127.0.0.1:1/0"
        logging.getLogger("ahr.rag.cache").setLevel(logging.ERROR)
        migrations(connection)
        async with llm, embedder, reranker:
            vectors = await embedder.embed(
                [
                    build_embedding_text(
                        body_text=passage["text"],
                        title=passage["title"],
                        source_name=passage.get("publisher", passage["title"]),
                        published_at=passage.get("published_at"),
                    )
                    for passage in passages.values()
                ]
            )
            chunks = seed(
                connection, passages, fixture["asked_at"], vectors, embedder.model_name
            )
            for case, available in fixture["cases"].items():
                active = [chunks[key] for key in [*controls, *available]]
                connection.execute(
                    "UPDATE content_chunk SET is_active = id = ANY(%s::uuid[])",
                    (active,),
                )
                connection.commit()
                answer = await answer_question(
                    fixture["question"],
                    embedder=embedder,
                    reranker=reranker,
                    llm=llm,
                    asked_at=fixture["asked_at"],
                    persist=False,
                    bypass_cache=True,
                )
                payload = answer.as_dict()
                citations = payload["citations"]
                cited_chunks = {c["chunkId"] for c in citations}
                has_models = chunks["current-models"] in cited_chunks and all(
                    name in answer.answer_markdown.lower()
                    for name in ("deepseek-flash", "deepseek-v4-pro")
                )
                quoted_prices = amounts(answer.answer_markdown)
                has_price = (
                    chunks["current-pricing"] in cited_chunks
                    and quoted_prices == expected_prices
                )
                gap = " ".join(answer.limitations) + " " + answer.answer_markdown
                price_missing = bool(
                    re.search(r"(?:价格|价目|单价|费率|费表)", gap)
                ) and bool(
                    re.search(r"(?:不足|未提供|未找到|无法|缺少|没有|未列|缺乏)", gap)
                )
                # A missing quote must not turn old announcement wording into a numerical rate.
                passed = (
                    not answer.refused
                    and has_models
                    and (
                        has_price
                        if case == "with-pricing"
                        else price_missing and not quoted_prices
                    )
                )
                report["rows"].append(
                    {
                        "case": case,
                        "passed": passed,
                        "answer": answer.answer_markdown,
                        "limitations": answer.limitations,
                        "citations": citations,
                        "metrics": answer.metrics,
                        "refused": answer.refused,
                    }
                )
                print(f"{case}: {'PASS' if passed else 'FAIL'}", flush=True)
    with output.open("x", encoding="utf-8", newline="\n") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)
    return int(not all(row["passed"] for row in report["rows"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args.env_file, args.output)))
