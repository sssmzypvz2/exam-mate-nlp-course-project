"""Authenticated trial practice APIs. No browser receives unrevealed solutions."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import practice_references as references
from app import practice_service as service
from app.config import settings
from app.db import get_db
from app.practice_db import PracticePaper, PracticeReference
from app.security import authorize, require_course_access
from app.services.course_service import transaction
from app.services.file_storage import FileStorage

router = APIRouter(prefix="/practice", tags=["practice"], dependencies=[Depends(authorize)])


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PracticeProfile(Request):
    course_level: Literal["INTRODUCTORY", "UNDERGRADUATE", "ADVANCED"] = "UNDERGRADUATE"
    exam_style: Literal["MIXED", "CONCEPTUAL", "CALCULATION", "PROOF"] = "MIXED"
    institution_context: str | None = Field(default=None, max_length=120)
    instructor_requirements: str | None = Field(default=None, max_length=1000)
    duration_minutes: int | None = Field(default=None, ge=15, le=240)


class QuoteRequest(Request):
    course_id: UUID
    tier_id: Literal["basic", "advanced", "expert"]
    mode: Literal["PRACTICE", "MOCK"] = "PRACTICE"
    question_count: int = Field(default=5, ge=1, le=20)
    question_types: list[Literal["SINGLE_CHOICE", "SHORT_ANSWER", "CALCULATION", "PROOF"]] = Field(min_length=1, max_length=4)
    difficulty: Literal["BASIC", "STANDARD", "CHALLENGE"] = "STANDARD"
    include_inferred: bool = True
    reference_ids: list[UUID] = Field(default_factory=list, max_length=3)
    profile: PracticeProfile = Field(default_factory=PracticeProfile)

    @field_validator("reference_ids")
    @classmethod
    def unique_references(cls, value):
        if len(value) != len(set(value)):
            raise ValueError("同一份参考题不能重复选择")
        return sorted(value, key=str)

    @field_validator("question_types")
    @classmethod
    def unique_types(cls, value):
        if len(value) != len(set(value)):
            raise ValueError("Duplicate question types")
        return sorted(value)

    @model_validator(mode="after")
    def enough_questions_for_types(self):
        if len(self.question_types) > self.question_count:
            raise ValueError("题量不能少于所选题型数量；每种题型至少生成一道")
        return self


class ActionRequest(Request):
    idempotency_key: str = Field(min_length=8, max_length=120, pattern=r"^[A-Za-z0-9_.:-]+$")


class CreateRequest(ActionRequest):
    course_id: UUID
    quote_id: UUID


class Answer(Request):
    question_id: UUID
    answer: str = Field(max_length=12000)


class SubmitRequest(ActionRequest):
    answers: list[Answer] = Field(min_length=1, max_length=20)


def private(response):
    response.headers["Cache-Control"] = "no-store"


@router.get("/tiers")
def list_tiers(response: Response):
    private(response)
    return service.tiers()


@router.get("/references")
def list_references(response: Response, course_id: UUID = Query(...), db: Session = Depends(get_db), principal=Depends(authorize)):
    private(response)
    require_course_access(db, course_id, principal)
    rows = db.scalars(select(PracticeReference).where(PracticeReference.course_id == course_id)
                      .order_by(PracticeReference.created_at.desc(), PracticeReference.id.desc()).limit(20)).all()
    return {"references": [references.view(row) for row in rows]}


@router.post("/references", status_code=202)
async def upload_reference(response: Response, course_id: UUID = Form(...),
        kind: Literal["PAST_EXAM", "REFERENCE"] = Form(default="REFERENCE"), file: UploadFile = File(...),
        db: Session = Depends(get_db), principal=Depends(authorize)):
    private(response)
    require_course_access(db, course_id, principal)
    db.commit()  # Release request identity reads before streaming a file to disk.
    stored = await FileStorage(settings).save(file)
    try:
        with transaction(db):
            result = references.register(db, principal, course_id, stored, kind)
        stored.retained = result["id"] == str(stored.id)
        return result
    finally:
        stored.discard()


@router.get("/references/{reference_id}")
def get_reference(reference_id: UUID, response: Response, db: Session = Depends(get_db), principal=Depends(authorize)):
    private(response)
    return references.view(references.get_reference(db, principal, reference_id))


@router.post("/references/{reference_id}/archive")
def archive_reference(reference_id: UUID, body: ActionRequest, response: Response, db: Session = Depends(get_db), principal=Depends(authorize)):
    private(response)
    with transaction(db):
        return references.archive(db, principal, reference_id, body)


@router.post("/quote")
def create_quote(body: QuoteRequest, response: Response, db: Session = Depends(get_db), principal=Depends(authorize)):
    private(response)
    with transaction(db):
        return service.quote(db, principal, body)


@router.post("/papers", status_code=202)
def create_paper(body: CreateRequest, response: Response, db: Session = Depends(get_db), principal=Depends(authorize)):
    private(response)
    with transaction(db):
        return service.create_paper(db, principal, body)


@router.get("/library")
def library(response: Response, course_id: UUID | None = Query(default=None),
        q: str | None = Query(default=None, max_length=120),
        status: Literal["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"] | None = Query(default=None),
        offset: int = Query(default=0, ge=0), limit: int = Query(default=12, ge=1, le=50),
        db: Session = Depends(get_db), principal=Depends(authorize)):
    private(response)
    return service.paper_library(db, principal, course_id=course_id, q=q, status=status, offset=offset, limit=limit)


@router.get("/papers")
def list_papers(response: Response, course_id: UUID = Query(...), db: Session = Depends(get_db), principal=Depends(authorize)):
    private(response)
    require_course_access(db, course_id, principal)
    rows = db.scalars(select(PracticePaper).where(PracticePaper.course_id == course_id)
                      .order_by(PracticePaper.created_at.desc(), PracticePaper.id.desc()).limit(100)).all()
    return {"papers": [service.paper_view(row) for row in rows]}


@router.get("/papers/{paper_id}")
def get_paper(paper_id: UUID, response: Response, db: Session = Depends(get_db), principal=Depends(authorize)):
    private(response)
    return service.paper_view(service.get_paper(db, principal, paper_id))


@router.post("/papers/{paper_id}/submit")
def submit(paper_id: UUID, body: SubmitRequest, response: Response, db: Session = Depends(get_db), principal=Depends(authorize)):
    private(response)
    with transaction(db):
        return service.submit_paper(db, principal, paper_id, body)


@router.post("/papers/{paper_id}/cancel")
def cancel(paper_id: UUID, body: ActionRequest, response: Response, db: Session = Depends(get_db), principal=Depends(authorize)):
    private(response)
    with transaction(db):
        return service.cancel_paper(db, principal, paper_id, body)
