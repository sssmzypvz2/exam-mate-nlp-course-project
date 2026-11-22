"""Actual scope/conflict audit transitions with deterministic stored evidence."""

import copy
from uuid import uuid4

from sqlalchemy import select

from app.api.schemas import CorrectionRequest, DocumentUpdate
from app.db import TopicDiscovery, WorkspaceEvent
from app.question_agent import AnswerInput
from app.repositories.course_repository import latest_successful_jobs
from app.revision_service import correct_topic, update_document
from app.scope_engine import answer_question, next_question
from tests.scope_sqlite import analysis_job, course, document, sync, topic_named
from tests.scope_sqlite import scope_db as scope_db  # noqa: PLC0414


def conflict_fixture(db):
    c = course(db)
    book = document(db, c.id, "教材.pdf", "TEXTBOOK")
    analysis_job(db, book, [("树", [("红黑树", "EXPLANATION", "红黑树是一种平衡搜索树。")])])
    sync(db, c.id)
    first = next_question(db, c.id)
    answer_question(db, c.id, first.id, AnswerInput(option="没有讲", idempotency_key=uuid4()))
    lecture = document(db, c.id, "课堂.pdf", "TEACHER_SLIDES")
    extraction = analysis_job(
        db, lecture, [("树", [("红黑树", "EXPLANATION", "课堂详细演示了红黑树的插入与旋转操作。")])]
    )
    sync(db, c.id)
    target = topic_named(db, c.id, "红黑树")
    return c, lecture, extraction, target


def events(db):
    db.flush()
    return db.scalars(
        select(WorkspaceEvent)
        .where(WorkspaceEvent.kind == "CONFLICT")
        .order_by(WorkspaceEvent.created_at, WorkspaceEvent.id)
    ).all()


def test_reparse_replan_and_unsure_do_not_duplicate_conflict_or_override_decision(scope_db):
    db = scope_db
    c, lecture, extracted, target = conflict_fixture(db)
    original = events(db)
    assert len(original) == 1 and original[0].title == "新证据与原确认冲突"
    assert original[0].detail["topic_id"] == str(target.id)
    assert original[0].detail["before"]["status"] == "NOT_COVERED"
    assert original[0].detail["after"]["status"] == "NOT_COVERED"
    assert original[0].detail["after"]["confidence"] == 1
    assert original[0].detail["before"]["has_conflict"] is False
    assert original[0].detail["after"]["has_conflict"] is True
    sync(db, c.id)
    next_question(db, c.id)
    repeated = analysis_job(db, lecture)
    payload = copy.deepcopy(extracted.result)
    payload["chapters"][0]["topics"][0]["source"][0]["chunk_id"] = str(uuid4())
    repeated.result = payload
    sync(db, c.id)
    question = next_question(db, c.id)
    answer_question(db, c.id, question.id, AnswerInput(option="不确定", idempotency_key=uuid4()))
    assert target.status == "NOT_COVERED" and target.confidence == 1
    assert db.get(TopicDiscovery, target.id).has_conflict
    assert len(events(db)) == 1
    correction = CorrectionRequest(
        course_id=c.id,
        topic_id=target.id,
        expected_revision=target.revision,
        action="SET",
        option="简单提过",
        idempotency_key=uuid4(),
    )
    correct_topic(db, correction)
    correct_topic(db, correction)
    sync(db, c.id)
    all_events = events(db)
    assert len(all_events) == 2
    resolved = next(row for row in all_events if row.title == "已澄清证据冲突")
    assert resolved.detail["reason"] == "USER_CORRECTION"
    assert resolved.detail["before"]["has_conflict"] is True
    assert resolved.detail["after"]["has_conflict"] is False
    assert resolved.detail["after"]["teaching_depth"] == "BRIEF"


def test_explicit_answer_or_revoke_adds_exactly_one_resolution(scope_db):
    db = scope_db
    c, _lecture, _extracted, target = conflict_fixture(db)
    question = next_question(db, c.id)
    body = AnswerInput(option="简单提过", idempotency_key=uuid4())
    answer_question(db, c.id, question.id, body)
    answer_question(db, c.id, question.id, body)
    assert len(events(db)) == 2
    resolution = next(row for row in events(db) if row.title == "已澄清证据冲突")
    assert resolution.detail["reason"] == "USER_ANSWER"
    skip_doc = document(db, c.id, "跳过范围说明.pdf", "TEACHER_SLIDES")
    analysis_job(db, skip_doc, [("树", [("红黑树", "EXPLICIT_SKIP", "本学期跳过红黑树。")])])
    sync(db, c.id)
    assert db.get(TopicDiscovery, target.id).has_conflict
    revoke = CorrectionRequest(
        course_id=c.id,
        topic_id=target.id,
        expected_revision=target.revision,
        action="REVOKE",
        idempotency_key=uuid4(),
    )
    correct_topic(db, revoke)
    correct_topic(db, revoke)
    assert len(events(db)) == 4
    revoked = next(row for row in events(db) if row.title == "撤销确认后解除冲突")
    assert revoked.detail["after"]["status"] == "UNCERTAIN"
    assert revoked.detail["after"]["has_conflict"] is False


def test_evidence_archive_resolution_is_not_claimed_as_user_clarification(scope_db):
    db = scope_db
    c, lecture, _extracted, target = conflict_fixture(db)
    update_document(
        db,
        lecture.id,
        DocumentUpdate(course_id=c.id, is_active=False),
        latest_successful_jobs(c.id),
    )
    assert target.status == "NOT_COVERED" and target.confidence == 1
    assert not db.get(TopicDiscovery, target.id).has_conflict
    changed = next(row for row in events(db) if row.title == "活动证据冲突已变化")
    assert changed.detail["reason"] == "EVIDENCE_CHANGED"
    assert "原确认" not in changed.title
    assert len(events(db)) == 2
    update_document(
        db, lecture.id, DocumentUpdate(course_id=c.id, is_active=True), latest_successful_jobs(c.id)
    )
    sync(db, c.id)
    assert db.get(TopicDiscovery, target.id).has_conflict and len(events(db)) == 3
