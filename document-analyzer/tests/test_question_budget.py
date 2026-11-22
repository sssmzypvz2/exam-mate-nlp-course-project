"""Optional question limits on isolated SQLite; no provider requests."""

from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from app.config import Settings, settings
from app.db import PlannerDecision, QuestionPlanningTask, ScopeAnswer, ScopeQuestion
from app.question_agent import AnswerInput
from app.scope_engine import answer_question, next_question, set_session_paused
from app.services.course_service import CourseBackendService
from tests.scope_sqlite import course, topic
from tests.scope_sqlite import scope_db as scope_db  # noqa: PLC0414 - pytest fixture re-export


def test_question_limit_defaults_to_unlimited(monkeypatch):
    monkeypatch.delenv("MAX_QUESTIONS_PER_EVIDENCE_ROUND", raising=False)
    assert Settings(_env_file=None).max_questions_per_evidence_round is None


@pytest.mark.parametrize("value", [None, "", "  ", "none", "NULL"])
def test_empty_optional_question_limit_is_unlimited(value):
    assert Settings(_env_file=None, max_questions_per_evidence_round=value).max_questions_per_evidence_round is None


@pytest.mark.parametrize("value", [0, -1])
def test_explicit_question_limit_must_be_positive(value):
    with pytest.raises(ValidationError, match="max_questions_per_evidence_round must be positive"):
        Settings(_env_file=None, max_questions_per_evidence_round=value)


def test_question_limit_parses_optional_environment(monkeypatch):
    monkeypatch.setenv("MAX_QUESTIONS_PER_EVIDENCE_ROUND", "")
    assert Settings(_env_file=None).max_questions_per_evidence_round is None
    monkeypatch.setenv("MAX_QUESTIONS_PER_EVIDENCE_ROUND", "12")
    assert Settings(_env_file=None).max_questions_per_evidence_round == 12


def test_unlimited_confirmation_continues_past_thirty_without_resetting_history(scope_db, monkeypatch):
    monkeypatch.setattr(settings, "max_questions_per_evidence_round", None)
    db = scope_db
    c = course(db)
    for index in range(37):
        topic(db, c.id, name=f"候选 {index:02d}")
    q = next_question(db, c.id)
    for _index in range(35):
        answer_question(db, c.id, q.id, AnswerInput(option="没有讲", idempotency_key=uuid4()))
        plan = db.get(PlannerDecision, c.id)
        assert plan.action == "ASK_TOPIC"
        q = db.get(ScopeQuestion, plan.question_id)
        assert q.status == "OPEN"
    assert db.scalar(select(func.count()).select_from(ScopeAnswer)) == 35
    assert plan.questions_asked == 36 and plan.round_id == 0
    set_session_paused(db, c.id, True)
    set_session_paused(db, c.id, False)
    assert plan.questions_asked == 36 and plan.round_id == 0
    assert plan.question_id == q.id


def test_old_budget_stop_can_replan_after_limit_removed_without_overriding_manual_pause(scope_db, monkeypatch):
    db = scope_db
    c = course(db)
    topic(db, c.id, name="已回答")
    topic(db, c.id, name="尚待确认")
    monkeypatch.setattr(settings, "max_questions_per_evidence_round", 1)
    q = next_question(db, c.id)
    answer_question(db, c.id, q.id, AnswerInput(option="不确定", idempotency_key=uuid4()))
    plan = db.get(PlannerDecision, c.id)
    assert plan.action == "FINALIZE_PARTIAL" and plan.questions_asked == 1
    answer_id = db.scalar(select(ScopeAnswer.id))
    db.commit()

    monkeypatch.setattr(settings, "max_questions_per_evidence_round", None)
    service = CourseBackendService(db)
    resumed = service.plan(c.id)
    assert resumed.reason == "AWAITING_ANSWER"
    assert plan.action == "ASK_TOPIC" and plan.questions_asked == 2
    next_question_id = resumed.question.id
    set_session_paused(db, c.id, True)
    db.commit()
    assert service.plan(c.id).reason == "PAUSED"
    assert plan.session_paused and plan.questions_asked == 2
    set_session_paused(db, c.id, False)
    assert plan.action == "ASK_TOPIC" and plan.questions_asked == 2
    assert plan.question_id == next_question_id
    assert db.scalar(select(ScopeAnswer.id)) == answer_id
    assert db.get(ScopeQuestion, q.id).status == "ANSWERED"


@pytest.mark.parametrize("limit,already_asked,expected_cap", [(None, 40, 20), (30, 28, 2), (30, 0, 20)])
def test_batch_cap_only_uses_remaining_count_when_limit_is_explicit(scope_db, monkeypatch, limit, already_asked, expected_cap):
    monkeypatch.setattr(settings, "max_questions_per_evidence_round", limit)
    monkeypatch.setattr(settings, "ai_question_planning_enabled", True)
    monkeypatch.setattr(settings, "ai_question_batch_size", 20)
    db = scope_db
    c = course(db)
    topic(db, c.id)
    assert next_question(db, c.id) is None
    plan = db.get(PlannerDecision, c.id)
    plan.questions_asked = already_asked
    assert next_question(db, c.id) is None
    assert db.get(QuestionPlanningTask, c.id).payload["batch_size"] == expected_cap
    assert plan.action == "PLANNING" and plan.questions_asked == already_asked
