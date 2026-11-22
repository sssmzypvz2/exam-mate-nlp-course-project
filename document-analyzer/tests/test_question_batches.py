"""Durable queues on SQLite with counted model substitutes; no paid providers."""
import json
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app import background_planner
from app.ai_question_planner import AIQuestionPlanner
from app.config import settings
from app.db import PlannerDecision, QuestionBatch, QuestionContext, QuestionPlanningTask, ScopeQuestion
from app.question_agent import AnswerInput
from app.scope_engine import answer_question, next_question, publish_question, save_question_batch, set_session_paused
from app.services.course_service import CourseBackendService
from tests.scope_sqlite import analysis_job, course, document, topic
from tests.scope_sqlite import scope_db as scope_db


def choice(rows, method="AI"):
    return {"topic_ids": [str(row.id) for row in rows], "question": "请核对明确列出的知识点。",
            "reason": "自制批次测试", "selection_method": method, "expected_information_gain": .8 if method == "AI" else None}


@pytest.fixture(autouse=True)
def batch_mode(monkeypatch):
    monkeypatch.setattr(settings, "ai_question_planning_enabled", True)
    monkeypatch.setattr(settings, "ai_question_batch_size", 5)


def current(db, cid):
    return db.scalar(select(ScopeQuestion).where(ScopeQuestion.course_id == cid, ScopeQuestion.status == "OPEN"))


def test_one_provider_invoke_services_five_answers_across_sessions(scope_db, monkeypatch):
    db = scope_db
    c = course(db)
    for index in range(7):
        topic(db, c.id, name=f"概念 {index:02d}")
    next_question(db, c.id)
    db.commit()
    sessions = sessionmaker(db.get_bind(), expire_on_commit=False)
    monkeypatch.setattr(background_planner, "SessionLocal", sessions)
    calls = []
    class Chain:
        def invoke(self, messages):
            calls.append(messages)
            options = json.loads(messages[-1][1])["question_options"]
            return {"questions": [{"group_id": option["id"], "reason": "自制批次测试",
                "expected_information_gain": .8} for option in options[:5]]}
    monkeypatch.setattr(background_planner, "AIQuestionPlanner", lambda cfg, **kwargs: AIQuestionPlanner(cfg, chain=Chain(), **kwargs))
    assert background_planner.process_planning_task(background_planner.claim_planning_task())
    batch_id = None
    for index in range(5):
        with sessions() as read_request:
            response = CourseBackendService(read_request).questions(c.id)
            assert response.question_batch.position == index + 1
            assert response.question_batch.remaining == 4 - index
        with sessions.begin() as request:
            q = current(request, c.id)
            ctx = request.get(QuestionContext, q.id)
            batch_id = batch_id or ctx.batch_id
            assert ctx.batch_id == batch_id and ctx.batch_position == index + 1
            if index == 2:
                set_session_paused(request, c.id, True)
                set_session_paused(request, c.id, False)
                assert current(request, c.id).id == q.id
            body = AnswerInput(option="详细讲过", idempotency_key=uuid4())
            answer_question(request, c.id, q.id, body)
            next_id = current(request, c.id).id if current(request, c.id) else None
            assert answer_question(request, c.id, q.id, body).idempotent_replay
            assert (current(request, c.id).id if current(request, c.id) else None) == next_id
            assert request.get(QuestionPlanningTask, c.id).status == ("PENDING" if index == 4 else "SUCCEEDED")
        assert len(calls) == 1


def test_saving_prefetch_retains_current_open_and_consumes_without_ai(scope_db):
    db = scope_db
    c = course(db)
    rows = [topic(db, c.id, name=f"内容 {index:02d}") for index in range(4)]
    opened = publish_question(db, c.id, [rows[0]], method="AI")
    batch = save_question_batch(db, c.id, [choice([row]) for row in rows[1:]])
    db.commit()
    assert current(db, c.id).id == opened.id and batch.cursor == 0
    assert db.get(PlannerDecision, c.id).questions_asked == 1
    assert db.get(QuestionPlanningTask, c.id) is None
    answer_question(db, c.id, opened.id, AnswerInput(option="没有讲", idempotency_key=uuid4()))
    assert current(db, c.id).payload["related_topics"] == [str(rows[1].id)]
    assert batch.cursor == 1 and db.get(QuestionPlanningTask, c.id) is None


def test_temporary_reanalysis_defers_cached_question_without_discard_or_replanning(scope_db):
    db = scope_db
    c = course(db)
    first = topic(db, c.id, name="当前问题")
    doc = document(db, c.id)
    deferred = topic(db, c.id, name="暂候资料", source_refs=[{"document_id": str(doc.id)}])
    ready = topic(db, c.id, name="其它内容")
    opened = publish_question(db, c.id, [first], method="AI")
    batch = save_question_batch(db, c.id, [choice([deferred]), choice([ready])])
    job = analysis_job(db, doc, status="RUNNING")
    answer_question(db, c.id, opened.id, AnswerInput(option="没有讲", idempotency_key=uuid4()))
    assert current(db, c.id).payload["related_topics"] == [str(ready.id)]
    assert batch.cursor == 0 and [item["status"] for item in batch.questions] == ["READY", "PUBLISHED"]
    q = current(db, c.id)
    answer_question(db, c.id, q.id, AnswerInput(option="没有讲", idempotency_key=uuid4()))
    assert current(db, c.id) is None and db.get(PlannerDecision, c.id).action == "WAIT_ANALYSIS"
    assert db.get(QuestionPlanningTask, c.id) is None
    assert batch.questions[0]["status"] == "READY"
    job.status = "SUCCEEDED"
    db.flush()
    resumed = next_question(db, c.id)
    assert resumed.payload["related_topics"] == [str(deferred.id)]
    assert db.get(QuestionContext, resumed.id).batch_id == batch.id
    assert batch.status == "EXHAUSTED" and db.get(QuestionPlanningTask, c.id) is None


def test_budget_pause_retains_queue_and_resume_reuses_it(scope_db, monkeypatch):
    db = scope_db
    monkeypatch.setattr(settings, "max_questions_per_evidence_round", 2)
    c = course(db)
    rows = [topic(db, c.id, name=f"内容 {index:02d}") for index in range(3)]
    opened = publish_question(db, c.id, [rows[0]], method="AI")
    batch = save_question_batch(db, c.id, [choice([rows[1]]), choice([rows[2]])])
    answer_question(db, c.id, opened.id, AnswerInput(option="详细讲过", idempotency_key=uuid4()))
    answer_question(db, c.id, current(db, c.id).id, AnswerInput(option="详细讲过", idempotency_key=uuid4()))
    assert current(db, c.id) is None
    assert db.get(PlannerDecision, c.id).action == "FINALIZE_PARTIAL" and batch.cursor == 1
    assert batch.questions[1]["status"] == "READY"
    set_session_paused(db, c.id, False)
    q = current(db, c.id)
    assert q.payload["related_topics"] == [str(rows[2].id)]
    for _ in range(3):
        set_session_paused(db, c.id, True)
        set_session_paused(db, c.id, False)
        assert current(db, c.id).id == q.id
    assert db.get(PlannerDecision, c.id).questions_asked == 1
    assert db.get(QuestionPlanningTask, c.id) is None


def test_provider_failure_prepares_fallback_batch_once(scope_db, monkeypatch):
    db = scope_db
    c = course(db)
    rows = [topic(db, c.id, name=f"候选 {index:02d}") for index in range(7)]
    next_question(db, c.id)
    db.commit()
    sessions = sessionmaker(db.get_bind(), expire_on_commit=False)
    monkeypatch.setattr(background_planner, "SessionLocal", sessions)
    calls = []
    class Chain:
        def invoke(self, messages):
            calls.append(messages)
            raise RuntimeError("synthetic provider failure")
    monkeypatch.setattr(background_planner, "AIQuestionPlanner", lambda cfg, **kwargs: AIQuestionPlanner(cfg, chain=Chain(), **kwargs))
    assert background_planner.process_planning_task(background_planner.claim_planning_task())
    for index in range(5):
        with sessions.begin() as request:
            q = current(request, c.id)
            assert request.get(QuestionContext, q.id).selection_method == "RULE_FALLBACK"
            answer_question(request, c.id, q.id, AnswerInput(option="不确定", idempotency_key=uuid4()))
            assert request.get(QuestionPlanningTask, c.id).status == ("PENDING" if index == 4 else "FAILED")
        assert len(calls) == 1
