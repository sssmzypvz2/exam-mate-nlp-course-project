"""Personal-session HTTP contracts for group confirmations and pause controls.

Uses relational SQLite and provider substitutes, not real PostgreSQL/models.
"""
from uuid import UUID, uuid4
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import background_planner
from app.config import settings
from app.db import AccountUser, Course, PlannerDecision, QuestionPlanningTask, ScopeAnswer, ScopeAnswerItem, ScopeCorrection, ScopeQuestion, TopicDiscovery, get_db
from app.discovery import ensure_discovery
from app.main import app
from app.scope_engine import next_question, planning_snapshot, publish_question
from tests.scope_sqlite import analysis_job, course, document, topic
from tests.scope_sqlite import scope_db as scope_db

ORIGIN = {"Origin": "http://127.0.0.1:5174"}


@pytest.fixture
def account_api(scope_db, monkeypatch, tmp_path):
    db = scope_db
    monkeypatch.setattr(settings, "account_auth_enabled", True)
    monkeypatch.setattr(settings, "registration_enabled", True)
    monkeypatch.setattr(settings, "ai_question_planning_enabled", True)
    monkeypatch.setattr(settings, "web_allowed_origins", ORIGIN["Origin"])
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    monkeypatch.setattr(background_planner, "AIQuestionPlanner", Mock(side_effect=AssertionError("HTTP called a model")))
    app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(app) as client:
            client.headers.update(ORIGIN)
            signed = client.post("/auth/register", json={"username": "group_tester", "password": "Independent-test-password!"})
            assert signed.status_code == 200
            user = db.get(AccountUser, UUID(signed.json()["user"]["id"]))
            yield client, db, user
    finally:
        app.dependency_overrides.clear()


def owned_course(db, user):
    c = course(db)
    c.owner_id = user.id
    return c


def test_http_questions_are_read_only_and_pause_is_persistent_idempotent(account_api):
    client, db, user = account_api
    c = owned_course(db, user)
    a, b = topic(db, c.id, name="IP 地址"), topic(db, c.id, name="子网划分")
    q = publish_question(db, c.id, [a, b], method="AI", gain=.8)
    db.commit()
    for _ in range(3):
        response = client.get(f"/questions?course_id={c.id}")
        assert response.status_code == 200
        value = response.json()
        assert value["question"]["selection_method"] == "AI"
        assert len(value["question"]["payload"]["topic_summaries"]) == 2
        assert value["question"]["expected_information_gain"] == .8
    assert db.get(PlannerDecision, c.id).questions_asked == 1
    for _ in range(3):
        paused = client.post("/pause", json={"course_id": str(c.id)})
        assert paused.status_code == 200 and paused.json()["session_paused"]
        assert paused.json()["reason"] == "PAUSED"
        assert paused.json()["question"]["id"] == str(q.id)
        assert db.get(ScopeQuestion, q.id).status == "OPEN"
        assert client.post("/answer", json={"course_id": str(c.id), "question_id": str(q.id), "option": "没有讲", "idempotency_key": str(uuid4())}).status_code == 409
        resumed = client.post("/resume", json={"course_id": str(c.id)})
        assert resumed.status_code == 200 and not resumed.json()["session_paused"]
        assert resumed.json()["question"]["id"] == str(q.id)
    assert db.get(PlannerDecision, c.id).questions_asked == 1
    assert db.scalar(select(func.count()).select_from(ScopeAnswer)) == 0
    background_planner.AIQuestionPlanner.assert_not_called()


def test_http_batch_updates_only_selected_and_history_correction_revoke_are_per_item(account_api):
    client, db, user = account_api
    c = owned_course(db, user)
    a, b = topic(db, c.id, name="IP 地址"), topic(db, c.id, name="子网划分")
    child = topic(db, c.id, name="IPv6 地址")
    q = publish_question(db, c.id, [a, b], method="AI")
    db.commit()
    body = {"course_id": str(c.id), "question_id": str(q.id), "option": "没有讲",
            "selected_topic_ids": [str(b.id)], "idempotency_key": str(uuid4())}
    assert client.post("/answer", json={**body, "selected_topic_ids": []}).status_code == 422
    assert client.post("/answer", json={**body, "selected_topic_ids": [str(child.id)]}).status_code == 422
    answer = client.post("/answer", json=body)
    assert answer.status_code == 200
    assert len(answer.json()["topics"]) == 2
    assert a.status == child.status == "UNCERTAIN" and a.revision == child.revision == 0
    assert b.status == "NOT_COVERED" and b.confidence == 1
    assert ensure_discovery(db, a).paused_hash is None and a.retry_after is None
    assert client.post("/answer", json=body).json()["idempotent_replay"] is True
    assert db.scalar(select(func.count()).select_from(ScopeAnswer)) == 1
    assert db.scalar(select(func.count()).select_from(ScopeAnswerItem)) == 2
    item = db.scalar(select(ScopeAnswerItem).where(ScopeAnswerItem.topic_id == b.id))
    correction = {"course_id": str(c.id), "topic_id": str(b.id), "action": "SET", "option": "简单提过",
                  "expected_revision": b.revision, "idempotency_key": str(uuid4())}
    assert client.post("/correction", json=correction).status_code == 200
    saved = db.scalar(select(ScopeCorrection).where(ScopeCorrection.topic_id == b.id))
    assert saved.supersedes_id == item.id
    assert client.post("/correction", json={"course_id": str(c.id), "topic_id": str(b.id), "action": "REVOKE",
        "expected_revision": b.revision, "idempotency_key": str(uuid4())}).status_code == 200
    assert b.status == "UNKNOWN" and db.get(TopicDiscovery, b.id).active_confirmation_id is None
    events = client.get(f"/courses/{c.id}/history").json()["events"]
    answers = [event for event in events if event["kind"] == "ANSWER"]
    assert len(answers) == 1 and answers[0]["topic_id"] == str(b.id)
    background_planner.AIQuestionPlanner.assert_not_called()


def test_http_queueing_never_calls_model_and_foreign_pause_is_hidden(account_api):
    client, db, user = account_api
    c = owned_course(db, user)
    topic(db, c.id)
    assert next_question(db, c.id) is None
    db.commit()
    for _ in range(3):
        response = client.get(f"/questions?course_id={c.id}")
        assert response.status_code == 200 and response.json()["reason"] == "PLANNING"
    assert db.get(QuestionPlanningTask, c.id).attempts == 0
    assert client.post("/pause", json={"course_id": str(c.id)}).json()["session_paused"]
    assert db.get(QuestionPlanningTask, c.id).status == "PAUSED"
    assert client.post("/resume", json={"course_id": str(c.id)}).json()["reason"] == "PLANNING"
    other = AccountUser(username="other_account", display_name="Other", password_hash="not-a-real-password", active=True)
    db.add(other)
    db.flush()
    foreign = owned_course(db, other)
    db.commit()
    assert client.post("/pause", json={"course_id": str(foreign.id)}).status_code == 404
    assert client.post("/resume", json={"course_id": str(foreign.id)}).status_code == 404
    assert client.post("/pause", json={"course_id": str(c.id)}, headers={"Origin": "https://foreign.example"}).status_code == 403
    background_planner.AIQuestionPlanner.assert_not_called()


def test_scope_progress_is_mean_certainty_with_conflicts_zero_and_exclusions_one(account_api):
    client, db, user = account_api
    empty = owned_course(db, user)
    db.commit()
    initial = client.get(f"/syllabus?course_id={empty.id}").json()["scope_progress"]
    assert initial["certainty_ratio"] is None and initial["resolved_ratio"] is None
    topic(db, empty.id, name="Uncertain", confidence=.4)
    topic(db, empty.id, name="Not taught", status="NOT_COVERED", confidence=1, teaching_depth="NOT_COVERED")
    conflict = topic(db, empty.id, name="Conflict", status="CONFIRMED", confidence=1, teaching_depth="BRIEF")
    ensure_discovery(db, conflict).has_conflict = True
    topic(db, empty.id, name="Unknown", status="UNKNOWN", confidence=0)
    db.commit()
    response = client.get(f"/syllabus?course_id={empty.id}")
    assert response.status_code == 200
    value = response.json()
    progress = value["scope_progress"]
    assert progress == {"candidate_count": 4, "resolved_count": 1, "unresolved_count": 3,
                        "conflict_count": 1, "resolved_ratio": .25, "certainty_ratio": .35,
                        "range_certainty_ratio": .35, "inferred_count": 0,
                        "active_scope_count": 0, "answered_scope_count": 0}
    assert value["exam_scope_status"] == "UNKNOWN"
    background_planner.AIQuestionPlanner.assert_not_called()


def test_reanalysis_invalidates_planning_snapshot_but_worker_status_transition_does_not(account_api):
    _client, db, user = account_api
    c = owned_course(db, user)
    topic(db, c.id)
    doc = document(db, c.id)
    before = planning_snapshot(db, c.id)[0]
    job = analysis_job(db, doc, status="QUEUED")
    queued = planning_snapshot(db, c.id)[0]
    assert queued != before
    job.status = "RUNNING"
    db.flush()
    assert planning_snapshot(db, c.id)[0] == queued
    job.status = "FAILED"
    db.flush()
    assert planning_snapshot(db, c.id)[0] == before
