import hashlib
import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Response, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.agent import EmbeddingService, merge_results
from app.api.router import router as course_agent_router
from app.api.schemas import DocumentUpdate, SourceType
from app.config import settings
from app.db import Chunk, Course, Document, DocumentLifecycle, Job, ScopeTopic, QuestionContext, get_db
from app.discovery import ensure_discovery
from app.parsers import SUPPORTED, AnalysisError, validate_file
from app.question_agent import AmbiguousAnswer, AnswerInput, question_priority
from app.question_schemas import (
    QuestionEnvelope,
    ScopeTopicCreate,
    ScopeTopicOut,
    ScopeTopicPatch,
)
from app.question_service import (
    AnswerResult,
    ScopeServiceError,
    answer_question,
    assign_state,
    lock_course,
    next_question,
    obsolete_questions,
    sync_analysis_topics,
    topic_state,
)
from app.repositories.course_repository import CourseRepository
from app.repositories.course_repository import latest_successful_jobs as active_successful_jobs
from app.revision_service import update_document
from app.schemas import (
    AnalysisResult,
    CourseCreate,
    CourseOut,
    JobOut,
    SearchHit,
    SearchRequest,
    UploadOut,
)
from app.scope_version import touch_scope
from app.security import Principal, authorize, require_course_access, require_document_access, require_job_access
from app.web_session import router as web_preview_router
from app.accounts import router as account_router
from app.workspace_api import router as workspace_router
from app.practice_api import router as practice_router
from app.auth_email import router as email_router
from app.payments_api import router as payments_router

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app):
    if not settings.account_auth_enabled and not settings.api_token:
        raise RuntimeError("Enable personal accounts or configure API_TOKEN before starting")
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    yield


app = FastAPI(title="考前搭子", version="0.11.0", lifespan=lifespan)
app.include_router(course_agent_router)
app.include_router(web_preview_router)
app.include_router(account_router)
app.include_router(workspace_router)
app.include_router(practice_router)
app.include_router(email_router)
app.include_router(payments_router)


@app.exception_handler(ScopeServiceError)
async def handle_scope_error(request, exc):
    return JSONResponse(status_code=exc.status_code, content={"detail": str(exc)})


@app.exception_handler(AmbiguousAnswer)
async def handle_ambiguous_answer(request, exc):
    return JSONResponse(status_code=422, content={"detail": str(exc)})


AUTH = [Depends(authorize)]


def require_course(db, course_id, principal, write=False):
    return require_course_access(db, course_id, principal, write)


def job_out(job):
    return JobOut(
        id=job.id,
        document_id=job.document_id,
        status=job.status,
        attempts=job.attempts,
        warnings=job.warnings,
        error_code=job.error_code,
        progress=getattr(job, "progress", None),
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


def latest_successful_jobs(course_id):
    # Legacy result/search endpoints share the current material lifecycle policy.
    return active_successful_jobs(course_id)


@app.get("/health")
def health():
    return {"status": "alive"}


@app.post("/v1/courses", response_model=CourseOut, status_code=201, dependencies=AUTH)
def create_course(body: CourseCreate, db: Session = Depends(get_db), principal: Principal = Depends(authorize)):
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Course name cannot be blank")
    from app.workspace_limits import check_course_capacity
    check_course_capacity(db, principal)
    course = Course(name=name, owner_id=principal.user_id)
    db.add(course)
    db.commit()
    return CourseOut(id=course.id, name=course.name)


@app.post(
    "/v1/courses/{course_id}/documents",
    response_model=UploadOut,
    status_code=202,
    dependencies=AUTH,
)
async def upload_document(
    course_id: uuid.UUID, file: UploadFile = File(...),
    source_type: SourceType = Form(default="UNKNOWN"), db: Session = Depends(get_db),
    principal: Principal = Depends(authorize),
):
    require_course(db, course_id, principal, write=True)
    filename = (file.filename or "upload").replace("\\", "/").rsplit("/", 1)[-1]
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED:
        await file.close()
        raise HTTPException(415, "Supported: PDF, PPT/PPTX, PNG/JPEG/WebP/TIFF")
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    document_id = uuid.uuid4()
    path = (settings.upload_dir / f"{document_id}{suffix}").resolve()
    digest = hashlib.sha256()
    total = 0
    retained = False
    try:
        with path.open("xb") as stream:
            while part := await file.read(1024 * 1024):
                total += len(part)
                if total > settings.max_upload_mb * 1024 * 1024:
                    raise HTTPException(413, "File too large")
                digest.update(part)
                stream.write(part)
        if not total:
            raise HTTPException(422, "Empty file")
        try:
            await run_in_threadpool(validate_file, path, settings)
        except AnalysisError as exc:
            raise HTTPException(422, exc.code) from exc
        previous = db.scalar(
            select(Document).where(
                Document.course_id == course_id, Document.sha256 == digest.hexdigest()
            )
        )
        if previous is None:
            if not principal.trusted_service:
                from sqlalchemy import func
                count = db.scalar(select(func.count()).select_from(Document).where(Document.course_id == course_id))
                if count >= settings.max_documents_per_course:
                    raise HTTPException(409, "Document capacity reached for this course")
            document = Document(
                id=document_id,
                course_id=course_id,
                filename=filename,
                path=str(path),
                sha256=digest.hexdigest(),
                source_type=source_type,
            )
            db.add(document)
            db.flush()
            job = Job(document_id=document_id)
            db.add(job)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                raise
            retained = True
            return UploadOut(document_id=document_id, job_id=job.id, duplicate=False)
        life = db.get(DocumentLifecycle, previous.id)
        source_change = source_type != "UNKNOWN" and previous.source_type != source_type
        inactive = life is not None and not life.is_active
        if source_change or inactive:
            update_document(db, previous.id, DocumentUpdate(
                course_id=course_id, source_type=source_type if source_change else None,
                is_active=True if inactive else None,
            ), latest_successful_jobs(course_id))
            if inactive:
                CourseRepository(db).ensure_scope(course_id).material_completeness = "UNKNOWN"
            db.commit()
        job = db.scalar(
            select(Job)
            .where(Job.document_id == previous.id)
            .order_by(Job.created_at.desc(), Job.id.desc())
        )
        return UploadOut(document_id=previous.id, job_id=job.id, duplicate=True)
    except IntegrityError:
        # Concurrent uploads of the same bytes converge to the committed document.
        db.rollback()
        previous = db.scalar(
            select(Document).where(
                Document.course_id == course_id, Document.sha256 == digest.hexdigest()
            )
        )
        if previous is None:
            raise HTTPException(409, "Concurrent upload conflict; retry")
        job = db.scalar(
            select(Job)
            .where(Job.document_id == previous.id)
            .order_by(Job.created_at.desc(), Job.id.desc())
        )
        return UploadOut(document_id=previous.id, job_id=job.id, duplicate=True)
    finally:
        await file.close()
        if not retained:
            path.unlink(missing_ok=True)


@app.post(
    "/v1/documents/{document_id}/analyze", response_model=JobOut, status_code=202, dependencies=AUTH
)
def reanalyze(document_id: uuid.UUID, db: Session = Depends(get_db), principal: Principal = Depends(authorize)):
    snapshot = require_document_access(db, document_id, principal, write=True)
    lock_course(db, snapshot.course_id)
    documents = CourseRepository(db).list_documents(snapshot.course_id, [document_id], lock=True)
    document = documents[0]
    job = db.scalar(
        select(Job).where(Job.document_id == document_id, Job.status.in_(["QUEUED", "RUNNING"]))
    )
    if job is None:
        job = Job(document_id=document_id)
        db.add(job)
    db.flush()
    next_question(db, document.course_id)
    db.commit()
    return job_out(job)


@app.get("/v1/jobs/{job_id}", response_model=JobOut, dependencies=AUTH)
def get_job(job_id: uuid.UUID, db: Session = Depends(get_db), principal: Principal = Depends(authorize)):
    job = require_job_access(db, job_id, principal)
    return job_out(job)


@app.get("/v1/jobs/{job_id}/result", response_model=AnalysisResult, dependencies=AUTH)
def get_job_result(job_id: uuid.UUID, db: Session = Depends(get_db), principal: Principal = Depends(authorize)):
    job = require_job_access(db, job_id, principal)
    if job.status != "SUCCEEDED":
        raise HTTPException(409, {"status": job.status, "error_code": job.error_code})
    return AnalysisResult.model_validate(job.result)


@app.get("/v1/courses/{course_id}/status", dependencies=AUTH)
def course_status(course_id: uuid.UUID, db: Session = Depends(get_db), principal: Principal = Depends(authorize)):
    require_course(db, course_id, principal)
    documents = CourseRepository(db).list_documents(course_id)
    items = []
    for document in documents:
        job = db.scalar(
            select(Job)
            .where(Job.document_id == document.id)
            .order_by(Job.created_at.desc(), Job.id.desc())
        )
        items.append(
            {
                "document_id": str(document.id),
                "filename": document.filename,
                "latest_job": job_out(job).model_dump(mode="json") if job else None,
            }
        )
    return {"course_id": str(course_id), "documents": items}


@app.get("/v1/courses/{course_id}/result", response_model=AnalysisResult, dependencies=AUTH)
def course_result(course_id: uuid.UUID, response: Response, db: Session = Depends(get_db), principal: Principal = Depends(authorize)):
    course = require_course(db, course_id, principal)
    jobs = db.scalars(select(Job).where(Job.id.in_(latest_successful_jobs(course_id)))).all()
    count = len(CourseRepository(db).list_documents(course_id))
    response.headers["X-Analyzed-Documents"] = str(len(jobs))
    response.headers["X-Total-Documents"] = str(count)
    response.headers["X-Analysis-Coverage"] = "complete" if len(jobs) == count else "partial"
    return merge_results(course.name, [AnalysisResult.model_validate(job.result) for job in jobs])


@app.post("/v1/courses/{course_id}/search", response_model=list[SearchHit], dependencies=AUTH)
def search(course_id: uuid.UUID, body: SearchRequest, db: Session = Depends(get_db), principal: Principal = Depends(authorize)):
    require_course(db, course_id, principal)
    try:
        vector = EmbeddingService(settings).embed_query(body.query)
    except Exception as exc:
        logger.exception("Query embedding failed")
        code = exc.code if isinstance(exc, AnalysisError) else "EMBEDDING_PROVIDER_FAILED"
        raise HTTPException(503, code) from exc
    distance = Chunk.embedding.cosine_distance(vector)
    rows = db.execute(
        select(Chunk, distance.label("distance"))
        .where(
            Chunk.course_id == course_id,
            Chunk.job_id.in_(latest_successful_jobs(course_id)),
            Chunk.embedding_model == settings.embedding_model,
        )
        .order_by(distance)
        .limit(body.limit)
    ).all()
    return [
        SearchHit(
            document_id=chunk.document_id,
            chunk_id=chunk.id,
            text=chunk.text,
            locator=chunk.locator,
            similarity=max(-1.0, min(1.0, 1 - float(dist))),
        )
        for chunk, dist in rows
    ]


def scope_topic_out(row):
    state = topic_state(row)
    return ScopeTopicOut(
        topic=state, question_priority=question_priority(state), source=row.source_refs
    )


@app.post("/v1/courses/{course_id}/scope/sync", dependencies=AUTH)
def sync_scope(course_id: uuid.UUID, db: Session = Depends(get_db), principal: Principal = Depends(authorize)):
    require_course(db, course_id, principal, write=True)
    try:
        result = sync_analysis_topics(db, course_id, latest_successful_jobs(course_id))
        db.commit()
        return result
    except ScopeServiceError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc


@app.post(
    "/v1/courses/{course_id}/scope/topics",
    response_model=ScopeTopicOut,
    status_code=201,
    dependencies=AUTH,
)
def add_scope_topic(course_id: uuid.UUID, body: ScopeTopicCreate, db: Session = Depends(get_db), principal: Principal = Depends(authorize)):
    require_course(db, course_id, principal, write=True)
    from app.agent import normalized

    try:
        lock_course(db, course_id)
        name, chapter = body.name.strip(), body.chapter.strip()
        if not name or not chapter:
            raise ScopeServiceError("Topic name and chapter cannot be blank", 422)
        name_key, chapter_key = normalized(name), normalized(chapter)
        if db.scalar(
            select(ScopeTopic).where(
                ScopeTopic.course_id == course_id,
                ScopeTopic.name_key == name_key,
                ScopeTopic.chapter_key == chapter_key,
            )
        ):
            raise ScopeServiceError("Topic already exists in this chapter")
        row = ScopeTopic(
            id=uuid.uuid4(),
            course_id=course_id,
            name=name,
            chapter=chapter,
            name_key=name_key,
            chapter_key=chapter_key,
            importance=body.importance,
            confidence=0,
            status="UNKNOWN",
            teaching_depth="UNKNOWN",
            source_refs=[],
            revision=0,
        )
        db.add(row)
        touch_scope(db, course_id)
        next_question(db, course_id)
        db.commit()
        return scope_topic_out(row)
    except ScopeServiceError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc


@app.get(
    "/v1/courses/{course_id}/scope/topics", response_model=list[ScopeTopicOut], dependencies=AUTH
)
def list_scope_topics(course_id: uuid.UUID, db: Session = Depends(get_db), principal: Principal = Depends(authorize)):
    require_course(db, course_id, principal)
    rows = db.scalars(select(ScopeTopic).where(ScopeTopic.course_id == course_id)).all()
    return sorted(
        [scope_topic_out(row) for row in rows],
        key=lambda item: (-item.question_priority, str(item.topic.id)),
    )


@app.patch(
    "/v1/courses/{course_id}/scope/topics/{topic_id}",
    response_model=ScopeTopicOut,
    dependencies=AUTH,
)
def patch_scope_topic(
    course_id: uuid.UUID, topic_id: uuid.UUID, body: ScopeTopicPatch, db: Session = Depends(get_db),
    principal: Principal = Depends(authorize),
):
    require_course(db, course_id, principal, write=True)
    try:
        lock_course(db, course_id)
        row = db.scalar(
            select(ScopeTopic)
            .where(
                ScopeTopic.course_id == course_id,
                ScopeTopic.id == topic_id,
            )
            .with_for_update()
        )
        if row is None:
            raise ScopeServiceError("Topic not found", 404)
        if body.confidence is not None and row.status in ("CONFIRMED", "NOT_COVERED"):
            raise ScopeServiceError("Cannot overwrite confirmed scope confidence")
        changes = body.model_dump(exclude_unset=True)
        before = topic_state(row)
        state = type(before).model_validate(
            {
                **before.model_dump(),
                **changes,
                "revision": before.revision + 1,
            }
        )
        assign_state(row, state)
        meta = ensure_discovery(db, row)
        if "importance" in changes:
            meta.importance_manual = True
        if "confidence" in changes:
            meta.confidence_manual = True
        obsolete_questions(db, course_id, topic_id)
        touch_scope(db, course_id)
        next_question(db, course_id)
        db.commit()
        return scope_topic_out(row)
    except ScopeServiceError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc


@app.post(
    "/v1/courses/{course_id}/questions/next",
    response_model=QuestionEnvelope,
    responses={204: {"description": "No eligible question; unresolved cooldowns may remain"}},
    dependencies=AUTH,
)
def generate_next_question(course_id: uuid.UUID, db: Session = Depends(get_db), principal: Principal = Depends(authorize)):
    require_course(db, course_id, principal, write=True)
    try:
        question = next_question(db, course_id)
        db.commit()
        if question is None:
            return Response(status_code=204)
        context = db.get(QuestionContext, question.id)
        extra = ({"kind": context.kind, "reason": context.reason, "selection_method": context.selection_method,
                  "expected_information_gain": context.expected_information_gain}
                 if isinstance(context, QuestionContext) else {})
        return QuestionEnvelope(
            id=question.id, priority=question.priority, payload=question.payload, **extra
        )
    except ScopeServiceError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc


@app.post(
    "/v1/courses/{course_id}/questions/{question_id}/answer",
    response_model=AnswerResult,
    dependencies=AUTH,
)
def submit_question_answer(
    course_id: uuid.UUID, question_id: uuid.UUID, body: AnswerInput, db: Session = Depends(get_db),
    principal: Principal = Depends(authorize),
):
    require_course(db, course_id, principal, write=True)
    try:
        result = answer_question(
            db, course_id, question_id, body, settings.question_cooldown_seconds
        )
        db.commit()
        return result
    except AmbiguousAnswer as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc
    except ScopeServiceError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc
