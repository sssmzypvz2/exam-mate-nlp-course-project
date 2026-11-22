"""Isolated relational range queue checks; no live database/model is used."""
import json
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app import background_planner, background_range_planner
from app.config import settings
from app.db import (
    Course,
    PlannerDecision,
    QuestionContext,
    QuestionPlanningTask,
    RangeSession,
    ScopeClaim,
    ScopeQuestion,
    ScopeTopic,
    ScopeUnit,
)
from app.question_agent import AnswerInput
from app.range_planner import AIRangePlanner
from app.range_scope import range_next_question
from app.scope_engine import answer_question
from tests.scope_sqlite import analysis_job, course, document, topic
from tests.scope_sqlite import scope_db as scope_db  # noqa: PLC0414 - pytest fixture re-export


def prepare(db, monkeypatch):
    monkeypatch.setattr(settings, "hierarchical_scope_enabled", True)
    monkeypatch.setattr(settings, "ai_question_planning_enabled", True)
    monkeypatch.setattr(settings, "max_questions_per_evidence_round", None)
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
    doc = document(db, c.id, filename="self-authored-lecture.pdf")
    analysis_job(db, doc, [])
    rows = [topic(db, c.id, name=f"自制概念{index}", chapter=f"自制章节{index}", source_refs=[{
        "document_id": str(doc.id), "page": index + 1, "quote": "这是自制测试课堂讲解原文",
        "content_role": "EXPLANATION", "extraction_quality": .95,
    }]) for index in range(2)]
    assert range_next_question(db, c.id) == (True, None)
    db.commit()
    work = background_planner.claim_planning_task()
    assert work and work["payload"]["mode"] == "RANGE"
    return c.id, [row.id for row in rows], work, sessions, opened


def fake_range_model(monkeypatch, during=None, fail=False):
    calls = []

    class Chain:
        def invoke(self, messages):
            calls.append(messages)
            if during:
                during()
            if fail:
                raise RuntimeError("private-provider-state")
            data = json.loads(messages[1][1])
            return {"questions": [{"unit_id": option["unit_id"], "label": "仅供识别的辅助专题",
                "reason": "先核对本章真实课件范围，减少逐项确认。", "expected_information_gain": .8}
                for option in data["scope_unit_options"]]}

    monkeypatch.setattr(background_range_planner, "AIRangePlanner", lambda cfg, **kwargs:
                        AIRangePlanner(cfg, chain=Chain(), **kwargs))
    return calls


def test_real_range_hash_is_claimed_and_one_batch_survives_ordinary_scope_answer(scope_db, monkeypatch):
    cid, ids, work, sessions, opened = prepare(scope_db, monkeypatch)

    def provider_context():
        assert opened["count"] == 0 and not scope_db.in_transaction()

    calls = fake_range_model(monkeypatch, provider_context)
    assert background_planner.process_planning_task(work)
    with sessions.begin() as db:
        first = db.scalar(select(ScopeQuestion).where(ScopeQuestion.course_id == cid, ScopeQuestion.status == "OPEN"))
        assert db.get(QuestionContext, first.id).kind == "ASK_SCOPE"
        assert "仅供识别" not in first.payload["question"]
        first_unit = first.payload["scope_target"]["unit_id"]
        answer_question(db, cid, first.id, AnswerInput(scope_answer={"coverage": "ALL"}, idempotency_key=uuid4()))
        second = db.scalar(select(ScopeQuestion).where(ScopeQuestion.course_id == cid, ScopeQuestion.status == "OPEN"))
        assert second.id != first.id and second.payload["scope_target"]["unit_id"] != first_unit
        assert db.scalar(select(func.count()).select_from(ScopeClaim)) == 1
        assert db.get(QuestionPlanningTask, cid).status == "SUCCEEDED"
        for identifier in ids:
            row = db.get(ScopeTopic, identifier)
            assert row.status == "UNCERTAIN" and row.confidence == .2 and row.revision == 0
    assert len(calls) == 1
    assert background_planner.claim_planning_task() is None


@pytest.mark.parametrize("change", ["pause", "archive", "detail_mode"])
def test_range_pause_archive_or_detail_mode_before_call_blocks_paid_request(scope_db, monkeypatch, change):
    cid, _ids, work, sessions, _opened = prepare(scope_db, monkeypatch)
    calls = fake_range_model(monkeypatch)
    with sessions.begin() as db:
        if change == "pause":
            db.get(PlannerDecision, cid).session_paused = True
        elif change == "archive":
            db.get(Course, cid).archived = True
        else:
            db.get(RangeSession, cid).detail_mode = True
    assert not background_planner.process_planning_task(work)
    assert not calls
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(ScopeQuestion)) == 0


@pytest.mark.parametrize("change", ["pause", "archive", "detail_mode", "unit_hash", "lease_owner"])
def test_changes_during_range_provider_call_prevent_old_result_publication(scope_db, monkeypatch, change):
    cid, _ids, work, sessions, _opened = prepare(scope_db, monkeypatch)
    new_owner = uuid4()

    def during():
        with sessions.begin() as db:
            if change == "pause":
                db.get(PlannerDecision, cid).session_paused = True
            elif change == "archive":
                db.get(Course, cid).archived = True
            elif change == "detail_mode":
                db.get(RangeSession, cid).detail_mode = True
            elif change == "unit_hash":
                db.scalar(select(ScopeUnit).where(ScopeUnit.course_id == cid)).unit_hash = "changed-unit-hash"
            else:
                db.get(QuestionPlanningTask, cid).lease_owner = new_owner

    calls = fake_range_model(monkeypatch, during)
    assert not background_planner.process_planning_task(work)
    assert len(calls) == 1
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(ScopeQuestion)) == 0
        if change == "lease_owner":
            task = db.get(QuestionPlanningTask, cid)
            assert task.lease_owner == new_owner and task.status == "RUNNING"


def test_expired_range_lease_recovers_same_snapshot_without_paying_twice(scope_db, monkeypatch):
    cid, _ids, work, sessions, _opened = prepare(scope_db, monkeypatch)

    def expire_lease():
        with sessions.begin() as db:
            db.get(QuestionPlanningTask, cid).lease_expires_at = background_planner.now() - timedelta(seconds=1)

    calls = fake_range_model(monkeypatch, expire_lease)
    assert not background_planner.process_planning_task(work)
    retry = background_planner.claim_planning_task()
    assert retry and retry["force_fallback"]
    assert background_planner.process_planning_task(retry)
    assert len(calls) == 1
    with sessions() as db:
        question = db.scalar(select(ScopeQuestion).where(ScopeQuestion.course_id == cid, ScopeQuestion.status == "OPEN"))
        assert db.get(QuestionContext, question.id).selection_method == "RULE_FALLBACK"
        assert db.get(QuestionPlanningTask, cid).error_code == "AI_PLANNER_INTERRUPTED"


def test_range_provider_failure_uses_transparent_cached_fallback_once(scope_db, monkeypatch):
    cid, _ids, work, sessions, _opened = prepare(scope_db, monkeypatch)
    calls = fake_range_model(monkeypatch, fail=True)
    assert background_planner.process_planning_task(work)
    assert len(calls) == 1
    with sessions() as db:
        task = db.get(QuestionPlanningTask, cid)
        assert task.status == "FAILED" and task.error_code == "AI_PLANNER_PROVIDER_FAILED"
        assert len(db.get(RangeSession, cid).scope_queue) == 2
