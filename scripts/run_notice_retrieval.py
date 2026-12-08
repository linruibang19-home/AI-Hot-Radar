"""Replay official notice corrections with real retrieval in disposable PostgreSQL."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote
from uuid import NAMESPACE_URL, UUID, uuid5

import psycopg
import yaml
from run_frozen_rag import (
    FIXTURES,
    FREEZE,
    checksum,
    disposable_postgres,
    migrations,
    provider_clients,
    seed,
)

from ahr.config import get_settings  # noqa: E402
from ahr.rag import service  # noqa: E402
from ahr.rag.context import build_embedding_text  # noqa: E402
from ahr.rag.trace import RetrievalTrace  # noqa: E402

SUITES = (
    (
        "OpenAI",
        "2026-12-08-same-window-correction.yaml",
        (
            "present-despite-old-ranked-first",
            "before-correction-with-both-notices",
            "old-archive-only",
            "before-correction-original-missing",
        ),
    ),
    (
        "GitHub",
        "2026-12-08-github-runner-correction.yaml",
        (
            "github-data-residency-distractor",
            "github-before-correction",
            "github-current-original-only",
            "github-before-original-missing",
        ),
    ),
)


def item_id(key: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"fixture:{key}:item")


def seed_entities(
    connection: psycopg.Connection, passages: dict, publisher: str
) -> None:
    """Give the temporal channel the publisher entities it resolves in these questions."""
    entity_id = uuid5(NAMESPACE_URL, f"fixture:notice:publisher:{publisher}")
    connection.execute(
        "INSERT INTO entity (id, slug, name, entity_type) VALUES (%s, %s, %s, 'company')",
        (entity_id, f"eval-{publisher.casefold()}", publisher),
    )
    for key, passage in passages.items():
        if passage.get("publisher") == publisher:
            connection.execute(
                "INSERT INTO item_entity (content_item_id, entity_id, role) VALUES (%s, %s, 'subject')",
                (item_id(key), entity_id),
            )
    connection.commit()


async def run_case(case, suite, passages, chunks, embedding, reranker, generation):
    trace = RetrievalTrace()
    verified = []
    stages = {}
    passage_for_chunk = {value: key for key, value in chunks.items()}
    passage_for_item = {str(item_id(key)): key for key in chunks}
    resolve = service.resolve_notice

    def record_verification(question, candidates):
        verified.extend(
            passage_for_chunk[candidate.chunk_id] for candidate in candidates
        )
        return resolve(question, candidates)

    async def report(stage, detail):
        stages[stage] = detail

    # Observe the existing trace and the resolver's inputs without replacing any
    # channel, rank, source or publication decision.
    with (
        patch.object(service, "RetrievalTrace", return_value=trace),
        patch.object(service, "resolve_notice", side_effect=record_verification),
        patch.object(
            generation,
            "summarize",
            side_effect=AssertionError("The notice route should not generate"),
        ),
    ):
        answer = await service.answer_question(
            case["question"],
            embedder=embedding,
            reranker=reranker,
            llm=generation,
            asked_at=suite["asked_at"],
            persist=False,
            bypass_cache=True,
            on_stage=report,
        )
    expected = case["expects_citation"]
    targets = sorted(key for key in case["available"] if key != "data-residency-date")
    ranked = {
        passage_for_chunk[chunk]: {
            "channels": candidate.channels.split("+") if candidate.channels else [],
            "dense_rank": candidate.dense_rank,
            "sparse_rank": candidate.sparse_rank,
            "fused_rank": candidate.fused_rank,
            "rerank_rank": candidate.rerank_rank,
            "final_rank": candidate.final_rank,
        }
        for chunk, candidate in trace.candidates.items()
        if candidate.fused_rank is not None
    }
    missing_retrieval = sorted(set(targets) - ranked.keys())
    missing_verification = sorted((set(targets) & ranked.keys()) - set(verified))
    payload = answer.as_dict()
    citations = [
        {"passage": passage_for_chunk[c["chunkId"]], **c} for c in payload["citations"]
    ]
    final_evidence = [passage_for_item[str(row["itemId"])] for row in answer.considered]
    if expected:
        supported = (
            final_evidence == [expected]
            and [c["passage"] for c in citations] == [expected]
            and not answer.refused
            and re.findall(r"\d{4}-\d{2}-\d{2}", answer.answer_markdown)
            == [case["expects_date"]]
            and citations[0]["url"] == passages[expected]["url"]
            and citations[0]["excerpt"] == passages[expected]["text"]
        )
    else:
        supported = (
            answer.refused
            and not citations
            and not answer.answer_markdown
            and "证据不足" in (answer.refusal_reason or "")
        )
    window = answer.plan.time_range if answer.plan else None
    correct_window = bool(
        window and (window.start, window.end) == tuple(suite["window"])
    )
    return {
        "case": case["id"],
        "question": case["question"],
        "expected_citation": expected,
        "required_passages": targets,
        "retrieved": ranked,
        "verification_evidence": verified,
        "final_evidence": final_evidence,
        "missing_retrieval": missing_retrieval,
        "missing_before_verification": missing_verification,
        "wrong_selection_after_retrieval": not missing_retrieval
        and not missing_verification
        and not supported,
        "answer": answer.answer_markdown,
        "citations": citations,
        "refused": answer.refused,
        "refusal_reason": answer.refusal_reason,
        "correct_window": correct_window,
        "plan": payload["plan"],
        "reranker_degraded": "rerank" in answer.metrics["degraded"],
        "stages": stages,
    }


async def run(env_file: Path) -> dict:
    os.environ["REDIS_URL"] = "redis://127.0.0.1:1/0"
    logging.getLogger("ahr.rag.cache").setLevel(logging.ERROR)
    control_text = FREEZE.read_text(encoding="utf-8")
    controls = yaml.safe_load(control_text)["passages"]
    generation, embedding, reranker = provider_clients(env_file)
    results = {
        "task": "TASK-M4-018",
        "embedding": embedding.model_name,
        "reranker": reranker.model_name,
        "controls_sha256": checksum(control_text),
        "suites": [],
    }
    async with generation, embedding, reranker:
        for publisher, filename, case_ids in SUITES:
            source = FIXTURES / filename
            text = source.read_text(encoding="utf-8")
            suite = yaml.safe_load(text)
            cases = [case for case in suite["cases"] if case["id"] in case_ids]
            if {case["id"] for case in cases} != set(case_ids):
                raise ValueError(f"Case list does not match {filename}")
            keys = sorted({key for case in cases for key in case["available"]})
            passages = controls | {
                key: {**suite["passages"][key], "publisher": publisher} for key in keys
            }
            if "data-residency-date" in passages:
                # Give the independently seeded distractor its own locator in the same article.
                residency = passages["data-residency-date"]
                residency["url"] += ":~:text=" + quote(residency["text"], safe="")
            with (
                disposable_postgres() as conninfo,
                psycopg.connect(conninfo) as connection,
            ):
                os.environ["DATABASE_URL"] = conninfo
                get_settings.cache_clear()
                migrations(connection)
                postgres, pgvector = connection.execute(
                    "SELECT current_setting('server_version'), "
                    "(SELECT extversion FROM pg_extension WHERE extname = 'vector')"
                ).fetchone()
                vectors = await embedding.embed(
                    [
                        build_embedding_text(
                            body_text=row["text"],
                            title=row["title"],
                            source_name=row.get("publisher", row["title"]),
                            published_at=row.get("published_at"),
                        )
                        for row in passages.values()
                    ]
                )
                chunks = seed(
                    connection,
                    passages,
                    suite["asked_at"],
                    vectors,
                    embedding.model_name,
                )
                seed_entities(connection, passages, publisher)
                rows = []
                for case in cases:
                    active = [
                        chunks[key]
                        for key in sorted(set(controls) | set(case["available"]))
                    ]
                    connection.execute(
                        "UPDATE content_chunk SET is_active = id = ANY(%s::uuid[])",
                        (active,),
                    )
                    connection.commit()
                    row = await run_case(
                        case, suite, passages, chunks, embedding, reranker, generation
                    )
                    rows.append(row)
                    print(
                        f"{case['id']}: {row['refusal_reason'] or row['answer']}",
                        flush=True,
                    )
                results["suites"].append(
                    {
                        "publisher": publisher,
                        "fixture_sha256": checksum(text),
                        "postgres": postgres,
                        "pgvector": pgvector,
                        "passage_count": len(passages),
                        "cases": rows,
                    }
                )
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("--output must name a new file")
    results = asyncio.run(run(args.env_file))
    with args.output.open("x", encoding="utf-8", newline="\n") as output:
        output.write(
            json.dumps(results, ensure_ascii=False, indent=2, default=str) + "\n"
        )
    return int(
        any(
            row["missing_retrieval"]
            or row["missing_before_verification"]
            or row["wrong_selection_after_retrieval"]
            or not row["correct_window"]
            or row["reranker_degraded"]
            for suite in results["suites"]
            for row in suite["cases"]
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
