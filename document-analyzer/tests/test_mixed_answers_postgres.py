"""Atomic per-item answers on real PG; no real provider calls or user data."""
import os
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.api.schemas import AnswerRequest, CorrectionRequest
from app.db import (
    PlannerDecision,
    QuestionBatch,
    QuestionPlanningTask,
    ScopeAnswer,
    ScopeAnswerItem,
    ScopeCorrection,
    ScopeQuestion,
    ScopeTopic,
    TopicDiscovery,
)
from app.revision_service import correct_topic
from app.scope_common import ScopeServiceError
from app.scope_engine import publish_question, save_question_batch
from app.services.course_service import CourseBackendService
from tests.scope_sqlite import course, topic
from tests.test_scope_efficiency_postgres import efficiency_pg as efficiency_pg  # noqa: PLC0414

pytestmark = pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="No disposable PostgreSQL")


def seed_group(sessions, course_ids):
    with sessions.begin() as db:
        c = course(db, "Synthetic per-item answers " + uuid4().hex)
        course_ids.append(c.id)
        rows = [topic(db, c.id, name=name, chapter="网络层") for name in (
            "路由表查找", "分组转发", "静态路由", "路由收敛", "Dijkstra 算法", "拥塞控制", "流量控制")]
        question = publish_question(db, c.id, rows[:4], method="AI")
        batch = save_question_batch(db, c.id, [{"topic_ids": [str(row.id)], "question": "请核对明确项目。",
            "reason": "Synthetic cache fixture", "selection_method": "AI", "expected_information_gain": .8}
            for row in rows[5:]])
        return c.id, question.id, [row.id for row in rows], batch.id


def body(cid, qid, ids, key=None):
    options = ["详细讲过", "简单提过", "没有讲", "不确定"]
    return AnswerRequest(course_id=cid, question_id=qid, idempotency_key=key or uuid4(),
        topic_answers=[{"topic_id": identifier, "option": option} for identifier, option in zip(ids, options, strict=True)])


def submit(sessions, request):
    with sessions() as db:
        return CourseBackendService(db).answer(request)


def test_pg_mixed_states_are_atomic_audited_and_consume_one_cached_question(efficiency_pg):
    sessions, courses = efficiency_pg
    cid, qid, ids, batch_id = seed_group(sessions, courses)
    request = body(cid, qid, ids[:4])
    response = submit(sessions, request)
    assert not response.idempotent_replay and len(response.topics) == 4
    with sessions() as db:
        rows = [db.get(ScopeTopic, identifier) for identifier in ids]
        assert [(row.status, row.teaching_depth, row.confidence) for row in rows[:4]] == [
            ("CONFIRMED", "DETAILED", 1), ("CONFIRMED", "BRIEF", 1),
            ("NOT_COVERED", "NOT_COVERED", 1), ("UNCERTAIN", "UNKNOWN", .2)]
        assert [row.revision for row in rows] == [1, 1, 1, 1, 0, 0, 0]
        assert rows[3].retry_after is not None
        assert all(row.retry_after is None for row in rows[:3])
        uncertain = db.get(TopicDiscovery, ids[3])
        assert uncertain.paused_hash == uncertain.evidence_hash and uncertain.unsure_count == 1
        assert all(db.get(TopicDiscovery, identifier).paused_hash is None for identifier in ids[:3])
        answer = db.scalar(select(ScopeAnswer).where(ScopeAnswer.course_id == cid))
        items = db.scalars(select(ScopeAnswerItem).where(ScopeAnswerItem.answer_id == answer.id)
                           .order_by(ScopeAnswerItem.position)).all()
        assert [item.interpretation["decision"] for item in items] == ["TAUGHT", "TAUGHT", "NOT_TAUGHT", "UNSURE"]
        assert [item.interpretation["teaching_depth"] for item in items] == ["DETAILED", "BRIEF", "NOT_COVERED", "UNKNOWN"]
        assert all(item.selected for item in items)
        assert answer.interpretation == items[0].interpretation
        current = db.scalar(select(ScopeQuestion).where(ScopeQuestion.course_id == cid, ScopeQuestion.status == "OPEN"))
        current_id = current.id
        assert current.payload["related_topics"] == [str(ids[5])]
        assert db.get(QuestionBatch, batch_id).cursor == 1
        assert db.get(PlannerDecision, cid).questions_asked == 2
        assert db.get(QuestionPlanningTask, cid) is None
    reordered = request.model_copy(update={"topic_answers": list(reversed(request.topic_answers))})
    assert submit(sessions, reordered).idempotent_replay
    changed = request.model_dump(mode="json")
    changed["topic_answers"][1]["option"] = "没有讲"
    with pytest.raises(ScopeServiceError):
        submit(sessions, AnswerRequest.model_validate(changed))
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(ScopeAnswer).where(ScopeAnswer.course_id == cid)) == 1
        assert db.get(QuestionBatch, batch_id).cursor == 1
        assert db.scalar(select(ScopeQuestion.id).where(ScopeQuestion.course_id == cid, ScopeQuestion.status == "OPEN")) == current_id
        assert db.get(ScopeTopic, ids[1]).teaching_depth == "BRIEF"


@pytest.mark.parametrize("invalid", ["missing", "unlisted", "stale_member"])
def test_pg_invalid_mixed_group_rolls_back_every_item(efficiency_pg, invalid):
    sessions, courses = efficiency_pg
    cid, qid, ids, batch_id = seed_group(sessions, courses)
    selected = ids[:3] if invalid == "missing" else ids[:4]
    if invalid == "unlisted":
        selected = [*ids[:3], ids[4]]
    options = ["详细讲过", "简单提过", "没有讲", "不确定"]
    request = AnswerRequest(course_id=cid, question_id=qid, idempotency_key=uuid4(),
        topic_answers=[{"topic_id": identifier, "option": options[index]} for index, identifier in enumerate(selected)])
    if invalid == "stale_member":
        with sessions.begin() as db:
            db.get(ScopeTopic, ids[3]).revision += 1
    with pytest.raises(ScopeServiceError):
        submit(sessions, request)
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(ScopeAnswer).where(ScopeAnswer.course_id == cid)) == 0
        assert db.scalar(select(func.count()).select_from(ScopeAnswerItem).where(ScopeAnswerItem.course_id == cid)) == 0
        assert all(db.get(ScopeTopic, identifier).status == "UNCERTAIN" for identifier in ids)
        assert all(db.get(ScopeTopic, identifier).revision == 0 for identifier in ids[:3])
        assert db.get(ScopeQuestion, qid).status == "OPEN"
        assert db.get(QuestionBatch, batch_id).cursor == 0
        assert db.get(PlannerDecision, cid).questions_asked == 1


def test_pg_revoke_one_mixed_item_retains_other_decisions_and_event_links(efficiency_pg):
    sessions, courses = efficiency_pg
    cid, qid, ids, _batch = seed_group(sessions, courses)
    submit(sessions, body(cid, qid, ids[:4]))
    with sessions.begin() as db:
        before = {identifier: (db.get(ScopeTopic, identifier).status, db.get(ScopeTopic, identifier).revision)
                  for identifier in (ids[0], ids[2], ids[3], ids[4])}
        item = db.scalar(select(ScopeAnswerItem).where(ScopeAnswerItem.course_id == cid, ScopeAnswerItem.topic_id == ids[1]))
        state, _ = correct_topic(db, CorrectionRequest(course_id=cid, topic_id=ids[1], expected_revision=1,
            action="REVOKE", idempotency_key=uuid4()))
        assert state.status.value == "UNKNOWN"
        correction = db.scalar(select(ScopeCorrection).where(ScopeCorrection.topic_id == ids[1]))
        assert correction.supersedes_id == item.id
        for identifier, expected in before.items():
            row = db.get(ScopeTopic, identifier)
            assert (row.status, row.revision) == expected
