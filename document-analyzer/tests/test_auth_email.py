"""HTTP/SQLite recovery checks with an SMTP substitute; no external mail is sent."""
import secrets
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app import auth_email, email_delivery
from app.accounts import COOKIE, now, password_hash, token_hash, verify_password
from app.accounts import router as account_router
from app.config import settings
from app.db import AccountSession, AccountUser, get_db
from app.email_db import AccountEmail, AccountEmailToken, EmailRateBucket
from app.email_delivery import EmailConfig, configured, normalized_email
from tests.scope_sqlite import scope_db as scope_db  # noqa: PLC0414 - pytest fixture re-export

ORIGIN = "http://127.0.0.1:5174"
PASSWORD = "Email-binding-password-123!"
NEW_PASSWORD = "New-recovery-password-456!"
ENCODED = password_hash(PASSWORD)


@pytest.fixture
def email_accounts(scope_db, monkeypatch):
    db = scope_db
    monkeypatch.setattr(settings, "web_allowed_origins", ORIGIN)
    monkeypatch.setattr(settings, "account_auth_enabled", True)
    cfg = EmailConfig(_env_file=None, smtp_host="smtp.synthetic.invalid", smtp_username="synthetic-user",
                      smtp_password="synthetic-smtp-password", email_from="sender@example.com", web_public_url="https://fixed.example")
    monkeypatch.setattr(auth_email, "configuration", lambda: cfg)
    opened = []
    class TrackedSession(Session):
        def __enter__(self):
            opened.append(self)
            return super().__enter__()
        def __exit__(self, *args):
            try:
                return super().__exit__(*args)
            finally:
                opened.remove(self)
    sessions = sessionmaker(db.get_bind(), class_=TrackedSession, expire_on_commit=False)
    monkeypatch.setattr(auth_email, "SessionLocal", sessions)
    user = AccountUser(username="email_owner", display_name="邮箱测试", password_hash=ENCODED, role="USER", active=True, must_change_password=False)
    db.add(user)
    db.flush()
    cookie = secrets.token_urlsafe(32)
    db.add(AccountSession(token_hash=token_hash(cookie), user_id=user.id, expires_at=now() + timedelta(hours=1)))
    db.commit()
    sent = []
    def send(config, destination, purpose, token):
        assert opened == [] and not db.in_transaction(), "SMTP must run outside any database transaction"
        sent.append({"destination": destination, "purpose": purpose, "token": token, "cfg": config})
    monkeypatch.setattr(auth_email, "send_email", send)
    app = FastAPI()
    app.include_router(account_router)
    app.include_router(auth_email.router)
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as client:
        client.headers["Origin"] = ORIGIN
        client.cookies.set(COOKIE, cookie)
        yield {"client": client, "db": db, "user": user, "cookie": cookie, "cfg": cfg,
               "sent": sent, "sessions": sessions, "app": app}


def bind(fixture, email="Student@Example.COM", password=PASSWORD):
    return fixture["client"].post("/auth/email/bind", json={"email": email, "current_password": password})


def verify_last(fixture):
    return fixture["client"].post("/auth/email/verify", json={"token": fixture["sent"][-1]["token"]})


def forgot(fixture, email="student@example.com"):
    return fixture["client"].post("/auth/password/forgot", json={"email": email})


def test_binding_requires_sent_link_and_only_hashes_tokens(email_accounts):
    f = email_accounts
    first = bind(f)
    assert first.status_code == 200 and first.json()["pending"]["status"] == "QUEUED"
    assert f["client"].get("/auth/email").json()["email"] is None
    assert len(f["sent"]) == 1 and f["sent"][0]["destination"] == "student@example.com"
    secret = f["sent"][0]["token"]
    assert len(secret) == 43 and secret not in first.text and "https://fixed.example" not in first.text
    f["db"].expire_all()
    row = f["db"].scalar(select(AccountEmailToken))
    assert row.token_hash == token_hash(secret) and row.delivery_status == "SENT"
    assert secret not in str(row.__dict__)
    assert verify_last(f).status_code == 200
    state = f["client"].get("/auth/email")
    assert state.headers["cache-control"] == "no-store" and state.headers["referrer-policy"] == "no-referrer"
    assert state.json() == {"email": "student@example.com", "email_verified": True, "pending": None, "delivery_configured": True}
    assert verify_last(f).status_code == 400


def test_wrong_password_and_missing_login_cannot_bind(email_accounts):
    f = email_accounts
    assert bind(f, password="incorrect").status_code == 401
    assert not f["sent"]
    f["client"].cookies.clear()
    assert bind(f).status_code == 401
    assert f["client"].get("/auth/email").status_code == 401


def test_old_verified_email_remains_until_new_address_is_verified(email_accounts):
    f = email_accounts
    assert bind(f).status_code == 200 and verify_last(f).status_code == 200
    assert bind(f, "new@example.org").status_code == 200
    state = f["client"].get("/auth/email").json()
    assert state["email"] == "student@example.com" and state["pending"]["masked_email"] == "n***@example.org"
    assert verify_last(f).status_code == 200
    assert f["client"].get("/auth/email").json()["email"] == "new@example.org"


def test_verified_mailbox_cannot_be_taken_over_case_insensitively(email_accounts):
    f = email_accounts
    other = AccountUser(username="email_other", display_name="other", password_hash=ENCODED, role="USER", active=True)
    f["db"].add(other)
    f["db"].flush()
    f["db"].add(AccountEmail(user_id=other.id, email="student@example.com"))
    f["db"].commit()
    assert bind(f, "STUDENT@EXAMPLE.COM").status_code == 409 and f["sent"] == []


def test_pending_collision_cannot_overwrite_verified_owner(email_accounts):
    f = email_accounts
    assert bind(f).status_code == 200
    other = AccountUser(username="race_other", display_name="other", password_hash=ENCODED, role="USER", active=True)
    f["db"].add(other)
    f["db"].flush()
    f["db"].add(AccountEmail(user_id=other.id, email="student@example.com"))
    f["db"].commit()
    assert verify_last(f).status_code == 409
    assert f["db"].get(AccountEmail, f["user"].id) is None


def test_forgot_unknown_disabled_unconfigured_and_rate_limited_have_same_response(email_accounts, monkeypatch):
    f = email_accounts
    assert bind(f).status_code == 200 and verify_last(f).status_code == 200
    f["sent"].clear()
    known = forgot(f)
    assert known.status_code == 200 and len(f["sent"]) == 1
    unknown = forgot(f, "unknown@example.com")
    assert unknown.status_code == 200 and unknown.json() == known.json() and len(f["sent"]) == 1
    f["db"].get(AccountUser, f["user"].id).active = False
    f["db"].commit()
    disabled = forgot(f)
    assert disabled.json() == known.json() and len(f["sent"]) == 1
    monkeypatch.setattr(auth_email, "configuration", lambda: EmailConfig(_env_file=None))
    assert forgot(f).json() == known.json() and len(f["sent"]) == 1
    for _ in range(8):
        assert forgot(f).status_code == 200 and forgot(f).json() == known.json()
    assert f["db"].scalar(select(EmailRateBucket)) is not None
    assert not any(record["token"] in known.text for record in f["sent"])


def test_unconfigured_binding_returns_explicit_503_without_secret_delivery(email_accounts, monkeypatch):
    f = email_accounts
    monkeypatch.setattr(auth_email, "configuration", lambda: EmailConfig(_env_file=None))
    assert bind(f).status_code == 503 and bind(f).json()["detail"] == "EMAIL_NOT_CONFIGURED"
    assert f["client"].get("/auth/email").json()["delivery_configured"] is False
    assert f["sent"] == []


def test_reset_is_single_use_reuses_password_policy_and_revokes_every_session(email_accounts):
    f = email_accounts
    assert bind(f).status_code == 200 and verify_last(f).status_code == 200
    second_cookie = secrets.token_urlsafe(32)
    f["db"].add(AccountSession(user_id=f["user"].id, token_hash=token_hash(second_cookie), expires_at=now() + timedelta(hours=1)))
    f["db"].commit()
    assert forgot(f).status_code == 200
    reset_token = f["sent"][-1]["token"]
    bad = f["client"].post("/auth/password/reset", json={"token": reset_token, "new_password": "short"})
    assert bad.status_code == 422
    result = f["client"].post("/auth/password/reset", json={"token": reset_token, "new_password": NEW_PASSWORD})
    assert result.status_code == 200 and reset_token not in result.text
    f["db"].expire_all()
    assert verify_password(NEW_PASSWORD, f["db"].get(AccountUser, f["user"].id).password_hash)
    assert all(row.revoked_at is not None for row in f["db"].scalars(select(AccountSession)))
    assert f["client"].post("/auth/password/reset", json={"token": reset_token, "new_password": "Different-password-789"}).status_code == 400
    assert f["client"].get("/auth/email").status_code == 401


@pytest.mark.parametrize("change", ["expired", "disabled", "password", "email", "failed_delivery"])
def test_stale_reset_tokens_cannot_recover_changed_accounts(email_accounts, change):
    f = email_accounts
    assert bind(f).status_code == 200 and verify_last(f).status_code == 200
    forgot(f)
    secret = f["sent"][-1]["token"]
    f["db"].expire_all()
    row = f["db"].scalar(select(AccountEmailToken).where(AccountEmailToken.purpose == "RESET_PASSWORD"))
    if change == "expired":
        row.expires_at = now() - timedelta(seconds=1)
    elif change == "disabled":
        f["db"].get(AccountUser, f["user"].id).active = False
    elif change == "password":
        f["db"].get(AccountUser, f["user"].id).password_hash = password_hash("Password-was-changed-789")
    elif change == "email":
        f["db"].get(AccountEmail, f["user"].id).email = "changed@example.org"
    else:
        row.delivery_status = "FAILED"
    f["db"].commit()
    result = f["client"].post("/auth/password/reset", json={"token": secret, "new_password": NEW_PASSWORD})
    assert result.status_code == 400 and result.json()["detail"] == "EMAIL_LINK_INVALID_OR_EXPIRED"


def test_bind_and_recovery_tokens_are_purpose_bound_and_new_requests_revoke_old_links(email_accounts):
    f = email_accounts
    bind(f)
    first = f["sent"][-1]["token"]
    assert f["client"].post("/auth/password/reset", json={"token": first, "new_password": NEW_PASSWORD}).status_code == 400
    bind(f, "second@example.com")
    assert f["client"].post("/auth/email/verify", json={"token": first}).status_code == 400
    assert verify_last(f).status_code == 200


def test_cached_user_is_refreshed_before_consuming_password_recovery_token(email_accounts):
    f = email_accounts
    bind(f)
    assert verify_last(f).status_code == 200
    forgot(f)
    secret = f["sent"][-1]["token"]
    # Hold the old ORM identity while a separate writer changes the password.
    cached = f["db"].get(AccountUser, f["user"].id)
    original = cached.password_hash
    f["db"].commit()
    with f["sessions"].begin() as other:
        other.get(AccountUser, cached.id).password_hash = password_hash("Concurrent-password-change-789")
    assert cached.password_hash == original
    response = f["client"].post("/auth/password/reset", json={"token": secret, "new_password": NEW_PASSWORD})
    assert response.status_code == 400
    assert verify_password("Concurrent-password-change-789", cached.password_hash)


def test_changed_password_hides_invalid_pending_email_without_writing_during_get(email_accounts):
    f = email_accounts
    assert bind(f).status_code == 200
    assert f["client"].get("/auth/email").json()["pending"] is not None
    user = f["db"].get(AccountUser, f["user"].id)
    user.password_hash = password_hash("Changed-before-email-verification-789")
    f["db"].commit()
    state = f["client"].get("/auth/email")
    assert state.status_code == 200 and state.json()["pending"] is None
    assert not f["db"].new and not f["db"].dirty and not f["db"].deleted
    assert verify_last(f).status_code == 400


def test_smtp_failure_is_persisted_without_token_leak_or_automatic_retry(email_accounts, monkeypatch, caplog):
    f = email_accounts
    attempts = []
    def failing(_cfg, _destination, _purpose, token):
        attempts.append(token)
        raise RuntimeError("private-link-" + token + "-private-smtp-password")
    monkeypatch.setattr(auth_email, "send_email", failing)
    response = bind(f)
    f["db"].expire_all()
    row = f["db"].scalar(select(AccountEmailToken))
    assert response.status_code == 200 and row.delivery_status == "FAILED" and len(attempts) == 1
    state = f["client"].get("/auth/email")
    assert state.json()["pending"]["status"] == "FAILED"
    assert attempts[0] not in response.text + state.text + caplog.text and "private-smtp-password" not in caplog.text
    assert f["client"].post("/auth/email/verify", json={"token": attempts[0]}).status_code == 400


def test_binding_is_rate_limited_and_origin_checked(email_accounts):
    f = email_accounts
    for index in range(3):
        assert bind(f, f"target{index}@example.com").status_code == 200
    assert bind(f, "fourth@example.com").status_code == 429
    assert len(f["sent"]) == 3
    denied = f["client"].post("/auth/password/forgot", json={"email": "x@example.com"}, headers={"Origin": "https://attacker.example"})
    assert denied.status_code == 403


def test_validation_errors_never_echo_submitted_tokens_or_passwords(email_accounts):
    client = email_accounts["client"]
    token = secrets.token_urlsafe(32) + "!"
    response = client.post("/auth/password/reset", json={"token": token, "new_password": "sensitive-short" * 20})
    assert response.status_code == 422 and token not in response.text and "sensitive-short" not in response.text
    assert response.headers["cache-control"] == "no-store"
    rejected = client.post("/auth/email/bind", json={"email": "a@example.com", "current_password": "private-smtp-pass" * 20})
    assert rejected.status_code == 422 and "private-smtp-pass" not in rejected.text


@pytest.mark.parametrize("email", ["bad", "a\r\nBcc:other@example.com", "a..b@example.com", "a@localhost", "x" * 255 + "@example.com"])
def test_basic_mailbox_validation_rejects_header_injection_and_bad_shapes(email):
    with pytest.raises(ValueError):
        normalized_email(email)


@pytest.mark.parametrize("public", ["https://user:password@site.example", "http://public.example", "https://site.example/path", "https://site.example/?evil=1", "https://site.example/#fragment"])
def test_mail_config_rejects_unsafe_public_link_origins(public):
    cfg = EmailConfig(_env_file=None, smtp_host="smtp.invalid", smtp_username="x", smtp_password="x", email_from="from@example.com", web_public_url=public)
    assert not configured(cfg)


@pytest.mark.parametrize("security", ["SSL", "STARTTLS"])
def test_transport_uses_fixed_server_url_tls_and_one_send_attempt(monkeypatch, security):
    cfg = EmailConfig(_env_file=None, smtp_host="smtp.invalid", smtp_username="smtp-user", smtp_password="smtp-secret",
                      email_from="from@example.com", web_public_url="https://fixed.example", smtp_security=security)
    events, messages = [], []
    class SMTP:
        def __init__(self, host, port, **kwargs):
            events.append(("connect", host, port, kwargs["timeout"]))
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            pass
        def ehlo(self):
            events.append("ehlo")
        def starttls(self, context):
            events.append("tls")
        def login(self, username, password):
            events.append(("login", username, password))
        def send_message(self, message):
            messages.append(message)
    monkeypatch.setattr(email_delivery.smtplib, "SMTP_SSL", SMTP)
    monkeypatch.setattr(email_delivery.smtplib, "SMTP", SMTP)
    secret = secrets.token_urlsafe(32)
    email_delivery.send_email(cfg, "to@example.com", "RESET_PASSWORD", secret)
    assert len(messages) == 1 and messages[0]["To"] == "to@example.com"
    assert "https://fixed.example/?auth_action=reset-password#token=" + secret in messages[0].get_content()
    assert "https://attacker.example" not in messages[0].get_content()
    assert ("connect", "smtp.invalid", 465, 10) in events
    if security == "STARTTLS":
        assert events.index("tls") < events.index(("login", "smtp-user", "smtp-secret"))
