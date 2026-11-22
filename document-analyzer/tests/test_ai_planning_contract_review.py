"""Independent relational review of grouped answers and planning invariants.

SQLite checks state/transaction semantics; it does not claim PostgreSQL lock QA.
"""
import json
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app import background_planner
from app.ai_question_planner import AIQuestionPlanner
from app.config import settings
from app.db import (
    Course,
    PlannerDecision,
    QuestionPlanningTask,
    ScopeAnswer,
    ScopeQuestion,
    TopicDiscovery,
)
from app.discovery import ensure_discovery
from app.question_agent import AnswerInput
from app.scope_common import ScopeServiceError
from app.scope_engine import (
    answer_question,
    next_question,
    publish_question,
    set_session_paused,
)
from tests.scope_sqlite import course, document, topic
from tests.scope_sqlite import scope_db as scope_db  # noqa: PLC0414 - pytest fixture re-export


@pytest.fixture(autouse=True)
def deterministic_planning(monkeypatch):
    monkeypatch.setattr(settings, "ai_question_planning_enabled", False)
    monkeypatch.setattr(settings, "max_questions_per_evidence_round", 30)


def group(db):
    c = course(db)
    a = topic(db, c.id, name="IP 地址")
    b = topic(db, c.id, name="子网划分")
    q = publish_question(db, c.id, [a, b], method="AI", gain=.8)
    return c, a, b, q


def test_group_answer_only_updates_explicitly_selected_ids(scope_db):
    db = scope_db
    c, a, b, q = group(db)
    answer_question(db, c.id, q.id, AnswerInput(
        option="详细讲过", selected_topic_ids=[a.id], idempotency_key=uuid4()))
    assert a.status == "CONFIRMED" and a.revision == 1
    assert b.status == "UNCERTAIN" and b.revision == 0
    assert b.retry_after is None
    assert db.get(TopicDiscovery, b.id).paused_hash is None


def test_group_cannot_update_an_unlisted_child_or_other_topic(scope_db):
    db = scope_db
    c, a, b, q = group(db)
    child = topic(db, c.id, name="IPv6 地址")
    with pytest.raises(ScopeServiceError, match="explicitly listed"):
        answer_question(db, c.id, q.id, AnswerInput(
            option="详细讲过", selected_topic_ids=[a.id, child.id], idempotency_key=uuid4()))
    assert a.revision == b.revision == child.revision == 0
    assert db.scalar(select(func.count()).select_from(ScopeAnswer)) == 0


def test_change_in_nonselected_group_member_invalidates_entire_answer(scope_db):
    db = scope_db
    c, a, b, q = group(db)
    b.revision += 1
    db.flush()
    with pytest.raises(ScopeServiceError, match="[Tt]opic changed"):
        answer_question(db, c.id, q.id, AnswerInput(
            option="详细讲过", selected_topic_ids=[a.id], idempotency_key=uuid4()))
    assert a.revision == 0 and a.status == "UNCERTAIN"
    assert q.status == "OPEN"
    assert db.scalar(select(func.count()).select_from(ScopeAnswer)) == 0


def test_evidence_hash_change_without_revision_still_rejects_whole_group(scope_db):
    db = scope_db
    c, a, b, q = group(db)
    ensure_discovery(db, b).evidence_hash = "new-evidence"
    db.flush()
    with pytest.raises(ScopeServiceError, match="Evidence"):
        answer_question(db, c.id, q.id, AnswerInput(
            option="详细讲过", selected_topic_ids=[a.id], idempotency_key=uuid4()))
    assert a.revision == b.revision == 0
    assert db.scalar(select(func.count()).select_from(ScopeAnswer)) == 0


def test_group_replay_is_order_independent_and_returns_original_snapshot(scope_db):
    db = scope_db
    c, a, b, q = group(db)
    key = uuid4()
    first = answer_question(db, c.id, q.id, AnswerInput(
        option="简单提过", selected_topic_ids=[a.id, b.id], idempotency_key=key))
    a.revision += 1
    db.flush()
    replay = answer_question(db, c.id, q.id, AnswerInput(
        option="简单提过", selected_topic_ids=[b.id, a.id], idempotency_key=key))
    assert replay.idempotent_replay
    assert replay.topic == first.topic and replay.topics == first.topics
    assert db.scalar(select(func.count()).select_from(ScopeAnswer)) == 1


def test_pause_keeps_open_group_and_prevents_answer_mutation(scope_db):
    db = scope_db
    c, a, b, q = group(db)
    set_session_paused(db, c.id, True)
    assert next_question(db, c.id) is None
    with pytest.raises(ScopeServiceError, match="paused"):
        answer_question(db, c.id, q.id, AnswerInput(option="详细讲过", idempotency_key=uuid4()))
    assert q.status == "OPEN"
    assert a.revision == b.revision == 0


def test_evidence_change_invalidates_question_without_resetting_budget(scope_db):
    db = scope_db
    c = course(db)
    a = topic(db, c.id)
    first = next_question(db, c.id)
    assert db.get(PlannerDecision, c.id).questions_asked == 1
    a.revision += 1
    ensure_discovery(db, a).evidence_hash = "a-different-evidence-fingerprint"
    db.flush()
    second = next_question(db, c.id)
    assert first.status == "OBSOLETE" and second.id != first.id
    assert db.get(PlannerDecision, c.id).questions_asked == 2


def test_parent_answer_does_not_expand_to_unlisted_child(scope_db):
    db = scope_db
    c = course(db)
    parent = topic(db, c.id, name="树")
    child = topic(db, c.id, name="红黑树")
    q = publish_question(db, c.id, [parent], method="AI")
    answer_question(db, c.id, q.id, AnswerInput(option="详细讲过", idempotency_key=uuid4()))
    assert parent.status == "CONFIRMED"
    assert child.status == "UNCERTAIN" and child.confidence < 1 and child.revision == 0


def prepare_planning_worker(db, monkeypatch, unknown_shared_document=False, separate_questions=False):
    monkeypatch.setattr(settings, "ai_question_planning_enabled", True)
    monkeypatch.setattr(settings, "ai_planning_lease_seconds", 120)
    opened = {"count": 0}

    class TrackedSession(Session):
        def __enter__(self):
            opened["count"] += 1
            return super().__enter__()

        def __exit__(self, *args):
            try:
                return super().__exit__(*args)
            finally:
                opened["count"] -= 1

    sessions = sessionmaker(db.get_bind(), class_=TrackedSession, expire_on_commit=False)
    monkeypatch.setattr(background_planner, "SessionLocal", sessions)
    c = course(db)
    doc = document(db, c.id)
    options = {"chapter": "未识别章节"} if unknown_shared_document else {}
    source = {"document_id": str(doc.id), "source_type": "TEACHER_SLIDES", "quote": "自制共同资料引文"}
    a = topic(db, c.id, name="IP 地址", source_refs=[source | {"page": 2}], **options)
    b = topic(db, c.id, name="子网划分", source_refs=[source | {"page": 20 if separate_questions else 3}], **options)
    assert next_question(db, c.id) is None
    db.commit()
    work = background_planner.claim_planning_task()
    assert work is not None
    return c.id, a.id, b.id, work, sessions, opened


def install_fake_comparison(monkeypatch, topic_ids, before_return=None, question_topic_ids=None):
    calls = []

    class Chain:
        def invoke(self, messages):
            calls.append(messages)
            if before_return:
                before_return()
            groups = question_topic_ids if question_topic_ids is not None else [topic_ids]
            options = json.loads(messages[-1][1])["question_options"]
            selected = []
            for group in groups:
                identifiers = {str(value) for value in group}
                option = next(option for option in options if identifiers.issubset(option["topic_ids"]))
                selected.append({"group_id": option["id"], "reason": "自制测试比较后建议核对所列条目。",
                                 "expected_information_gain": .8})
            return {"questions": selected}

    monkeypatch.setattr(background_planner, "AIQuestionPlanner", lambda cfg, **kwargs:
                        AIQuestionPlanner(cfg, chain=Chain(), **kwargs))
    return calls


def test_background_comparison_owns_no_database_context_during_model_invoke(scope_db, monkeypatch):
    db = scope_db
    cid, aid, bid, work, sessions, opened = prepare_planning_worker(db, monkeypatch)

    def while_provider_is_running():
        assert opened["count"] == 0
        assert not db.in_transaction()

    calls = install_fake_comparison(monkeypatch, [aid, bid], while_provider_is_running)
    assert background_planner.process_planning_task(work)
    assert len(calls) == 1
    with sessions() as check:
        question = check.scalar(select(ScopeQuestion).where(ScopeQuestion.course_id == cid))
        assert question.status == "OPEN"
        assert question.payload["related_topics"] == [str(aid), str(bid)]
        assert all(name in question.payload["question"] for name in ("IP 地址", "子网划分"))


def test_unknown_chapter_ai_group_is_published_only_with_shared_active_document(scope_db, monkeypatch):
    cid, aid, bid, work, sessions, _opened = prepare_planning_worker(
        scope_db, monkeypatch, unknown_shared_document=True)
    calls = install_fake_comparison(monkeypatch, [aid, bid])
    assert background_planner.process_planning_task(work)
    assert len(calls) == 1
    with sessions() as check:
        task = check.get(QuestionPlanningTask, cid)
        question = check.scalar(select(ScopeQuestion).where(ScopeQuestion.course_id == cid))
        assert task.status == "SUCCEEDED"
        assert task.result_payload["questions"][0]["selection_method"] == "AI"
        assert question.payload["related_topics"] == [str(aid), str(bid)]


def test_one_model_batch_is_consumed_across_answers_without_another_request(scope_db, monkeypatch):
    cid, aid, bid, work, sessions, _opened = prepare_planning_worker(scope_db, monkeypatch, separate_questions=True)
    calls = install_fake_comparison(monkeypatch, [aid], question_topic_ids=[[aid], [bid]])
    assert background_planner.process_planning_task(work)
    with sessions.begin() as answering:
        first = answering.scalar(select(ScopeQuestion).where(
            ScopeQuestion.course_id == cid, ScopeQuestion.status == "OPEN"))
        assert first.payload["related_topics"] == [str(aid)]
        answer_question(answering, cid, first.id, AnswerInput(option="详细讲过", idempotency_key=uuid4()))
        second = answering.scalar(select(ScopeQuestion).where(
            ScopeQuestion.course_id == cid, ScopeQuestion.status == "OPEN"))
        assert second.id != first.id and second.payload["related_topics"] == [str(bid)]
        assert answering.get(QuestionPlanningTask, cid).status == "SUCCEEDED"
    assert len(calls) == 1
    assert background_planner.claim_planning_task() is None


@pytest.mark.parametrize("change", ["pause", "archive"])
def test_pause_or_archive_before_request_prevents_any_model_call(scope_db, monkeypatch, change):
    cid, aid, _bid, work, sessions, _opened = prepare_planning_worker(scope_db, monkeypatch)
    calls = install_fake_comparison(monkeypatch, [aid])
    with sessions.begin() as changed:
        if change == "pause":
            changed.get(PlannerDecision, cid).session_paused = True
        else:
            changed.get(Course, cid).archived = True
    assert not background_planner.process_planning_task(work)
    assert not calls
    with sessions() as check:
        assert check.scalar(select(func.count()).select_from(ScopeQuestion)) == 0


@pytest.mark.parametrize("change", ["pause", "archive", "revision", "lease_owner"])
def test_changes_while_provider_runs_prevent_stale_publication(scope_db, monkeypatch, change):
    cid, aid, _bid, work, sessions, _opened = prepare_planning_worker(scope_db, monkeypatch)
    new_owner = uuid4()

    def change_during_request():
        with sessions.begin() as changed:
            if change == "pause":
                changed.get(PlannerDecision, cid).session_paused = True
            elif change == "archive":
                changed.get(Course, cid).archived = True
            elif change == "revision":
                # Changing a selected row is sufficient to invalidate the full snapshot.
                from app.db import ScopeTopic
                changed.get(ScopeTopic, aid).revision += 1
            else:
                changed.get(QuestionPlanningTask, cid).lease_owner = new_owner

    calls = install_fake_comparison(monkeypatch, [aid], change_during_request)
    assert not background_planner.process_planning_task(work)
    assert len(calls) == 1
    with sessions() as check:
        assert check.scalar(select(func.count()).select_from(ScopeQuestion)) == 0
        if change == "lease_owner":
            task = check.get(QuestionPlanningTask, cid)
            assert task.lease_owner == new_owner and task.status == "RUNNING"
