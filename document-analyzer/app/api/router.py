from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.schemas import (
    AnalyzeRequest,
    AnalyzeResponse,
    AnswerRequest,
    AnswerResponse,
    QuestionsResponse,
    SyllabusResponse,
    UploadResponse,
    SourceType, CorrectionRequest, CorrectionResponse, DocumentUpdate, AliasRequest, PlanRequest,
    ScopeClaimActionRequest, ScopeClaimCorrectionRequest, ScopeClaimActionResponse,
)
from app.config import settings
from app.db import get_db
from app.schemas import JobOut
from app.security import authorize
from app.services.course_service import CourseBackendService
from app.services.file_storage import FileStorage

router = APIRouter(tags=["course-agent"], dependencies=[Depends(authorize)])


def get_service(db: Session = Depends(get_db), principal=Depends(authorize)):
    return CourseBackendService(db, principal=principal)


@router.post("/upload", response_model=UploadResponse, status_code=201)
async def upload(
    file: UploadFile = File(...),
    course_id: UUID | None = Form(default=None),
    course_name: str | None = Form(default=None),
    source_type: SourceType = Form(default="UNKNOWN"),
    supersedes_id: UUID | None = Form(default=None),
    service: CourseBackendService = Depends(get_service),
):
    if course_id is not None:
        service.check_course_access(course_id, write=True)
    stored = await FileStorage(settings).save(file)
    try:
        return await run_in_threadpool(service.register_upload, stored, course_id, course_name, source_type, supersedes_id)
    finally:
        stored.discard()


@router.post("/analyze", response_model=AnalyzeResponse, status_code=202)
def analyze(body: AnalyzeRequest, service: CourseBackendService = Depends(get_service)):
    return service.analyze(body)


@router.get("/syllabus", response_model=SyllabusResponse)
def syllabus(
    response: Response,
    course_id: UUID = Query(...),
    service: CourseBackendService = Depends(get_service),
):
    response.headers["Cache-Control"] = "no-store"
    return service.syllabus(course_id)


@router.get("/questions", response_model=QuestionsResponse)
def questions(
    response: Response,
    course_id: UUID = Query(...),
    service: CourseBackendService = Depends(get_service),
):
    # Event handlers prepare the next action; this endpoint only reads it.
    response.headers["Cache-Control"] = "no-store"
    return service.questions(course_id)


@router.post("/answer", response_model=AnswerResponse)
def answer(body: AnswerRequest, service: CourseBackendService = Depends(get_service)):
    return service.answer(body)


@router.get("/tasks/{job_id}", response_model=JobOut)
def task(job_id: UUID, response: Response, service: CourseBackendService = Depends(get_service)):
    response.headers["Cache-Control"] = "no-store"
    return service.task(job_id)


@router.post("/correction", response_model=CorrectionResponse)
def correction(body: CorrectionRequest, service: CourseBackendService = Depends(get_service)):
    return service.correction(body)


@router.put("/documents/{document_id}")
def document_update(document_id: UUID, body: DocumentUpdate, service: CourseBackendService = Depends(get_service)):
    return service.document_update(document_id, body)


@router.post("/aliases")
def alias(body: AliasRequest, service: CourseBackendService = Depends(get_service)):
    return service.alias(body)


@router.post("/plan", response_model=QuestionsResponse)
def plan(body: PlanRequest, service: CourseBackendService = Depends(get_service)):
    return service.plan(body.course_id)


@router.post("/pause", response_model=QuestionsResponse)
def pause(body: PlanRequest, service: CourseBackendService = Depends(get_service)):
    return service.pause(body.course_id, True)


@router.post("/continue-details", response_model=QuestionsResponse)
def continue_details(body: PlanRequest, service: CourseBackendService = Depends(get_service)):
    return service.continue_details(body.course_id)


@router.post("/scope-claims/{claim_id}/revoke", response_model=ScopeClaimActionResponse)
def revoke_scope_claim(claim_id: UUID, body: ScopeClaimActionRequest, service: CourseBackendService = Depends(get_service)):
    return service.change_scope_claim(claim_id, body, revoke=True)


@router.post("/scope-claims/{claim_id}/correct", response_model=ScopeClaimActionResponse)
def correct_scope_claim(claim_id: UUID, body: ScopeClaimCorrectionRequest, service: CourseBackendService = Depends(get_service)):
    return service.change_scope_claim(claim_id, body)


@router.post("/resume", response_model=QuestionsResponse)
def resume(body: PlanRequest, service: CourseBackendService = Depends(get_service)):
    return service.pause(body.course_id, False)
