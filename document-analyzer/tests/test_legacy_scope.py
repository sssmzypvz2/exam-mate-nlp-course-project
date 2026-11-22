"""Legacy HTTP compatibility over SQLite SQLAlchemy; not PostgreSQL/real-model tests."""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.api.schemas import DocumentUpdate
from app.config import settings
from app.db import Document, DocumentLifecycle, Job, TopicDiscovery, get_db
from app.main import app
from app.repositories.course_repository import latest_successful_jobs
from app.revision_service import update_document
from tests.scope_sqlite import analysis_job, course, document, sync, topic_named
from tests.scope_sqlite import scope_db as scope_db  # noqa: PLC0414 - pytest fixture re-export


@pytest.fixture
def legacy_client(scope_db, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "api_token", "legacy-test")
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    app.dependency_overrides[get_db] = lambda: scope_db
    try:
        with TestClient(app, headers={"Authorization": "Bearer legacy-test"}) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


def test_legacy_status_and_result_exclude_archived_evidence(scope_db, legacy_client):
    db = scope_db
    c = course(db)
    active = document(db, c.id)
    archived = document(db, c.id, filename="old-textbook.pdf", source_type="TEXTBOOK")
    analysis_job(db, active, [("树", [("树", "EXPLANATION", "课堂讨论树的结构")])])
    analysis_job(db, archived, [("树", [("红黑树", "EXPLANATION", "教材介绍红黑树的结构")])])
    sync(db, c.id)
    update_document(db, archived.id, DocumentUpdate(course_id=c.id, is_active=False),
                    latest_successful_jobs(c.id))
    db.commit()
    status = legacy_client.get(f"/v1/courses/{c.id}/status")
    assert status.status_code == 200
    assert [doc["document_id"] for doc in status.json()["documents"]] == [str(active.id)]
    result = legacy_client.get(f"/v1/courses/{c.id}/result")
    assert result.status_code == 200
    assert result.headers["X-Total-Documents"] == "1"
    assert result.headers["X-Analyzed-Documents"] == "1"
    assert [topic["name"] for chapter in result.json()["chapters"]
            for topic in chapter["topics"]] == ["树"]


def test_legacy_reanalysis_rejects_archived_document(scope_db, legacy_client):
    db = scope_db
    c = course(db)
    doc = document(db, c.id)
    update_document(db, doc.id, DocumentUpdate(course_id=c.id, is_active=False),
                    latest_successful_jobs(c.id))
    db.commit()
    response = legacy_client.post(f"/v1/documents/{doc.id}/analyze")
    assert response.status_code == 404
    assert db.scalar(select(func.count()).select_from(Job)) == 0


def test_legacy_upload_accepts_source_and_duplicate_updates_metadata(scope_db, legacy_client):
    db = scope_db
    c = course(db)
    db.commit()
    path = f"/v1/courses/{c.id}/documents"
    first = legacy_client.post(path, data={"source_type": "TEXTBOOK"},
                               files={"file": ("reference.pdf", b"%PDF-1.4\n")})
    assert first.status_code == 202
    doc = db.scalar(select(Document).where(Document.course_id == c.id))
    assert doc.source_type == "TEXTBOOK"
    second = legacy_client.post(path, data={"source_type": "TEACHER_SLIDES"},
                                files={"file": ("renamed.pdf", b"%PDF-1.4\n")})
    assert second.status_code == 202
    assert second.json()["duplicate"]
    assert second.json()["document_id"] == first.json()["document_id"]
    assert db.get(Document, doc.id).source_type == "TEACHER_SLIDES"
    assert db.get(DocumentLifecycle, doc.id).revision == 1


def test_legacy_manual_importance_survives_new_evidence(scope_db, legacy_client):
    db = scope_db
    c = course(db)
    doc = document(db, c.id)
    analysis_job(db, doc, [("树", [("树", "EXPLANATION", "课堂讨论树的结构")])])
    sync(db, c.id)
    candidate = topic_named(db, c.id, "树")
    db.commit()
    response = legacy_client.patch(f"/v1/courses/{c.id}/scope/topics/{candidate.id}",
                                   json={"importance": 0.123})
    assert response.status_code == 200
    assert db.get(TopicDiscovery, candidate.id).importance_manual
    analysis_job(db, doc, [("树", [("树", "WORKED_EXAMPLE", "课堂新增了树的完整例题")])])
    sync(db, c.id)
    assert candidate.importance == pytest.approx(0.123)


def test_legacy_search_query_is_lifecycle_filtered():
    from sqlalchemy.dialects import postgresql

    from app.main import latest_successful_jobs as legacy_jobs

    statement = str(legacy_jobs(uuid4()).compile(dialect=postgresql.dialect()))
    assert "document_lifecycle" in statement
    assert "is_active IS true" in statement
