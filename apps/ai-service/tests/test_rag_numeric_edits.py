"""Adversarial boundaries for the numeric audit and private evidence labels (ADR-0061)."""

import pytest

from ahr.rag.answer import (
    Evidence,
    apply_numeric_edits,
    bind_citations,
    build_numeric_audit_prompt,
    needs_numeric_relation_audit,
    parse_numeric_audit_output,
    public_evidence_text,
)


def _source(n: int, text: str) -> Evidence:
    return Evidence(n, f"chunk{n}", "item", "title", "author", "primary", None, "url", text)


EVIDENCE = [_source(1, "耗时从 11 分钟降至 2 分钟"), _source(2, "得分升至 26%")]


@pytest.mark.parametrize(
    "text",
    [
        "从 11 分钟降至约 2 分钟[E1]。",
        "每次从 50 秒缩短到 2 秒。",
        "时间从约 11 分钟到 2 分钟。",
        "延迟 1.2s → 300ms。",
        "耗时由 12 s 降低到 9 s。",
        "得分从 0.42 升至 0.68。",
        "Duration dropped from 11 min to 2 min.",
    ],
)
def test_missed_comparisons(text: str) -> None:
    assert needs_numeric_relation_audit(text)


def test_evidence_labels_do_not_create_numbers_or_citations() -> None:
    assert not needs_numeric_relation_audit("2026-12-10 至 2026-12-17，V4 上调价格[E1]。")
    assert not needs_numeric_relation_audit("默认端口变更（8080 → 9931）[E1]。")
    assert not needs_numeric_relation_audit("Qwen3.6-27B 支持扩展至约 100 万 token [E2]。")
    assert not needs_numeric_relation_audit("E3 将该指标降至 2 分钟[E1][E3]。")
    assert not needs_numeric_relation_audit("耗时降至 2 分钟 [1]。")
    assert (
        public_evidence_text("Xeon E3-1230 和 E5 将于明日上市") == "Xeon E3-1230 和 E5 将于明日上市"
    )
    body, citations, _, notes = bind_citations(
        "据E2所述，E1 将该对照称为测试[E2]。",
        [{"text": "E1 将这组结果称为测试", "evidence_ids": ["E2"]}],
        EVIDENCE,
        limitations=["据E2介绍尚无其他测试。"],
    )
    assert body == "据该来源所述，该来源将该对照称为测试[1]。"
    assert len(citations) == 1 and citations[0].chunk_id == "chunk2"
    assert citations[0].claim_text == "该来源将这组结果称为测试"
    assert notes == ["据该来源介绍尚无其他测试。"]


def test_two_local_corrections_are_grounded_and_simultaneous() -> None:
    draft = {
        "answer_markdown": "耗时从 11 分钟降至 3 分钟[E1]。得分升至 22%。[E2]",
        "limitations": ["保留缺口"],
        "claims": [{"text": "旧声明"}],
    }
    prompt = build_numeric_audit_prompt("问", draft, EVIDENCE)
    assert "旧声明" not in prompt and "保留缺口" in prompt
    assert all(source.text in prompt for source in EVIDENCE)
    updated = apply_numeric_edits(
        draft, [{"old": "22%", "new": "26%"}, {"old": "3 分钟", "new": "2 分钟"}], EVIDENCE
    )
    assert updated
    assert updated["answer_markdown"] == "耗时从 11 分钟降至 2 分钟[E1]。得分升至 26%。[E2]"
    assert updated["claims"] == [
        {"text": "耗时从 11 分钟降至 2 分钟。", "evidence_ids": ["E1"]},
        {"text": "得分升至 26%。", "evidence_ids": ["E2"]},
    ]
    assert draft["answer_markdown"].endswith("22%。[E2]")
    assert updated["limitations"] == draft["limitations"]


@pytest.mark.parametrize(
    "raw",
    [
        '{"verdict":"edit","edits":[]}',
        '{"verdict":"ok","verdict":"ok"}',
        '{"verdict":"ok","answer_markdown":"张冠李戴"}',
        '{"verdict":"edit","edits":[{"old":"3","new":"2[E1]"}]}',
        '{"verdict":"edit","edits":[{"old":"3","new":"2","other":1}]}',
        '{"verdict":"edit","edits":[{"old":"3","new":"2","new":"1"}]}',
        '{"verdict":"edit","edits":[{"old":"3美元","new":"2元"}]}',
        '{"verdict":"edit","edits":[{"old":"3","new":"2\\n"}]}',
        '{"verdict":"edit","edits":[{"old":3,"new":2}]}',
        '{"verdict":"edit","edits":[{"old":"3","new":"3"}]}',
    ],
)
def test_reject_nonconforming_reply(raw: str) -> None:
    assert parse_numeric_audit_output(raw) is None


@pytest.mark.parametrize(
    ("text", "old", "new"),
    [
        ("3 分钟[E1]，3 分钟[E1]", "3", "2"),
        ("13 分钟[E1]", "3", "2"),
        ("1.3 分钟[E1]", "3", "2"),
        ("3 分钟。其他信息[E1]", "3", "2"),
        ("3 小时[E1]", "3", "2"),
        ("3 分钟[E4]", "3", "2"),
        ("3 分钟[E1]", "3", "12"),
        ("3 分钟[E1]", "3", "1"),
        ("3%[E1]。得分另见[E2]", "3", "26"),
        ("3%[E1]", "3", "2"),
        ("https://example.org/3 [E1]", "3", "2"),
        ("E3 另有数据[E1]", "3", "2"),
        ("内容[E1]", "1", "2"),
    ],
)
def test_no_ambiguous_cross_source_or_partial_edits(text: str, old: str, new: str) -> None:
    assert (
        apply_numeric_edits({"answer_markdown": text}, [{"old": old, "new": new}], EVIDENCE) is None
    )


def test_reject_overlaps() -> None:
    changes = [{"old": "3 分钟", "new": "2 分钟"}, {"old": "3", "new": "2"}]
    assert apply_numeric_edits({"answer_markdown": "3 分钟[E1]"}, changes, EVIDENCE) is None


def test_compact_rewrite_derives_the_corrected_claim_not_the_old_draft() -> None:
    raw = (
        '{"answer_markdown":"时间缩短到 2 分钟。[E1]", "claims":[], "limitations":["缺少独立评测"]}'
    )
    parsed = parse_numeric_audit_output(raw)
    assert parsed and parsed["claims"] == [{"text": "时间缩短到 2 分钟。", "evidence_ids": ["E1"]}]
    assert parsed["limitations"] == ["缺少独立评测"]
