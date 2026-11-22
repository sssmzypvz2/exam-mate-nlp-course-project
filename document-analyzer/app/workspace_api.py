"""Account-owned course management, protected source files and readable audit history.

Course archives retain documents, scope decisions and their append-only audit rows.
The existing analysis endpoints remain the sole source of scope state transitions.
"""

from datetime import UTC
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import (
    Course,
    CourseScopeRecord,
    Document,
    DocumentLifecycle,
    Job,
    ScopeAnswer,
    ScopeAnswerItem,
    ScopeClaim, ScopeClaimEvent, ScopeUnit,
    PlannerDecision,
    QuestionPlanningTask,
    ScopeCorrection,
    ScopeQuestion,
    ScopeTopic,
    WorkspaceEvent,
    get_db,
)
from app.schemas import JobOut
from app.security import (
    Principal,
    current_principal,
    require_course_access,
    require_document_access,
)
from app.workspace_limits import check_course_capacity

router = APIRouter(tags=["workspace"])


class CourseCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value):
        value = value.strip()
        if not value or any(ord(char) < 32 for char in value):
            raise ValueError("课程名称不能为空，且不能包含控制字符")
        return value


class CourseUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    archived: bool | None = None

    @field_validator("name")
    @classmethod
    def clean_name(cls, value):
        return CourseCreate.clean_name(value) if value is not None else value

    @model_validator(mode="after")
    def has_update(self):
        if self.name is None and self.archived is None:
            raise ValueError("请提供课程名称或归档状态")
        return self


def course_output(row):
    return {
        "id": str(row.id),
        "name": row.name,
        "archived": bool(row.archived),
        "created_at": row.created_at,
    }


def append_event(db, course_id, kind, title, **detail):
    db.add(WorkspaceEvent(course_id=course_id, kind=kind, title=title, detail=detail))


@router.get("/courses")
def list_courses(
    response: Response,
    archived: Literal["active", "archived", "all"] = "active",
    db: Session = Depends(get_db),
    principal: Principal = Depends(current_principal),
):
    response.headers["Cache-Control"] = "no-store"
    statement = select(Course)
    if not principal.trusted_service:
        statement = statement.where(Course.owner_id == principal.user_id)
    if archived != "all":
        statement = statement.where(Course.archived.is_(archived == "archived"))
    rows = db.scalars(statement.order_by(Course.created_at.desc(), Course.id)).all()
    return {"courses": [course_output(row) for row in rows]}


@router.post("/courses", status_code=201)
def create_course(
    body: CourseCreate,
    response: Response,
    db: Session = Depends(get_db),
    principal: Principal = Depends(current_principal),
):
    response.headers["Cache-Control"] = "no-store"
    check_course_capacity(db, principal)
    course = Course(name=body.name, owner_id=principal.user_id, archived=False)
    db.add(course)
    db.flush()
    db.add(CourseScopeRecord(course_id=course.id, revision=0, material_completeness="UNKNOWN"))
    append_event(db, course.id, "COURSE", "创建课程", name=course.name)
    db.commit()
    return course_output(course)


@router.patch("/courses/{course_id}")
def update_course(
    course_id: UUID,
    body: CourseUpdate,
    response: Response,
    db: Session = Depends(get_db),
    principal: Principal = Depends(current_principal),
):
    # Read access deliberately permits restoring an archived course. Domain writes
    # (uploads, answers and analysis) use the stricter write access helper.
    course = require_course_access(db, course_id, principal)
    course = db.scalar(
        select(Course)
        .where(Course.id == course.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    before = {"name": course.name, "archived": bool(course.archived)}
    if body.name is not None:
        course.name = body.name
    if body.archived is not None:
        course.archived = body.archived
    after = {"name": course.name, "archived": bool(course.archived)}
    if before != after:
        if before["archived"] != after["archived"]:
            title = "归档课程" if course.archived else "恢复课程"
            if course.archived:
                planning = db.get(QuestionPlanningTask, course.id)
                if planning:
                    planning.status, planning.lease_owner, planning.lease_expires_at = "PAUSED", None, None
                plan = db.get(PlannerDecision, course.id)
                if plan:
                    plan.session_paused, plan.action, plan.reason = True, "PAUSED", "课程已归档，范围确认保持暂停。"
                live_jobs = db.scalars(
                    select(Job)
                    .join(Document, Job.document_id == Document.id)
                    .where(Document.course_id == course.id, Job.status.in_(["QUEUED", "RUNNING"]))
                    .with_for_update(of=Job)
                ).all()
                for job in live_jobs:
                    job.status, job.error_code = "FAILED", "COURSE_ARCHIVED"
                    job.lease_owner, job.lease_expires_at = None, None
        else:
            title = "修改课程名称"
        append_event(db, course.id, "COURSE", title, before=before, after=after)
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return course_output(course)


def job_output(row):
    return JobOut.model_validate(row, from_attributes=True).model_dump(mode="json") if row else None


@router.get("/courses/{course_id}/documents")
def documents(
    course_id: UUID,
    response: Response,
    db: Session = Depends(get_db),
    principal: Principal = Depends(current_principal),
):
    require_course_access(db, course_id, principal)
    response.headers["Cache-Control"] = "no-store"
    rows = db.scalars(
        select(Document)
        .where(Document.course_id == course_id)
        .order_by(Document.created_at.desc(), Document.id)
    ).all()
    output = []
    for row in rows:
        life = db.get(DocumentLifecycle, row.id)
        job = db.scalar(
            select(Job)
            .where(Job.document_id == row.id)
            .order_by(Job.created_at.desc(), Job.id.desc())
            .limit(1)
        )
        output.append(
            {
                "id": str(row.id),
                "document_id": str(row.id),
                "filename": row.filename,
                "source_type": row.source_type,
                "is_active": life.is_active if life else True,
                "revision": life.revision if life else 0,
                "supersedes_id": str(life.supersedes_id) if life and life.supersedes_id else None,
                "created_at": row.created_at,
                "status": job.status if job else "UPLOADED",
                "latest_job": job_output(job),
                "file_url": f"/documents/{row.id}/file",
            }
        )
    return {"documents": output}


_MIME = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
_INLINE = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}


@router.get("/documents/{document_id}/file")
def source_file(
    document_id: UUID,
    download: bool = False,
    db: Session = Depends(get_db),
    principal: Principal = Depends(current_principal),
):
    row = require_document_access(db, document_id, principal)
    # Never serve arbitrary database paths, symlinks escaping storage or user
    # supplied URL paths. Uploaded blobs always live directly under upload_dir.
    root = settings.upload_dir.resolve()
    path = Path(row.path).resolve()
    if not path.is_relative_to(root) or path.parent != root or not path.is_file():
        raise HTTPException(404, "原始资料不存在")
    suffix = path.suffix.lower()
    if suffix not in _MIME:
        raise HTTPException(415, "不支持预览此文件类型")
    filename = row.filename.replace("\\", "/").rsplit("/", 1)[-1]
    filename = (
        "".join(char for char in filename if ord(char) >= 32 and ord(char) != 127)
        or f"资料{suffix}"
    )
    return FileResponse(
        path,
        media_type=_MIME[suffix],
        filename=filename,
        content_disposition_type="attachment" if download or suffix not in _INLINE else "inline",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
        },
    )


def _iso(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat()


def _event(identifier, at, kind, title, detail, **extra):
    return {
        "id": str(identifier),
        "at": _iso(at),
        "kind": kind,
        "title": title,
        "detail": detail,
        **extra,
    }


_DECISION = {
    "DETAILED": "详细讲过",
    "BRIEF": "简单提过",
    "NOT_COVERED": "明确没讲",
    "UNKNOWN": "尚未确认",
    "UNSURE": "暂不确定",
}


@router.get("/courses/{course_id}/history")
def history(
    course_id: UUID,
    response: Response,
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    principal: Principal = Depends(current_principal),
):
    course = require_course_access(db, course_id, principal)
    response.headers["Cache-Control"] = "no-store"
    events = []
    saved = db.scalars(select(WorkspaceEvent).where(WorkspaceEvent.course_id == course_id)).all()
    for row in saved:
        data = row.detail or {}
        detail = data.get("description") or data.get("filename") or data.get("name") or ""
        if not detail and data.get("before") != data.get("after"):
            before, after = data.get("before", {}), data.get("after", {})
            if before.get("name") != after.get("name"):
                detail = f"{before.get('name', '')} → {after.get('name', '')}"
        events.append(
            _event(
                row.id,
                row.created_at,
                row.kind,
                row.title,
                detail,
                before=data.get("before"),
                after=data.get("after"),
                topic_id=data.get("topic_id"),
            )
        )
    if not any(row.title == "创建课程" for row in saved):
        events.append(
            _event(f"course:{course.id}", course.created_at, "COURSE", "创建课程", course.name)
        )
    docs = db.scalars(select(Document).where(Document.course_id == course_id)).all()
    for doc in docs:
        events.append(
            _event(f"document:{doc.id}", doc.created_at, "MATERIAL", "上传资料", doc.filename)
        )
    jobs = db.scalars(
        select(Job)
        .join(Document, Job.document_id == Document.id)
        .where(Document.course_id == course_id)
    ).all()
    names = {doc.id: doc.filename for doc in docs}
    for job in jobs:
        label = {
            "QUEUED": "等待分析",
            "RUNNING": "正在分析",
            "SUCCEEDED": "分析完成",
            "FAILED": "分析失败",
        }[job.status]
        detail = names.get(job.document_id, "资料")
        if job.error_code:
            detail += f" · {job.error_code}"
        events.append(
            _event(
                f"job:{job.id}",
                job.updated_at,
                "ANALYSIS",
                label,
                detail,
                job_id=str(job.id),
                status=job.status,
                warnings=job.warnings or [],
            )
        )
    topic_names = dict(
        db.execute(
            select(ScopeTopic.id, ScopeTopic.name).where(ScopeTopic.course_id == course_id)
        ).all()
    )
    questions = {
        row.id: row.topic_id
        for row in db.scalars(select(ScopeQuestion).where(ScopeQuestion.course_id == course_id))
    }
    for row in db.scalars(select(ScopeAnswer).where(ScopeAnswer.course_id == course_id)):
        if (row.interpretation or {}).get("decision") == "SCOPE":
            continue  # Broad range claims have a separate, explicitly inferred audit trail.
        items = db.scalars(select(ScopeAnswerItem).where(ScopeAnswerItem.answer_id == row.id)
                           .order_by(ScopeAnswerItem.position)).all()
        if items:
            for item in items:
                if not item.selected:
                    continue
                interpretation = item.interpretation
                unsure = interpretation.get("decision") == "UNSURE"
                depth = interpretation.get("teaching_depth", "UNKNOWN")
                label = "暂不确定" if unsure else _DECISION.get(depth, depth)
                events.append(_event(item.id, item.created_at, "ANSWER", "暂缓范围确认" if unsure else "确认讲授范围",
                    f"{topic_names.get(item.topic_id, item.result_state.get('name', '知识点'))} · {label}",
                    topic_id=str(item.topic_id), before=item.previous_state, after=item.result_state,
                    batch_id=str(row.id)))
            continue
        topic_id = questions.get(row.question_id)
        name = topic_names.get(topic_id, row.result_state.get("name", "知识点"))
        interpretation = row.interpretation or {}
        if interpretation.get("decision") == "UNSURE":
            label, title = "暂不确定", "暂缓范围确认"
        elif (
            interpretation.get("decision") == "TAUGHT"
            and interpretation.get("teaching_depth") == "UNKNOWN"
        ):
            label, title = "讲过，详细程度待确认", "确认讲授范围"
        else:
            option = interpretation.get("teaching_depth") or (row.request_payload or {}).get(
                "option", "UNKNOWN"
            )
            label, title = _DECISION.get(option, option), "确认讲授范围"
        events.append(
            _event(
                row.id,
                row.created_at,
                "ANSWER",
                title,
                f"{name} · {label}",
                topic_id=str(topic_id) if topic_id else None,
                before=row.previous_state,
                after=row.result_state,
            )
        )
    for event in db.scalars(select(ScopeClaimEvent).where(ScopeClaimEvent.course_id == course_id)):
        claim = db.get(ScopeClaim, event.claim_id)
        unit = db.get(ScopeUnit, claim.unit_id)
        labels = {"ALL": "整体讲过的范围推定", "PARTIAL": "部分讲授范围", "NONE": "本资料未讲的范围推定", "UNSURE": "整体范围暂不确定"}
        titles = {"CREATED": "记录范围判断", "CORRECT": "更正范围判断", "REVOKE": "撤销范围判断", "STALE": "范围证据已变化"}
        detail = f"{unit.label} · {labels[claim.coverage]}"
        if claim.cutoff_position is not None:
            detail += f" · 讲到第 {claim.cutoff_position} {'张' if unit.locator_kind == 'slide' else '页'}，之后未讲"
        events.append(_event(event.id, event.created_at, "SCOPE_CLAIM", titles.get(event.action, "范围判断记录"),
            detail, claim_id=str(claim.id), unit_id=str(unit.id), inferred=True, after=event.result_payload))
    for row in db.scalars(select(ScopeCorrection).where(ScopeCorrection.course_id == course_id)):
        revoke = row.request_payload.get("action") == "REVOKE"
        option = row.request_payload.get("option", "UNKNOWN")
        name = topic_names.get(row.topic_id, row.result_state.get("name", "知识点"))
        detail = name if revoke else f"{name} · {_DECISION.get(option, option)}"
        events.append(
            _event(
                row.id,
                row.created_at,
                "REVOKE" if revoke else "CORRECTION",
                "撤销范围确认" if revoke else "更正讲授范围",
                detail,
                topic_id=str(row.topic_id),
                before=row.previous_state,
                after=row.result_state,
            )
        )
    events.sort(key=lambda item: (item["at"], item["id"]), reverse=True)
    return {
        "events": events[offset : offset + limit],
        "total": len(events),
        "offset": offset,
        "limit": limit,
    }
