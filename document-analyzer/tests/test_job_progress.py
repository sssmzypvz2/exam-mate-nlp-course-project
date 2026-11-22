"""Progress and provider-call counters with relational DBs and fake providers.

The PostgreSQL parameter requires TEST_DATABASE_URL and calls no real model/OCR.
"""
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app import worker
from app.agent import EmbeddingService, KnowledgeExtractor, make_chunks
from app.config import Settings, settings
from app.db import Base, Course, DocumentLifecycle, Job
from app.parsers import ParsedDocument, Segment
from app.schemas import Extraction, JobOut
from tests.postgres_helpers import cleanup_courses
from tests.scope_sqlite import analysis_job, course, document, scope_session


@pytest.fixture(params=["sqlite", "postgres"])
def progress_db(request):
    if request.param == "sqlite":
        with scope_session() as db:
            yield db
        return
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("No disposable PostgreSQL; SQLite is not PostgreSQL validation")
    engine = create_engine(url)
    Base.metadata.create_all(engine)
    label = "progress-test-" + uuid4().hex
    with Session(engine, expire_on_commit=False) as db:
        db.info["course_name"] = label
        try:
            yield db
        finally:
            db.rollback()
            with engine.begin() as connection:
                ids = connection.scalars(select(Course.id).where(Course.name == label)).all()
                cleanup_courses(connection, ids)
    engine.dispose()


def prepare_pipeline(db, monkeypatch, after_first=None):
    c = course(db, db.info.get("course_name", "progress-test"))
    doc = document(db, c.id)
    owner = uuid4()
    job = analysis_job(db, doc, status="RUNNING", lease_owner=owner,
                       lease_expires_at=datetime.now(UTC) + timedelta(minutes=5))
    db.commit()
    sessions = sessionmaker(db.get_bind(), expire_on_commit=False)
    monkeypatch.setattr(worker, "SessionLocal", sessions)
    monkeypatch.setattr(worker, "heartbeat", lambda *args: None)
    monkeypatch.setattr(worker, "fail_job", Mock(wraps=worker.fail_job))
    parsed = ParsedDocument([
        Segment("Dijkstra algorithm solves shortest paths.", "Graphs", {"page": page})
        for page in (1, 2)
    ])
    class Parser:
        def __init__(self, cfg, on_progress=None):
            self.report = on_progress
        def parse(self, path):
            self.report(stage="PARSING", current=2, total=2, unit="页", message="读取完成")
            return parsed
    chain = Mock()
    def extract_response(_messages):
        if after_first is not None:
            after_first(sessions, c, doc, job)
        return Extraction(topics=[{"name": "Dijkstra algorithm", "chapter": "Graphs",
                                   "evidence_quote": "Dijkstra algorithm solves shortest paths"}])
    chain.invoke.side_effect = extract_response
    embedding = Mock()
    embedding.embed_documents.side_effect = lambda texts: [[1.] * settings.embedding_dimensions for _ in texts]
    monkeypatch.setattr(worker, "DocumentParser", Parser)
    monkeypatch.setattr(worker, "KnowledgeExtractor", lambda cfg, on_progress=None: KnowledgeExtractor(cfg, chain, on_progress))
    monkeypatch.setattr(worker, "EmbeddingService", lambda cfg, on_progress=None: EmbeddingService(cfg, embedding, on_progress))
    return c, doc, job, owner, sessions, chain, embedding


def test_relational_progress_and_document_cache_keep_each_source(progress_db, monkeypatch):
    db = progress_db
    c, doc, job, owner, sessions, chain, embedding = prepare_pipeline(db, monkeypatch)
    for index in range(35):
        worker.update_progress(job.id, owner, stage="PARSING", current=index, total=35,
                               unit="页", message=f"正在读取第 {index} 页")
    db.expire_all()
    history = db.get(Job, job.id).progress["events"]
    assert len(history) == 30 and history[0]["current"] == 5 and history[-1]["current"] == 34
    worker.process_job(job.id, owner)
    db.expire_all()
    result = db.get(Job, job.id)
    assert result.status == "SUCCEEDED"
    assert chain.invoke.call_count == 1  # two exact text/chapter/method/quality inputs
    assert embedding.embed_documents.call_count == 1
    sources = result.result["chapters"][0]["topics"][0]["source"]
    assert [source["page"] for source in sources] == [1, 2]
    assert len({source["chunk_id"] for source in sources}) == 2
    payload = JobOut.model_validate(result, from_attributes=True)
    assert payload.progress.stage == "COMPLETE" and payload.progress.updated_at.tzinfo is not None
    assert len(payload.progress.events) == 30 and payload.progress.events[-1].stage == "COMPLETE"
    previous = result.progress
    with pytest.raises(worker.LeaseLost):
        worker.update_progress(job.id, owner, stage="OCR", current=99, total=100)
    db.expire_all()
    assert db.get(Job, job.id).progress == previous
    worker.fail_job.assert_not_called()


@pytest.mark.parametrize("event", ["new_owner", "expired", "course_archive", "document_archive"])
def test_change_during_paid_request_stops_next_request_without_failure_overwrite(progress_db, monkeypatch, event):
    def change(sessions, c, doc, job):
        with sessions.begin() as other:
            row = other.get(Job, job.id)
            if event == "new_owner":
                row.lease_owner = uuid4()
            elif event == "expired":
                row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
            else:
                row.status, row.error_code = "FAILED", event.upper()
                row.lease_owner = row.lease_expires_at = None
                if event == "course_archive":
                    other.get(Course, c.id).archived = True
                else:
                    life = other.get(DocumentLifecycle, doc.id)
                    if life is None:
                        other.add(DocumentLifecycle(document_id=doc.id, is_active=False))
                    else:
                        life.is_active = False
    db = progress_db
    c, doc, job, owner, sessions, chain, embedding = prepare_pipeline(db, monkeypatch, change)
    worker.process_job(job.id, owner)
    assert chain.invoke.call_count == 1
    embedding.embed_documents.assert_not_called()
    worker.fail_job.assert_not_called()
    db.expire_all()
    row = db.get(Job, job.id)
    assert row.result is None
    if event in ("new_owner", "expired"):
        assert row.status == "RUNNING"
    else:
        assert row.status == "FAILED" and row.error_code == event.upper()


def test_extraction_cache_scope_uses_all_inputs_and_is_not_cross_document():
    parsed = ParsedDocument([
        Segment("Dijkstra algorithm solves shortest paths.", chapter, {"page": index + 1}, method=method, quality=quality)
        for index, (chapter, method, quality) in enumerate([
            ("Graphs", "native", .95), ("Graphs", "native", .95),
            ("Other", "native", .95), ("Graphs", "ocr", .95), ("Graphs", "native", .60),
        ])
    ])
    cfg = Settings(_env_file=None, embedding_request_dimensions=None)
    chain = Mock()
    chain.invoke.return_value = Extraction(topics=[])
    extractor = KnowledgeExtractor(cfg, chain)
    chunks = make_chunks(parsed, cfg)
    for _ in range(2):
        extractor.extract("Graphs", uuid4(), "self-authored.pdf", chunks)
    assert chain.invoke.call_count == 8


def test_progress_guard_precedes_chat_and_each_embedding_batch():
    cfg = Settings(_env_file=None, embedding_dimensions=2, embedding_request_dimensions=None, embedding_batch_size=1)
    def lost(**kwargs):
        raise worker.LeaseLost()
    chain = Mock()
    chunks = make_chunks(ParsedDocument([Segment("Dijkstra algorithm solves shortest paths.", "Graphs", {"page": 1})]), cfg)
    with pytest.raises(worker.LeaseLost):
        KnowledgeExtractor(cfg, chain, on_progress=lost).extract("Graphs", uuid4(), "fixture.pdf", chunks)
    chain.invoke.assert_not_called()
    client = Mock()
    client.embed_documents.return_value = [[1., 2.]]
    checks = []
    def guard(**values):
        checks.append(values)
        if values["current"] == 1:
            raise worker.LeaseLost()
    with pytest.raises(worker.LeaseLost):
        EmbeddingService(cfg, client, on_progress=guard).embed_documents(["first", "second"])
    assert client.embed_documents.call_count == 1
    assert checks[0]["current"] == 0


def test_guarded_sdk_provider_failures_do_not_make_unchecked_internal_retries(monkeypatch):
    import httpx
    import langchain_openai
    from openai import InternalServerError

    requests = []
    reports = []
    def reject(request):
        requests.append(request.url.path)
        return httpx.Response(503, json={"error": {"message": "test unavailable", "type": "server_error"}})
    cfg = Settings(_env_file=None, chat_model="test-chat", embedding_model="test-embedding",
                   model_api_key="substitute-not-a-real-key", model_base_url="https://example.invalid/v1",
                   embedding_dimensions=2, embedding_request_dimensions=None)
    chat_cls, embed_cls = langchain_openai.ChatOpenAI, langchain_openai.OpenAIEmbeddings
    with httpx.Client(transport=httpx.MockTransport(reject)) as client:
        monkeypatch.setattr(langchain_openai, "ChatOpenAI", lambda **kwargs: chat_cls(http_client=client, **kwargs))
        monkeypatch.setattr(langchain_openai, "OpenAIEmbeddings", lambda **kwargs: embed_cls(http_client=client, **kwargs))
        report = lambda **values: reports.append(values)
        chunks = make_chunks(ParsedDocument([Segment("Dijkstra algorithm solves shortest paths.", "Graphs", {"page": 1})]), cfg)
        with pytest.raises(InternalServerError):
            KnowledgeExtractor(cfg, on_progress=report).extract("Graphs", uuid4(), "fixture.pdf", chunks)
        with pytest.raises(InternalServerError):
            EmbeddingService(cfg, on_progress=report).embed_documents(["first"])
    assert requests == ["/v1/chat/completions", "/v1/embeddings"]
    assert [entry["stage"] for entry in reports] == ["EXTRACTING", "EMBEDDING"]
