from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.api.schemas import AnalyzeRequest, AnswerRequest, DocumentProgress
from app.db import Job, ScopeQuestion
from app.question_service import ScopeServiceError
from app.schemas import JobOut
from app.services import course_service
from app.services.course_service import CourseBackendService
from tests.scope_sqlite import analysis_job
from tests.scope_sqlite import course as make_course
from tests.scope_sqlite import document as make_document
from tests.scope_sqlite import scope_db as scope_db  # noqa: PLC0414 - pytest fixture re-export
from tests.scope_sqlite import topic as make_topic
from tests.test_question_service import row


def job(document_id, status="SUCCEEDED", warnings=None):
    at = datetime.now(UTC)
    return SimpleNamespace(
        id=uuid4(),
        document_id=document_id,
        status=status,
        attempts=1,
        warnings=warnings or [],
        error_code=None,
        created_at=at,
        updated_at=at,
    )


def prepare():
    db, repo = Mock(), Mock()
    course = SimpleNamespace(id=uuid4(), name="高等数学")
    record = SimpleNamespace(revision=3, material_completeness="COMPLETE")
    repo.lock_course.return_value = course
    repo.get_scope.return_value = record
    repo.ensure_scope.return_value = record
    repo.list_documents.return_value = []
    repo.list_topics.return_value = []
    return CourseBackendService(db, repo), db, repo, course, record


def test_analyze_reuses_active_and_successful_jobs(scope_db):
    db = scope_db
    course = make_course(db)
    docs = [make_document(db, course.id), make_document(db, course.id)]
    active = analysis_job(db, docs[0], status="RUNNING")
    succeeded = analysis_job(db, docs[1])
    db.commit()
    result = CourseBackendService(db).analyze(AnalyzeRequest(course_id=course.id))
    assert {item.id for item in result.jobs} == {active.id, succeeded.id}
    assert db.scalar(select(func.count()).select_from(Job)) == 2


def test_force_creates_new_job_only_when_no_active_job(scope_db):
    db = scope_db
    course = make_course(db)
    document = make_document(db, course.id)
    previous = analysis_job(db, document)
    db.commit()
    service = CourseBackendService(db)
    first = service.analyze(AnalyzeRequest(course_id=course.id, force=True)).jobs[0]
    assert first.id != previous.id
    assert first.status == "QUEUED"
    assert service.analyze(AnalyzeRequest(course_id=course.id, force=True)).jobs[0].id == first.id
    assert db.scalar(select(func.count()).select_from(Job)) == 2


def test_missing_documents_rolls_back_without_enqueuing(scope_db):
    db = scope_db
    course, other = make_course(db), make_course(db, "另一门课")
    foreign_document = make_document(db, other.id)
    db.commit()
    with pytest.raises(ScopeServiceError, match="do not belong") as error:
        CourseBackendService(db).analyze(
            AnalyzeRequest(course_id=course.id, document_ids=[foreign_document.id])
        )
    assert error.value.status_code == 404
    assert db.scalar(select(func.count()).select_from(Job)) == 0


def test_no_uploaded_documents_cannot_start_analysis(scope_db):
    db = scope_db
    course = make_course(db)
    db.commit()
    with pytest.raises(ScopeServiceError, match="Upload"):
        CourseBackendService(db).analyze(AnalyzeRequest(course_id=course.id))
    assert db.scalar(select(func.count()).select_from(Job)) == 0


def test_syllabus_preserves_all_four_states_and_real_denominator():
    service, _db, _repo, course, record = prepare()
    topics = [
        row(status="CONFIRMED", confidence=1, teaching_depth="DETAILED"),
        row(status="NOT_COVERED", confidence=1, teaching_depth="NOT_COVERED"),
        row(status="UNKNOWN", confidence=0),
        row(),
    ]
    progress = [
        DocumentProgress(
            document_id=uuid4(),
            filename="lecture.pdf",
            latest_job=JobOut.model_validate(vars(job(uuid4()))),
        )
    ]
    result = service.build_syllabus(course, record, topics, progress)
    coverage = result.chapters[0].coverage
    assert coverage.candidate_count == 4
    assert coverage.resolved_ratio == 0.5
    assert len(result.unresolved_topic_ids) == 2
    assert result.completion_status == "PARTIAL"
    assert result.exam_scope_status == "UNKNOWN"


@pytest.mark.parametrize(
    "status,warnings,completeness,expected",
    [
        ("SUCCEEDED", [], "COMPLETE", "COMPLETE"),
        ("FAILED", [], "COMPLETE", "PARTIAL"),
        ("RUNNING", [], "COMPLETE", "PARTIAL"),
        ("SUCCEEDED", ["OCR_EMPTY"], "COMPLETE", "PARTIAL"),
        ("SUCCEEDED", [], "UNKNOWN", "PARTIAL"),
    ],
)
def test_completion_does_not_hide_analysis_or_material_gaps(
    status, warnings, completeness, expected
):
    service, _db, _repo, course, record = prepare()
    record.material_completeness = completeness
    topic = row(status="CONFIRMED", confidence=1, teaching_depth="BRIEF")
    progress = [
        DocumentProgress(
            document_id=uuid4(),
            filename="lecture.pdf",
            latest_job=JobOut.model_validate(vars(job(uuid4(), status, warnings))),
        )
    ]
    result = service.build_syllabus(course, record, [topic], progress)
    assert result.completion_status == expected
    assert result.chapters[0].topics[0].teaching_depth == "BRIEF"


def test_pending_analysis_does_not_create_premature_questions(monkeypatch, scope_db):
    db = scope_db
    course = make_course(db)
    document = make_document(db, course.id)
    analysis_job(db, document, status="RUNNING")
    db.commit()
    generate = Mock()
    monkeypatch.setattr(course_service, "next_question", generate)
    result = CourseBackendService(db).questions(course.id)
    assert result.question is None
    assert result.reason == "ANALYSIS_PENDING"
    generate.assert_not_called()
    assert db.scalar(select(func.count()).select_from(ScopeQuestion)) == 0


def test_cooldown_is_distinct_from_scope_completion(scope_db):
    db = scope_db
    course = make_course(db)
    make_topic(db, course.id, retry_after=datetime.now(UTC) + timedelta(hours=1))
    db.commit()
    db.expire_all()
    assert CourseBackendService(db).questions(course.id).reason == "COOLDOWN"


def test_ambiguous_answer_rolls_back_transaction(monkeypatch):
    from app.question_agent import AmbiguousAnswer

    service, db, _repo, course, _record = prepare()

    def reject(*args):
        raise AmbiguousAnswer("请选择明确选项")

    monkeypatch.setattr(course_service, "answer_question", reject)
    body = AnswerRequest(
        course_id=course.id, question_id=uuid4(), text="我不会", idempotency_key=uuid4()
    )
    with pytest.raises(AmbiguousAnswer):
        service.answer(body)
    db.rollback.assert_called_once()
    db.commit.assert_not_called()
