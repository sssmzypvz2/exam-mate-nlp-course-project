"""Request identity and ownership boundaries for modern and legacy APIs."""
import secrets
from dataclasses import dataclass
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import Course, Document, Job, get_db

bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Principal:
    user_id: UUID | None = None
    username: str = ""
    role: str = "USER"
    trusted_service: bool = False


def authorize(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
              db: Session = Depends(get_db)) -> Principal:
    from app.web_session import check_origin, valid_session
    if (credentials and credentials.scheme.lower() == "bearer" and settings.api_token
            and secrets.compare_digest(credentials.credentials, settings.api_token)):
        return Principal(role="ADMIN", trusted_service=True)
    if settings.account_auth_enabled:
        from app.accounts import session_user
        user = session_user(request, db)
        if user is not None:
            if request.method not in ("GET", "HEAD", "OPTIONS"):
                check_origin(request)
            if user.must_change_password:
                raise HTTPException(403, "PASSWORD_CHANGE_REQUIRED")
            return Principal(user.id, user.username, user.role)
    elif valid_session(request):
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            check_origin(request)
        return Principal(trusted_service=True)
    raise HTTPException(401, "Sign-in required", headers={"WWW-Authenticate": "Bearer"})


current_principal = authorize


def require_course_access(db: Session, course_id: UUID, principal: Principal, write: bool = False) -> Course:
    if write and isinstance(db, Session):
        query = select(Course).where(Course.id == course_id)
        if not principal.trusted_service:
            query = query.where(Course.owner_id == principal.user_id)
        course = db.scalar(query.with_for_update().execution_options(populate_existing=True))
    else:
        course = db.get(Course, course_id)
    if course is None or (not principal.trusted_service and course.owner_id != principal.user_id):
        raise HTTPException(404, "Course not found")
    if write and course.archived is True:
        raise HTTPException(409, "Archived courses are read-only; restore the course first")
    return course


def require_document_access(db: Session, document_id: UUID, principal: Principal,
                            write: bool = False) -> Document:
    row = db.get(Document, document_id)
    if row is None:
        raise HTTPException(404, "Document not found")
    require_course_access(db, row.course_id, principal, write)
    return row


def require_job_access(db: Session, job_id: UUID, principal: Principal, write: bool = False) -> Job:
    row = db.get(Job, job_id)
    if row is None:
        raise HTTPException(404, "Job not found")
    require_document_access(db, row.document_id, principal, write)
    return row
