"""Owned workspace HTTP behavior on a relational SQLite test database.

No model provider is called. PostgreSQL lock/concurrency behavior is exercised by
the separate explicitly configured PostgreSQL integration suite.
"""

from contextlib import contextmanager
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.api.schemas import AnswerRequest, CorrectionRequest, DocumentUpdate
from app.config import settings
from app.db import AccountUser, Course, Job, ScopeCorrection, ScopeQuestion, WorkspaceEvent, get_db
from app.question_agent import QuestionGenerator
from app.scope_common import topic_state
from app.security import Principal, current_principal
from app.services.course_service import CourseBackendService
from app.workspace_api import router
from tests.scope_sqlite import analysis_job, document, scope_session, topic


@contextmanager
def workspace(monkeypatch, tmp_path):
    with scope_session() as db:
        users = []
        for username in ("alice", "bob"):
            user = AccountUser(
                id=uuid4(),
                username=username,
                display_name=username,
                password_hash="test-only-never-valid",
                role="USER",
                active=True,
                must_change_password=False,
            )
            db.add(user)
            users.append(user)
        db.commit()
        identity = [Principal(users[0].id, users[0].username, "USER")]
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[current_principal] = lambda: identity[0]
        monkeypatch.setattr(settings, "upload_dir", tmp_path)
        with TestClient(app) as client:
            yield db, client, identity, users


def test_personal_courses_rename_archive_restore_and_ownership(monkeypatch, tmp_path):
    with workspace(monkeypatch, tmp_path) as (db, client, identity, users):
        assert client.get("/courses").json() == {"courses": []}
        for name in (" ", "a\nname", "x" * 201):
            assert client.post("/courses", json={"name": name}).status_code == 422
        response = client.post("/courses", json={"name": " 数据结构 "})
        assert response.status_code == 201
        course = response.json()
        identifier = course["id"]
        assert course["name"] == "数据结构" and not course["archived"]
        assert db.get(Course, UUID(identifier)).owner_id == users[0].id
        assert client.patch(f"/courses/{identifier}", json={"name": "数据结构A"}).status_code == 200
        assert client.patch(f"/courses/{identifier}", json={}).status_code == 422
        assert (
            client.patch(f"/courses/{identifier}", json={"owner_id": str(users[1].id)}).status_code
            == 422
        )
        assert client.patch(f"/courses/{identifier}", json={"archived": True}).json()["archived"]
        assert client.get("/courses").json()["courses"] == []
        assert len(client.get("/courses?archived=archived").json()["courses"]) == 1
        assert client.patch(f"/courses/{identifier}", json={"archived": False}).status_code == 200
        count = db.scalar(select(func.count()).select_from(WorkspaceEvent))
        client.patch(f"/courses/{identifier}", json={"archived": False})
        assert db.scalar(select(func.count()).select_from(WorkspaceEvent)) == count
        identity[0] = Principal(users[1].id, users[1].username, "ADMIN")
        assert client.get("/courses?archived=all").json()["courses"] == []
        for url in (f"/courses/{identifier}/documents", f"/courses/{identifier}/history"):
            assert client.get(url).status_code == 404
        assert client.patch(f"/courses/{identifier}", json={"name": "stolen"}).status_code == 404


def test_archiving_course_cancels_pending_jobs_and_keeps_documents(monkeypatch, tmp_path):
    with workspace(monkeypatch, tmp_path) as (db, client, _identity, _users):
        from uuid import UUID

        course_id = UUID(client.post("/courses", json={"name": "算法"}).json()["id"])
        doc = document(db, course_id)
        job = analysis_job(db, doc, status="RUNNING", lease_owner=uuid4())
        db.commit()
        assert client.patch(f"/courses/{course_id}", json={"archived": True}).status_code == 200
        assert job.status == "FAILED" and job.error_code == "COURSE_ARCHIVED"
        assert job.lease_owner is None and job.lease_expires_at is None
        assert len(client.get(f"/courses/{course_id}/documents").json()["documents"]) == 1
        assert db.scalar(select(func.count()).select_from(Job)) == 1


def test_course_quota_includes_archives_and_trusted_service_is_explicit(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "max_courses_per_user", 1)
    with workspace(monkeypatch, tmp_path) as (_db, client, identity, _users):
        first = client.post("/courses", json={"name": "第一门"})
        assert first.status_code == 201
        client.patch(f"/courses/{first.json()['id']}", json={"archived": True})
        assert client.post("/courses", json={"name": "绕过归档配额"}).status_code == 409
        identity[0] = Principal(role="ADMIN", trusted_service=True)
        assert len(client.get("/courses?archived=all").json()["courses"]) == 1
        assert client.post("/courses", json={"name": "兼容服务课程"}).status_code == 201


def test_protected_originals_are_owner_scoped_and_cannot_escape_storage(monkeypatch, tmp_path):
    with workspace(monkeypatch, tmp_path) as (db, client, identity, users):
        from uuid import UUID

        course_id = UUID(client.post("/courses", json={"name": "数学"}).json()["id"])
        doc = document(db, course_id, filename='讲义".pdf')
        payload = b"%PDF-1.7\nself-authored fixture"
        path = tmp_path / f"{doc.id}.pdf"
        path.write_bytes(payload)
        doc.path = str(path)
        db.commit()
        url = f"/documents/{doc.id}/file"
        result = client.get(url)
        assert result.status_code == 200 and result.content == payload
        assert result.headers["content-type"] == "application/pdf"
        assert result.headers["content-disposition"].startswith("inline;")
        assert result.headers["x-content-type-options"] == "nosniff"
        assert (
            client.get(url + "?download=1").headers["content-disposition"].startswith("attachment;")
        )
        listing = client.get(f"/courses/{course_id}/documents").json()
        assert str(tmp_path) not in str(listing) and "sha256" not in str(listing)
        identity[0] = Principal(users[1].id, users[1].username, "USER")
        assert client.get(url).status_code == 404
        identity[0] = Principal(users[0].id, users[0].username, "USER")
        outside = tmp_path.parent / f"{uuid4()}.pdf"
        outside.write_bytes(b"private content")
        try:
            doc.path = str(outside)
            db.commit()
            assert client.get(url).status_code == 404
        finally:
            outside.unlink()
        doc.path = str(tmp_path / "missing.pdf")
        db.commit()
        assert client.get(url).status_code == 404


def test_history_retains_material_changes_and_corrected_revoked_decisions(monkeypatch, tmp_path):
    with workspace(monkeypatch, tmp_path) as (db, client, _identity, _users):
        from uuid import UUID

        course_id = UUID(client.post("/courses", json={"name": "数据结构"}).json()["id"])
        doc = document(db, course_id, source_type="TEXTBOOK")
        knowledge = topic(db, course_id, name="红黑树", chapter="树")
        db.commit()
        service = CourseBackendService(db)
        service.correction(
            CorrectionRequest(
                course_id=course_id,
                topic_id=knowledge.id,
                expected_revision=knowledge.revision,
                action="SET",
                option="没有讲",
                idempotency_key=uuid4(),
            )
        )
        service.correction(
            CorrectionRequest(
                course_id=course_id,
                topic_id=knowledge.id,
                expected_revision=knowledge.revision,
                action="REVOKE",
                idempotency_key=uuid4(),
            )
        )
        service.document_update(doc.id, DocumentUpdate(course_id=course_id, is_active=False))
        service.document_update(doc.id, DocumentUpdate(course_id=course_id, is_active=True))
        service.document_update(doc.id, DocumentUpdate(course_id=course_id, is_active=True))
        service.document_update(
            doc.id, DocumentUpdate(course_id=course_id, source_type="PERSONAL_NOTES")
        )
        events = client.get(f"/courses/{course_id}/history").json()["events"]
        assert {event["kind"] for event in events} >= {"COURSE", "MATERIAL", "CORRECTION", "REVOKE"}
        titles = [event["title"] for event in events]
        assert titles.count("恢复资料") == 1 and titles.count("归档资料") == 1
        assert titles.count("修改资料来源") == 1
        decision = next(event for event in events if event["kind"] == "CORRECTION")
        assert decision["after"]["status"] == "NOT_COVERED"
        revoke = next(event for event in events if event["kind"] == "REVOKE")
        assert (
            revoke["before"]["status"] == "NOT_COVERED" and revoke["after"]["status"] == "UNKNOWN"
        )
        assert db.scalar(select(func.count()).select_from(ScopeCorrection)) == 2
        paged = client.get(f"/courses/{course_id}/history?limit=2&offset=1").json()
        assert len(paged["events"]) == 2 and paged["total"] == len(events)
        assert paged["events"] == events[1:3]


def test_workspace_auth_is_required_before_listing_or_source_lookup(monkeypatch, tmp_path):
    app = FastAPI()
    app.include_router(router)
    monkeypatch.setattr(settings, "api_token", "test-token")
    monkeypatch.setattr(settings, "account_auth_enabled", False)
    monkeypatch.setattr(settings, "web_preview_code", "")
    with scope_session() as db:
        app.dependency_overrides[get_db] = lambda: db
        with TestClient(app) as client:
            assert client.get("/courses").status_code == 401
            assert client.get(f"/documents/{uuid4()}/file").status_code == 401


def test_unsure_answer_history_says_pending_and_preserves_previous_state(monkeypatch, tmp_path):
    with workspace(monkeypatch, tmp_path) as (db, client, _identity, _users):
        course_id = UUID(client.post("/courses", json={"name": "数据结构"}).json()["id"])
        knowledge = topic(db, course_id, name="红黑树", chapter="树")
        question = ScopeQuestion(
            id=uuid4(),
            course_id=course_id,
            topic_id=knowledge.id,
            topic_revision=knowledge.revision,
            priority=0.5,
            status="OPEN",
            payload=QuestionGenerator().generate(topic_state(knowledge)).model_dump(mode="json"),
        )
        db.add(question)
        db.commit()
        CourseBackendService(db).answer(
            AnswerRequest(
                course_id=course_id,
                question_id=question.id,
                option="不确定",
                idempotency_key=uuid4(),
            )
        )
        history = client.get(f"/courses/{course_id}/history").json()["events"]
        answer = next(event for event in history if event["kind"] == "ANSWER")
        assert answer["title"] == "暂缓范围确认" and "暂不确定" in answer["detail"]
        assert answer["before"]["status"] == answer["after"]["status"] == "UNCERTAIN"
        assert answer["after"]["confidence"] == answer["before"]["confidence"]
