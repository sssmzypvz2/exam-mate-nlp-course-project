"""Actual scope logic and SQLAlchemy queries on SQLite, not PG integration.

``row`` and ``question`` remain payload helpers for API-only tests.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.db import PlannerDecision, ScopeAnswer, ScopeQuestion, TopicDiscovery
from app.question_agent import AnswerInput
from app.question_service import ScopeServiceError, answer_question, next_question
from tests.scope_sqlite import analysis_job, course, document, sync, topic, topic_named
from tests.scope_sqlite import scope_db as scope_db  # noqa: PLC0414 - pytest fixture re-export


def row(**changes):
    values = {
        "id": uuid4(),
        "course_id": uuid4(),
        "name": "分部积分法",
        "chapter": "积分方法",
        "name_key": "分部积分法",
        "chapter_key": "积分方法",
        "importance": 0.9,
        "confidence": 0.2,
        "status": "UNCERTAIN",
        "teaching_depth": "UNKNOWN",
        "revision": 0,
        "retry_after": None,
        "source_refs": [],
    }
    return SimpleNamespace(**{**values, **changes})


def question(topic, **changes):
    return SimpleNamespace(
        **{
            "id": uuid4(),
            "course_id": topic.course_id,
            "topic_id": topic.id,
            "topic_revision": topic.revision,
            "status": "OPEN",
            **changes,
        }
    )


def test_next_question_picks_top_and_flushes(scope_db):
    db = scope_db
    c = course(db)
    top = topic(db, c.id)
    topic(db, c.id, name="换元积分", importance=0.1, confidence=0)
    selected = next_question(db, c.id)
    assert selected.topic_id == top.id
    assert selected.priority == pytest.approx(0.72)
    assert selected.payload["related_topics"] == [str(top.id)]
    assert db.get(ScopeQuestion, selected.id) is selected
    assert db.get(PlannerDecision, c.id).question_id == selected.id


def test_pending_question_is_reused(scope_db):
    db = scope_db
    c = course(db)
    topic(db, c.id)
    pending = next_question(db, c.id)
    asked = db.get(PlannerDecision, c.id).questions_asked
    assert next_question(db, c.id).id == pending.id
    assert db.scalar(select(func.count()).select_from(ScopeQuestion)) == 1
    assert db.get(PlannerDecision, c.id).questions_asked == asked


def test_stale_pending_question_is_obsolete(scope_db):
    db = scope_db
    c = course(db)
    candidate = topic(db, c.id)
    pending = next_question(db, c.id)
    candidate.revision += 1
    db.flush()
    selected = next_question(db, c.id)
    assert pending.status == "OBSOLETE"
    assert selected.id != pending.id
    assert selected.topic_revision == 1


def test_answer_records_before_after_and_marks_question_answered(scope_db):
    db = scope_db
    c = course(db)
    candidate = topic(db, c.id)
    pending = next_question(db, c.id)
    body = AnswerInput(option="没有讲", idempotency_key=uuid4())
    result = answer_question(db, c.id, pending.id, body)
    saved = db.scalar(select(ScopeAnswer))
    assert candidate.status == "NOT_COVERED"
    assert candidate.confidence == 1
    assert pending.status == "ANSWERED"
    assert saved.previous_state["status"] == "UNCERTAIN"
    assert saved.result_state["status"] == "NOT_COVERED"
    assert not result.idempotent_replay
    assert db.get(PlannerDecision, c.id).action == "FINALIZE"


def test_answer_replay_returns_original_snapshot_without_updating(scope_db):
    db = scope_db
    c = course(db)
    candidate = topic(db, c.id)
    pending = next_question(db, c.id)
    body = AnswerInput(option="不确定", idempotency_key=uuid4())
    first = answer_question(db, c.id, pending.id, body)
    candidate.revision += 1
    db.flush()
    result = answer_question(db, c.id, pending.id, body)
    assert result.idempotent_replay
    assert result.topic == first.topic
    assert db.scalar(select(func.count()).select_from(ScopeAnswer)) == 1


def test_idempotency_key_reuse_with_different_answer_is_rejected(scope_db):
    db = scope_db
    c = course(db)
    topic(db, c.id)
    pending = next_question(db, c.id)
    key = uuid4()
    answer_question(db, c.id, pending.id, AnswerInput(option="没有讲", idempotency_key=key))
    with pytest.raises(ScopeServiceError, match="different answer"):
        answer_question(db, c.id, pending.id, AnswerInput(option="详细讲过", idempotency_key=key))
    assert db.scalar(select(func.count()).select_from(ScopeAnswer)) == 1


def test_stale_answer_cannot_overwrite_new_topic_revision(scope_db):
    db = scope_db
    c = course(db)
    candidate = topic(db, c.id)
    pending = next_question(db, c.id)
    candidate.revision += 1
    db.flush()
    with pytest.raises(ScopeServiceError, match="Topic changed"):
        answer_question(
            db, c.id, pending.id, AnswerInput(option="详细讲过", idempotency_key=uuid4())
        )
    assert candidate.status == "UNCERTAIN"
    assert db.scalar(select(func.count()).select_from(ScopeAnswer)) == 0


def test_sync_does_not_import_extraction_quality_as_scope_confidence(scope_db):
    db = scope_db
    c = course(db)
    doc = document(db, c.id)
    analysis_job(
        db, doc, [("积分方法", [("分部积分法", "EXPLANATION", "分部积分法由乘积求导公式推导")])]
    )
    result = sync(db, c.id)
    saved = topic_named(db, c.id, "分部积分法")
    assert saved.confidence == pytest.approx(0.65)
    assert saved.confidence != saved.source_refs[0]["extraction_quality"]
    assert saved.status == "UNCERTAIN"
    assert saved.importance == pytest.approx(0.8)
    assert result["created"] == 1


def test_unknown_source_requests_context_before_scope_question(scope_db):
    db = scope_db
    c = course(db)
    doc = document(db, c.id, source_type="UNKNOWN")
    analysis_job(
        db, doc, [("积分方法", [("分部积分法", "EXPLANATION", "分部积分法由乘积求导公式推导")])]
    )
    sync(db, c.id)
    saved = topic_named(db, c.id, "分部积分法")
    assert saved.confidence == pytest.approx(0.05)
    assert saved.status == "UNCERTAIN"
    assert next_question(db, c.id) is None
    assert db.get(PlannerDecision, c.id).action == "REQUEST_SOURCE_CONTEXT"


def test_sync_never_overwrites_user_confirmation(scope_db):
    db = scope_db
    c = course(db)
    doc = document(db, c.id)
    analysis_job(
        db, doc, [("积分方法", [("分部积分法", "EXPLANATION", "分部积分法由乘积求导公式推导")])]
    )
    sync(db, c.id)
    pending = next_question(db, c.id)
    answer_question(db, c.id, pending.id, AnswerInput(option="简单提过", idempotency_key=uuid4()))
    analysis_job(db, doc, [])
    result = sync(db, c.id)
    saved = topic_named(db, c.id, "分部积分法")
    assert saved.status == "CONFIRMED"
    assert saved.confidence == 1
    assert saved.teaching_depth == "BRIEF"
    assert saved.source_refs == []
    assert result["updated"] == 1


def test_answered_question_rejects_second_different_submission(scope_db):
    db = scope_db
    c = course(db)
    topic(db, c.id)
    pending = next_question(db, c.id)
    answer_question(db, c.id, pending.id, AnswerInput(option="没有讲", idempotency_key=uuid4()))
    with pytest.raises(ScopeServiceError, match="already answered"):
        answer_question(db, c.id, pending.id, AnswerInput(option="没有讲", idempotency_key=uuid4()))


def test_uncertain_answer_preserves_topic_and_pauses_same_evidence(scope_db):
    db = scope_db
    c = course(db)
    candidate = topic(db, c.id)
    pending = next_question(db, c.id)
    result = answer_question(
        db,
        c.id,
        pending.id,
        AnswerInput(option="不确定", idempotency_key=uuid4()),
        cooldown_seconds=60,
    )
    assert result.topic.status == "UNCERTAIN"
    assert result.topic.confidence == 0.2
    assert result.topic.retry_after > datetime.now(UTC)
    meta = db.get(TopicDiscovery, candidate.id)
    assert meta.paused_hash == meta.evidence_hash
    db.commit()
    db.expire_all()
    candidate.retry_after = datetime(2000, 1, 1, tzinfo=UTC)
    db.flush()
    assert next_question(db, c.id) is None
    assert db.get(PlannerDecision, c.id).action == "REQUEST_MATERIAL"
