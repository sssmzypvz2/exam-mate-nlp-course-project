"""Pure planning tests: no database, model, credentials, or provider requests."""
from collections import Counter
from copy import deepcopy
from random import Random
from types import SimpleNamespace

import pytest

from app.practice_blueprint import build_blueprint, question_matches_slot


def topic(identifier, chapter, importance=1, confirmed=True):
    return {"id": identifier, "name": "知识点 " + identifier, "chapter": chapter,
            "scope_basis": "CONFIRMED" if confirmed else "RANGE_INFERRED",
            "importance": importance, "sources": [{"quote": "不能被改写的依据"}]}


def test_large_first_chapter_does_not_hide_later_chapters():
    topics = [topic(f"a{i}", "第一章", importance=20) for i in range(45)]
    topics += [topic("b", "第二章"), topic("c", "第三章"), topic("d", "第四章")]
    plan = build_blueprint(topics, 5, ["SHORT_ANSWER"])
    assert plan["total_topics"] == 48
    assert plan["total_chapters"] == 4
    assert set(plan["covered_chapters"]) == {"第一章", "第二章", "第三章", "第四章"}
    assert not plan["uncovered_chapters"]
    assert {"b", "c", "d"}.issubset(plan["selected_topic_ids"])


@pytest.mark.parametrize(("count", "types"), [
    (1, ["PROOF"]),
    (5, ["SINGLE_CHOICE", "CALCULATION", "SHORT_ANSWER", "PROOF"]),
    (20, ["SINGLE_CHOICE", "CALCULATION", "SHORT_ANSWER", "PROOF"]),
])
def test_exact_slot_count_every_requested_type_and_bounded_context(count, types):
    topics = [topic(f"{chapter}-{i}", f"第{chapter}章") for chapter in range(7) for i in range(40)]
    plan = build_blueprint(topics, count, types)
    assert len(plan["slots"]) == count
    assert [slot["index"] for slot in plan["slots"]] == list(range(1, count + 1))
    assert {slot["required_type"] for slot in plan["slots"]} == set(types)
    assert len(plan["selected_topic_ids"]) <= 60
    assert len(plan["selected_topic_ids"]) == len(set(plan["selected_topic_ids"]))
    assert sum(chapter["question_count"] for chapter in plan["chapters"]) == count


def test_fewer_questions_explicitly_reports_uncovered_chapters():
    topics = [topic(str(i), f"章{i}", importance=i) for i in range(8)]
    plan = build_blueprint(topics, 3, ["SHORT_ANSWER"])
    assert len(plan["chapters"]) == 8
    assert plan["covered_chapters"] == ["章7", "章6", "章5"]
    assert plan["uncovered_chapters"] == ["章4", "章3", "章2", "章1", "章0"]
    assert sum(chapter["question_count"] == 0 for chapter in plan["chapters"]) == 5


def test_duplicate_and_reordered_inputs_do_not_change_plan_or_mutate_inputs():
    topics = [topic(str(i), f"章{i % 3}", importance=i % 7, confirmed=i % 2 == 0) for i in range(30)]
    original = deepcopy(topics)
    expected = build_blueprint(topics, 20, ["PROOF", "SINGLE_CHOICE"])
    shuffled = deepcopy(topics)
    Random(83).shuffle(shuffled)
    shuffled.extend(deepcopy(shuffled[:4]))
    assert build_blueprint(shuffled, 20, ["SINGLE_CHOICE", "PROOF", "PROOF"]) == expected
    assert topics == original


def test_confirmed_chapter_and_topic_are_preferred_to_high_importance_inference():
    topics = [topic("inferred", "推定章", importance=100, confirmed=False),
              topic("confirmed", "确认章", importance=1),
              topic("same-chapter-inferred", "确认章", importance=1000, confirmed=False)]
    plan = build_blueprint(topics, 1, ["SHORT_ANSWER"])
    assert plan["covered_chapters"] == ["确认章"]
    assert plan["slots"][0]["topic_ids"][0] == "confirmed"
    assert plan["uncovered_chapters"] == ["推定章"]


def test_chapter_quotas_are_fair_and_topic_candidates_rotate():
    topics = [topic(f"{chapter}-{i}", chapter, importance=100 - i)
              for chapter in ("A", "B", "C") for i in range(30)]
    plan = build_blueprint(topics, 20, ["SHORT_ANSWER"])
    counts = Counter(slot["chapter"] for slot in plan["slots"])
    assert max(counts.values()) - min(counts.values()) == 1
    assert [slot["chapter"] for slot in plan["slots"][:6]] == ["A", "B", "C", "A", "B", "C"]
    assert plan["slots"][0]["topic_ids"] == ["A-0", "A-1", "A-2"]
    assert plan["slots"][3]["topic_ids"] == ["A-3", "A-4", "A-5"]
    assert len(plan["selected_topic_ids"]) == 60


def test_no_slot_candidates_can_cross_a_chapter_boundary():
    topics = [topic(f"{chapter}-{i}", chapter) for chapter in ("甲", "乙", "丙") for i in range(4)]
    by_id = {row["id"]: row for row in topics}
    plan = build_blueprint(topics, 20, ["CALCULATION", "PROOF"])
    for slot in plan["slots"]:
        assert 1 <= len(slot["topic_ids"]) <= 3
        assert len(slot["topic_ids"]) == len(set(slot["topic_ids"]))
        assert all(by_id[identifier]["chapter"] == slot["chapter"] for identifier in slot["topic_ids"])


def test_chapter_ids_are_stable_when_question_count_or_topic_count_changes():
    topics = [topic("a", "甲"), topic("b", "乙")]
    small = build_blueprint(topics, 1, ["SHORT_ANSWER"])
    large = build_blueprint(topics + [topic("c", "甲")], 20, ["PROOF"])
    assert {row["name"]: row["id"] for row in small["chapters"]} == {
        row["name"]: row["id"] for row in large["chapters"]}
    assert all(len(row["topic_names"]) <= 3 for row in large["chapters"])


def test_blank_chapter_is_a_named_group_and_does_not_change_input():
    topics = [topic("a", None), topic("b", "  ")]
    plan = build_blueprint(topics, 1, ["SHORT_ANSWER"])
    assert plan["total_chapters"] == 1
    assert plan["covered_chapters"] == ["未分章"]
    assert topics[0]["chapter"] is None


@pytest.mark.parametrize(("count", "types"), [
    (0, ["PROOF"]), (21, ["PROOF"]), (True, ["PROOF"]),
    (1, ["PROOF", "CALCULATION"]), (1, []), (1, ["UNSUPPORTED"]), (1, "PROOF"),
])
def test_invalid_count_or_types_fail_explicitly(count, types):
    with pytest.raises((ValueError, TypeError)):
        build_blueprint([topic("a", "甲")], count, types)


def test_empty_pool_or_conflicting_duplicate_authorization_fails_closed():
    with pytest.raises(ValueError):
        build_blueprint([], 1, ["PROOF"])
    with pytest.raises(ValueError):
        build_blueprint([topic("a", "甲"), topic("a", "乙")], 1, ["PROOF"])


def test_slot_matching_requires_type_and_authorized_ids_not_question_prose():
    slot = {"chapter": "网络层", "required_type": "SHORT_ANSWER", "topic_ids": ["routing"]}
    assert question_matches_slot({"type": "SHORT_ANSWER", "topic_ids": ["routing"]}, slot)
    assert not question_matches_slot({"type": "PROOF", "topic_ids": ["routing"]}, slot)
    assert not question_matches_slot({"type": "SHORT_ANSWER", "topic_ids": ["same-chapter-other"],
                                      "stem": "网络层 routing 的原理"}, slot)
    assert not question_matches_slot({"type": "SHORT_ANSWER", "topic_ids": "routing"}, slot)
    assert not question_matches_slot({"type": "SHORT_ANSWER"}, slot)


def test_slot_matching_accepts_model_objects_without_dependency_on_pydantic():
    question = SimpleNamespace(type="CALCULATION", topic_ids=["a"])
    slot = SimpleNamespace(required_type="CALCULATION", topic_ids=["a", "b"])
    assert question_matches_slot(question, slot)
