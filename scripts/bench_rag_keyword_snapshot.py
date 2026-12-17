"""Compare two sparse_search implementations on one read-only isolated snapshot.
Use a private copy of the production backup. Never serialize question text or excerpts.
Run with the AI Service src on PYTHONPATH, PG* supplied by the local verifier,
and the path of the checked-out baseline's retrieval.py as the only argument.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

import psycopg
import yaml

from ahr.rag import retrieval as current
from ahr.rag.planner import plan

ROOT = Path(__file__).resolve().parents[1]


def cases(conn):
    seen = set()
    for key, p, m in conn.execute(
        """SELECT id, retrieval_plan, metrics FROM rag_query
           WHERE metrics#>>'{stages_ms,sparse}' IS NOT NULL AND retrieval_plan ? 'question'
           ORDER BY (metrics#>>'{stages_ms,sparse}')::integer DESC, id"""
    ):
        q, t = p["question"], p.get("time_range")
        window = None
        if t and p["freshness_required"]:
            window = (datetime.fromisoformat(t["from"]), datetime.fromisoformat(t["to"]))
        aliases = m.get("aliases") or []
        pub = bool(t and t.get("basis") == "published_time")
        signature = (q, window, pub, tuple(aliases))
        if signature in seen:
            continue
        seen.add(signature)
        yield str(key)[:8], q, window, aliases, pub, m["stages_ms"]["sparse"]

    for path in sorted((ROOT / "data/golden").glob("*.yaml")):
        for row in yaml.safe_load(path.read_text("utf-8"))["questions"]:
            q = row["question"]
            moment = row["asked_at"]
            if isinstance(moment, str):
                moment = datetime.fromisoformat(moment)
            p = plan(q, asked_at=moment)
            t = p.time_range
            window = (t.start, t.end) if t and p.freshness_required else None
            aliases = current.expand_vendor_aliases(conn, current.resolve_query_entities(conn, q))
            yield row["id"], q, window, aliases, bool(t and t.basis == "published_time"), None


class Timed:
    def __init__(self, conn):
        self.conn = conn
        self.stages = {}

    def cursor(self):
        return self

    def __enter__(self):
        self.cur = self.conn.cursor()
        return self

    def __exit__(self, *args):
        self.cur.close()

    def execute(self, sql, params=()):
        stage = (
            "rank"
            if "matched AS" in sql
            else "df"
            if "WITH terms AS" in sql
            else "count"
            if "count(*)" in sql
            else "entity"
        )
        start = time.perf_counter()
        self.cur.execute(sql, params)
        self.stages[stage] = round(1000 * (time.perf_counter() - start), 3)

    def fetchall(self):
        return self.cur.fetchall()

    def fetchone(self):
        return self.cur.fetchone()


def compare(conn, baseline):
    assert conn.info.host == "127.0.0.1"
    assert conn.execute("show transaction_read_only").fetchone()[0] == "on"
    summary = []
    for index, (key, q, window, aliases, pub, orig) in enumerate(cases(conn)):
        terms = current.entity_names(conn, current.resolve_query_entities(conn, q)) + aliases
        row = {"id": key, "recorded_ms": orig, "window": bool(window)}
        hits = {}
        versions = [("before", baseline), ("after", current)]
        for version, module in versions[::-1] if index % 2 else versions:
            timed = Timed(conn)
            start = time.perf_counter()
            results = module.sparse_search(
                timed, q, extra_terms=aliases, entity_terms=terms, window=window, published_only=pub
            )
            timed.stages["total"] = round(1000 * (time.perf_counter() - start), 3)
            hits[version] = [vars(hit) for hit in results]
            row[version] = timed.stages
        row["same"] = hits["after"] == hits["before"]
        row["size"] = len(hits["after"])
        for version in ("before", "after"):
            row[version]["hash"] = hashlib.sha256(
                json.dumps(hits[version], sort_keys=True).encode()
            ).hexdigest()
        print(json.dumps(row), flush=True)
        summary.append(row)
    for version in ("before", "after"):
        print(version, statistics.median(r[version]["total"] for r in summary), file=sys.stderr)
    assert len([r for r in summary if r["id"].startswith("RAG-GOLD-")]) == 90
    assert all(r["same"] for r in summary)


def load_baseline(path):
    spec = importlib.util.spec_from_file_location("baseline_retrieval", path)
    assert spec and spec.loader
    baseline = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = baseline
    spec.loader.exec_module(baseline)
    return baseline


if __name__ == "__main__":
    with psycopg.connect(
        host="127.0.0.1",
        connect_timeout=5,
        options="-c default_transaction_read_only=on -c statement_timeout=45000",
        prepare_threshold=None,
    ) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        compare(db, load_baseline(sys.argv[1]))
