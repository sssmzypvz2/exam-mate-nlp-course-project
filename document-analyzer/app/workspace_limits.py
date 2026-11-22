"""Small pilot quotas checked inside the same transaction as resource creation."""

from fastapi import HTTPException
from sqlalchemy import func, select

from app.config import settings
from app.db import AccountUser, Course


def check_course_capacity(db, principal, cfg=None):
    if principal.trusted_service:
        return
    cfg = cfg or settings
    # Serialize creators for one account, including implicit course creation by
    # the upload and legacy APIs. Archived courses still consume storage.
    user = db.scalar(
        select(AccountUser).where(AccountUser.id == principal.user_id).with_for_update()
    )
    if user is None or not user.active:
        raise HTTPException(401, "账号不可用")
    count = db.scalar(select(func.count()).select_from(Course).where(Course.owner_id == user.id))
    if count >= cfg.max_courses_per_user:
        raise HTTPException(409, f"每个账号最多创建 {cfg.max_courses_per_user} 门课程")
