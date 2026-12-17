"""Replay saved public answers and inject one wrong quantity at a time, offline.

As in bench_rag_keyword_snapshot.py, supply a loopback snapshot through PG*
and pass the baseline answer.py. Never output prompts, evidence or identifiers.
Reported byte counts are compact JSON, not provider tokens or network timings.
"""

from __future__ import annotations

import importlib.util
import json
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import psycopg

from ahr.rag import answer, service

RUNS = Path(__file__).resolve().parents[1] / "data/eval-runs"
MARKER = re.compile(r"\[(\d+)\]")
VALUE = re.compile(r"(?<![\d.])\d+(?:\.\d+)?\s*(?:%|％|倍|秒|分钟|小时|美元|GB|MB)")
SENTINEL = "918273645"


def read_baseline(path):
    spec = importlib.util.spec_from_file_location("baseline_answer", path)
    assert spec and spec.loader
    baseline = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = baseline
    spec.loader.exec_module(baseline)
    return baseline


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def original_passages(db):
    lookup = defaultdict(list)
    for q, number, chunk, item, title, name, tier, published, url, text in db.execute(
        """SELECT c.rag_query_id::text, c.citation_no, ch.id::text, ci.id::text,
                  COALESCE(ci.zh_title, ci.title), s.name, s.source_tier, ci.published_at,
                  ci.canonical_url, ch.body_text
             FROM rag_citation c JOIN content_chunk ch ON ch.id=c.content_chunk_id
             JOIN content_revision cr ON cr.id=ch.content_revision_id
             JOIN content_item ci ON ci.id=cr.content_item_id
             JOIN source s ON s.id=ci.source_id ORDER BY 1,2"""
    ):
        lookup[q].append(
            answer.Evidence(number, chunk, item, title, name, tier, published, url, text)
        )
    return lookup


def corrected_cases(body, evidence):
    """Known-answer faults, not fresh model responses. Only source-backed quantities."""
    for value in dict.fromkeys(VALUE.findall(body)):
        if body.count(value) != 1:
            continue
        old = re.sub(r"\d+(?:\.\d+)?", SENTINEL, value, count=1)
        if old in body:
            continue
        draft = {"answer_markdown": body.replace(value, old), "limitations": []}
        edits = [{"old": old, "new": value}]
        # Select by literal presence in the original passage behind its marker.
        sentence = next(
            m.group() for m in answer._EDIT_SENTENCE.finditer(body) if value in m.group()
        )
        ids = set(answer._CITATION_RE.findall(sentence))
        if not any(str(e.number) in ids and value in e.text for e in evidence):
            continue
        draft["claims"] = answer._inline_audit_claims(draft["answer_markdown"])
        yield draft, {"verdict": "edit", "edits": edits}


def replay(db, baseline):
    assert db.info.host == "127.0.0.1"
    assert db.execute("show transaction_read_only").fetchone()[0] == "on"
    originals = original_passages(db)
    counts = Counter()
    samples = defaultdict(list)
    for row in db.execute(service._CONVERSATION_SELECT + " GROUP BY q.id ORDER BY q.id").fetchall():
        shown = service._as_conversation(row)
        ev = originals[row[0]]
        assert shown["refused"] == (row[3] == "REFUSED")
        counts["history"] += 1
        if shown["refused"]:
            counts["refused"] += 1
            counts["hidden_old_drafts"] += bool(row[2])
            assert not shown["answerMarkdown"] and not ev
            continue
        if row[5].get("route") in ("corpus_stats", "clarification"):
            assert not ev and shown["answerMarkdown"]
            counts[row[5]["route"]] += 1
            continue
        assert ev and shown["answerMarkdown"] == answer.public_evidence_text(row[2])
        assert MARKER.findall(row[2]) == MARKER.findall(shown["answerMarkdown"])
        seen = set(map(int, MARKER.findall(row[2])))
        assert seen <= {e.number for e in ev}
        counts["legacy_without_inline"] += not seen
        for c, e in zip(shown["citations"], ev, strict=True):
            assert (c["number"], c["itemId"], c["url"]) == (
                e.number,
                e.content_item_id,
                e.canonical_url,
            )
            assert c["excerpt"] and c["excerpt"] == e.text[: service.EXCERPT_CHARS].strip(" ")
            counts["source_links"] += 1
        body = MARKER.sub(r"[E\1]", row[2])
        old = baseline.needs_numeric_relation_audit(body)
        new = answer.needs_numeric_relation_audit(body)
        counts["additional_triggers"] += new and not old
        counts["removed_triggers"] += old and not new
        if not new:
            continue
        for draft, edit in corrected_cases(body, ev):
            ref = {
                "answer_markdown": body,
                "claims": answer._inline_audit_claims(body),
                "limitations": [],
            }
            expected = None
            versions = [("before", baseline, ref), ("after", answer, edit)]
            for name, module, message in versions[::-1] if counts["pairs"] % 2 else versions:
                start = time.perf_counter_ns()
                prompt = module.build_numeric_audit_prompt(row[1], draft, ev)
                elapsed = time.perf_counter_ns() - start
                samples[name + "_prompt_us"].append(elapsed / 1000)
                samples[name + "_input_bytes"].append(
                    len((module.NUMERIC_AUDIT_SYSTEM_PROMPT + prompt).encode())
                )
                raw = dump(message)
                samples[name + "_output_bytes"].append(len(raw.encode()))
                start = time.perf_counter_ns()
                candidate = module.parse_numeric_audit_output(raw)
                assert candidate
                if name == "after":
                    candidate = module.apply_numeric_edits(draft, candidate["edits"], ev)
                assert candidate and candidate["answer_markdown"] == body
                assert not module.has_unsafe_percentage_currency_mix(body)
                bound, citations, problems, _ = module.bind_citations(body, candidate["claims"], ev)
                assert not problems and not module.check_invariants(
                    bound, citations, ev, refused=False
                )
                samples[name + "_check_bind_us"].append((time.perf_counter_ns() - start) / 1000)
                result = (
                    bound,
                    [(c.number, c.chunk_id, c.canonical_url, c.claim_text) for c in citations],
                )
                if expected is not None:
                    assert expected == result
                expected = result
            assert answer.apply_numeric_edits(draft, edit["edits"], []) is None
            assert not answer.bind_citations(body, ref["claims"], [])[1]
            counts["pairs"] += 1
    assert (
        counts["pairs"] > 0
        and counts["source_links"] == db.execute("SELECT count(*) FROM rag_citation").fetchone()[0]
    )
    return counts, samples


def archived(baseline, counts, samples):
    frozen = json.loads((RUNS / "m4-rag-eval-GEN-NUMAUDIT-20260924.json").read_text("utf-8"))
    for row in frozen["questions"]:
        body = row["answer_markdown"] or ""
        assert MARKER.findall(body) == MARKER.findall(answer.public_evidence_text(body))
        counts["golden_saved"] += 1
    for path in sorted(RUNS.glob("audit-ab-*-20260924.json")):
        for case in json.loads(path.read_text("utf-8")):
            for k in ("old_raw", "new_raw"):
                raw = case[k]
                current = answer.parse_numeric_audit_output(raw)
                assert current and current == baseline.parse_numeric_audit_output(raw)
                counts["archived_replies"] += 1
                if k == "new_raw" and current.get("answer_markdown"):
                    compact = dump({**current, "claims": []})
                    rebuilt = answer.parse_numeric_audit_output(compact)
                    assert rebuilt and rebuilt["claims"]
                    assert rebuilt["answer_markdown"] == current["answer_markdown"]
                    assert rebuilt["limitations"] == current["limitations"]
                    samples["archived_full_bytes"].append(len(dump(current).encode()))
                    samples["archived_compact_bytes"].append(len(compact.encode()))
    assert counts["golden_saved"] == 90 and counts["archived_replies"] == 72


if __name__ == "__main__":
    before = read_baseline(sys.argv[1])
    with psycopg.connect(
        host="127.0.0.1",
        connect_timeout=5,
        options="-c default_transaction_read_only=on -c statement_timeout=30000",
    ) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        results, metrics = replay(conn, before)
    archived(before, results, metrics)
    print(
        json.dumps(
            {
                "counts": results,
                "metrics": {
                    key: {
                        "n": len(values),
                        "median": round(statistics.median(values), 3),
                        "total": round(sum(values), 3),
                    }
                    for key, values in metrics.items()
                },
            }
        )
    )
