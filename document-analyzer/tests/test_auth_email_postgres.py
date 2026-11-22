"""Recovery ownership and one-use transactions on disposable PostgreSQL; SMTP stub only."""
import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, event, select
from sqlalchemy.orm import sessionmaker

from app import auth_email
from app.accounts import COOKIE, now, password_hash, token_hash, verify_password
from app.config import settings
from app.db import AccountAudit, AccountSession, AccountUser, Base, get_db
from app.email_db import AccountEmail, AccountEmailToken, EmailRateBucket
from app.email_delivery import EmailConfig

pytestmark = pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="No disposable PostgreSQL")
ORIGIN = "http://localhost"
PASSWORD = "Synthetic-email-recovery-123!"
NEW_PASSWORD = "Synthetic-new-recovery-456!"


@pytest.fixture
def email_pg(monkeypatch):
    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    with sessions() as db:
        original_rate_keys = set(db.scalars(select(EmailRateBucket.key)))
    monkeypatch.setattr(auth_email, "SessionLocal", sessions)
    monkeypatch.setattr(settings, "account_auth_enabled", True)
    monkeypatch.setattr(settings, "web_allowed_origins", ORIGIN)
    cfg = EmailConfig(_env_file=None, smtp_host="synthetic.invalid", smtp_username="synthetic",
                      smtp_password="synthetic-only-password", email_from="sender@example.com", web_public_url="https://fixed.example")
    monkeypatch.setattr(auth_email, "configuration", lambda: cfg)
    ids, cookies, sent = [], [], []
    encoded = password_hash(PASSWORD)
    with sessions.begin() as db:
        for _ in range(2):
            user = AccountUser(username="email_pg_" + uuid4().hex[:12], display_name="Synthetic email PG",
                               password_hash=encoded, role="USER", active=True, must_change_password=False)
            db.add(user)
            db.flush()
            cookie = secrets.token_urlsafe(32)
            db.add(AccountSession(user_id=user.id, token_hash=token_hash(cookie), expires_at=now() + timedelta(hours=1)))
            ids.append(user.id)
            cookies.append(cookie)
    def stub(_cfg, email, purpose, token):
        sent.append({"email": email, "purpose": purpose, "token": token})
    monkeypatch.setattr(auth_email, "send_email", stub)
    app = FastAPI()
    app.include_router(auth_email.router)
    def database():
        with sessions() as db:
            yield db
    app.dependency_overrides[get_db] = database
    try:
        yield app, sessions, ids, cookies, sent
    finally:
        with engine.begin() as db:
            db.execute(delete(AccountEmailToken).where(AccountEmailToken.user_id.in_(ids)))
            db.execute(delete(AccountEmail).where(AccountEmail.user_id.in_(ids)))
            db.execute(delete(AccountSession).where(AccountSession.user_id.in_(ids)))
            db.execute(delete(AccountAudit).where(AccountAudit.actor_id.in_(ids)))
            db.execute(delete(AccountUser).where(AccountUser.id.in_(ids)))
            # Includes unknown-email and IP buckets while retaining pre-test rows.
            created_keys = set(db.scalars(select(EmailRateBucket.key))) - original_rate_keys
            db.execute(delete(EmailRateBucket).where(EmailRateBucket.key.in_(created_keys)))
        engine.dispose()


def authenticated(app, cookie):
    client = TestClient(app)
    client.headers["Origin"] = ORIGIN
    client.cookies.set(COOKIE, cookie)
    return client


def test_pg_verified_binding_and_reset_revoke_sessions_and_reject_replay(email_pg):
    app, sessions, ids, cookies, sent = email_pg
    email = "pg_" + uuid4().hex + "@example.com"
    with authenticated(app, cookies[0]) as client:
        bound = client.post("/auth/email/bind", json={"email": email.upper(), "current_password": PASSWORD})
        assert bound.status_code == 200 and email not in bound.json()["pending"]["masked_email"]
        verify_token = sent[-1]["token"]
        with sessions() as db:
            challenge = db.scalar(select(AccountEmailToken).where(AccountEmailToken.user_id == ids[0]))
            assert challenge.token_hash == token_hash(verify_token) and challenge.delivery_status == "SENT"
            assert db.get(AccountEmail, ids[0]) is None
        assert client.post("/auth/email/verify", json={"token": verify_token}).status_code == 200
        assert client.post("/auth/email/verify", json={"token": verify_token}).status_code == 400
        assert client.get("/auth/email").json()["email"] == email
        with sessions.begin() as db:
            db.add(AccountSession(user_id=ids[0], token_hash=token_hash(secrets.token_urlsafe(32)), expires_at=now() + timedelta(hours=1)))
        forgot = client.post("/auth/password/forgot", json={"email": email})
        unknown = client.post("/auth/password/forgot", json={"email": "unbound_" + uuid4().hex + "@example.com"})
        assert forgot.status_code == unknown.status_code == 200 and forgot.json() == unknown.json()
        reset_token = sent[-1]["token"]
        result = client.post("/auth/password/reset", json={"token": reset_token, "new_password": NEW_PASSWORD})
        assert result.status_code == 200
        assert client.post("/auth/password/reset", json={"token": reset_token, "new_password": PASSWORD}).status_code == 400
    with sessions() as db:
        assert verify_password(NEW_PASSWORD, db.get(AccountUser, ids[0]).password_hash)
        assert all(row.revoked_at is not None for row in db.scalars(select(AccountSession).where(AccountSession.user_id == ids[0])))
        assert db.get(AccountEmail, ids[0]).email == email


def test_pg_two_pending_verifications_cannot_claim_the_same_mailbox(email_pg):
    app, sessions, ids, cookies, sent = email_pg
    email = "race_" + uuid4().hex + "@example.com"
    for cookie in cookies:
        with authenticated(app, cookie) as client:
            assert client.post("/auth/email/bind", json={"email": email, "current_password": PASSWORD}).status_code == 200
    tokens = [record["token"] for record in sent]
    def verify(token):
        with TestClient(app) as client:
            return client.post("/auth/email/verify", json={"token": token}, headers={"Origin": ORIGIN}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(verify, tokens))
    assert sorted(statuses) == [200, 409]
    with sessions() as db:
        owners = db.scalars(select(AccountEmail).where(AccountEmail.email == email)).all()
        assert len(owners) == 1 and owners[0].user_id in ids


def test_pg_password_change_while_reset_waits_for_account_lock_invalidates_old_token(email_pg):
    app, sessions, ids, cookies, sent = email_pg
    email = "concurrent_" + uuid4().hex + "@example.com"
    with authenticated(app, cookies[0]) as client:
        assert client.post("/auth/email/bind", json={"email": email, "current_password": PASSWORD}).status_code == 200
        assert client.post("/auth/email/verify", json={"token": sent[-1]["token"]}).status_code == 200
        assert client.post("/auth/password/forgot", json={"email": email}).status_code == 200
    old_token = sent[-1]["token"]
    concurrent_password = "Concurrent-already-changed-789!"
    encoded = password_hash(concurrent_password)
    writer = sessions()
    writer.begin()
    locked = writer.scalar(select(AccountUser).where(AccountUser.id == ids[0]).with_for_update())
    locked.password_hash = encoded
    writer.flush()
    waiting = Event()
    engine = writer.get_bind()
    def account_lock_attempt(_connection, _cursor, statement, _parameters, _context, _many):
        if "account_users" in statement.lower() and "for update" in statement.lower():
            waiting.set()
    def reset():
        with TestClient(app) as client:
            return client.post("/auth/password/reset", json={"token": old_token, "new_password": NEW_PASSWORD},
                               headers={"Origin": ORIGIN}).status_code
    event.listen(engine, "before_cursor_execute", account_lock_attempt)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(reset)
            try:
                assert waiting.wait(5), "Recovery did not reach the account row lock"
            finally:
                writer.commit()  # Always release the row before joining the consumer.
            assert future.result(timeout=10) == 400
    finally:
        event.remove(engine, "before_cursor_execute", account_lock_attempt)
        writer.close()
    with sessions() as db:
        assert verify_password(concurrent_password, db.get(AccountUser, ids[0]).password_hash)
