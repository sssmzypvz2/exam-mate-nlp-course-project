"""Opt-in browser access to one shared developer workspace, not student accounts.

The demonstration does not need this module or any model credentials. A server-side
preview code can unlock real backend data without exposing the API bearer token.
"""

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections import OrderedDict
from threading import Lock

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import Course, get_db

COOKIE = "course_preview_session"
router = APIRouter(tags=["developer-preview"])
_failures: OrderedDict[str, tuple[int, float]] = OrderedDict()
_failure_lock = Lock()


def _signature(message: str) -> str:
    return hmac.new(
        settings.api_token.encode(), ("course-preview-v1:" + message).encode(), hashlib.sha256
    ).hexdigest()


def _new_session() -> str:
    payload = json.dumps(
        {"exp": int(time.time()) + settings.web_session_seconds, "nonce": secrets.token_hex(16)},
        separators=(",", ":"),
    )
    message = base64.urlsafe_b64encode(payload.encode()).decode()
    return message + "." + _signature(message)


def valid_session(request: Request) -> bool:
    if settings.account_auth_enabled or not settings.web_preview_code or not settings.api_token:
        return False
    token = request.cookies.get(COOKIE, "")
    if len(token) > 1024:
        return False
    try:
        message, signature = token.split(".", 1)
        if not hmac.compare_digest(signature, _signature(message)):
            return False
        payload = json.loads(base64.urlsafe_b64decode(message))
        return isinstance(payload["exp"], int) and time.time() < payload["exp"]
    except (ValueError, TypeError, KeyError):
        return False


def check_origin(request: Request) -> None:
    # Explicit allowlist; never derive trusted origins from a client Host header.
    allowed = {origin.strip().rstrip("/") for origin in settings.web_allowed_origins.split(",")}
    if request.headers.get("origin", "").rstrip("/") not in allowed:
        raise HTTPException(403, "Origin is not allowed for browser preview")


class PreviewLogin(BaseModel):
    invite_code: str = Field(min_length=1, max_length=256)


@router.get("/auth/session")
def read_session(request: Request, response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    if settings.account_auth_enabled:
        from app.accounts import session_payload, session_user
        return session_payload(session_user(request, db))
    authenticated = valid_session(request)
    return {
        "authenticated": authenticated,
        "label": settings.web_preview_label if authenticated else "",
    }


@router.post("/auth/session")
def sign_in(body: PreviewLogin, request: Request, response: Response):
    check_origin(request)
    response.headers["Cache-Control"] = "no-store"
    if settings.account_auth_enabled:
        raise HTTPException(410, "Shared preview login is disabled; use your personal account")
    if not settings.web_preview_code or not settings.api_token:
        raise HTTPException(503, "Real backend preview is not configured; use the sample demo")
    remote = request.client.host if request.client else "unknown"
    now = time.monotonic()
    with _failure_lock:
        count, until = _failures.get(remote, (0, now + 300))
        if now >= until:
            count, until = 0, now + 300
        if count >= 6:
            raise HTTPException(429, "Too many attempts; retry in five minutes")
        if not secrets.compare_digest(body.invite_code.encode(), settings.web_preview_code.encode()):
            _failures[remote] = (count + 1, until)
            _failures.move_to_end(remote)
            while len(_failures) > 1024:
                _failures.popitem(last=False)
            raise HTTPException(401, "Invalid preview code")
        _failures.pop(remote, None)
    response.set_cookie(
        COOKIE, _new_session(), max_age=settings.web_session_seconds,
        httponly=True, secure=settings.web_cookie_secure, samesite="strict", path="/",
    )
    return {"authenticated": True, "label": settings.web_preview_label}


@router.delete("/auth/session")
def sign_out(request: Request, response: Response, db: Session = Depends(get_db)):
    check_origin(request)
    response.headers["Cache-Control"] = "no-store"
    response.delete_cookie(COOKIE, path="/", secure=settings.web_cookie_secure,
                           httponly=True, samesite="strict")
    if settings.account_auth_enabled:
        from app.accounts import COOKIE as ACCOUNT_COOKIE, now, token_hash, session_payload
        from app.db import AccountSession
        token = request.cookies.get(ACCOUNT_COOKIE, "")
        if token and len(token) <= 128:
            row = db.get(AccountSession, token_hash(token))
            if row:
                row.revoked_at = now()
                db.commit()
        response.delete_cookie(ACCOUNT_COOKIE, path="/", secure=settings.web_cookie_secure,
                               httponly=True, samesite="strict")
        return session_payload()
    return {"authenticated": False, "label": ""}


def require_browser_session(request: Request):
    if not valid_session(request):
        raise HTTPException(401, "Developer preview sign-in required")


