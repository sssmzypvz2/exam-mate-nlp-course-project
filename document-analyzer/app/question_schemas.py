from uuid import UUID
from typing import Literal

from pydantic import Field, model_validator

from app.question_agent import QuestionPayload, ScopeTopicState
from app.schemas import StrictModel


class ScopeTopicCreate(StrictModel):
    name: str = Field(min_length=1, max_length=200)
    chapter: str = Field(default="未识别章节", min_length=1, max_length=200)
    importance: float = Field(default=0.5, ge=0, le=1)


class ScopeTopicPatch(StrictModel):
    importance: float | None = Field(default=None, ge=0, le=1)
    confidence: float | None = Field(default=None, ge=0, lt=1)

    @model_validator(mode="after")
    def check_patch(self):
        if not self.model_fields_set or any(
            getattr(self, field) is None for field in self.model_fields_set
        ):
            raise ValueError("Provide a non-null importance or confidence")
        return self


class ScopeTopicOut(StrictModel):
    topic: ScopeTopicState
    question_priority: float
    source: list[dict]


class QuestionEnvelope(StrictModel):
    id: UUID
    priority: float
    payload: QuestionPayload
    kind: str = "ASK_TOPIC"
    reason: str = ""
    selection_method: Literal["AI", "RULE_FALLBACK", "RULE"] = "RULE"
    expected_information_gain: float | None = Field(default=None, ge=0, le=1)
