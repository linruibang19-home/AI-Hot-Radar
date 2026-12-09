"""Run real retrieval and generation on frozen public excerpts in a disposable database."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import secrets
import socket
import subprocess
import sys
import tempfile
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import psycopg
import yaml
from dotenv import dotenv_values
from psycopg.conninfo import make_conninfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/ai-service/src"))

from ahr.processing.llm import LlmClient, LlmConfig  # noqa: E402
from ahr.rag.answer import ANSWER_PROMPT_VERSION  # noqa: E402
from ahr.rag.context import build_embedding_text  # noqa: E402
from ahr.rag.embeddings import EmbeddingClient, EmbeddingConfig  # noqa: E402
from ahr.rag.rerank import RerankClient, RerankConfig  # noqa: E402
from ahr.rag.service import answer_question  # noqa: E402

FIXTURES = ROOT / "data/golden/frozen-citations"
FREEZE = FIXTURES / "2026-12-08.yaml"
PRICE_ROLES = FIXTURES / "2026-12-08-price-roles.yaml"


def loopback_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


@contextmanager
def disposable_postgres() -> Iterator[str]:
    with tempfile.TemporaryDirectory(prefix="ahr-frozen-rag-") as directory:
        root = Path(directory)
        data = root / "pgdata"
        password = secrets.token_hex(24)
        password_file = root / "init-password"
        password_file.write_text(password + "\n", encoding="ascii")
        subprocess.run(
            [
                "initdb",
                "-D",
                str(data),
                "-U",
                "frozen",
                "--auth=scram-sha-256",
                f"--pwfile={password_file}",
                "--encoding=UTF8",
                "--no-locale",
            ],
            check=True,
            timeout=90,
            capture_output=True,
        )
        password_file.unlink()
        port = loopback_port()
        start = ["pg_ctl", "-D", str(data), "-w", "-t", "25"]
        conninfo = make_conninfo(
            host="127.0.0.1",
            port=port,
            dbname="postgres",
            user="frozen",
            password=password,
            connect_timeout=5,
        )
        try:
            subprocess.run(
                [
                    *start,
                    "-l",
                    str(root / "postgres.log"),
                    "-o",
                    f"-h 127.0.0.1 -p {port}",
                    "start",
                ],
                check=True,
                timeout=35,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            yield conninfo
        finally:
            if (data / "postmaster.pid").exists():
                subprocess.run(
                    [*start, "-m", "fast", "stop"], check=True, timeout=35, capture_output=True
                )


def provider_clients(path: Path) -> tuple[LlmClient, EmbeddingClient, RerankClient]:
    values = dotenv_values(path, interpolate=False)
    required = (
        "LLM_BASE_URL",
        "LLM_API_KEY",
        "LLM_MODEL",
        "EMBEDDING_BASE_URL",
        "EMBEDDING_API_KEY",
        "EMBEDDING_MODEL",
        "RERANKER_MODEL",
    )
    if missing := [name for name in required if not values.get(name)]:
        raise ValueError(f"Evaluation credentials missing: {', '.join(missing)}")
    config = {name: str(values[name]).strip() for name in required}
    for name in ("LLM_BASE_URL", "EMBEDDING_BASE_URL"):
        config[name] = config[name].rstrip("/")
    # This harness sends only frozen public source text to explicit official endpoints.
    if (
        config["LLM_BASE_URL"] not in {"https://api.deepseek.com", "https://api.deepseek.com/v1"}
        or config["EMBEDDING_BASE_URL"] != "https://api.siliconflow.cn/v1"
    ):
        raise ValueError("This evaluation expects official DeepSeek and SiliconFlow endpoints")
    return (
        LlmClient(
            LlmConfig(
                base_url=config["LLM_BASE_URL"],
                api_key=config["LLM_API_KEY"],
                model=config["LLM_MODEL"],
                temperature=0.0,
                max_attempts=1,
                total_timeout=70,
            )
        ),
        EmbeddingClient(
            EmbeddingConfig(
                base_url=config["EMBEDDING_BASE_URL"],
                api_key=config["EMBEDDING_API_KEY"],
                model=config["EMBEDDING_MODEL"],
                max_attempts=1,
            )
        ),
        RerankClient(
            RerankConfig(
                base_url=config["EMBEDDING_BASE_URL"],
                api_key=config["EMBEDDING_API_KEY"],
                model=config["RERANKER_MODEL"],
                max_attempts=1,
            )
        ),
    )


def checksum(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def migrations(connection: psycopg.Connection) -> None:
    def version(path: Path) -> tuple[int, ...]:
        return tuple(map(int, path.name.split("__", 1)[0][1:].split("_")))

    for path in sorted((ROOT / "database/migrations").glob("V*.sql"), key=version):
        connection.execute(path.read_text(encoding="utf-8"), prepare=False)
        connection.commit()


def seed(
    connection: psycopg.Connection,
    passages: dict[str, Any],
    asked_at: Any,
    vectors: list[list[float]],
    model: str,
) -> dict[str, str]:
    chunks = {}
    for (key, passage), vector in zip(passages.items(), vectors, strict=True):
        url, title, body = (passage[name] for name in ("url", "title", "text"))
        tier = passage.get("source_tier", "primary")
        source = f"frozen-{key}"
        item = uuid5(NAMESPACE_URL, f"fixture:{key}:item")
        revision = uuid5(NAMESPACE_URL, f"fixture:{key}:revision")
        chunk = uuid5(NAMESPACE_URL, f"fixture:{key}:chunk")
        chunks[key] = str(chunk)
        connection.execute(
            """INSERT INTO source
               (id, name, organization, source_group, region, source_tier, priority, profile,
                discovery_url, content_access, verification, config_version)
               VALUES (%s, %s, 'Frozen evaluation', 'documentation', 'global', %s,
                       'P1', 'docs_changelog', %s, 'official', 'verified', 'frozen-eval')""",
            (source, passage.get("publisher", title), tier, url),
        )
        connection.execute(
            """INSERT INTO content_item
               (id, source_id, canonical_url, canonical_url_hash, item_type, language, title,
                published_at, observed_at, current_revision_id, workflow_state, source_tier)
               VALUES (%s, %s, %s, %s, 'article', 'en', %s, %s, %s, %s, 'PUBLISHED', %s)""",
            (
                item,
                source,
                url,
                checksum(url),
                title,
                passage.get("published_at"),
                passage.get("observed_at", asked_at - timedelta(seconds=1)),
                revision,
                tier,
            ),
        )
        connection.execute(
            """INSERT INTO content_revision
               (id, content_item_id, revision_no, title, body_text, content_sha256,
                extraction_method, extraction_version, quality_score, quality_decision)
               VALUES (%s, %s, 1, %s, %s, %s, 'official_excerpt', 'frozen-eval', 1, 'ACCEPTED')""",
            (revision, item, title, body, checksum(body)),
        )
        connection.execute(
            """INSERT INTO content_chunk
               (id, content_revision_id, chunk_set_id, ordinal, body_text, token_count,
                embedding, embedding_model)
               VALUES (%s, %s, %s, 0, %s, %s, %s::vector, %s)""",
            (chunk, revision, revision, body, len(body.split()), str(vector), model),
        )
    connection.commit()
    return chunks


async def run(args: argparse.Namespace, conninfo: str) -> int:
    os.environ["DATABASE_URL"] = conninfo
    os.environ["REDIS_URL"] = "redis://127.0.0.1:1/0"
    logging.getLogger("ahr.rag.cache").setLevel(logging.ERROR)
    fixture = yaml.safe_load(FREEZE.read_text(encoding="utf-8"))
    supplemental = yaml.safe_load(PRICE_ROLES.read_text(encoding="utf-8"))
    asked_at = fixture["asked_at"]
    passages = fixture["passages"] | supplemental["passages"]
    cases = fixture["cases"] + supplemental["cases"]
    pair_passages = defaultdict(set)
    for case in cases:
        pair_passages[case["pair"]].update(case.get("available", case.get("retrieved", [])))
    # Reserve the supplemental output passage for the price-role cases.
    controls = set(fixture["passages"])
    requested = set(args.case)
    if requested - {case["id"] for case in cases}:
        raise ValueError("Unknown case ID")
    generation, embedding, reranker = provider_clients(args.env_file)
    with psycopg.connect(conninfo) as connection:
        migrations(connection)
        postgres, pgvector = connection.execute(
            "SELECT current_setting('server_version_num'), "
            "(SELECT extversion FROM pg_extension WHERE extname = 'vector')"
        ).fetchone()
        async with generation, embedding, reranker:
            vectors = await embedding.embed(
                [
                    build_embedding_text(
                        body_text=row["text"],
                        title=row["title"],
                        source_name=row["title"],
                        published_at=row.get("published_at"),
                    )
                    for row in passages.values()
                ]
            )
            chunks = seed(connection, passages, asked_at, vectors, embedding.model_name)
            passage_ids = {value: key for key, value in chunks.items()}
            item_ids = {str(uuid5(NAMESPACE_URL, f"fixture:{key}:item")): key for key in passages}
            with args.output.open("x", encoding="utf-8", newline="\n") as output:
                metadata = {
                    "run_id": args.run_id,
                    "asked_at": asked_at.isoformat(),
                    "generation": generation.model_name,
                    "embedding": embedding.model_name,
                    "reranker": reranker.model_name,
                    "answer_prompt": ANSWER_PROMPT_VERSION,
                    "postgres": postgres,
                    "pgvector": pgvector,
                    "source_sha256": checksum(FREEZE.read_text(encoding="utf-8")),
                    "price_roles_sha256": checksum(PRICE_ROLES.read_text(encoding="utf-8")),
                }
                output.write(json.dumps(metadata) + "\n")
                for case in cases:
                    if requested and case["id"] not in requested:
                        continue
                    available = set(case.get("available", case.get("retrieved", [])))
                    allowed = (controls - pair_passages[case["pair"]]) | available
                    connection.execute(
                        "UPDATE content_chunk SET is_active = id = ANY(%s::uuid[])",
                        ([chunks[key] for key in sorted(allowed)],),
                    )
                    connection.commit()
                    stages: dict[str, Any] = {}

                    async def report(
                        stage: str, detail: dict[str, Any], recorded: dict[str, Any] = stages
                    ) -> None:
                        recorded[stage] = detail

                    result = await answer_question(
                        case["question"],
                        embedder=embedding,
                        reranker=reranker,
                        llm=generation,
                        asked_at=asked_at,
                        persist=False,
                        bypass_cache=True,
                        corpus_cutoff=asked_at,
                        on_stage=report,
                    )
                    data = result.as_dict()
                    for citation in data["citations"]:
                        citation["passageId"] = passage_ids[citation["chunkId"]]
                    considered = [item_ids[str(row["itemId"])] for row in result.considered]
                    row = {
                        "case_id": case["id"],
                        "question": case["question"],
                        "allowed_passages": sorted(allowed),
                        "considered_passages": considered,
                        "answer": result.answer_markdown,
                        "citations": data["citations"],
                        "refused": result.refused,
                        "refusal_reason": result.refusal_reason,
                        "limitations": result.limitations,
                        "model": result.model,
                        "metrics": result.metrics,
                        "stages": stages,
                    }
                    output.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
                    output.flush()
                    print(
                        f"{case['id']}: {'refused' if result.refused else 'answered'}", flush=True
                    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--case", action="append", default=[])
    args = parser.parse_args()
    if args.output.exists():
        parser.error("--output must name a new file")
    try:
        with disposable_postgres() as connection:
            return asyncio.run(run(args, connection))
    except subprocess.CalledProcessError as error:
        print(
            f"Isolated PostgreSQL command failed: {error.cmd[0]} ({error.returncode})",
            file=sys.stderr,
        )
        if error.stderr:
            print(error.stderr.decode("utf-8", errors="replace")[-2000:], file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
