"""Optional real PostgreSQL HTTP/Worker roundtrip with deterministic model substitutes."""

import os
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app import worker
from app.config import settings
from app.db import (
    Base,
    Job,
    get_db,
)
from app.main import app
from app.schemas import Extraction
from tests.postgres_helpers import cleanup_courses


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="No disposable PostgreSQL")
def test_five_endpoint_roundtrip_and_worker_publication(monkeypatch, tmp_path):
    import pymupdf

    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    sessions = sessionmaker(engine, expire_on_commit=False)
    with engine.begin() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        Base.metadata.create_all(connection)

    def db_override():
        with sessions() as db:
            yield db

    monkeypatch.setattr(settings, "api_token", "integration-token")
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    monkeypatch.setattr(worker, "SessionLocal", sessions)

    class Extractor:
        def extract(self, course, document_id, filename, chunks):
            from app.agent import KnowledgeExtractor

            class Chain:
                def invoke(self, messages):
                    return Extraction(
                        topics=[
                            {
                                "name": "Dijkstra algorithm",
                                "chapter": "Chapter 2 Graphs",
                                "evidence_quote": "Dijkstra algorithm solves shortest paths",
                            }
                        ]
                    )

            return KnowledgeExtractor(settings, Chain()).extract(
                course, document_id, filename, chunks
            )

    class Embeddings:
        def embed_documents(self, texts):
            return [[1.0] * settings.embedding_dimensions for _ in texts]

    monkeypatch.setattr(worker, "KnowledgeExtractor", lambda cfg, **kwargs: Extractor())
    monkeypatch.setattr(worker, "EmbeddingService", lambda cfg, **kwargs: Embeddings())
    app.dependency_overrides[get_db] = db_override
    payload_path = tmp_path / "fixture.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text(
            (40, 40),
            "Chapter 2 Graphs\nDijkstra algorithm solves shortest paths in nonnegative graphs.",
        )
        pdf.save(payload_path)
    course_id = document_id = job_id = None
    headers = {"Authorization": "Bearer integration-token"}
    try:
        with TestClient(app) as http:
            upload = http.post(
                "/upload",
                headers=headers,
                data={"course_name": "Algorithms", "source_type": "TEACHER_SLIDES"},
                files={"file": ("lecture.pdf", payload_path.read_bytes())},
            )
            assert upload.status_code == 201
            course_id = UUID(upload.json()["course_id"])
            document_id = UUID(upload.json()["document_id"])
            assert upload.json()["analysis_state"] == "UPLOADED"
            analyze = http.post(
                "/analyze",
                headers=headers,
                json={"course_id": str(course_id), "material_completeness": "COMPLETE"},
            )
            assert analyze.status_code == 202
            assert analyze.json()["jobs"][0]["document_id"] == str(document_id)
            job_id = UUID(analyze.json()["jobs"][0]["id"])
            assert (
                http.get(f"/questions?course_id={course_id}", headers=headers).json()["reason"]
                == "ANALYSIS_PENDING"
            )
            owner = uuid4()
            with sessions.begin() as db:
                job = db.get(Job, job_id)
                job.status = "RUNNING"
                job.lease_owner = owner
                job.lease_expires_at = datetime.now(UTC) + timedelta(minutes=5)
            worker.process_job(job_id, owner)
            assert http.get(f"/tasks/{job_id}", headers=headers).json()["status"] == "SUCCEEDED"
            first = http.get(f"/questions?course_id={course_id}", headers=headers).json()
            second = http.get(f"/questions?course_id={course_id}", headers=headers).json()
            assert first["question"]["id"] == second["question"]["id"]
            answer = {
                "course_id": str(course_id),
                "question_id": first["question"]["id"],
                "option": "简单提过",
                "idempotency_key": str(uuid4()),
            }
            result = http.post("/answer", headers=headers, json=answer)
            assert result.status_code == 200
            replay = http.post("/answer", headers=headers, json=answer).json()
            assert replay["idempotent_replay"]
            assert replay["revision"] == result.json()["revision"]
            syllabus = http.get(f"/syllabus?course_id={course_id}", headers=headers).json()
            assert syllabus["chapters"][0]["topics"][0]["status"] == "CONFIRMED"
            assert syllabus["chapters"][0]["topics"][0]["teaching_depth"] == "BRIEF"
            assert syllabus["completion_status"] == "COMPLETE"
            assert syllabus["exam_scope_status"] == "UNKNOWN"
    finally:
        app.dependency_overrides.clear()
        if course_id:
            with engine.begin() as connection:
                cleanup_courses(connection, [course_id])
        engine.dispose()
