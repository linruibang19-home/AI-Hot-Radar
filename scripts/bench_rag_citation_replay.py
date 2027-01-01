"""P6-D archived replay, CPU timings only. Pass cd35286 answer.py with AI Service src on PYTHONPATH.

Checks sentence attachment in a fixed published body with empty claims, without
inventing evidence. It does not attempt to score the truth of those claims.
"""

from __future__ import annotations

import json
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from bench_rag_numeric_snapshot import RUNS, archived, read_baseline

from ahr.rag import answer
from ahr.rag.sentence_support import cited_sentences

MARKER = re.compile(r"\[(\d+)\]")


def normalized(text):
    return re.sub(r"[\s*_。？！？!?、,，\x60#>\-]+", "", text)


def compare(base):
    frozen = json.loads((RUNS / "m4-rag-eval-GEN-NUMAUDIT-20260924.json").read_text("utf-8"))
    counts = Counter()
    archived(base, counts, defaultdict(list))
    samples = defaultdict(list)
    for i in range(7):
        for row in frozen["questions"]:
            if not row.get("answer_markdown") or row["refused"]:
                continue
            prose = row["answer_markdown"]
            markers = list(map(int, MARKER.findall(prose)))
            if not markers:
                continue
            assert 0 < min(markers) <= max(markers) <= row["citations"]
            model = MARKER.sub(r"[E\1]", prose)
            ev = [
                answer.Evidence(n, str(n), str(n), "", "", "", None, "", "")
                for n in range(1, 1 + row["citations"])
            ]
            local = defaultdict(set)
            for sentence in cited_sentences(prose):
                for number in sentence.numbers:
                    local[number].add(normalized(sentence.text))
            pair = {}
            versions = [("before", base), ("after", answer)]
            for name, mod in versions[::-1] if i % 2 else versions:
                started = time.perf_counter_ns()
                body, refs, dangling, _ = mod.bind_citations(model, [], ev)
                elapsed = (time.perf_counter_ns() - started) / 1e3
                samples[name].append(elapsed)
                assert not dangling and not mod.check_invariants(body, refs, ev, refused=False)
                assert not mod.bind_citations(model, [], [])[1]
                record = [c.chunk_id for c in refs]
                pair[name] = body, record
                if i == 0:
                    counts[name + "_refs"] += len(refs)
                    for c in refs:
                        n = int(c.chunk_id)
                        claim = normalized(c.claim_text)
                        counts[name + "_empty"] += int(not claim)
                        counts[name + "_local"] += int(bool(claim) and claim in local[n])
            assert pair["before"] == pair["after"]
            if i == 0:
                counts["answers_with_inline_refs"] += 1
    assert counts["answers_with_inline_refs"] == 89
    assert counts["after_refs"] == counts["before_refs"] == counts["after_local"] == 303
    assert counts["after_empty"] == 0
    return {
        "rounds": 7,
        "counts": dict(counts),
        "median_bind_us": {
            name: round(statistics.median(values), 2) for name, values in samples.items()
        },
    }


if __name__ == "__main__":
    print(json.dumps(compare(read_baseline(Path(sys.argv[1])))))
