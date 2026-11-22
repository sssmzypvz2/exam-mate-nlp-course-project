import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app import worker
from app.config import settings
from app.db import Chunk, DocumentLifecycle, Job, PlannerDecision, ScopeQuestion, TopicMention
from app.parsers import AnalysisError, ParsedDocument, Segment
from app.schemas import AnalysisResult
from tests.scope_sqlite import analysis_job, course, document
from tests.scope_sqlite import scope_db as scope_db  # noqa: PLC0414 - pytest fixture re-export


def prepare(monkeypatch, lease_matches=True):
    job_id, owner, document_id, course_id = [uuid.uuid4() for _ in range(4)]
    job = SimpleNamespace(
        id=job_id,
        document_id=document_id,
        status="RUNNING",
        lease_owner=owner if lease_matches else uuid.uuid4(),
        lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    document = SimpleNamespace(
        id=document_id, course_id=course_id, filename="lecture.pdf", path="unused.pdf"
    )
    course = SimpleNamespace(id=course_id, name="高等数学", archived=False)

    class FakeSession:
        def __init__(self):
            self.added = []
            self.executed = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, model, identifier):
            if model is DocumentLifecycle:
                return None
            return {job_id: job, document_id: document, course_id: course}[identifier]

        def scalar(self, query):
            from app.db import Course
            if query.column_descriptions[0]["entity"] is Course:
                return course
            return job

        def execute(self, query):
            self.executed.append(query)

        def add(self, row):
            self.added.append(row)

        def flush(self):
            pass

    db = FakeSession()
    factory = Mock(return_value=db)
    factory.begin = Mock(return_value=db)
    monkeypatch.setattr(worker, "SessionLocal", factory)
    monkeypatch.setattr(worker, "heartbeat", lambda *args: None)
    monkeypatch.setattr(worker, "update_progress", lambda _id, _owner, **values: setattr(job, "progress", worker.progress_payload(**values)))
    monkeypatch.setattr(worker, "sync_analysis_topics", Mock())
    parsed = ParsedDocument([Segment("分部积分法用于积分计算", "第三章", {"page": 1})])
    parser = Mock()
    parser.parse.return_value = parsed
    monkeypatch.setattr(worker, "DocumentParser", lambda cfg, **kwargs: parser)
    from app.agent import KnowledgeExtractor
    from tests.test_agent import FakeChain

    extractor = KnowledgeExtractor(
        settings,
        FakeChain(
            [
                {
                    "name": "分部积分法",
                    "chapter": "第三章",
                    "evidence_quote": "分部积分法用于积分计算",
                }
            ]
        ),
    )
    monkeypatch.setattr(worker, "KnowledgeExtractor", lambda cfg, **kwargs: extractor)
    embedding = Mock()
    embedding.embed_documents.side_effect = lambda texts: [
        [1.0] * settings.embedding_dimensions for _ in texts
    ]
    monkeypatch.setattr(worker, "EmbeddingService", lambda cfg, **kwargs: embedding)
    return job_id, owner, job, db, parser


def test_pipeline_publishes_result_chunks_and_mentions(monkeypatch):
    job_id, owner, job, db, parser = prepare(monkeypatch)
    worker.process_job(job_id, owner)
    parser.parse.assert_called_once_with(Path("unused.pdf"))
    assert job.status == "SUCCEEDED"
    assert job.lease_owner is None
    result = AnalysisResult.model_validate(job.result)
    assert result.chapters[0].topics[0].name == "分部积分法"
    assert any(isinstance(row, Chunk) for row in db.added)
    mention = next(row for row in db.added if isinstance(row, TopicMention))
    assert mention.name == "分部积分法"
    worker.sync_analysis_topics.assert_called_once()


def test_lost_lease_cannot_publish(monkeypatch):
    job_id, owner, job, db, _parser = prepare(monkeypatch, lease_matches=False)
    worker.process_job(job_id, owner)
    assert job.status == "RUNNING"
    assert not db.added
    assert not db.executed
    worker.sync_analysis_topics.assert_not_called()


def test_lost_lease_does_not_even_parse_or_call_a_provider(monkeypatch):
    job_id, owner, _job, _db, parser = prepare(monkeypatch, lease_matches=False)
    worker.process_job(job_id, owner)
    parser.parse.assert_not_called()


def test_archived_course_does_not_begin_provider_work(monkeypatch):
    job_id, owner, job, db, parser = prepare(monkeypatch)
    from app.db import Course
    db.get(Course, db.get(worker.Document, job.document_id).course_id).archived = True
    worker.process_job(job_id, owner)
    parser.parse.assert_not_called()
    assert not db.added


def relational_pipeline(db, monkeypatch):
    """SQLite SQL/transactions with deterministic parser/model substitutes, not real OCR/PG."""
    c = course(db)
    doc = document(db, c.id)
    owner = uuid.uuid4()
    job = analysis_job(db, doc, status="RUNNING", lease_owner=owner,
                       lease_expires_at=datetime.now(UTC) + timedelta(minutes=5))
    db.commit()
    sessions = sessionmaker(db.get_bind(), expire_on_commit=False)
    monkeypatch.setattr(worker, "SessionLocal", sessions)
    monkeypatch.setattr(worker, "heartbeat", lambda *args: None)
    parser = Mock()
    parser.parse.return_value = ParsedDocument([
        Segment("分部积分法用于积分计算", "第三章", {"page": 1})])
    monkeypatch.setattr(worker, "DocumentParser", lambda cfg, **kwargs: parser)
    from app.agent import KnowledgeExtractor
    from tests.test_agent import FakeChain

    extractor = KnowledgeExtractor(settings, FakeChain([{
        "name": "分部积分法", "chapter": "第三章", "evidence_quote": "分部积分法用于积分计算",
    }]))
    monkeypatch.setattr(worker, "KnowledgeExtractor", lambda cfg, **kwargs: extractor)
    embedding = Mock()
    embedding.embed_documents.side_effect = lambda texts: [
        [1.0] * settings.embedding_dimensions for _ in texts]
    monkeypatch.setattr(worker, "EmbeddingService", lambda cfg, **kwargs: embedding)
    return c, doc, job, owner, parser, sessions


def test_relational_publication_also_persists_question_without_frontend(scope_db, monkeypatch):
    db = scope_db
    c, _doc, job, owner, _parser, _sessions = relational_pipeline(db, monkeypatch)
    worker.process_job(job.id, owner)
    db.expire_all()
    assert db.get(Job, job.id).status == "SUCCEEDED"
    plan = db.get(PlannerDecision, c.id)
    assert plan.action == "ASK_TOPIC"
    assert db.get(ScopeQuestion, plan.question_id).status == "OPEN"
    assert db.scalar(select(func.count()).select_from(Chunk)) == 1


def test_relational_failure_replaces_wait_plan(scope_db, monkeypatch):
    db = scope_db
    c, _doc, job, owner, parser, _sessions = relational_pipeline(db, monkeypatch)
    worker.next_question(db, c.id)
    db.commit()
    assert db.get(PlannerDecision, c.id).action == "WAIT_ANALYSIS"
    parser.parse.side_effect = AnalysisError("NO_READABLE_TEXT")
    worker.process_job(job.id, owner)
    db.expire_all()
    failed = db.get(Job, job.id)
    assert failed.status == "FAILED"
    assert failed.error_code == "NO_READABLE_TEXT"
    assert failed.lease_owner is None
    assert db.get(PlannerDecision, c.id).action == "ANALYSIS_FAILED"


def test_stale_failure_cannot_overwrite_new_lease(scope_db, monkeypatch):
    db = scope_db
    c, _doc, job, owner, parser, _sessions = relational_pipeline(db, monkeypatch)
    new_owner = uuid.uuid4()
    job.lease_owner = new_owner
    worker.next_question(db, c.id)
    db.commit()
    parser.parse.side_effect = AnalysisError("NO_READABLE_TEXT")
    worker.process_job(job.id, owner)
    db.expire_all()
    assert db.get(Job, job.id).status == "RUNNING"
    assert db.get(Job, job.id).lease_owner == new_owner
    assert db.get(PlannerDecision, c.id).action == "WAIT_ANALYSIS"


def test_retry_exhaustion_triggers_terminal_planning(scope_db, monkeypatch):
    db = scope_db
    c, _doc, job, _owner, _parser, _sessions = relational_pipeline(db, monkeypatch)
    job.attempts = settings.max_job_attempts
    job.lease_expires_at = datetime.now(UTC) - timedelta(minutes=1)
    worker.next_question(db, c.id)
    db.commit()
    assert worker.claim_job() is None
    db.expire_all()
    assert db.get(Job, job.id).error_code == "WORKER_RETRY_LIMIT"
    assert db.get(PlannerDecision, c.id).action == "ANALYSIS_FAILED"


def test_archive_during_parsing_prevents_late_publication(scope_db, monkeypatch):
    from app.api.schemas import DocumentUpdate
    from app.repositories.course_repository import latest_successful_jobs
    from app.revision_service import update_document

    db = scope_db
    c, doc, job, owner, parser, sessions = relational_pipeline(db, monkeypatch)
    parsed = parser.parse.return_value

    def archive_while_parsing(_path):
        with sessions.begin() as other:
            update_document(other, doc.id, DocumentUpdate(course_id=c.id, is_active=False),
                            latest_successful_jobs(c.id))
        return parsed

    parser.parse.side_effect = archive_while_parsing
    worker.process_job(job.id, owner)
    db.expire_all()
    assert db.get(Job, job.id).error_code == "DOCUMENT_ARCHIVED"
    assert not db.get(DocumentLifecycle, doc.id).is_active
    assert db.scalar(select(func.count()).select_from(Chunk)) == 0
    assert db.scalar(select(func.count()).select_from(ScopeQuestion)) == 0
