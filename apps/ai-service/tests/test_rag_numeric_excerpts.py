"""P6-D: shared references in an unchanged parent, including the historical read path."""

from unittest.mock import MagicMock

from ahr.rag import parent, service
from ahr.rag.answer import MAX_PARENT_CHARS
from ahr.rag.excerpts import focus_excerpt, numeric_targets
from ahr.rag.retrieval import EXCERPT_CHARS

MINUTES = "平均耗时从约 11 分钟降至约 2 分钟。"
PROJECTS = "社区清单收录77个项目和演示，其中64项涉及机器人操作。"
BODY = "任务从**11分钟**降到**2分钟**。[1] 还有 77 个项目，其中 64 项涉及操作 [1]。"
FIRST = "背景。" * 100 + MINUTES + "说明。" * 150
SECOND = "更多说明。" * 70 + PROJECTS + "余文。" * 100
DEFAULT = FIRST[:EXCERPT_CHARS]


def test_shared_marker_shows_both_numeric_passages_without_conflating_them() -> None:
    text = FIRST + "\n\n" + SECOND
    excerpt = focus_excerpt(text, numeric_targets(BODY)[1], DEFAULT)
    assert excerpt == MINUTES + " … " + PROJECTS
    assert len(excerpt) <= EXCERPT_CHARS
    assert all(part in text for part in excerpt.split(" … "))


def test_no_matching_on_partial_numbers_other_units_or_invisible_neighbours() -> None:
    targets = numeric_targets("共有77个项目，其中64项相关 [1]。")[1]
    for other in (
        "177个项目，其中64项涉及机器人操作。",
        "77次测试，64项涉及机器人操作。",
        "77个项目。\n\n64项任务。",
        PROJECTS + PROJECTS,
        "后" * MAX_PARENT_CHARS + PROJECTS,
        "Authorization: Bearer secretvalue " + PROJECTS,
    ):
        assert focus_excerpt(DEFAULT + other, targets, DEFAULT) == DEFAULT
    assert numeric_targets("有 77 个项目 [1]。其中有 64 项 [2]。") == {}
    assert numeric_targets("版本 1.77 个变更、64 项改进 [1]。") == {}


def test_unit_aliases_and_markers_do_not_change_the_original_source() -> None:
    excerpt = "The change took 11 minutes before and 2 minutes now."
    target = numeric_targets("用时从 11 分钟缩短至 2 分钟 [1][2]。")
    assert target[1] == target[2]
    assert excerpt in focus_excerpt(DEFAULT + "\n" + excerpt, target[2], DEFAULT)


def test_batch_preserves_hit_specific_windows_and_orders_and_skips_missing() -> None:
    db = MagicMock()
    cursor = db.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = [
        (str(i), i, f"段{i}", 800, [], "same-revision", hit, "", str(hit))
        for hit in (0, 3)
        for i in range(4)
    ]
    blocks = parent.expand_many(db, ["3", "missing", "0"])
    cursor.execute.assert_called_once()
    assert set(blocks) == {"0", "3"}
    assert blocks["3"].text == "段2\n\n段3"
    assert blocks["0"].chunk_ids == ("0", "1")
    assert blocks["0"].tier == blocks["3"].tier == "neighbours"
    assert blocks["3"].token_count == 1600
    assert parent.expand_many(db, []) == {}
    cursor.execute.assert_called_once()


def test_readback_groups_by_hit_and_chunk_set_and_never_exposes_private_keys() -> None:
    # A 2303-token two-chunk revision uses neighbours. The primary hit must not move.
    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = [
        ("a", 0, FIRST, 1169, [], "rev", 0, "", "a"),
        ("b", 1, SECOND, 1134, [], "rev", 0, "", "a"),
    ]
    cited = {"_anchor": "a", "number": 1, "excerpt": DEFAULT, "claim": "项目"}
    row = (
        "id",
        "问",
        BODY,
        "ANSWERED",
        {},
        {"parent_tiers": {"neighbours": 1}},
        None,
        [],
        "thread",
        [cited],
    )
    result = service._read_answers(connection, [row, row])
    assert cursor.execute.call_count == 1
    sql, params = cursor.execute.call_args.args
    assert "hit.chunk_set_id = ch.chunk_set_id" in sql
    assert "hit.content_revision_id = ch.content_revision_id" in sql
    assert params == (["a"],)
    for answer in result:
        [citation] = answer["citations"]
        assert "_anchor" not in citation
        assert citation["excerpt"] == MINUTES + " … " + PROJECTS
    assert cited["excerpt"] == DEFAULT
    assert service._as_conversation(row)["citations"][0]["excerpt"] == DEFAULT


def test_english_duration_requires_an_unambiguous_unit_for_both_endpoints() -> None:
    target = numeric_targets("用时从 11 分钟缩短至 2 分钟 [1]。")[1]
    for phrase in (
        "two minutes per task, down from 11, with similar accuracy.",
        "11 minutes per task to about 2, at similar accuracy.",
        "two minutes to complete a task, compared to 11 minutes.",
    ):
        assert phrase in focus_excerpt(DEFAULT + "\n" + phrase, target, DEFAULT)
    for phrase in (
        "two minutes per task, down from 11 seconds.",
        "two minutes per task, down from 11.5 hours.",
        "two minutes, build v11.",
        "two minutes, up from 11% of clients.",
    ):
        assert focus_excerpt(DEFAULT + phrase, target, DEFAULT) == DEFAULT


def test_two_windows_keep_a_long_speed_comparison_and_short_duration() -> None:
    target = numeric_targets("标准和快速为17倍和26倍 [1]。用时从11分钟到2分钟 [1]。")[1]
    first = "17 times as fast " + ("as the previous model " * 5) + "26 times as fast."
    second = "two minutes per task, down from 11."
    text = DEFAULT + first + "\n\n" + "other context " * 30 + second
    excerpt = focus_excerpt(text, target, DEFAULT)
    assert "17 times" in excerpt and "26 times" in excerpt and second in excerpt
    assert len(excerpt) <= EXCERPT_CHARS
    assert focus_excerpt(DEFAULT + "17 times a day and 26 times a day", target, DEFAULT) == DEFAULT


def test_already_visible_passage_keeps_original_context() -> None:
    lead = "测量范围。" + MINUTES + "设备差异。"
    target = numeric_targets(BODY)[1]
    assert focus_excerpt(lead + "后文" * 200, target, lead) == lead
    assert focus_excerpt("", target, "Authorization: Bearer example") == ""


def test_no_numeric_pair_does_not_read_any_parent() -> None:
    connection = MagicMock()
    row = (
        "id",
        "问",
        "只有摘要 [1]。",
        "ANSWERED",
        {},
        {"parent_tiers": {"neighbours": 1}},
        None,
        [],
        "thread",
        [{"_anchor": "a", "number": 1, "excerpt": "原文"}],
    )
    assert service._read_answers(connection, [row])[0]["citations"][0]["excerpt"] == "原文"
    connection.cursor.assert_not_called()
