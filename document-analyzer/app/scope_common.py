from uuid import UUID

from sqlalchemy import select

from app.db import Course
from app.question_agent import ScopeTopicState
from app.schemas import StrictModel
from pydantic import Field


class ScopeServiceError(ValueError):
    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


def lock_course(db, course_id):
    course = db.scalar(select(Course).where(Course.id == course_id).with_for_update())
    if course is None:
        raise ScopeServiceError("Course not found", 404)
    return course


def topic_state(row):
    return ScopeTopicState(id=row.id, name=row.name, chapter=row.chapter, importance=row.importance,
        confidence=row.confidence, status=row.status, teaching_depth=row.teaching_depth,
        revision=row.revision, retry_after=row.retry_after)


def assign_state(row, state):
    for field in ("importance", "confidence", "status", "teaching_depth", "revision", "retry_after"):
        value = getattr(state, field)
        setattr(row, field, value.value if hasattr(value, "value") else value)


class AnswerResult(StrictModel):
    question_id: UUID
    topic: ScopeTopicState
    idempotent_replay: bool
    topics: list[ScopeTopicState] = Field(default_factory=list)
