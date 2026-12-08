"""Compare the sparse SQL stages on a disposable restore of a verified backup."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import statistics
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from time import perf_counter
from types import ModuleType, SimpleNamespace

import psycopg
import yaml
from replay_deepseek_pricing import FIXTURE
from run_frozen_rag import ROOT, disposable_postgres, migrations

from ahr.rag import retrieval  # noqa: E402

TABLES = {"source", "content_item", "content_revision", "content_chunk", "entity"}
BASELINE = "0c5317251d49845091268550131e97ae74ce3da9"


def restore_corpus(backup: Path, conninfo: str) -> None:
    expected = backup.with_suffix(".dump.sha256").read_text(encoding="utf-8").split()[0]
    with backup.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != expected.lower():
            raise ValueError("Backup SHA-256 mismatch")
    entries = subprocess.check_output(
        ["pg_restore", "--list", str(backup)], timeout=30
    ).decode()
    selected = [
        line
        for line in entries.splitlines()
        if (match := re.search(r"TABLE DATA public (\S+) ", line))
        and match[1] in TABLES
    ]
    if len(selected) != len(TABLES):
        raise ValueError(
            "The requested corpus tables are not all present in the backup"
        )
    with psycopg.connect(conninfo) as connection:
        migrations(connection)
        connection.execute(
            "DROP INDEX IF EXISTS idx_chunk_embedding, idx_content_chunk_active_embedding"
        )
    with tempfile.TemporaryDirectory(prefix="ahr-sparse-toc-") as directory:
        toc = Path(directory) / "restore.list"
        toc.write_text("\n".join(selected) + "\n", encoding="ascii")
        subprocess.run(
            [
                "pg_restore",
                "--data-only",
                "--disable-triggers",
                "--exit-on-error",
                "--no-owner",
                "--no-privileges",
                "--use-list",
                str(toc),
                "-d",
                conninfo,
                str(backup),
            ],
            check=True,
            timeout=480,
            capture_output=True,
        )


class TimedConnection:
    def __init__(self, connection: psycopg.Connection):
        self.connection = connection
        self.samples: dict[str, list[float]] = {}

    @contextmanager
    def cursor(self):
        with self.connection.cursor() as cursor:
            execute = cursor.execute

            # Check the statement prefix so comments or inner count calls don't
            # count as additional rounds through PostgreSQL.
            def timed_execute(sql, *args, **kwargs):
                query = sql.lstrip()
                if query.startswith("SELECT count(*) FROM content_chunk"):
                    label = "active_count"
                elif query.startswith("WITH terms AS"):
                    label = "term_frequency"
                elif query.startswith("WITH term AS MATERIALIZED"):
                    label = "match_and_rank"
                else:
                    label = "entity_tokens"
                started = perf_counter()
                result = execute(sql, *args, **kwargs)
                self.samples.setdefault(label, []).append(
                    (perf_counter() - started) * 1000
                )
                return result

            yield SimpleNamespace(
                execute=timed_execute,
                fetchone=cursor.fetchone,
                fetchall=cursor.fetchall,
            )


def baseline_module() -> ModuleType:
    source = subprocess.check_output(
        [
            "git",
            "show",
            f"{BASELINE}:apps/ai-service/src/ahr/rag/retrieval.py",
        ],
        cwd=ROOT,
        timeout=10,
    )
    module = ModuleType("ahr.rag._sparse_baseline")
    module.__package__ = "ahr.rag"
    sys.modules[module.__name__] = module
    exec(compile(source, f"{BASELINE}:retrieval.py", "exec"), module.__dict__)
    return module


def measure(connection: psycopg.Connection, question: str) -> dict:
    prior = baseline_module()
    entities = retrieval.resolve_query_entities(connection, question)
    aliases = retrieval.expand_vendor_aliases(connection, entities)
    names = retrieval.entity_names(connection, entities)
    modes = {"before": prior.sparse_search, "after": retrieval.sparse_search}
    results: dict[str, list] = {key: [] for key in modes}
    expected = None
    for iteration in range(6):
        # Alternate the order so neither implementation always gets a warmer cache.
        for label in modes if iteration % 2 == 0 else reversed(modes):
            timed = TimedConnection(connection)
            started = perf_counter()
            hits = modes[label](
                timed, question, extra_terms=aliases, entity_terms=names
            )
            elapsed = (perf_counter() - started) * 1000
            signature = [(hit.chunk_id, hit.score) for hit in hits]
            if expected is None:
                expected = signature
            if signature != expected:
                raise ValueError(f"Candidate order or score changed in {label}")
            if iteration:
                results[label].append(
                    {
                        "total_ms": round(elapsed, 3),
                        "stages_ms": {
                            key: [round(value, 3) for value in values]
                            for key, values in timed.samples.items()
                        },
                    }
                )
    return {
        "question": question,
        "baseline": BASELINE,
        "active_chunks": connection.execute(
            "SELECT count(*) FROM content_chunk WHERE is_active"
        ).fetchone()[0],
        "candidates": len(expected or []),
        "order_and_scores_identical": True,
        "median_ms": {
            key: round(statistics.median(row["total_ms"] for row in rows), 3)
            for key, rows in results.items()
        },
        "runs": results,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backup", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    question = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))["question"]
    with disposable_postgres() as conninfo:
        restore_corpus(args.backup, conninfo)
        with psycopg.connect(conninfo) as connection:
            connection.execute("ANALYZE")
            connection.commit()
            result = measure(connection, question)
    with args.output.open("x", encoding="utf-8", newline="\n") as file:
        json.dump(result, file, ensure_ascii=False, indent=2)
    print(json.dumps(result["median_ms"]))
