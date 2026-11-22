"""Personal accounts with salted scrypt and revocable, hashed opaque sessions."""
import base64
import hashlib
import hmac
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.db import AccountAudit, AccountLoginAttempt, AccountSession, AccountUser, Course, Document, Job, get_db
from app.web_session import check_origin

COOKIE = "course_account_session"
router = APIRouter(tags=["accounts"])


def now():
    return datetime.now(UTC)


def utc(value):
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def password_hash(password: str) -> str:
    if not isinstance(password, str) or not 10 <= len(password) <= 128:
        raise ValueError("Password must contain 10–128 characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=3, dklen=32, maxmem=64 * 1024 * 1024)
    return "scrypt$32768$8$3$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = encoded.split("$")
        if scheme != "scrypt" or (int(n), int(r), int(p)) != (32768, 8, 3):
            return False
        actual = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt, validate=True),
                                n=32768, r=8, p=3, dklen=32, maxmem=64 * 1024 * 1024)
        return hmac.compare_digest(actual, base64.b64decode(digest, validate=True))
    except (ValueError, TypeError):
        return False


_DUMMY_HASH = password_hash("timing-only-dummy-password")


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def session_user(request: Request, db: Session) -> AccountUser | None:
    token = request.cookies.get(COOKIE, "")
    if not token or len(token) > 128:
        return None
    row = db.get(AccountSession, token_hash(token))
    if row is None or row.revoked_at is not None or utc(row.expires_at) <= now():
        return None
    user = db.get(AccountUser, row.user_id)
    return user if user is not None and user.active else None


def current_user(request: Request, db: Session = Depends(get_db)) -> AccountUser:
    if not settings.account_auth_enabled:
        raise HTTPException(503, "Personal accounts are disabled")
    user = session_user(request, db)
    if user is None:
        raise HTTPException(401, "Sign-in required")
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        check_origin(request)
    return user


def require_admin(user: AccountUser = Depends(current_user)) -> AccountUser:
    if user.must_change_password:
        raise HTTPException(403, "PASSWORD_CHANGE_REQUIRED")
    if user.role != "ADMIN":
        raise HTTPException(403, "Administrator access required")
    return user


def public_user(user):
    return {"id": str(user.id), "username": user.username, "display_name": user.display_name,
            "role": user.role, "active": user.active, "must_change_password": user.must_change_password,
            "created_at": user.created_at, "last_login_at": user.last_login_at}


def session_payload(user=None):
    return {"authenticated": user is not None, "label": user.display_name if user else "",
            "user": public_user(user) if user else None, "account_auth_enabled": settings.account_auth_enabled,
            "registration_enabled": settings.registration_enabled and settings.account_auth_enabled}


def issue_session(db: Session, user: AccountUser, response: Response):
    token = secrets.token_urlsafe(32)
    db.add(AccountSession(token_hash=token_hash(token), user_id=user.id,
                          expires_at=now() + timedelta(seconds=settings.account_session_seconds)))
    user.last_login_at = now()
    response.set_cookie(COOKIE, token, max_age=settings.account_session_seconds,
                        httponly=True, secure=settings.web_cookie_secure, samesite="strict", path="/")
    response.headers["Cache-Control"] = "no-store"


def revoke_sessions(db, user_id):
    db.execute(update(AccountSession).where(AccountSession.user_id == user_id,
               AccountSession.revoked_at.is_(None)).values(revoked_at=now()))


def audit(db, actor_id, target_id, action, detail=None):
    db.add(AccountAudit(actor_id=actor_id, target_id=target_id, action=action, detail=detail or {}))


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Credentials(Input):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=10, max_length=128)

    @field_validator("username")
    @classmethod
    def normalize_username(cls, value):
        value = value.strip().lower()
        if not re.fullmatch(r"[a-z0-9_]{3,32}", value):
            raise ValueError("Username must contain 3–32 letters, digits or underscores")
        return value


class Register(Credentials):
    display_name: str = Field(default="", max_length=80)


class ChangePassword(Input):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=10, max_length=128)


class AdminCreate(Register):
    role: Literal["ADMIN", "USER"] = "USER"


class AdminUpdate(Input):
    active: bool | None = None
    role: Literal["ADMIN", "USER"] | None = None
    display_name: str | None = Field(default=None, min_length=1, max_length=80)

    @field_validator("display_name")
    @classmethod
    def nonblank_name(cls, value):
        if value is not None and not value.strip():
            raise ValueError("Display name cannot be blank")
        return value.strip() if value is not None else None


class ResetPassword(Input):
    password: str = Field(min_length=10, max_length=128)


def auth_enabled(request: Request, response: Response):
    check_origin(request)
    response.headers["Cache-Control"] = "no-store"
    if not settings.account_auth_enabled:
        raise HTTPException(503, "Personal accounts are disabled")


def lock_auth_capacity(db):
    # Serialize capacity/admin invariants across PostgreSQL API processes.
    if db.bind.dialect.name == "postgresql":
        from sqlalchemy import text
        db.execute(text("SELECT pg_advisory_xact_lock(1717479231)"))


def lock_admin(db, admin):
    """Recheck privilege after waiting for another administrator's transaction."""
    lock_auth_capacity(db)
    current = db.scalar(select(AccountUser).where(AccountUser.id == admin.id)
                        .with_for_update().execution_options(populate_existing=True))
    if current is None or not current.active or current.role != "ADMIN" or current.must_change_password:
        raise HTTPException(403, "Administrator access required")
    return current


def login_bucket(db, key, limit):
    row = db.scalar(select(AccountLoginAttempt).where(AccountLoginAttempt.key == key).with_for_update())
    moment = now()
    if row is None:
        row = AccountLoginAttempt(key=key, failures=0, window_started_at=moment)
        db.add(row)
    if (moment - utc(row.window_started_at)).total_seconds() >= settings.account_login_window_seconds:
        row.failures, row.window_started_at, row.blocked_until = 0, moment, None
    if row.blocked_until is not None and utc(row.blocked_until) > moment:
        raise HTTPException(429, "Too many sign-in attempts; try again later", headers={"Retry-After": str(settings.account_login_window_seconds)})
    return row, limit


def buckets(db, request, username):
    # Client supplied proxy headers must not bypass login throttling.
    remote = request.client.host if request.client else "unknown"
    lock_auth_capacity(db)
    keys = [("ip:" + remote, settings.account_login_max_attempts * 5),
            ("user:" + username, settings.account_login_max_attempts)]
    return [login_bucket(db, hashlib.sha256(key.encode()).hexdigest(), limit) for key, limit in keys]


def failed_login(db, values):
    for row, limit in values:
        row.failures += 1
        if row.failures >= limit:
            row.blocked_until = now() + timedelta(seconds=settings.account_login_window_seconds)
    db.commit()


def create_user(db: Session, username: str, password: str, display_name: str = "", role="USER",
                must_change_password=False) -> AccountUser:
    lock_auth_capacity(db)
    if db.scalar(select(func.count()).select_from(AccountUser)) >= settings.max_users:
        raise HTTPException(409, "Account capacity reached; contact the administrator")
    user = AccountUser(username=username.lower(), display_name=display_name.strip() or username,
                       password_hash=password_hash(password), role=role, active=True,
                       must_change_password=must_change_password)
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Username already exists") from None
    return user


def bootstrap_admin(db: Session, username: str, password: str, *, must_change_password=True):
    """Idempotent bootstrap: existing administrators never have passwords reset."""
    normalized = Credentials(username=username, password=password).username
    user = db.scalar(select(AccountUser).where(AccountUser.username == normalized))
    if user is not None:
        if user.role != "ADMIN" or not user.active:
            raise RuntimeError("Bootstrap username already exists without active administrator privileges")
        return user, False
    user = create_user(db, normalized, password, display_name=normalized, role="ADMIN",
                       must_change_password=must_change_password)
    audit(db, user.id, user.id, "ADMIN_BOOTSTRAPPED")
    db.flush()
    return user, True


@router.post("/auth/register")
def register(body: Register, request: Request, response: Response, db: Session = Depends(get_db)):
    auth_enabled(request, response)
    if not settings.registration_enabled:
        raise HTTPException(403, "Registration is closed; contact the administrator")
    values = buckets(db, request, "register:" + (request.client.host if request.client else "unknown"))
    for row, limit in values:
        row.failures += 1
        if row.failures >= limit:
            row.blocked_until = now() + timedelta(seconds=settings.account_login_window_seconds)
    # Persist attempts even if a duplicate username later rolls back creation.
    db.commit()
    user = create_user(db, body.username, body.password, body.display_name)
    audit(db, user.id, user.id, "ACCOUNT_REGISTERED")
    issue_session(db, user, response)
    db.commit()
    return session_payload(user)


@router.post("/auth/login")
def login(body: Credentials, request: Request, response: Response, db: Session = Depends(get_db)):
    auth_enabled(request, response)
    values = buckets(db, request, body.username)
    user = db.scalar(select(AccountUser).where(AccountUser.username == body.username)
                     .with_for_update().execution_options(populate_existing=True))
    matched = verify_password(body.password, user.password_hash if user else _DUMMY_HASH)
    if not matched or user is None or not user.active:
        failed_login(db, values)
        raise HTTPException(401, "Invalid username or password")
    account_bucket = values[1][0]
    account_bucket.failures, account_bucket.blocked_until = 0, None
    issue_session(db, user, response)
    db.commit()
    return session_payload(user)


@router.post("/auth/password")
def change_password(body: ChangePassword, request: Request, response: Response,
                    user: AccountUser = Depends(current_user), db: Session = Depends(get_db)):
    values = buckets(db, request, "password:" + user.username)
    user = db.scalar(select(AccountUser).where(AccountUser.id == user.id)
                     .with_for_update().execution_options(populate_existing=True))
    if not verify_password(body.current_password, user.password_hash):
        failed_login(db, values)
        raise HTTPException(401, "Current password is incorrect")
    if body.current_password == body.new_password:
        raise HTTPException(422, "New password must differ from current password")
    user.password_hash = password_hash(body.new_password)
    user.must_change_password = False
    audit(db, user.id, user.id, "PASSWORD_CHANGED")
    revoke_sessions(db, user.id)
    issue_session(db, user, response)
    db.commit()
    return session_payload(user)


@router.post("/auth/logout-all")
def logout_all(response: Response, user: AccountUser = Depends(current_user), db: Session = Depends(get_db)):
    revoke_sessions(db, user.id)
    db.commit()
    response.delete_cookie(COOKIE, path="/", httponly=True, secure=settings.web_cookie_secure, samesite="strict")
    response.headers["Cache-Control"] = "no-store"
    return session_payload()


@router.get("/admin/users")
def list_users(response: Response, _: AccountUser = Depends(require_admin), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    return {"users": [public_user(row) for row in db.scalars(select(AccountUser).order_by(AccountUser.created_at, AccountUser.id)).all()]}


@router.post("/admin/users", status_code=201)
def admin_create(body: AdminCreate, response: Response, admin: AccountUser = Depends(require_admin), db: Session = Depends(get_db)):
    admin = lock_admin(db, admin)
    user = create_user(db, body.username, body.password, body.display_name, body.role, must_change_password=True)
    audit(db, admin.id, user.id, "ACCOUNT_CREATED", {"role": user.role})
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"user": public_user(user)}


@router.patch("/admin/users/{user_id}")
def admin_update(user_id: UUID, body: AdminUpdate, response: Response,
                 admin: AccountUser = Depends(require_admin), db: Session = Depends(get_db)):
    admin = lock_admin(db, admin)
    user = db.scalar(select(AccountUser).where(AccountUser.id == user_id).with_for_update())
    if user is None:
        raise HTTPException(404, "User not found")
    if user.id == admin.id and (body.active is False or body.role == "USER"):
        raise HTTPException(409, "Cannot disable or demote your current administrator account")
    if user.active and user.role == "ADMIN" and (body.active is False or body.role == "USER"):
        admins = db.scalar(select(func.count()).select_from(AccountUser).where(AccountUser.active.is_(True), AccountUser.role == "ADMIN"))
        if admins <= 1:
            raise HTTPException(409, "At least one active administrator is required")
    for key, value in body.model_dump(exclude_none=True).items():
        setattr(user, key, value.strip() if isinstance(value, str) else value)
    if body.active is False or body.role is not None:
        revoke_sessions(db, user.id)
    audit(db, admin.id, user.id, "ACCOUNT_UPDATED", body.model_dump(exclude_none=True))
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"user": public_user(user)}


@router.post("/admin/users/{user_id}/password")
def admin_reset(user_id: UUID, body: ResetPassword, response: Response,
                admin: AccountUser = Depends(require_admin), db: Session = Depends(get_db)):
    admin = lock_admin(db, admin)
    user = db.scalar(select(AccountUser).where(AccountUser.id == user_id)
                     .with_for_update().execution_options(populate_existing=True))
    if user is None:
        raise HTTPException(404, "User not found")
    if user.id == admin.id:
        raise HTTPException(409, "Use the personal password-change form for your own account")
    user.password_hash = password_hash(body.password)
    user.must_change_password = True
    revoke_sessions(db, user.id)
    audit(db, admin.id, user.id, "PASSWORD_RESET")
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True}


@router.get("/admin/audit")
def admin_audit(response: Response, _: AccountUser = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.scalars(select(AccountAudit).order_by(AccountAudit.created_at.desc(), AccountAudit.id.desc()).limit(100)).all()
    response.headers["Cache-Control"] = "no-store"
    return {"events": [{"id": str(row.id), "actor_id": str(row.actor_id) if row.actor_id else None,
             "target_id": str(row.target_id) if row.target_id else None, "action": row.action,
             "detail": row.detail, "created_at": row.created_at} for row in rows]}


@router.get("/admin/stats")
def admin_stats(response: Response, _: AccountUser = Depends(require_admin), db: Session = Depends(get_db)):
    count = lambda cls, *criteria: db.scalar(select(func.count()).select_from(cls).where(*criteria))
    response.headers["Cache-Control"] = "no-store"
    return {"users": count(AccountUser), "active_users": count(AccountUser, AccountUser.active.is_(True)),
            "administrators": count(AccountUser, AccountUser.active.is_(True), AccountUser.role == "ADMIN"),
            "courses": count(Course), "documents": count(Document),
            "jobs": {state: count(Job, Job.status == state) for state in ("QUEUED", "RUNNING", "SUCCEEDED", "FAILED")}}
