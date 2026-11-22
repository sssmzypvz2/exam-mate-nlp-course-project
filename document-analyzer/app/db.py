import uuid
from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CheckConstraint,
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from app.config import settings


class Base(DeclarativeBase):
    pass


class Course(Base):
    __tablename__ = "courses"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200))
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("account_users.id"), index=True)
    archived: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AccountUser(Base):
    __tablename__ = "account_users"
    __table_args__ = (CheckConstraint("role IN ('ADMIN','USER')"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    username: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(80))
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(10), default="USER")
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AccountSession(Base):
    __tablename__ = "account_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("account_users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AccountLoginAttempt(Base):
    __tablename__ = "account_login_attempts"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    window_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    blocked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AccountAudit(Base):
    __tablename__ = "account_audit"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("account_users.id"), index=True)
    target_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("account_users.id"), index=True)
    action: Mapped[str] = mapped_column(String(40))
    detail: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WorkspaceEvent(Base):
    __tablename__ = "workspace_events"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"), index=True)
    kind: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(240))
    detail: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CourseScopeRecord(Base):
    __tablename__ = "course_scope_records"
    __table_args__ = (
        CheckConstraint("revision >= 0"),
        CheckConstraint("material_completeness IN ('UNKNOWN','PARTIAL','COMPLETE')"),
    )
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    material_completeness: Mapped[str] = mapped_column(String(20), default="UNKNOWN")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (UniqueConstraint("course_id", "sha256"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"), index=True)
    filename: Mapped[str] = mapped_column(Text)
    path: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    source_type: Mapped[str] = mapped_column(String(30), default="UNKNOWN")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Job(Base):
    __tablename__ = "analysis_jobs"
    __table_args__ = (
        CheckConstraint("status IN ('QUEUED','RUNNING','SUCCEEDED','FAILED')"),
        Index(
            "uq_live_document_job",
            "document_id",
            unique=True,
            postgresql_where=text("status IN ('QUEUED','RUNNING')"),
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="QUEUED", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    lease_owner: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[dict | None] = mapped_column(JSONB)
    warnings: Mapped[list] = mapped_column(JSONB, default=list)
    error_code: Mapped[str | None] = mapped_column(String(60))
    progress: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Chunk(Base):
    __tablename__ = "document_chunks"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("analysis_jobs.id"), index=True)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id"), index=True)
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"), index=True)
    text: Mapped[str] = mapped_column(Text)
    locator: Mapped[dict] = mapped_column(JSONB)
    embedding: Mapped[list[float]] = mapped_column(Vector(settings.embedding_dimensions))
    embedding_model: Mapped[str] = mapped_column(Text)


class TopicMention(Base):
    __tablename__ = "topic_mentions"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("analysis_jobs.id"), index=True)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id"), index=True)
    chapter: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    # Document analysis does not confirm teaching scope.
    status: Mapped[str] = mapped_column(String(20), default="UNCERTAIN")
    extraction_confidence: Mapped[float]
    sources: Mapped[list] = mapped_column(JSONB)


class ScopeTopic(Base):
    __tablename__ = "scope_topics"
    __table_args__ = (
        UniqueConstraint("course_id", "id"),
        UniqueConstraint("course_id", "chapter_key", "name_key"),
        CheckConstraint("importance >= 0 AND importance <= 1"),
        CheckConstraint("confidence >= 0 AND confidence <= 1"),
        CheckConstraint("status IN ('UNKNOWN','UNCERTAIN','CONFIRMED','NOT_COVERED')"),
        CheckConstraint("teaching_depth IN ('UNKNOWN','DETAILED','BRIEF','NOT_COVERED')"),
        CheckConstraint(
            "(status IN ('CONFIRMED','NOT_COVERED') AND confidence = 1) OR "
            "(status IN ('UNKNOWN','UNCERTAIN') AND confidence < 1)"
        ),
        CheckConstraint(
            "(status = 'NOT_COVERED' AND teaching_depth = 'NOT_COVERED') OR "
            "(status IN ('UNKNOWN','UNCERTAIN') AND teaching_depth = 'UNKNOWN') OR "
            "(status = 'CONFIRMED' AND teaching_depth IN ('UNKNOWN','DETAILED','BRIEF'))"
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    chapter: Mapped[str] = mapped_column(String(200))
    name_key: Mapped[str] = mapped_column(String(200))
    chapter_key: Mapped[str] = mapped_column(String(200))
    importance: Mapped[float] = mapped_column(default=0.5)
    # Decision certainty for question_priority; independent of Analyzer quality.
    confidence: Mapped[float] = mapped_column(default=0.0)
    status: Mapped[str] = mapped_column(String(20), default="UNKNOWN")
    teaching_depth: Mapped[str] = mapped_column(String(20), default="UNKNOWN")
    source_refs: Mapped[list] = mapped_column(JSONB, default=list)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    retry_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ScopeQuestion(Base):
    __tablename__ = "scope_questions"
    __table_args__ = (
        UniqueConstraint("course_id", "id"),
        ForeignKeyConstraint(
            ["course_id", "topic_id"], ["scope_topics.course_id", "scope_topics.id"]
        ),
        CheckConstraint("status IN ('OPEN','ANSWERED','OBSOLETE')"),
        Index(
            "uq_open_scope_question",
            "course_id",
            unique=True,
            postgresql_where=text("status = 'OPEN'"),
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"), index=True)
    topic_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    topic_revision: Mapped[int] = mapped_column(Integer)
    priority: Mapped[float]
    payload: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20), default="OPEN")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ScopeAnswer(Base):
    __tablename__ = "scope_answers"
    __table_args__ = (
        UniqueConstraint("course_id", "idempotency_key"),
        UniqueConstraint("question_id"),
        ForeignKeyConstraint(
            ["course_id", "question_id"], ["scope_questions.course_id", "scope_questions.id"]
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"), index=True)
    question_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    idempotency_key: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    request_payload: Mapped[dict] = mapped_column(JSONB)
    interpretation: Mapped[dict] = mapped_column(JSONB)
    previous_state: Mapped[dict] = mapped_column(JSONB)
    result_state: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ScopeAnswerItem(Base):
    __tablename__ = "scope_answer_items"
    __table_args__ = (UniqueConstraint("answer_id", "topic_id"),
        ForeignKeyConstraint(["course_id", "topic_id"], ["scope_topics.course_id", "scope_topics.id"]),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    answer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("scope_answers.id"), index=True)
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"), index=True)
    topic_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    position: Mapped[int] = mapped_column(Integer)
    selected: Mapped[bool] = mapped_column(Boolean)
    interpretation: Mapped[dict] = mapped_column(JSONB)
    previous_state: Mapped[dict] = mapped_column(JSONB)
    result_state: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DocumentLifecycle(Base):
    __tablename__ = "document_lifecycle"
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id"), primary_key=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("documents.id"))
    revision: Mapped[int] = mapped_column(Integer, default=0)


class TopicDiscovery(Base):
    __tablename__ = "topic_discovery"
    topic_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("scope_topics.id"), primary_key=True)
    evidence_hash: Mapped[str] = mapped_column(String(64), default="")
    acknowledged_hash: Mapped[str] = mapped_column(String(64), default="")
    paused_hash: Mapped[str | None] = mapped_column(String(64))
    importance_manual: Mapped[bool] = mapped_column(Boolean, default=False)
    confidence_manual: Mapped[bool] = mapped_column(Boolean, default=False)
    has_conflict: Mapped[bool] = mapped_column(Boolean, default=False)
    uncertainty_reasons: Mapped[list] = mapped_column(JSONB, default=list)
    score_basis: Mapped[dict] = mapped_column(JSONB, default=dict)
    active_confirmation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    unsure_count: Mapped[int] = mapped_column(Integer, default=0)


class TopicAlias(Base):
    __tablename__ = "topic_aliases"
    __table_args__ = (
        UniqueConstraint("course_id", "chapter_key", "alias_key"),
        ForeignKeyConstraint(["course_id", "topic_id"], ["scope_topics.course_id", "scope_topics.id"]),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"))
    topic_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    name: Mapped[str] = mapped_column(Text)
    alias_key: Mapped[str] = mapped_column(Text)
    chapter_key: Mapped[str] = mapped_column(Text)


class QuestionContext(Base):
    __tablename__ = "question_context"
    question_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("scope_questions.id"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(30), default="ASK_TOPIC")
    reason: Mapped[str] = mapped_column(Text)
    evidence_hash: Mapped[str] = mapped_column(String(64))
    topic_revisions: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'"))
    evidence_hashes: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'"))
    selection_method: Mapped[str] = mapped_column(String(20), default="RULE", server_default="RULE")
    expected_information_gain: Mapped[float | None]
    batch_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("question_batches.id"), index=True)
    batch_position: Mapped[int | None] = mapped_column(Integer)


class PlannerDecision(Base):
    __tablename__ = "planner_decisions"
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(30))
    reason: Mapped[str] = mapped_column(Text)
    question_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("scope_questions.id"))
    questions_asked: Mapped[int] = mapped_column(Integer, default=0)
    budget_hash: Mapped[str] = mapped_column(String(64), default="")
    session_paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    round_id: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class QuestionPlanningTask(Base):
    __tablename__ = "question_planning_tasks"
    __table_args__ = (CheckConstraint("status IN ('PENDING','RUNNING','SUCCEEDED','FAILED','PAUSED','STALE')"),)
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"), primary_key=True)
    status: Mapped[str] = mapped_column(String(20), default="PENDING", index=True)
    snapshot_hash: Mapped[str] = mapped_column(String(64))
    snapshot_revision: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict] = mapped_column(JSONB)
    result_payload: Mapped[dict | None] = mapped_column(JSONB)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    lease_owner: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(60))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class QuestionBatch(Base):
    __tablename__ = "question_batches"
    __table_args__ = (CheckConstraint("status IN ('ACTIVE','EXHAUSTED')"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="ACTIVE", index=True)
    questions: Mapped[list] = mapped_column(JSONB)
    cursor: Mapped[int] = mapped_column(Integer, default=0)
    diagnostics: Mapped[list] = mapped_column(JSONB, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ScopeUnit(Base):
    __tablename__ = "scope_units"
    __table_args__ = (UniqueConstraint("course_id", "document_id", "chapter_key", "unit_hash"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"), index=True)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id"), index=True)
    label: Mapped[str] = mapped_column(String(500))
    chapter: Mapped[str] = mapped_column(String(200))
    chapter_key: Mapped[str] = mapped_column(String(200))
    unit_hash: Mapped[str] = mapped_column(String(64))
    member_topic_ids: Mapped[list] = mapped_column(JSONB)
    member_locators: Mapped[dict] = mapped_column(JSONB)
    locator_kind: Mapped[str | None] = mapped_column(String(10))
    start: Mapped[int | None] = mapped_column(Integer)
    end: Mapped[int | None] = mapped_column(Integer)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RangeSession(Base):
    __tablename__ = "range_sessions"
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"), primary_key=True)
    detail_mode: Mapped[bool] = mapped_column(Boolean, default=False)
    critical_questions_asked: Mapped[int] = mapped_column(Integer, default=0)
    scope_queue: Mapped[list] = mapped_column(JSONB, default=list)
    diagnostics: Mapped[list] = mapped_column(JSONB, default=list)
    policy_version: Mapped[int] = mapped_column(Integer, default=0)


class ScopeClaim(Base):
    __tablename__ = "scope_claims"
    __table_args__ = (CheckConstraint("coverage IN ('ALL','PARTIAL','NONE','UNSURE')"),
        CheckConstraint("status IN ('ACTIVE','SUPERSEDED','REVOKED','STALE')"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"), index=True)
    unit_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("scope_units.id"), index=True)
    answer_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("scope_answers.id"))
    unit_hash: Mapped[str] = mapped_column(String(64))
    coverage: Mapped[str] = mapped_column(String(12))
    cutoff_position: Mapped[int | None] = mapped_column(Integer)
    exception_topic_ids: Mapped[list] = mapped_column(JSONB, default=list)
    note: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="ACTIVE")
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ScopeClaimEvent(Base):
    __tablename__ = "scope_claim_events"
    __table_args__ = (UniqueConstraint("course_id", "idempotency_key"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"), index=True)
    claim_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("scope_claims.id"), index=True)
    action: Mapped[str] = mapped_column(String(20))
    idempotency_key: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    request_payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    result_payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ScopeCorrection(Base):
    __tablename__ = "scope_corrections"
    __table_args__ = (UniqueConstraint("course_id", "idempotency_key"),
        ForeignKeyConstraint(["course_id", "topic_id"], ["scope_topics.course_id", "scope_topics.id"]),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    course_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("courses.id"))
    topic_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    idempotency_key: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    request_payload: Mapped[dict] = mapped_column(JSONB)
    previous_state: Mapped[dict] = mapped_column(JSONB)
    result_state: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


def get_db():
    with SessionLocal() as session:
        yield session
