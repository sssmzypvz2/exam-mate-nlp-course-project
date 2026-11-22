"""Persisted trial quotations, generation leases and unrevealed answer material."""
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class PracticeReference(Base):
    __tablename__ = "practice_references"
    __table_args__ = (
        UniqueConstraint("course_id", "sha256", "kind"),
        CheckConstraint("status IN ('QUEUED','RUNNING','SUCCEEDED','FAILED')"),
        CheckConstraint("kind IN ('PAST_EXAM','REFERENCE')"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"), index=True)
    creator_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("account_users.id"), index=True)
    filename: Mapped[str] = mapped_column(Text)
    path: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="QUEUED", index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    content_hash: Mapped[str | None] = mapped_column(String(64))
    excerpts: Mapped[list] = mapped_column(JSONB, default=list)
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    summary: Mapped[str | None] = mapped_column(Text)
    progress: Mapped[dict] = mapped_column(JSONB, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(80))
    warnings: Mapped[list] = mapped_column(JSONB, default=list)
    usage: Mapped[dict] = mapped_column(JSONB, default=dict)
    archive_key: Mapped[str | None] = mapped_column(String(120))
    lease_owner: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class PracticeQuote(Base):
    __tablename__ = "practice_quotes"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"), index=True)
    creator_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("account_users.id"), index=True)
    snapshot_hash: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSONB)
    tier: Mapped[dict] = mapped_column(JSONB)
    price_cents: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PracticePaper(Base):
    __tablename__ = "practice_papers"
    __table_args__ = (
        UniqueConstraint("course_id", "idempotency_key"),
        UniqueConstraint("quote_id"),
        CheckConstraint("status IN ('QUEUED','RUNNING','SUCCEEDED','FAILED','CANCELLED')"),
        Index("uq_active_practice_course", "course_id", unique=True,
              postgresql_where=text("status IN ('QUEUED','RUNNING')")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"), index=True)
    creator_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("account_users.id"), index=True)
    quote_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("practice_quotes.id"))
    idempotency_key: Mapped[str] = mapped_column(String(120))
    title: Mapped[str] = mapped_column(String(240))
    status: Mapped[str] = mapped_column(String(20), default="QUEUED", index=True)
    snapshot_hash: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSONB)
    tier: Mapped[dict] = mapped_column(JSONB)
    price_cents: Mapped[int] = mapped_column(Integer)
    payable_cents: Mapped[int] = mapped_column(Integer, default=0)
    billing_mode: Mapped[str] = mapped_column(String(20), default="TRIAL")
    progress: Mapped[dict] = mapped_column(JSONB, default=dict)
    questions: Mapped[list] = mapped_column(JSONB, default=list)
    answers_revealed: Mapped[bool] = mapped_column(Boolean, default=False)
    submission: Mapped[dict | None] = mapped_column(JSONB)
    submit_key: Mapped[str | None] = mapped_column(String(120))
    submit_hash: Mapped[str | None] = mapped_column(String(64))
    cancel_key: Mapped[str | None] = mapped_column(String(120))
    error_code: Mapped[str | None] = mapped_column(String(80))
    usage: Mapped[dict | None] = mapped_column(JSONB)
    # Private diagnostics may contain unrevealed answers. Only a strict summary
    # assembled by practice_service is ever returned by the API.
    quality_report: Mapped[dict | None] = mapped_column(JSONB)
    paid_stages: Mapped[list] = mapped_column(JSONB, default=list)
    lease_owner: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
