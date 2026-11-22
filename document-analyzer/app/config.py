from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    database_url: str = Field(default="postgresql+psycopg://analyzer:analyzer@localhost:5432/analyzer", repr=False)
    chat_model: str = ""
    embedding_model: str = ""
    model_api_key: str = Field(default="", repr=False)
    model_base_url: str = ""
    # Omit the provider extension unless the deployment opts in explicitly.
    model_enable_thinking: bool | None = None
    embedding_dimensions: int = 1536
    embedding_batch_size: int = 10
    # Optional request parameter; embedding_dimensions always validates returned vectors.
    embedding_request_dimensions: int | None = None
    api_token: str = Field(default="", repr=False)
    account_auth_enabled: bool = True
    registration_enabled: bool = True
    account_session_seconds: int = 604800
    account_login_window_seconds: int = 900
    account_login_max_attempts: int = 6
    max_users: int = 200
    max_courses_per_user: int = 20
    max_documents_per_course: int = 100
    # Optional shared developer workspace. Empty disables browser sign-in.
    web_preview_code: str = Field(default="", repr=False)
    web_preview_label: str = "开发者预览工作空间"
    web_allowed_origins: str = "http://127.0.0.1:5173,http://localhost:5173,http://127.0.0.1:4173,http://localhost:4173"
    web_cookie_secure: bool = False
    web_session_seconds: int = 3600
    upload_dir: Path = Path("data/uploads")
    ocr_provider: Literal["tesseract", "dashscope"] = "tesseract"
    ocr_model: str = ""
    ocr_max_output_tokens: int = 4096
    ocr_max_retries: int = 0
    ocr_lang: str = "chi_sim+eng"
    tesseract_cmd: str = "tesseract"
    libreoffice_cmd: str = "soffice"
    max_upload_mb: int = 30
    max_pages: int = 300
    max_chunks: int = 800
    chunk_size: int = 4500
    chunk_overlap: int = 300
    max_image_pixels: int = 25_000_000
    lease_seconds: int = 120
    model_timeout_seconds: int = 90
    max_job_attempts: int = 3
    question_cooldown_seconds: int = 86400
    # Unset means confirmation continues until the user stops or candidates end.
    max_questions_per_evidence_round: int | None = None
    ai_question_planning_enabled: bool = True
    ai_planning_lease_seconds: int = 180
    # Maximum per call; the AI chooses an actual batch length within this cap.
    ai_question_batch_size: int = 20
    hierarchical_scope_enabled: bool = True
    scope_critical_question_limit: int = 3

    @field_validator("max_questions_per_evidence_round", mode="before")
    @classmethod
    def optional_question_budget(cls, value):
        if isinstance(value, str) and value.strip().casefold() in ("", "none", "null"):
            return None
        return value

    @model_validator(mode="after")
    def validate_limits(self):
        positive = (
            self.embedding_dimensions,
            self.embedding_batch_size,
            self.max_upload_mb,
            self.max_pages,
            self.max_chunks,
            self.chunk_size,
            self.max_image_pixels,
            self.lease_seconds,
            self.model_timeout_seconds,
            self.max_job_attempts,
            self.web_session_seconds,
            self.account_session_seconds,
            self.account_login_window_seconds,
            self.account_login_max_attempts,
            self.max_users,
            self.max_courses_per_user,
            self.max_documents_per_course,
            self.ocr_max_output_tokens,
            self.ai_planning_lease_seconds,
        )
        if min(positive) <= 0 or not 0 <= self.chunk_overlap < self.chunk_size:
            raise ValueError("Invalid size, timeout or chunk limits")
        if self.embedding_request_dimensions is not None:
            if self.embedding_request_dimensions <= 0:
                raise ValueError("embedding_request_dimensions must be positive")
            if self.embedding_request_dimensions != self.embedding_dimensions:
                raise ValueError("embedding_request_dimensions must match embedding_dimensions")
        if self.ocr_max_output_tokens > 4096:
            raise ValueError("ocr_max_output_tokens cannot exceed the application limit of 4096")
        if not 0 <= self.ocr_max_retries <= 2:
            raise ValueError("ocr_max_retries must be between 0 and 2")
        if self.question_cooldown_seconds < 0:
            raise ValueError("question_cooldown_seconds cannot be negative")
        if self.max_questions_per_evidence_round is not None and self.max_questions_per_evidence_round < 1:
            raise ValueError("max_questions_per_evidence_round must be positive")
        if not 1 <= self.ai_question_batch_size <= 20:
            raise ValueError("ai_question_batch_size must be between 1 and 20")
        if not 0 <= self.scope_critical_question_limit <= 3:
            raise ValueError("scope_critical_question_limit must be between 0 and 3")
        return self


settings = Settings()
