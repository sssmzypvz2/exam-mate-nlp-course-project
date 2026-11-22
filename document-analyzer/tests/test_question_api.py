from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient

from app import main
from app.config import settings
from app.db import get_db
from app.question_agent import AmbiguousAnswer, ScopeTopicState
from app.question_service import AnswerResult
from tests.test_question_service import question, row


def test_question_and_answer_api_contract(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "api_token", "test-token")
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    topic = row()
    pending = question(topic)
    pending.priority = 0.72
    pending.payload = {
        "question": "老师有没有讲过分部积分法？",
        "options": ["详细讲过", "简单提过", "没有讲", "不确定"],
        "related_topics": [str(topic.id)],
    }
    monkeypatch.setattr(main, "next_question", lambda db, course_id: pending)
    result = AnswerResult(
        question_id=pending.id,
        topic=ScopeTopicState(
            id=topic.id,
            name=topic.name,
            importance=0.9,
            confidence=1,
            status="CONFIRMED",
            teaching_depth="BRIEF",
            revision=1,
        ),
        idempotent_replay=False,
    )
    monkeypatch.setattr(main, "answer_question", lambda *args: result)
    db = Mock()
    main.app.dependency_overrides[get_db] = lambda: db
    headers = {"Authorization": "Bearer test-token"}
    try:
        with TestClient(main.app) as client:
            response = client.post(f"/v1/courses/{topic.course_id}/questions/next", headers=headers)
            assert response.status_code == 200
            payload = response.json()["payload"]
            assert set(payload) == {"question", "options", "related_topics", "topic_summaries"}
            response = client.post(
                f"/v1/courses/{topic.course_id}/questions/{pending.id}/answer",
                headers=headers,
                json={"option": "简单提过", "idempotency_key": str(uuid4())},
            )
            assert response.status_code == 200
            assert response.json()["topic"]["status"] == "CONFIRMED"
            assert response.json()["topic"]["confidence"] == 1
            assert response.json()["topic"]["teaching_depth"] == "BRIEF"
    finally:
        main.app.dependency_overrides.clear()


def test_no_eligible_question_returns_204(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "api_token", "test-token")
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    monkeypatch.setattr(main, "next_question", lambda db, course_id: None)
    main.app.dependency_overrides[get_db] = lambda: Mock()
    try:
        with TestClient(main.app) as client:
            response = client.post(
                f"/v1/courses/{uuid4()}/questions/next",
                headers={"Authorization": "Bearer test-token"},
            )
            assert response.status_code == 204
            assert response.content == b""
    finally:
        main.app.dependency_overrides.clear()


def test_ambiguous_answer_is_422_and_rolls_back(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "api_token", "test-token")
    monkeypatch.setattr(settings, "upload_dir", tmp_path)

    def ambiguous(*args):
        raise AmbiguousAnswer("请选择当前知识点的选项")

    monkeypatch.setattr(main, "answer_question", ambiguous)
    db = Mock()
    main.app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(main.app) as client:
            response = client.post(
                f"/v1/courses/{uuid4()}/questions/{uuid4()}/answer",
                headers={"Authorization": "Bearer test-token"},
                json={"text": "我不会", "idempotency_key": str(uuid4())},
            )
            assert response.status_code == 422
            db.rollback.assert_called_once()
            db.commit.assert_not_called()
    finally:
        main.app.dependency_overrides.clear()


def test_confidence_patch_cannot_override_user_confirmation(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "api_token", "test-token")
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    monkeypatch.setattr(main, "lock_course", lambda *args: None)
    topic = row(status="CONFIRMED", confidence=1, teaching_depth="BRIEF")
    db = Mock()
    db.scalar.return_value = topic
    main.app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(main.app) as client:
            response = client.patch(
                f"/v1/courses/{topic.course_id}/scope/topics/{topic.id}",
                headers={"Authorization": "Bearer test-token"},
                json={"confidence": 0.2},
            )
            assert response.status_code == 409
            assert topic.confidence == 1
            db.commit.assert_not_called()
    finally:
        main.app.dependency_overrides.clear()
