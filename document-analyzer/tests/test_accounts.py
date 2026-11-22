"""Real relational account/ownership tests; no model calls or cloud credentials."""
from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.accounts import COOKIE, bootstrap_admin, now, password_hash, token_hash, verify_password
from app.config import settings
from app.db import AccountAudit, AccountLoginAttempt, AccountSession, AccountUser, Course, Document, Job, get_db
from app.main import app
from tests.scope_sqlite import scope_session

ORIGIN = {"Origin": "http://127.0.0.1:5174"}
PASSWORD = "Test-password-123!"
NEW_PASSWORD = "Another-password-456!"


@pytest.fixture
def accounts(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "account_auth_enabled", True)
    monkeypatch.setattr(settings, "registration_enabled", True)
    monkeypatch.setattr(settings, "web_allowed_origins", ORIGIN["Origin"])
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    monkeypatch.setattr(settings, "api_token", "trusted-service-only-test")
    monkeypatch.setattr(settings, "web_preview_code", "old-code-must-not-work")
    with scope_session() as db:
        app.dependency_overrides[get_db] = lambda: db
        try:
            with TestClient(app) as client:
                yield client, db
        finally:
            app.dependency_overrides.clear()


def register(client, username="student_one", password=PASSWORD):
    return client.post("/auth/register", json={"username": username, "password": password}, headers=ORIGIN)


def login(client, username="student_one", password=PASSWORD):
    return client.post("/auth/login", json={"username": username, "password": password}, headers=ORIGIN)


def logout(client):
    return client.delete("/auth/session", headers=ORIGIN)


def test_scrypt_hashes_are_salted_and_length_checked():
    first, second = password_hash(PASSWORD), password_hash(PASSWORD)
    assert first != second and first.startswith("scrypt$32768$8$3$")
    assert verify_password(PASSWORD, first)
    assert not verify_password("wrong", first)
    assert not verify_password(PASSWORD, "malformed")
    for value in ("short", "x" * 129):
        with pytest.raises(ValueError):
            password_hash(value)


def test_registration_login_session_is_persisted_and_secret_free(accounts):
    client, db = accounts
    assert client.get("/auth/session").json()["authenticated"] is False
    response = register(client, "Student_ONE")
    assert response.status_code == 200
    payload = response.json()
    assert payload["user"]["username"] == "student_one" and payload["user"]["role"] == "USER"
    assert "HttpOnly" in response.headers["set-cookie"] and "SameSite=strict" in response.headers["set-cookie"]
    token = client.cookies.get(COOKIE)
    session = db.get(AccountSession, token_hash(token))
    assert session and session.token_hash != token
    assert PASSWORD not in response.text and "password_hash" not in response.text
    with TestClient(app) as another:
        another.cookies.set(COOKIE, token)
        assert another.get("/auth/session").json()["authenticated"] is True
    assert logout(client).status_code == 200
    assert client.get("/auth/session").json()["authenticated"] is False
    assert login(client).status_code == 200


def test_duplicate_and_closed_registration(accounts, monkeypatch):
    client, _ = accounts
    assert register(client).status_code == 200
    assert register(client, "STUDENT_ONE").status_code == 409
    assert register(client, "bad/name").status_code == 422
    assert register(client, "student_two", "short").status_code == 422
    monkeypatch.setattr(settings, "registration_enabled", False)
    assert register(client, "student_two").status_code == 403
    assert client.get("/auth/session").json()["registration_enabled"] is False


def test_origin_guards_and_shared_preview_disabled(accounts):
    client, _ = accounts
    assert client.post("/auth/register", json={"username": "student_one", "password": PASSWORD}).status_code == 403
    assert client.post("/auth/login", json={"username": "student_one", "password": PASSWORD},
                       headers={"Origin": "https://attacker.example"}).status_code == 403
    assert client.post("/auth/session", json={"invite_code": "old-code-must-not-work"}, headers=ORIGIN).status_code == 410
    assert register(client).status_code == 200
    assert client.post("/v1/courses", json={"name": "CS"}).status_code == 403
    assert client.delete("/auth/session").status_code == 403


def test_password_change_revokes_other_sessions_and_logout_all(accounts):
    client, db = accounts
    assert register(client).status_code == 200
    first = client.cookies.get(COOKIE)
    assert login(client).status_code == 200
    second = client.cookies.get(COOKIE)
    response = client.post("/auth/password", json={"current_password": PASSWORD, "new_password": NEW_PASSWORD}, headers=ORIGIN)
    assert response.status_code == 200
    third = client.cookies.get(COOKIE)
    assert third not in (first, second)
    for old in (first, second):
        assert db.get(AccountSession, token_hash(old)).revoked_at is not None
    logout(client)
    assert login(client, password=PASSWORD).status_code == 401
    assert login(client, password=NEW_PASSWORD).status_code == 200
    assert client.post("/auth/logout-all", headers=ORIGIN).status_code == 200
    assert client.get("/auth/session").json()["authenticated"] is False


def test_persistent_rate_limit_and_expired_sessions(accounts):
    client, db = accounts
    assert register(client).status_code == 200
    token = client.cookies.get(COOKIE)
    session = db.get(AccountSession, token_hash(token))
    session.expires_at = now() - timedelta(seconds=1)
    db.commit()
    assert client.get("/auth/session").json()["authenticated"] is False
    for _ in range(settings.account_login_max_attempts):
        assert login(client, password="wrong-password-000").status_code == 401
    assert db.scalar(select(AccountLoginAttempt).where(AccountLoginAttempt.blocked_until.is_not(None)))
    with TestClient(app) as fresh:
        blocked = login(fresh)
        assert blocked.status_code == 429 and "Retry-After" in blocked.headers


def test_admin_invariants_disable_reset_and_audit(accounts):
    client, db = accounts
    admin, created = bootstrap_admin(db, "sssmzy", PASSWORD, must_change_password=False)
    old_hash = admin.password_hash
    same, again = bootstrap_admin(db, "sssmzy", NEW_PASSWORD)
    assert created and not again and same.password_hash == old_hash
    assert login(client, "sssmzy").status_code == 200
    created_user = client.post("/admin/users", json={"username": "student_two", "password": PASSWORD}, headers=ORIGIN)
    assert created_user.status_code == 201
    target = created_user.json()["user"]["id"]
    assert created_user.json()["user"]["must_change_password"] is True
    assert client.patch(f"/admin/users/{admin.id}", json={"active": False}, headers=ORIGIN).status_code == 409
    assert client.patch(f"/admin/users/{admin.id}", json={"role": "USER"}, headers=ORIGIN).status_code == 409
    assert client.post(f"/admin/users/{admin.id}/password", json={"password": NEW_PASSWORD}, headers=ORIGIN).status_code == 409
    assert client.post(f"/admin/users/{target}/password", json={"password": NEW_PASSWORD}, headers=ORIGIN).status_code == 200
    assert client.patch(f"/admin/users/{target}", json={"active": False}, headers=ORIGIN).status_code == 200
    audit = client.get("/admin/audit").json()
    assert {"ACCOUNT_CREATED", "ACCOUNT_UPDATED", "PASSWORD_RESET"}.issubset({e["action"] for e in audit["events"]})
    assert PASSWORD not in str(audit) and NEW_PASSWORD not in str(audit)
    assert client.get("/admin/stats").json()["users"] == 2
    logout(client)
    assert login(client, "student_two", NEW_PASSWORD).status_code == 401


def test_forced_password_change_and_non_admin_denied(accounts):
    client, db = accounts
    admin, _ = bootstrap_admin(db, "sssmzy", PASSWORD, must_change_password=True)
    assert login(client, "sssmzy").json()["user"]["must_change_password"] is True
    assert client.get("/admin/users").status_code == 403
    assert client.post("/courses", json={"name": "CS"}, headers=ORIGIN).status_code == 403
    assert client.post("/auth/password", json={"current_password": PASSWORD, "new_password": NEW_PASSWORD}, headers=ORIGIN).status_code == 200
    assert client.get("/admin/users").status_code == 200
    logout(client)
    assert register(client).status_code == 200
    assert client.get("/admin/users").status_code == 403
    assert client.get("/admin/stats").status_code == 403
    assert client.post("/admin/users", json={"username": "backdoor", "password": PASSWORD, "role": "ADMIN"}, headers=ORIGIN).status_code == 403


def test_cross_user_modern_and_legacy_resources_are_hidden(accounts):
    client, db = accounts
    first = register(client).json()["user"]
    course_response = client.post("/courses", json={"name": "Private CS"}, headers=ORIGIN)
    assert course_response.status_code == 201
    course_id = course_response.json()["id"]
    from uuid import UUID
    document = Document(id=uuid4(), course_id=UUID(course_id), filename="private.pdf", path="/private/not-returned", sha256="a" * 64)
    db.add(document)
    db.flush()
    job = Job(id=uuid4(), document_id=document.id, status="FAILED", error_code="fixture")
    db.add(job)
    db.commit()
    logout(client)
    assert register(client, "student_two").status_code == 200
    assert client.get("/courses").json()["courses"] == []
    checks = [
        ("get", f"/syllabus?course_id={course_id}", None),
        ("get", f"/questions?course_id={course_id}", None),
        ("get", f"/tasks/{job.id}", None),
        ("post", "/analyze", {"course_id": course_id}),
        ("post", "/plan", {"course_id": course_id}),
        ("post", "/answer", {"course_id": course_id, "question_id": str(uuid4()), "option": "没有讲", "idempotency_key": str(uuid4())}),
        ("post", "/correction", {"course_id": course_id, "topic_id": str(uuid4()), "expected_revision": 0, "action": "SET", "option": "没有讲", "idempotency_key": str(uuid4())}),
        ("put", f"/documents/{document.id}", {"course_id": course_id, "source_type": "TEXTBOOK"}),
        ("get", f"/v1/courses/{course_id}/status", None),
        ("get", f"/v1/courses/{course_id}/result", None),
        ("post", f"/v1/courses/{course_id}/search", {"query": "secret"}),
        ("post", f"/v1/courses/{course_id}/scope/sync", None),
        ("get", f"/v1/courses/{course_id}/scope/topics", None),
        ("post", f"/v1/courses/{course_id}/questions/next", None),
        ("post", f"/v1/documents/{document.id}/analyze", None),
        ("get", f"/v1/jobs/{job.id}", None),
        ("get", f"/v1/jobs/{job.id}/result", None),
    ]
    for method, path, body in checks:
        response = client.request(method, path, json=body, headers=ORIGIN)
        assert response.status_code == 404, (path, response.status_code, response.text)
    before = list(settings.upload_dir.iterdir())
    assert client.post("/upload", data={"course_id": course_id}, files={"file": ("fake.pdf", b"%PDF-1.4\n")}, headers=ORIGIN).status_code == 404
    assert list(settings.upload_dir.iterdir()) == before
    # Admin capability never grants implicit access to another student's course.
    second = db.scalar(select(AccountUser).where(AccountUser.username == "student_two"))
    second.role = "ADMIN"
    db.commit()
    assert client.get(f"/syllabus?course_id={course_id}").status_code == 404


def test_implicit_upload_and_legacy_course_creation_assign_owner_and_quota(accounts, monkeypatch):
    client, db = accounts
    user = register(client).json()["user"]
    response = client.post("/upload", files={"file": ("empty.pdf", b"%PDF-1.4\n")}, headers=ORIGIN)
    assert response.status_code == 201
    from uuid import UUID
    course = db.get(Course, UUID(response.json()["course_id"]))
    assert str(course.owner_id) == user["id"]
    monkeypatch.setattr(settings, "max_courses_per_user", 1)
    assert client.post("/v1/courses", json={"name": "Extra"}, headers=ORIGIN).status_code == 409
    assert client.post("/upload", files={"file": ("other.pdf", b"%PDF-1.4\nnew")}, headers=ORIGIN).status_code == 409
