from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.question_agent import AnswerInput, ScopeAnswerInput, ScopeTopicState
from app.question_schemas import QuestionEnvelope
from app.schemas import JobOut, StrictModel


class UploadResponse(StrictModel):
    course_id: UUID
    document_id: UUID
    filename: str
    duplicate: bool
    analysis_state: Literal["UPLOADED", "QUEUED", "RUNNING", "SUCCEEDED", "FAILED"]


class AnalyzeRequest(StrictModel):
    course_id: UUID
    document_ids: list[UUID] | None = Field(default=None, min_length=1, max_length=300)
    force: bool = False
    material_completeness: Literal["UNKNOWN", "PARTIAL", "COMPLETE"] | None = None

    @model_validator(mode="after")
    def unique_documents(self):
        if self.document_ids is not None and len(self.document_ids) != len(set(self.document_ids)):
            raise ValueError("document_ids cannot contain duplicates")
        return self


class AnalyzeResponse(StrictModel):
    course_id: UUID
    jobs: list[JobOut]


class SyllabusTopic(StrictModel):
    id: UUID
    name: str
    standard_name: str
    importance: float
    confidence: float
    status: str
    teaching_depth: str
    revision: int
    retry_after: datetime | None
    source: list[dict]
    has_conflict: bool = False
    uncertainty_reasons: list[str] = Field(default_factory=list)
    score_basis: dict = Field(default_factory=dict)
    active_confirmation_id: UUID | None = None
    needs_materials: bool = False
    scope_assessment: dict | None = None


class Coverage(StrictModel):
    candidate_count: int
    confirmed_count: int
    not_covered_count: int
    unknown_count: int
    uncertain_count: int
    resolved_ratio: float | None
    conflict_count: int = 0


class SyllabusChapter(StrictModel):
    name: str
    topics: list[SyllabusTopic]
    coverage: Coverage


class DocumentProgress(StrictModel):
    document_id: UUID
    filename: str
    latest_job: JobOut | None
    source_type: str = "UNKNOWN"
    revision: int = 0


class ScopeProgress(StrictModel):
    candidate_count: int = 0
    resolved_count: int = 0
    unresolved_count: int = 0
    conflict_count: int = 0
    resolved_ratio: float | None = None
    certainty_ratio: float | None = Field(default=None, ge=0, le=1)
    range_certainty_ratio: float | None = Field(default=None, ge=0, le=1)
    inferred_count: int = 0
    active_scope_count: int = 0
    answered_scope_count: int = 0


class SyllabusResponse(StrictModel):
    course_id: UUID
    course: str
    revision: int
    material_completeness: Literal["UNKNOWN", "PARTIAL", "COMPLETE"]
    completion_status: Literal["COMPLETE", "PARTIAL"]
    completion_basis: Literal["IDENTIFIED_CANDIDATE_TOPICS"]
    exam_scope_status: Literal["UNKNOWN"]
    chapters: list[SyllabusChapter]
    unresolved_topic_ids: list[UUID]
    documents: list[DocumentProgress]
    scope_progress: ScopeProgress = Field(default_factory=ScopeProgress)
    scope_claims: list[dict] = Field(default_factory=list)


class QuestionBatchMetadata(StrictModel):
    batch_id: UUID
    position: int = Field(ge=1)
    total: int = Field(ge=1)
    remaining: int = Field(ge=0)


class QuestionsResponse(StrictModel):
    course_id: UUID
    revision: int
    question: QuestionEnvelope | None
    reason: Literal[
        "AWAITING_ANSWER",
        "ANALYSIS_PENDING",
        "ANALYSIS_REQUIRED",
        "ANALYSIS_FAILED",
        "NO_TOPICS",
        "COOLDOWN",
        "ZERO_PRIORITY",
        "CURRENT_TOPICS_RESOLVED",
        "SOURCE_CONTEXT", "NEEDS_MATERIAL", "QUESTION_BUDGET", "PLANNING_REQUIRED",
        "PAUSED", "PLANNING", "PLANNING_FAILED",
        "SCOPE_OUTLINE_READY",
    ]
    plan_action: str = "WAIT"
    plan_reason: str = ""
    session_paused: bool = False
    question_batch: QuestionBatchMetadata | None = None


class AnswerRequest(AnswerInput):
    course_id: UUID
    question_id: UUID


class AnswerResponse(StrictModel):
    course_id: UUID
    revision: int
    question_id: UUID
    topic: ScopeTopicState
    idempotent_replay: bool
    topics: list[ScopeTopicState] = Field(default_factory=list)


class ScopeClaimActionRequest(StrictModel):
    course_id: UUID
    idempotency_key: UUID


class ScopeClaimCorrectionRequest(ScopeClaimActionRequest):
    scope_answer: ScopeAnswerInput


class ScopeClaimActionResponse(StrictModel):
    claim: dict
    idempotent_replay: bool


SourceType = Literal["TEACHER_SLIDES", "BOARD_PHOTO", "PERSONAL_NOTES", "TEXTBOOK", "ASSIGNMENT", "OTHER", "UNKNOWN"]


class CorrectionRequest(StrictModel):
    course_id: UUID
    topic_id: UUID
    expected_revision: int = Field(ge=0)
    action: Literal["SET", "REVOKE"]
    option: Literal["详细讲过", "简单提过", "没有讲"] | None = None
    reason: str = Field(default="", max_length=2000)
    idempotency_key: UUID

    @model_validator(mode="after")
    def check_choice(self):
        if (self.action == "SET" and self.option is None) or (self.action == "REVOKE" and self.option is not None):
            raise ValueError("SET requires option; REVOKE must not provide option")
        return self


class CorrectionResponse(StrictModel):
    course_id: UUID
    revision: int
    topic: ScopeTopicState
    idempotent_replay: bool


class DocumentUpdate(StrictModel):
    course_id: UUID
    source_type: SourceType | None = None
    is_active: bool | None = None
    expected_revision: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def needs_change(self):
        if self.source_type is None and self.is_active is None:
            raise ValueError("Provide source_type or is_active")
        return self


class AliasRequest(StrictModel):
    course_id: UUID
    topic_id: UUID
    name: str = Field(min_length=1, max_length=200)
    chapter: str | None = Field(default=None, min_length=1, max_length=200)


class PlanRequest(StrictModel):
    course_id: UUID
