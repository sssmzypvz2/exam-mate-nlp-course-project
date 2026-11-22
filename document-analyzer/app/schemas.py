from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Source(StrictModel):
    document_id: UUID
    filename: str
    chunk_id: UUID
    page: int | None = Field(default=None, ge=1)
    slide: int | None = Field(default=None, ge=1)
    region: str | None = None
    method: Literal["native", "ocr"]
    quote: str = Field(min_length=1)
    content_role: Literal["TITLE", "EXPLANATION", "WORKED_EXAMPLE", "EXERCISE", "REFERENCE", "EXPLICIT_SKIP", "MENTION"] = Field(
        default="MENTION",
        description="Role of the quoted evidence itself. A complete definition or explanation is EXPLANATION; TITLE is only a bare heading/name without explanation.",
    )
    extraction_quality: float = Field(default=0.95, ge=0, le=1)
    # Offsets in parsed segment text, not raw-file byte offsets.
    start_char: int = Field(ge=0)
    end_char: int = Field(ge=0)


class Topic(StrictModel):
    name: str = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)
    source: list[Source] = Field(min_length=1)


class Chapter(StrictModel):
    name: str = Field(min_length=1)
    topics: list[Topic]


class AnalysisResult(StrictModel):
    course: str = Field(min_length=1)
    chapters: list[Chapter]


class CourseCreate(StrictModel):
    name: str = Field(min_length=1, max_length=200)


class CourseOut(StrictModel):
    id: UUID
    name: str


class JobProgressEvent(StrictModel):
    stage: str = Field(min_length=1, max_length=40)
    message: str = Field(default="", max_length=300)
    current: int | None = Field(default=None, ge=0)
    total: int | None = Field(default=None, ge=0)
    unit: str | None = Field(default=None, max_length=30)
    updated_at: datetime


class JobProgress(JobProgressEvent):
    events: list[JobProgressEvent] = Field(default_factory=list, max_length=30)


class JobOut(StrictModel):
    id: UUID
    document_id: UUID
    status: str
    attempts: int
    warnings: list[str]
    error_code: str | None
    progress: JobProgress | None = None
    created_at: datetime
    updated_at: datetime


class UploadOut(StrictModel):
    document_id: UUID
    job_id: UUID
    duplicate: bool


class SearchRequest(StrictModel):
    query: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=5, ge=1, le=20)


class SearchHit(StrictModel):
    document_id: UUID
    chunk_id: UUID
    text: str
    locator: dict
    similarity: float


# A single chunk's LLM output. The LLM never chooses source IDs or confidence.
class ExtractedTopic(StrictModel):
    name: str = Field(min_length=1, max_length=200)
    chapter: str = Field(min_length=1, max_length=200)
    evidence_quote: str = Field(min_length=5, max_length=1500)
    content_role: Literal["TITLE", "EXPLANATION", "WORKED_EXAMPLE", "EXERCISE", "REFERENCE", "EXPLICIT_SKIP", "MENTION"] = "MENTION"


class Extraction(StrictModel):
    topics: list[ExtractedTopic] = Field(max_length=50)
