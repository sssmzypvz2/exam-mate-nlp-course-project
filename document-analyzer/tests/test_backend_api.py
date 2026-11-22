from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.api.router import get_service
from app.config import settings
from app.main import app
from app.question_service import ScopeServiceError


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "api_token", "test-token")
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    service = Mock()
    app.dependency_overrides[get_service] = lambda: service
    with TestClient(app) as client:
        yield client, service
    app.dependency_overrides.clear()


def test_five_public_endpoints_exist_and_require_auth(client):
    http, _service = client
    paths = http.get("/openapi.json").json()["paths"]
    for path, method in (
        ("/upload", "post"),
        ("/analyze", "post"),
        ("/syllabus", "get"),
        ("/questions", "get"),
        ("/answer", "post"),
    ):
        assert method in paths[path]
    assert http.get(f"/syllabus?course_id={uuid4()}").status_code == 401


def test_upload_only_registers_file_and_cleans_duplicates(client, tmp_path):
    http, service = client
    course_id, document_id = uuid4(), uuid4()
    service.register_upload.return_value = {
        "course_id": course_id,
        "document_id": document_id,
        "filename": "lecture.pdf",
        "duplicate": True,
        "analysis_state": "UPLOADED",
    }
    response = http.post(
        "/upload",
        headers={"Authorization": "Bearer test-token"},
        data={"course_id": str(course_id)},
        files={"file": ("lecture.pdf", b"%PDF-1.4\n")},
    )
    assert response.status_code == 201
    service.analyze.assert_not_called()
    assert not list(tmp_path.iterdir())


def test_analyze_returns_trackable_tasks(client):
    http, service = client
    course_id, document_id, job_id = uuid4(), uuid4(), uuid4()
    at = datetime.now(UTC)
    service.analyze.return_value = {
        "course_id": course_id,
        "jobs": [
            {
                "id": job_id,
                "document_id": document_id,
                "status": "QUEUED",
                "attempts": 0,
                "warnings": [],
                "error_code": None,
                "created_at": at,
                "updated_at": at,
            }
        ],
    }
    response = http.post(
        "/analyze",
        headers={"Authorization": "Bearer test-token"},
        json={"course_id": str(course_id), "document_ids": [str(document_id)]},
    )
    assert response.status_code == 202
    assert response.json()["jobs"][0]["id"] == str(job_id)


def test_course_id_is_required_for_reads(client):
    http, _service = client
    assert http.get("/syllabus", headers={"Authorization": "Bearer test-token"}).status_code == 422


def test_questions_distinguishes_no_question_reason_and_disables_cache(client):
    http, service = client
    course_id = uuid4()
    service.questions.return_value = {
        "course_id": course_id,
        "revision": 4,
        "question": None,
        "reason": "COOLDOWN",
    }
    response = http.get(
        f"/questions?course_id={course_id}", headers={"Authorization": "Bearer test-token"}
    )
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json()["reason"] == "COOLDOWN"


def test_wrong_course_error_is_mapped_to_404(client):
    http, service = client
    service.analyze.side_effect = ScopeServiceError("Wrong course", 404)
    response = http.post(
        "/analyze", headers={"Authorization": "Bearer test-token"}, json={"course_id": str(uuid4())}
    )
    assert response.status_code == 404


def test_answer_accepts_exact_option_and_returns_scope_update(client):
    http, service = client
    course_id, question_id, topic_id = uuid4(), uuid4(), uuid4()
    service.answer.return_value = {
        "course_id": course_id,
        "revision": 5,
        "question_id": question_id,
        "topic": {
            "id": topic_id,
            "name": "分部积分法",
            "chapter": "第三章",
            "importance": 0.9,
            "confidence": 1,
            "status": "NOT_COVERED",
            "teaching_depth": "NOT_COVERED",
            "revision": 1,
            "retry_after": None,
        },
        "idempotent_replay": False,
    }
    response = http.post(
        "/answer",
        headers={"Authorization": "Bearer test-token"},
        json={
            "course_id": str(course_id),
            "question_id": str(question_id),
            "option": "没有讲",
            "idempotency_key": str(uuid4()),
        },
    )
    assert response.status_code == 200
    assert response.json()["topic"]["confidence"] == 1
    assert response.json()["topic"]["status"] == "NOT_COVERED"


def test_scope_revision_created_and_incremented_in_caller_transaction():
    from app.scope_version import touch_scope

    db = Mock()
    db.get.return_value = None
    assert touch_scope(db, uuid4()) == 1
    record = db.add.call_args.args[0]
    db.get.return_value = record
    assert touch_scope(db, record.course_id) == 2
    db.commit.assert_not_called()
