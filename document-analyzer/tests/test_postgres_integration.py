"""Run only against a disposable, explicitly provided PostgreSQL database."""

import os
import uuid

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.config import settings
from app.db import (
    Base,
    Chunk,
    Course,
    CourseScopeRecord,
    Document,
    Job,
    ScopeTopic,
)
from app.question_agent import AnswerInput
from app.question_service import answer_question, next_question
from tests.postgres_helpers import cleanup_courses


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="No disposable PostgreSQL")
def test_vector_roundtrip_and_course_filter():
    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    with engine.begin() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        Base.metadata.create_all(connection)
    course_ids = [uuid.uuid4(), uuid.uuid4()]
    document_ids = [uuid.uuid4(), uuid.uuid4()]
    job_ids = [uuid.uuid4(), uuid.uuid4()]
    try:
        with Session(engine) as db:
            for course_id in course_ids:
                db.add(Course(id=course_id, name="测试课程"))
            db.flush()
            for course_id, document_id, job_id in zip(course_ids, document_ids, job_ids):
                db.add(
                    Document(
                        id=document_id,
                        course_id=course_id,
                        filename="test.pdf",
                        path="unused",
                        sha256=str(document_id),
                    )
                )
                db.flush()
                db.add(Job(id=job_id, document_id=document_id, status="SUCCEEDED"))
                db.flush()
                db.add(
                    Chunk(
                        id=uuid.uuid4(),
                        job_id=job_id,
                        document_id=document_id,
                        course_id=course_id,
                        text="分部积分法",
                        locator={"page": 1},
                        embedding=[1.0] * settings.embedding_dimensions,
                        embedding_model="test",
                    )
                )
            db.commit()
            vector = [1.0] * settings.embedding_dimensions
            rows = db.execute(
                select(Chunk, Chunk.embedding.cosine_distance(vector)).where(
                    Chunk.course_id == course_ids[0]
                )
            ).all()
            assert len(rows) == 1
            assert rows[0][0].course_id == course_ids[0]
            assert abs(rows[0][1]) < 0.00001
            scope_topic = ScopeTopic(
                course_id=course_ids[0],
                name="分部积分法",
                chapter="第三章",
                name_key="分部积分法",
                chapter_key="第三章",
                importance=0.9,
                confidence=0.2,
                status="UNCERTAIN",
                teaching_depth="UNKNOWN",
                revision=0,
            )
            db.add(scope_topic)
            db.flush()
            pending = next_question(db, course_ids[0])
            db.commit()
            assert pending.topic_id == scope_topic.id
            assert next_question(db, course_ids[0]).id == pending.id
            body = AnswerInput(option="简单提过", idempotency_key=uuid.uuid4())
            result = answer_question(db, course_ids[0], pending.id, body)
            db.commit()
            assert result.topic.status == "CONFIRMED"
            assert result.topic.confidence == 1
            assert db.get(CourseScopeRecord, course_ids[0]).revision == 1
            assert next_question(db, course_ids[0]) is None
            assert answer_question(db, course_ids[0], pending.id, body).idempotent_replay
            db.commit()
    finally:
        with engine.begin() as connection:
            cleanup_courses(connection, course_ids)
        engine.dispose()
