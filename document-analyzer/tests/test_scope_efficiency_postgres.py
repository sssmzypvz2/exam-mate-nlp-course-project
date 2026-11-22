"""Real PG, synthetic provider: explicit group coverage and >30-answer continuity."""
import json
import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app import background_planner
from app.ai_question_planner import AIQuestionPlanner
from app.config import settings
from app.db import (
    Base,
    Course,
    CourseScopeRecord,
    PlannerDecision,
    ScopeAnswer,
    ScopeQuestion,
    ScopeTopic,
    TopicDiscovery,
)
from app.question_agent import AnswerInput
from app.scope_engine import answer_question, next_question, set_session_paused
from app.services.course_service import CourseBackendService
from tests.postgres_helpers import cleanup_courses
from tests.scope_sqlite import analysis_job, course, document, topic

pytestmark = pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="No disposable PostgreSQL")


@pytest.fixture
def efficiency_pg(monkeypatch):
    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    ids = []
    monkeypatch.setattr(settings, "ai_question_planning_enabled", True)
    monkeypatch.setattr(settings, "max_questions_per_evidence_round", None)
    monkeypatch.setattr(settings, "ai_question_batch_size", 20)
    monkeypatch.setattr(background_planner, "SessionLocal", sessions)
    try:
        yield sessions, ids
    finally:
        with engine.begin() as db:
            cleanup_courses(db, ids)
        engine.dispose()


def option_provider(monkeypatch):
    calls = []

    class OptionChain:
        def invoke(self, messages):
            payload = json.loads(messages[-1][1])
            calls.append(payload)
            chosen = payload["question_options"][:payload["max_question_count"]]
            return {"questions": [{"group_id": item["id"],
                "reason": "Synthetic fixture: distinct explicit groups reduce remaining uncertainty.",
                "expected_information_gain": .8} for item in chosen]}

    monkeypatch.setattr(background_planner, "AIQuestionPlanner",
        lambda cfg, **kwargs: AIQuestionPlanner(cfg, chain=OptionChain(), **kwargs))
    return calls


def current(db, cid):
    return db.scalar(select(ScopeQuestion).where(ScopeQuestion.course_id == cid, ScopeQuestion.status == "OPEN"))


def test_pg_option_adapter_confirms_sixteen_explicit_topics_in_two_cached_answers(efficiency_pg, monkeypatch):
    sessions, ids = efficiency_pg
    with sessions.begin() as db:
        c = course(db, "Synthetic efficient coverage " + uuid4().hex)
        cid = c.id
        ids.append(cid)
        for group in range(2):
            doc = document(db, cid, filename=f"Self authored group {group}.pdf")
            analysis_job(db, doc)
            for index in range(8):
                topic(db, cid, name=f"明确项目 {group}-{index}", chapter=f"专题 {group}",
                    source_refs=[{"document_id": str(doc.id), "source_type": "TEACHER_SLIDES",
                        "page": 1, "content_role": "EXPLANATION", "extraction_quality": .95}])
        next_question(db, cid)
    calls = option_provider(monkeypatch)
    assert background_planner.process_planning_task(background_planner.claim_planning_task())
    assert len(calls) == 1 and len(calls[0]["question_options"]) == 2
    answered = set()
    for index in range(2):
        with sessions.begin() as db:
            question = current(db, cid)
            members = set(question.payload["related_topics"])
            assert len(members) == 8 and not answered.intersection(members)
            answer_question(db, cid, question.id, AnswerInput(option="详细讲过", idempotency_key=uuid4()))
            answered.update(members)
            rows = db.scalars(select(ScopeTopic).where(ScopeTopic.course_id == cid)).all()
            assert sum(row.status == "CONFIRMED" for row in rows) == (index + 1) * 8
            discoveries = {row.id: db.get(TopicDiscovery, row.id) for row in rows}
            syllabus = CourseBackendService.build_syllabus(db.get(Course, cid), db.get(CourseScopeRecord, cid), rows, [], discoveries)
            assert syllabus.scope_progress.certainty_ratio == pytest.approx(.6 if index == 0 else 1)
        assert len(calls) == 1
    assert len(answered) == 16
    with sessions() as db:
        assert current(db, cid) is None
        assert db.get(PlannerDecision, cid).action == "FINALIZE"


def test_pg_default_continues_to_second_batch_and_past_thirty_answers(efficiency_pg, monkeypatch):
    sessions, ids = efficiency_pg
    with sessions.begin() as db:
        c = course(db, "Synthetic continuity " + uuid4().hex)
        cid = c.id
        ids.append(cid)
        for index in range(32):
            topic(db, cid, name=f"独立条目 {index:02d}", chapter=f"独立专题 {index:02d}")
        next_question(db, cid)
    calls = option_provider(monkeypatch)
    assert background_planner.process_planning_task(background_planner.claim_planning_task())
    assert len(calls) == 1 and calls[0]["max_question_count"] == 20
    for index in range(31):
        with sessions.begin() as db:
            q = current(db, cid)
            assert q is not None
            qid = q.id
            answer = AnswerInput(option="没有讲", idempotency_key=uuid4())
            answer_question(db, cid, qid, answer)
            pending = current(db, cid)
            pending_id = pending.id if pending else None
            assert answer_question(db, cid, qid, answer).idempotent_replay
            again = current(db, cid)
            assert (again.id if again else None) == pending_id
        if index == 19:
            assert background_planner.process_planning_task(background_planner.claim_planning_task())
            assert len(calls) == 2
        else:
            assert len(calls) == (1 if index < 19 else 2)
    with sessions.begin() as db:
        plan = db.get(PlannerDecision, cid)
        qid = current(db, cid).id
        assert plan.questions_asked == 32 and plan.action == "ASK_TOPIC"
        assert db.scalar(select(func.count()).select_from(ScopeAnswer).where(ScopeAnswer.course_id == cid)) == 31
        set_session_paused(db, cid, True)
    with sessions.begin() as db:
        assert next_question(db, cid) is None
        assert current(db, cid).id == qid
        set_session_paused(db, cid, False)
        assert current(db, cid).id == qid
        assert db.get(PlannerDecision, cid).questions_asked == 32
    assert len(calls) == 2
