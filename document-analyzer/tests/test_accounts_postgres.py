"""Real PostgreSQL ownership boundaries; no model/OCR providers are called."""

import os
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import sessionmaker

from app.accounts import COOKIE, token_hash
from app.config import settings
from app.db import (
    AccountSession,
    AccountUser,
    Base,
    Course,
    ScopeQuestion,
    get_db,
)
from app.main import app
from app.security import Principal, require_course_access
from tests.postgres_helpers import cleanup_courses

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="No disposable PostgreSQL"
)


def _identity(db, label):
    user = AccountUser(
        username=f"pg_{label}_{uuid4().hex[:12]}",
        display_name=label,
        password_hash="invalid-test-password-hash",
        active=True,
        role="ADMIN" if label == "admin" else "USER",
        must_change_password=False,
    )
    db.add(user)
    db.flush()
    token = secrets.token_urlsafe(32)
    db.add(
        AccountSession(
            token_hash=token_hash(token),
            user_id=user.id,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
    )
    return user, token


def _cleanup(engine, users):
    with engine.begin() as connection:
        ids = [user.id for user in users]
        courses = connection.scalars(select(Course.id).where(Course.owner_id.in_(ids))).all()
        cleanup_courses(connection, courses)
        connection.execute(delete(AccountSession).where(AccountSession.user_id.in_(ids)))
        connection.execute(delete(AccountUser).where(AccountUser.id.in_(ids)))


def test_real_postgres_personal_sessions_modern_legacy_and_cross_resource_injection(
    monkeypatch, tmp_path
):
    import pymupdf

    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    users = []
    with sessions.begin() as db:
        alice, alice_token = _identity(db, "admin")
        bob, bob_token = _identity(db, "bob")
        users = [alice, bob]

    def database():
        with sessions() as db:
            yield db

    monkeypatch.setattr(settings, "account_auth_enabled", True)
    monkeypatch.setattr(settings, "web_allowed_origins", "http://localhost")
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    app.dependency_overrides[get_db] = database
    path = tmp_path / "self-authored.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text(
            (40, 40), "Self-authored graph lecture. No model analysis is run."
        )
        pdf.save(path)
    payload = path.read_bytes()
    try:
        with TestClient(app) as a, TestClient(app) as b:
            for client, token in ((a, alice_token), (b, bob_token)):
                client.headers["Origin"] = "http://localhost"
                client.cookies.set(COOKIE, token)
            a_course = a.post("/courses", json={"name": "Alice private course"}).json()["id"]
            b_course = b.post("/courses", json={"name": "Bob private course"}).json()["id"]
            legacy = a.post("/v1/courses", json={"name": "Alice legacy course"})
            assert legacy.status_code == 201
            implicit = a.post(
                "/upload",
                data={"course_name": "Alice implicit upload"},
                files={"file": ("lecture.pdf", payload)},
            )
            assert implicit.status_code == 201
            with sessions() as db:
                for course_id in (a_course, legacy.json()["id"], implicit.json()["course_id"]):
                    assert db.get(Course, UUID(course_id)).owner_id == alice.id
            upload = b.post(
                "/upload", data={"course_id": b_course}, files={"file": ("graph.pdf", payload)}
            )
            assert upload.status_code == 201
            document_id = upload.json()["document_id"]
            job = b.post("/analyze", json={"course_id": b_course}).json()["jobs"][0]
            assert job["status"] == "QUEUED"
            created = b.post(
                f"/v1/courses/{b_course}/scope/topics", json={"name": "Dijkstra", "chapter": "图"}
            )
            assert created.status_code == 201
            topic_id = created.json()["topic"]["id"]
            with sessions.begin() as db:
                question = db.scalar(
                    select(ScopeQuestion).where(
                        ScopeQuestion.course_id == UUID(b_course), ScopeQuestion.status == "OPEN"
                    )
                )
                if question is None:
                    question = ScopeQuestion(
                        id=uuid4(),
                        course_id=UUID(b_course),
                        topic_id=UUID(topic_id),
                        topic_revision=0,
                        priority=0.5,
                        status="OPEN",
                        payload={
                            "question": "老师讲过吗？",
                            "options": ["详细讲过", "简单提过", "没有讲", "不确定"],
                            "related_topics": [topic_id],
                        },
                    )
                    db.add(question)
                question_id = str(question.id)

            assert b_course not in str(a.get("/courses?archived=all").json())
            for url in (
                f"/syllabus?course_id={b_course}",
                f"/questions?course_id={b_course}",
                f"/tasks/{job['id']}",
                f"/v1/jobs/{job['id']}",
                f"/v1/jobs/{job['id']}/result",
                f"/courses/{b_course}/documents",
                f"/courses/{b_course}/history",
                f"/documents/{document_id}/file",
                f"/v1/courses/{b_course}/status",
                f"/v1/courses/{b_course}/result",
                f"/v1/courses/{b_course}/scope/topics",
            ):
                assert a.get(url).status_code == 404, url
            assert (
                a.post(f"/v1/courses/{b_course}/search", json={"query": "graph"}).status_code == 404
            )
            assert a.post("/analyze", json={"course_id": b_course}).status_code == 404
            assert a.post(f"/v1/documents/{document_id}/analyze").status_code == 404
            assert (
                a.put(
                    f"/documents/{document_id}", json={"course_id": a_course, "is_active": False}
                ).status_code
                == 404
            )
            assert (
                a.post(
                    "/correction",
                    json={
                        "course_id": a_course,
                        "topic_id": topic_id,
                        "expected_revision": 0,
                        "action": "SET",
                        "option": "没有讲",
                        "idempotency_key": str(uuid4()),
                    },
                ).status_code
                == 404
            )
            assert (
                a.post(
                    "/aliases", json={"course_id": a_course, "topic_id": topic_id, "name": "别名"}
                ).status_code
                == 404
            )
            assert (
                a.post(
                    "/answer",
                    json={
                        "course_id": a_course,
                        "question_id": question_id,
                        "option": "没有讲",
                        "idempotency_key": str(uuid4()),
                    },
                ).status_code
                == 404
            )
            assert (
                a.patch(
                    f"/v1/courses/{a_course}/scope/topics/{topic_id}", json={"importance": 0.2}
                ).status_code
                == 404
            )
            assert (
                a.post(
                    f"/v1/courses/{a_course}/questions/{question_id}/answer",
                    json={"option": "没有讲", "idempotency_key": str(uuid4())},
                ).status_code
                == 404
            )
            foreign_upload = a.post(
                "/upload",
                data={"course_id": a_course, "supersedes_id": document_id},
                files={"file": ("replacement.pdf", payload + b"\n%replacement")},
            )
            assert foreign_upload.status_code == 404
            assert b.get(f"/documents/{document_id}/file").content == payload
            assert b.get(f"/courses/{b_course}/documents").json()["documents"][0]["is_active"]
            assert b.patch(f"/courses/{b_course}", json={"archived": True}).status_code == 200
            for url, body in (
                ("/analyze", {"course_id": b_course}),
                ("/plan", {"course_id": b_course}),
            ):
                assert b.post(url, json=body).status_code == 409
            assert b.get(f"/documents/{document_id}/file").status_code == 200
            assert b.patch(f"/courses/{b_course}", json={"archived": False}).status_code == 200
            b.cookies.set(COOKIE, secrets.token_urlsafe(32))
            assert b.get("/courses").status_code == 401
    finally:
        app.dependency_overrides.clear()
        _cleanup(engine, users)
        engine.dispose()


def test_real_postgres_stale_loaded_course_cannot_bypass_archived_write():
    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    with sessions.begin() as db:
        user, _token = _identity(db, "stale")
        course = Course(name="stale archive regression", owner_id=user.id, archived=False)
        db.add(course)
        db.flush()
        course_id = course.id
    try:
        with sessions() as cached:
            assert cached.get(Course, course_id).archived is False
            with sessions.begin() as writer:
                writer.get(Course, course_id).archived = True
            with pytest.raises(HTTPException) as error:
                require_course_access(
                    cached, course_id, Principal(user.id, user.username), write=True
                )
            assert error.value.status_code == 409
    finally:
        _cleanup(engine, [user])
        engine.dispose()
