"""Relational scope tests on SQLite, not PostgreSQL/pgvector integration tests.

These use the application's mapped classes and actual SQLAlchemy queries/flushes.
SQLite cannot exercise PostgreSQL row locks, concurrent writers or vector search.
The adaptations below are test-only: JSONB storage, vector DDL, aware UTC values,
and PostgreSQL partial-index predicates copied into SQLite's equivalent option.
"""

from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pgvector.sqlalchemy import Vector
from sqlalchemy import DateTime, create_engine, event, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from sqlalchemy.types import TypeDecorator

from app.agent import normalized
from app.db import Base, Course, CourseScopeRecord, Document, DocumentLifecycle, Job, ScopeTopic
from app.repositories.course_repository import latest_successful_jobs


@compiles(JSONB, "sqlite")
def _sqlite_jsonb(_type, _compiler, **_kwargs):
    return "JSON"


@compiles(Vector, "sqlite")
def _sqlite_vector(_type, _compiler, **_kwargs):
    return "TEXT"


class _UTCDateTime(TypeDecorator):
    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, _dialect):
        return value.astimezone(UTC).replace(tzinfo=None) if value is not None else None

    def process_result_value(self, value, _dialect):
        return value.replace(tzinfo=UTC) if value is not None else None


@contextmanager
def scope_session():
    """A fresh SQLite database with FK/check/partial-unique constraints enabled."""
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")

    original_types = []
    original_predicates = []
    try:
        for table in Base.metadata.tables.values():
            for column in table.columns:
                if isinstance(column.type, DateTime):
                    original_types.append((column, column.type))
                    column.type = column.type.with_variant(_UTCDateTime(), "sqlite")
            for index in table.indexes:
                predicate = index.dialect_options["postgresql"].get("where")
                if predicate is not None:
                    original_predicates.append(
                        (index, index.dialect_options["sqlite"].get("where"))
                    )
                    index.dialect_options["sqlite"]["where"] = predicate
        Base.metadata.create_all(engine)
        with Session(engine, expire_on_commit=False) as db:
            yield db
    finally:
        engine.dispose()
        for column, original in original_types:
            column.type = original
        for index, original in original_predicates:
            index.dialect_options["sqlite"]["where"] = original


@pytest.fixture
def scope_db():
    with scope_session() as db:
        yield db


def course(db, name="数据结构"):
    row = Course(id=uuid4(), name=name)
    db.add(row)
    db.flush()
    db.add(CourseScopeRecord(course_id=row.id, revision=0, material_completeness="UNKNOWN"))
    db.flush()
    return row


def document(db, course_id, filename="lecture.pdf", source_type="TEACHER_SLIDES", **changes):
    row = Document(
        id=uuid4(),
        course_id=course_id,
        filename=filename,
        path="test-only.pdf",
        sha256=uuid4().hex * 2,
        source_type=source_type,
        **changes,
    )
    db.add(row)
    db.flush()
    db.add(DocumentLifecycle(document_id=row.id, is_active=True, revision=0))
    db.flush()
    return row


def analysis_job(db, doc, chapters=None, status="SUCCEEDED", **changes):
    """chapters contains (chapter, [(topic, role, quote), ...]) tuples."""
    payload = {"course": "数据结构", "chapters": []}
    for chapter, topics in chapters or []:
        payload["chapters"].append(
            {
                "name": chapter,
                "topics": [
                    {
                        "name": name,
                        "confidence": 0.95,
                        "source": [
                            {
                                "document_id": str(doc.id),
                                "filename": doc.filename,
                                "chunk_id": str(uuid4()),
                                "page": 1,
                                "method": "native",
                                "quote": quote,
                                "content_role": role,
                                "extraction_quality": 0.95,
                                "start_char": 0,
                                "end_char": len(quote),
                            }
                        ],
                    }
                    for name, role, quote in topics
                ],
            }
        )
    at = datetime.now(UTC)
    row = Job(
        id=uuid4(),
        document_id=doc.id,
        status=status,
        attempts=1,
        result=payload if status == "SUCCEEDED" else None,
        warnings=[],
        created_at=at,
        updated_at=at,
        **changes,
    )
    db.add(row)
    db.flush()
    return row


def topic(db, course_id, name="分部积分法", chapter="积分方法", **changes):
    values = {
        "id": uuid4(),
        "course_id": course_id,
        "name": name,
        "chapter": chapter,
        "name_key": normalized(name),
        "chapter_key": normalized(chapter),
        "importance": 0.9,
        "confidence": 0.2,
        "status": "UNCERTAIN",
        "teaching_depth": "UNKNOWN",
        "revision": 0,
        "retry_after": None,
        "source_refs": [],
    }
    row = ScopeTopic(**{**values, **changes})
    db.add(row)
    db.flush()
    return row


def sync(db, course_id):
    from app.scope_engine import sync_analysis_topics

    return sync_analysis_topics(db, course_id, latest_successful_jobs(course_id))


def topic_named(db, course_id, name):
    return db.scalar(
        select(ScopeTopic).where(ScopeTopic.course_id == course_id, ScopeTopic.name == name)
    )
