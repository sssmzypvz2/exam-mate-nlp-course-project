import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app import practice_generator as gen
from app.practice_assembly import candidate_slots, match_passed
from app.practice_blueprint import build_blueprint
from tests import test_practice_generator as fixtures

FakeClient, response, review = fixtures.FakeClient, fixtures.response, fixtures.review
cfg, paper, payload, tier = fixtures.cfg, fixtures.paper, fixtures.payload, fixtures.tier


def planned(payload, paper):
    payload = deepcopy(payload)
    second = deepcopy(payload["topics"][0])
    second.update(id="topic-second", chapter="第七章", name="第二章独有概念")
    second["sources"][0]["source_id"] = "s2"
    payload["topics"].append(second)
    payload["question_count"] = 2
    payload["blueprint"] = build_blueprint(payload["topics"], 2, payload["question_types"])
    questions = []
    for i, slot in enumerate(payload["blueprint"]["slots"], 1):
        q = deepcopy(paper["questions"][0])
        q.update(stem=f"第{i}题：计算这一个指定概念的结果。", topic_ids=slot["topic_ids"],
                 source_ids=["s1" if slot["topic_ids"][0] == payload["topics"][0]["id"] else "s2"])
        questions.append(q)
    return payload, {"title": "跨章节练习", "questions": questions}


def review_for(count):
    return {"checks": [{**review()["checks"][0], "question_index": i} for i in range(1, count+1)]}


def test_plan_and_bounded_original_context_reach_author_and_reviewer(payload, paper, tier, cfg):
    payload, paper = planned(payload, paper)
    payload["topics"][0]["sources"][0]["context"] = "原件中补充的完整定义与适用条件。"
    client = FakeClient([response(json.dumps(paper)), response(json.dumps(review_for(2)))])
    result = gen.generate_practice_paper(payload, tier, cfg, client=client)
    author = json.loads(client.requests[0]["messages"][1]["content"])
    reviewer = json.loads(client.requests[1]["messages"][1]["content"])
    assert len(author["candidate_slots"]) == 2
    assert len(author["blueprint"]["chapters"]) == 2
    assert reviewer["authorized_context"]["topics"][0]["sources"][0]["context"].startswith("原件")
    assert "course_name" not in author
    assert [q["topic_ids"] for q in result["questions"]] == [q["topic_ids"] for q in paper["questions"]]


def test_wrong_chapter_is_repaired_without_replacing_good_question(payload, paper, tier, cfg):
    payload, expected = planned(payload, paper)
    bad = deepcopy(expected)
    bad["questions"][1]["topic_ids"] = bad["questions"][0]["topic_ids"]
    bad["questions"][1]["source_ids"] = bad["questions"][0]["source_ids"]
    repaired = {"title": "跨章节练习", "questions": [expected["questions"][1]]}
    client = FakeClient([response(json.dumps(bad)), response(json.dumps(review_for(2))),
                         response(json.dumps(repaired)), response(json.dumps(review_for(1)))])
    result = gen.generate_practice_paper(payload, {**tier, "max_repair_rounds": 1}, cfg, client=client)
    fix = json.loads(client.requests[2]["messages"][1]["content"])
    assert len(fix["repair_slots"]) == 1
    assert fix["repair_slots"][0]["coverage_slot"]["index"] == 2
    assert fix["accepted_question_stems"][0]["stem"] == expected["questions"][0]["stem"]
    assert result["questions"][0]["stem"] == expected["questions"][0]["stem"]
    assert result["questions"][1]["topic_ids"] == expected["questions"][1]["topic_ids"]


def test_review_pass_cannot_publish_wrong_chapter(payload, paper, tier, cfg):
    payload, paper = planned(payload, paper)
    paper["questions"][1]["topic_ids"] = paper["questions"][0]["topic_ids"]
    paper["questions"][1]["source_ids"] = paper["questions"][0]["source_ids"]
    client = FakeClient([response(json.dumps(paper)), response(json.dumps(review_for(2)))])
    with pytest.raises(gen.PracticeGenerationError):
        gen.generate_practice_paper(payload, tier, cfg, client=client)


@pytest.mark.parametrize("change", ["foreign_topic", "wrong_chapter", "wrong_quota", "missing_type", "wrong_total"])
def test_invalid_server_plan_stops_before_paid_request(payload, paper, tier, cfg, change):
    payload, paper = planned(payload, paper)
    plan = payload["blueprint"]
    if change == "foreign_topic":plan["slots"][0]["topic_ids"] = ["foreign"]
    elif change == "wrong_chapter":plan["slots"][0]["chapter"] = "未授权章节"
    elif change == "wrong_quota":plan["chapters"][0]["question_count"] += 1
    elif change == "missing_type":plan["slots"][0]["required_type"] = "PROOF"
    else:plan["total_topics"] += 1
    client = FakeClient([])
    with pytest.raises(gen.PracticeGenerationError, match="PRACTICE_BLUEPRINT_INVALID"):
        gen.generate_practice_paper(payload, tier, cfg, client=client)
    assert client.requests == []


def test_matching_reassigns_overlapping_candidates_instead_of_starving_slot():
    slots = [{"index":1,"required_type":"SHORT_ANSWER","topic_ids":["a","b"]},
             {"index":2,"required_type":"SHORT_ANSWER","topic_ids":["a"]}]
    candidates = {1:SimpleNamespace(type="SHORT_ANSWER",topic_ids=["a"]),
                  2:SimpleNamespace(type="SHORT_ANSWER",topic_ids=["b"])}
    assert match_passed(slots,candidates,{1:None,2:None}) == {1:2,2:1}
    expanded = candidate_slots({"slots":slots},3)
    assert [x["final_slot"] for x in expanded] == [1,2,1]


def test_reversed_initial_candidates_are_reordered_without_extra_model_calls(payload, paper, tier, cfg):
    payload, paper = planned(payload, paper)
    expected = deepcopy(paper["questions"])
    paper["questions"].reverse()
    client = FakeClient([response(json.dumps(paper)), response(json.dumps(review_for(2)))])
    result = gen.generate_practice_paper(payload, tier, cfg, client=client)
    assert [q["topic_ids"] for q in result["questions"]] == [q["topic_ids"] for q in expected]
    assert len(client.requests) == 2


def test_first_round_without_spare_candidate_can_complete_after_review(payload, paper, tier, cfg):
    payload, paper = planned(payload, paper)
    expected = deepcopy(paper["questions"])
    paper["questions"].reverse()
    client = FakeClient([response(json.dumps(paper)), response(json.dumps(review_for(2)))])

    result = gen.generate_practice_paper(payload, {**tier, "candidate_extra_percent": 25}, cfg, client=client)

    author = json.loads(client.requests[0]["messages"][1]["content"])
    reviewer = json.loads(client.requests[1]["messages"][1]["content"])
    assert (author["requested_question_count"], author["question_count"]) == (2, 3)
    assert len(reviewer["paper"]["questions"]) == 2
    assert len(client.requests) == 2
    assert [question["stem"] for question in result["questions"]] == [question["stem"] for question in expected]
    assert result["quality_report"]["selection"]["candidate_count"] == 2
    assert result["quality_report"]["delivery_status"] == "COMPLETED"


@pytest.mark.parametrize("returned_count", [1, 4])
def test_first_round_pool_rejects_counts_outside_final_and_candidate_bounds(
        payload, paper, tier, cfg, returned_count):
    payload, paper = planned(payload, paper)
    paper["questions"] = paper["questions"][:1] if returned_count == 1 else paper["questions"] * 2
    client = FakeClient([response(json.dumps(paper))])

    with pytest.raises(gen.PracticeGenerationError) as exc:
        gen.generate_practice_paper(payload, {**tier, "candidate_extra_percent": 25}, cfg, client=client)

    report = exc.value.quality_report
    assert {issue["code"] for issue in report["initial_candidate_issues"]} == {"PRACTICE_OUTPUT_COUNT_MISMATCH"}
    assert report["selection"]["reviewed_count"] == 0
    assert len(client.requests) == 1


def test_unassigned_chapter_uses_same_normalization_as_planner(payload, paper):
    payload["topics"][0]["chapter"] = ""
    payload["blueprint"] = build_blueprint(payload["topics"], 1, payload["question_types"])
    prepared, _, _ = gen._prepare_payload(payload)
    assert prepared["blueprint"]["chapters"][0]["name"] == "未分章"
