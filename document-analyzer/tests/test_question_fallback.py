"""Safe grouped rule fallback; isolated SQLite and counted provider failures."""

from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app import background_planner
from app.ai_question_planner import AIQuestionPlanner
from app.config import settings
from app.db import QuestionContext, QuestionPlanningTask, ScopeQuestion
from app.discovery import ensure_discovery
from app.question_agent import AnswerInput
from app.scope_engine import answer_question, next_question
from tests.scope_sqlite import course, document, topic
from tests.scope_sqlite import scope_db as scope_db  # noqa: PLC0414 - pytest fixture re-export


def candidate(name, *, chapter="线性结构", doc_id=None, page=None, conflict=False):
    source = {"document_id": str(doc_id)} if doc_id else {}
    if page is not None:
        source["page"] = page
    return {"id": str(uuid4()), "name": name, "chapter": chapter,
            "importance": .8, "confidence": .2, "has_conflict": conflict,
            "sources": [source] if source else []}


def test_fallback_groups_nearby_explicit_items_and_keeps_conflicts_individual():
    doc_id = uuid4()
    rows = [candidate("栈", doc_id=doc_id, page=2), candidate("队列", doc_id=doc_id, page=3),
            candidate("双端队列", doc_id=doc_id, page=3),
            candidate("已有决定冲突", doc_id=doc_id, page=3, conflict=True)]
    result = background_planner._fallback_batch(rows, "AI_PLANNER_PROVIDER_FAILED", 20)
    questions = result["questions"]
    assert questions[0]["topic_ids"] == [rows[-1]["id"]]
    assert any(len(question["topic_ids"]) == 2 for question in questions)
    assert len({identifier for question in questions for identifier in question["topic_ids"]}) == len(rows)
    assert all(question["selection_method"] == "RULE_FALLBACK" for question in questions)
    assert all(question["expected_information_gain"] is None for question in questions)
    # Queue and double-ended queue can never be siblings in a single rule group.
    assert not any({rows[1]["id"], rows[2]["id"]}.issubset(question["topic_ids"]) for question in questions)


def test_fallback_does_not_group_missing_or_distant_or_other_document_positions():
    doc_id = uuid4()
    rows = [candidate("栈", doc_id=doc_id, page=1), candidate("队列", doc_id=doc_id, page=20),
            candidate("顺序表", doc_id=uuid4(), page=1), candidate("链表", doc_id=doc_id)]
    result = background_planner._fallback_batch(rows, "AI_PLANNER_NOT_CONFIGURED", 20)
    assert len(result["questions"]) == len(rows)
    assert all(len(question["topic_ids"]) == 1 for question in result["questions"])
    assert len(background_planner._fallback_batch(rows, "AI_PLANNER_NOT_CONFIGURED", 2)["questions"]) == 2


def test_failed_provider_publishes_group_and_partial_answer_keeps_unselected_state(scope_db, monkeypatch):
    db = scope_db
    monkeypatch.setattr(settings, "ai_question_planning_enabled", True)
    monkeypatch.setattr(settings, "max_questions_per_evidence_round", None)
    c = course(db)
    doc = document(db, c.id)
    rows = [topic(db, c.id, name=name, source_refs=[{"document_id": str(doc.id), "page": page}])
            for name, page in [("栈", 2), ("队列", 3), ("链表", 4)]]
    next_question(db, c.id)
    db.commit()
    sessions = sessionmaker(db.get_bind(), expire_on_commit=False)
    monkeypatch.setattr(background_planner, "SessionLocal", sessions)
    calls = []

    class Chain:
        def invoke(self, _messages):
            calls.append(True)
            raise RuntimeError("synthetic provider failure")

    monkeypatch.setattr(background_planner, "AIQuestionPlanner",
        lambda cfg, **kwargs: AIQuestionPlanner(cfg, chain=Chain(), **kwargs))
    assert background_planner.process_planning_task(background_planner.claim_planning_task())
    db.expire_all()
    q = db.scalar(select(ScopeQuestion).where(ScopeQuestion.course_id == c.id, ScopeQuestion.status == "OPEN"))
    assert set(q.payload["related_topics"]) == {str(row.id) for row in rows}
    assert db.get(QuestionContext, q.id).selection_method == "RULE_FALLBACK"
    assert db.get(QuestionPlanningTask, c.id).status == "FAILED" and len(calls) == 1
    untouched = {row.id: (row.status, row.confidence, row.revision, row.retry_after,
                          ensure_discovery(db, row).paused_hash) for row in rows[1:]}
    answer_question(db, c.id, q.id, AnswerInput(option="没有讲", selected_topic_ids=[rows[0].id],
                                              idempotency_key=uuid4()))
    for row in rows[1:]:
        assert (row.status, row.confidence, row.revision, row.retry_after,
                ensure_discovery(db, row).paused_hash) == untouched[row.id]
    assert rows[0].status == "NOT_COVERED" and rows[0].confidence == 1 and len(calls) == 1
