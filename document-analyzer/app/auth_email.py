"""Verified mailbox binding and one-use recovery. SMTP runs after HTTP response.

Only token hashes are stored. A process interruption before sending requires a
fresh request; no reusable plaintext outbox or automatic delivery retry exists.
"""
import hashlib
import secrets
from datetime import timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.accounts import (
    COOKIE,
    Input,
    audit,
    auth_enabled,
    current_user,
    lock_auth_capacity,
    now,
    password_hash,
    revoke_sessions,
    token_hash,
    utc,
    verify_password,
)
from app.config import settings
from app.db import AccountUser, SessionLocal, get_db
from app.email_db import AccountEmail, AccountEmailToken, EmailRateBucket
from app.email_delivery import EmailConfig, configured, normalized_email, send_email


class EmailRoute(APIRoute):
    """Validation errors must not echo a token or submitted password back out."""
    def get_route_handler(self):
        original = super().get_route_handler()
        async def handler(request):
            try:
                return await original(request)
            except RequestValidationError as exc:
                errors = [{key: error[key] for key in ("type", "loc", "msg")} for error in exc.errors()]
                return JSONResponse(status_code=422, content={"detail": errors},
                    headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
        return handler


router = APIRouter(tags=["account-email"], route_class=EmailRoute)
FORGOT_MESSAGE = "如果邮件服务已启用，且该邮箱已完成绑定、账号可用，我们会发送重设链接，请检查邮箱；也可稍后重试。"


def configuration():
    try:
        return EmailConfig()
    except ValueError:
        return None


def ready(cfg):
    return cfg is not None and configured(cfg)


def fingerprint(user):
    return hashlib.sha256(user.password_hash.encode()).hexdigest()


def mask(email):
    local, domain = email.split("@", 1)
    return local[:1] + "***@" + domain


def headers(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"


class EmailInput(Input):
    email: str = Field(min_length=3, max_length=254)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value):
        return normalized_email(value)


class BindInput(EmailInput):
    current_password: str = Field(min_length=1, max_length=128)


class TokenInput(Input):
    token: str = Field(min_length=32, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")


class RecoveryInput(TokenInput):
    new_password: str = Field(min_length=10, max_length=128)


def pending_view(row):
    return {"masked_email": mask(row.email), "status": row.delivery_status,
            "expires_at": utc(row.expires_at).isoformat()}


def rate_limit(db, request, purpose, email, cfg, user_id=None):
    """Consume all buckets, including unknown mailboxes, under a database lock."""
    lock_auth_capacity(db)
    window = cfg.email_rate_window_seconds if cfg else 900
    limit = cfg.email_bind_max_attempts if purpose == "BIND" and cfg else cfg.email_reset_max_attempts if cfg else 5
    remote = request.client.host if request.client else "unknown"
    keys = [(f"{purpose}:email:{email}", limit), (f"{purpose}:ip:{remote}", limit * 5)]
    if user_id is not None:
        keys.append((f"{purpose}:user:{user_id}", limit))
    allowed = True
    moment = now()
    for raw, maximum in keys:
        key = hashlib.sha256(raw.encode()).hexdigest()
        row = db.scalar(select(EmailRateBucket).where(EmailRateBucket.key == key).with_for_update())
        if row is None:
            row = EmailRateBucket(key=key, attempts=0, window_started_at=moment)
            db.add(row)
        if (moment - utc(row.window_started_at)).total_seconds() >= window:
            row.attempts, row.window_started_at = 0, moment
        if row.attempts >= maximum:
            allowed = False
        row.attempts += 1
    db.commit()
    return allowed


def invalidate(db, user_id, purpose=None):
    criteria = [AccountEmailToken.user_id == user_id, AccountEmailToken.consumed_at.is_(None)]
    if purpose:
        criteria.append(AccountEmailToken.purpose == purpose)
    db.execute(update(AccountEmailToken).where(*criteria).values(consumed_at=now(), delivery_status="CANCELLED"))


def challenge(db, user, email, purpose, cfg):
    invalidate(db, user.id, purpose)
    token = secrets.token_urlsafe(32)
    ttl = cfg.email_verify_ttl_seconds if purpose == "VERIFY_EMAIL" else cfg.email_reset_ttl_seconds
    row = AccountEmailToken(user_id=user.id, token_hash=token_hash(token), purpose=purpose,
        email=email, password_fingerprint=fingerprint(user), delivery_status="QUEUED",
        expires_at=now() + timedelta(seconds=ttl))
    db.add(row)
    db.flush()
    return row, token


def locked_user(db, user_id):
    return db.scalar(select(AccountUser).where(AccountUser.id == user_id).with_for_update()
                     .execution_options(populate_existing=True))


def challenge_valid(db, row, user=None):
    if not row or row.consumed_at is not None or utc(row.expires_at) <= now():
        return False
    user = user if user is not None else db.get(AccountUser, row.user_id)
    if not user or not user.active or fingerprint(user) != row.password_fingerprint:
        return False
    if row.purpose == "RESET_PASSWORD":
        email = db.scalar(select(AccountEmail).where(AccountEmail.user_id == user.id)
                          .execution_options(populate_existing=True))
        if not email or email.email != row.email:
            return False
    return True


def deliver(challenge_id, token, cfg):
    """Post-response, memory-only token delivery; never holds a DB transaction during SMTP."""
    try:
        with SessionLocal.begin() as db:
            lock_auth_capacity(db)
            row = db.scalar(select(AccountEmailToken).where(AccountEmailToken.id == challenge_id).with_for_update())
            if not row or row.delivery_status != "QUEUED":
                return
            user = locked_user(db, row.user_id)
            if token_hash(token) != row.token_hash or not challenge_valid(db, row, user):
                row.delivery_status, row.consumed_at = "CANCELLED", now()
                return
            row.delivery_status = "SENDING"
            destination, purpose = row.email, row.purpose
        # The plaintext token exists only in this background call's memory.
        send_email(cfg, destination, purpose, token)
        with SessionLocal.begin() as db:
            lock_auth_capacity(db)
            row = db.scalar(select(AccountEmailToken).where(AccountEmailToken.id == challenge_id).with_for_update())
            if row and row.delivery_status == "SENDING":
                user = locked_user(db, row.user_id)
                if challenge_valid(db, row, user):
                    row.delivery_status, row.sent_at = "SENT", now()
                else:
                    row.delivery_status, row.consumed_at = "CANCELLED", now()
    except Exception:  # noqa: BLE001 - SMTP details may contain a credential or recovery link
        try:
            with SessionLocal.begin() as db:
                row = db.scalar(select(AccountEmailToken).where(AccountEmailToken.id == challenge_id).with_for_update())
                if row and row.delivery_status in ("QUEUED", "SENDING"):
                    row.delivery_status = "FAILED"
        except Exception:  # noqa: BLE001,S110 - a database outage must not log a plaintext token
            pass


@router.get("/auth/email")
def email_state(response: Response, user: AccountUser = Depends(current_user), db: Session = Depends(get_db)):
    headers(response)
    verified = db.get(AccountEmail, user.id)
    pending = db.scalar(select(AccountEmailToken).where(AccountEmailToken.user_id == user.id,
        AccountEmailToken.purpose == "VERIFY_EMAIL", AccountEmailToken.consumed_at.is_(None),
        AccountEmailToken.expires_at > now()).order_by(AccountEmailToken.created_at.desc(), AccountEmailToken.id.desc()).limit(1))
    if pending and not challenge_valid(db, pending, user):
        pending = None
    return {"email": verified.email if verified else None, "email_verified": verified is not None,
            "pending": pending_view(pending) if pending else None, "delivery_configured": ready(configuration())}


@router.post("/auth/email/bind")
def bind_email(body: BindInput, request: Request, response: Response, tasks: BackgroundTasks,
        user: AccountUser = Depends(current_user), db: Session = Depends(get_db)):
    headers(response)
    cfg = configuration()
    if not ready(cfg):
        raise HTTPException(503, "EMAIL_NOT_CONFIGURED")
    if not rate_limit(db, request, "BIND", body.email, cfg, user.id):
        raise HTTPException(429, "EMAIL_RATE_LIMITED")
    lock_auth_capacity(db)
    user = db.scalar(select(AccountUser).where(AccountUser.id == user.id).with_for_update().execution_options(populate_existing=True))
    if not user or not user.active:
        raise HTTPException(401, "Sign-in required")
    if user.must_change_password:
        raise HTTPException(403, "PASSWORD_CHANGE_REQUIRED")
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(401, "EMAIL_CURRENT_PASSWORD_INVALID")
    owner = db.scalar(select(AccountEmail).where(AccountEmail.email == body.email))
    if owner:
        raise HTTPException(409, "EMAIL_ALREADY_BOUND" if owner.user_id == user.id else "EMAIL_ALREADY_IN_USE")
    row, token = challenge(db, user, body.email, "VERIFY_EMAIL", cfg)
    result = {"message": "验证邮件已排队，请在邮箱中打开一次性链接；完成验证后才会绑定。", "pending": pending_view(row)}
    identifier = row.id
    db.commit()
    tasks.add_task(deliver, identifier, token, cfg)
    return result


def usable_challenge(db, token, purpose):
    lock_auth_capacity(db)
    row = db.scalar(select(AccountEmailToken).where(AccountEmailToken.token_hash == token_hash(token),
        AccountEmailToken.purpose == purpose).with_for_update().execution_options(populate_existing=True))
    user = locked_user(db, row.user_id) if row else None
    # Refresh/lock the account before inspecting its fingerprint. A password
    # changed while waiting on this row lock must invalidate the old token.
    if not challenge_valid(db, row, user) or row.delivery_status != "SENT":
        raise HTTPException(400, "EMAIL_LINK_INVALID_OR_EXPIRED")
    return row, user


@router.post("/auth/email/verify")
def verify_email(body: TokenInput, request: Request, response: Response, db: Session = Depends(get_db)):
    auth_enabled(request, response)
    headers(response)
    row, user = usable_challenge(db, body.token, "VERIFY_EMAIL")
    owner = db.scalar(select(AccountEmail).where(AccountEmail.email == row.email))
    if owner and owner.user_id != user.id:
        row.consumed_at = now()
        db.commit()
        raise HTTPException(409, "EMAIL_ALREADY_IN_USE")
    verified = db.get(AccountEmail, user.id)
    if verified:
        verified.email, verified.verified_at = row.email, now()
    else:
        db.add(AccountEmail(user_id=user.id, email=row.email, verified_at=now()))
    invalidate(db, user.id)
    audit(db, user.id, user.id, "EMAIL_VERIFIED", {"masked_email": mask(row.email)})
    db.commit()
    return {"message": "邮箱已验证并绑定。", "email_verified": True}


@router.post("/auth/password/forgot")
def forgot_password(body: EmailInput, request: Request, response: Response, tasks: BackgroundTasks,
        db: Session = Depends(get_db)):
    auth_enabled(request, response)
    headers(response)
    cfg = configuration()
    if not rate_limit(db, request, "RESET", body.email, cfg):
        return {"message": FORGOT_MESSAGE}
    lock_auth_capacity(db)
    binding = db.scalar(select(AccountEmail).where(AccountEmail.email == body.email))
    user = db.get(AccountUser, binding.user_id) if binding else None
    if not ready(cfg) or not user or not user.active:
        db.commit()
        return {"message": FORGOT_MESSAGE}
    row, token = challenge(db, user, body.email, "RESET_PASSWORD", cfg)
    identifier = row.id
    db.commit()
    tasks.add_task(deliver, identifier, token, cfg)
    return {"message": FORGOT_MESSAGE}


@router.post("/auth/password/reset")
def reset_password(body: RecoveryInput, request: Request, response: Response, db: Session = Depends(get_db)):
    auth_enabled(request, response)
    headers(response)
    _row, user = usable_challenge(db, body.token, "RESET_PASSWORD")
    if verify_password(body.new_password, user.password_hash):
        raise HTTPException(422, "EMAIL_PASSWORD_UNCHANGED")
    user.password_hash = password_hash(body.new_password)
    user.must_change_password = False
    invalidate(db, user.id)
    revoke_sessions(db, user.id)
    audit(db, user.id, user.id, "PASSWORD_RECOVERED")
    db.commit()
    response.delete_cookie(COOKIE, path="/", httponly=True, secure=settings.web_cookie_secure, samesite="strict")
    return {"message": "密码已重设，所有登录已退出，请使用新密码重新登录。"}
