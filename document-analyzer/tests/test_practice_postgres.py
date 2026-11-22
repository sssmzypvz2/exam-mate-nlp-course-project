"""Practice persistence and worker contracts on isolated PG, synthetic provider only."""
import hashlib
import os
from datetime import timedelta
from uuid import uuid4

import pymupdf
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.orm import sessionmaker

from app import practice_generator, practice_references, practice_service
from app.config import settings
from app.db import Base, Document, Job, ScopeTopic, get_db
from app.discovery import refresh_discovery
from app.practice_api import ActionRequest, CreateRequest, QuoteRequest, SubmitRequest, router
from app.practice_db import PracticePaper, PracticeQuote, PracticeReference
from app.security import Principal, authorize
from app.services.file_storage import StoredFile
from tests.postgres_helpers import cleanup_courses
from tests.scope_sqlite import analysis_job, course, document, topic

pytestmark = pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="No disposable PostgreSQL")


@pytest.fixture
def practice_pg(monkeypatch):
    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    ids = []
    monkeypatch.setattr(settings, "model_api_key", "synthetic-provider-test-only")
    monkeypatch.setattr(settings, "model_base_url", "https://synthetic.invalid/v1")
    monkeypatch.setattr(settings, "chat_model", "synthetic-test-model")
    monkeypatch.setenv("PRACTICE_BASIC_ENABLED", "true")
    monkeypatch.setenv("PRACTICE_BASIC_MODEL", "")
    monkeypatch.setattr(practice_service, "SessionLocal", sessions)
    try:
        yield sessions, ids
    finally:
        with engine.begin() as db:
            cleanup_courses(db, ids)
        engine.dispose()


def prepare_course(sessions, ids):
    with sessions.begin() as db:
        row = course(db, "Self authored calculus " + uuid4().hex)
        cid = row.id
        ids.append(cid)
        doc = document(db, cid, filename="self-authored-calculus.pdf")
        analysis_job(db, doc)
        learned = topic(db, cid, name="Polynomial differentiation", chapter="Derivatives")
        refresh_discovery(db, learned, [{"document_id": str(doc.id), "source_type": "TEACHER_SLIDES",
            "filename": doc.filename, "page": 1, "content_role": "EXPLANATION", "extraction_quality": .95,
            "quote": "For real x and positive integer n, the derivative of x^n is n*x^(n-1)."}])
        learned.status, learned.teaching_depth, learned.confidence = "CONFIRMED", "DETAILED", 1.0
        unknown = topic(db, cid, name="Unconfirmed integration", chapter="Integrals")
        excluded = topic(db, cid, name="Explicitly excluded series", chapter="Series")
        excluded.status, excluded.teaching_depth, excluded.confidence = "NOT_COVERED", "NOT_COVERED", 1.0
        baseline = {item.id: (item.status, item.confidence, item.revision) for item in (learned, unknown, excluded)}
    return cid, baseline


def queue_paper(sessions, cid):
    principal = Principal(trusted_service=True)
    request = QuoteRequest(course_id=cid, tier_id="basic", mode="MOCK", question_count=1,
                           question_types=["CALCULATION"], difficulty="STANDARD", include_inferred=True)
    with sessions.begin() as db:
        quoted = practice_service.quote(db, principal, request)
    assert quoted["topic_count"] == 1
    assert quoted["price_cents"] > 0 and quoted["payable_cents"] == 0 and quoted["billing_mode"] == "TRIAL"
    body = CreateRequest(course_id=cid, quote_id=quoted["quote_id"], idempotency_key=uuid4().hex)
    with sessions.begin() as db:
        paper = practice_service.create_paper(db, principal, body)
    return body, paper


def synthetic_generator(monkeypatch, calls):
    def generate(payload, tier, cfg, on_before_request, *, on_quality_update=None):
        on_before_request("GENERATION")
        calls.append(tier["model"])
        on_before_request("REVIEW")
        report = {"policy_version": 4, "round": 0, "max_repair_rounds": 2, "accepted_count": 1, "total": 1, "issues": []}
        report.update({"delivery_status": "COMPLETED", "selection": {"candidate_count": 2, "reviewed_count": 2,
                       "rejected_count": 0, "selected_count": 1, "weak_model_recommended": False}})
        on_quality_update(report)
        source_topic = payload["topics"][0]
        return {"title": "Self authored calculus practice", "questions": [{"type": "CALCULATION",
            "stem": "Let f(x)=x^2. Compute f'(3).", "options": [],
            "topic_ids": [source_topic["id"]], "source_ids": [source_topic["sources"][0]["source_id"]],
            "answer": "6", "explanation": "The power rule gives f'(x)=2x, hence f'(3)=6.", "conditions": ["x is real"],
            "solution_steps": ["Differentiate f to obtain f'(x)=2x.", "Substitute the given point."],
            "verification": {"status": "MODEL_REVIEWED", "scope_supported": True}}],
            "quality_report": report, "usage": {"request_count": 2, "cost_status": "SYNTHETIC_TEST", "api_cost_cents": None}}
    monkeypatch.setattr(practice_generator, "generate_practice_paper", generate)


def test_pg_practice_survives_sessions_hides_solutions_and_never_changes_course_scope(practice_pg, monkeypatch):
    sessions, ids = practice_pg
    cid, baseline = prepare_course(sessions, ids)
    body, queued = queue_paper(sessions, cid)
    calls = []
    synthetic_generator(monkeypatch, calls)
    work = practice_service.claim_practice_task()
    assert str(work[0]) == queued["id"]
    practice_service.process_practice_task(*work)
    with sessions.begin() as db:
        paper = practice_service.create_paper(db, Principal(trusted_service=True), body)
        assert paper["id"] == queued["id"] and paper["status"] == "SUCCEEDED"
        assert paper["answers_revealed"] is False and len(paper["questions"]) == 1
        assert not {"answer", "explanation", "verification"}.intersection(paper["questions"][0])
        assert paper["questions"][0]["sources"][0]["filename"] == "self-authored-calculus.pdf"
    assert len(calls) == 1
    submission = SubmitRequest(idempotency_key=uuid4().hex,
        answers=[{"question_id": paper["questions"][0]["id"], "answer": "6"}])
    with sessions.begin() as db:
        revealed = practice_service.submit_paper(db, Principal(trusted_service=True), work[0], submission)
        assert revealed["questions"][0]["answer"] == "6"
        assert revealed["answers_revealed"] is True
    with sessions.begin() as db:
        assert practice_service.submit_paper(db, Principal(trusted_service=True), work[0], submission) == revealed
        assert db.get(PracticePaper, work[0]).paid_stages == ["GENERATION", "REVIEW"]
        for identifier, expected in baseline.items():
            row = db.get(ScopeTopic, identifier)
            assert (row.status, row.confidence, row.revision) == expected
    assert practice_service.claim_practice_task() is None


def test_pg_scope_change_before_provider_fails_without_a_paid_request(practice_pg, monkeypatch):
    sessions, ids = practice_pg
    cid, baseline = prepare_course(sessions, ids)
    _body, queued = queue_paper(sessions, cid)
    calls = []
    synthetic_generator(monkeypatch, calls)
    work = practice_service.claim_practice_task()
    with sessions.begin() as db:
        learned = db.get(ScopeTopic, next(iter(baseline)))
        learned.revision += 1
    practice_service.process_practice_task(*work)
    with sessions() as db:
        paper = db.get(PracticePaper, work[0])
        assert paper.status == "FAILED" and paper.paid_stages == []
        assert paper.error_code == "PRACTICE_SCOPE_CHANGED" and not paper.questions
    assert not calls and queued["status"] == "QUEUED"


def test_pg_expired_quote_and_expired_worker_do_not_implicitly_retry(practice_pg, monkeypatch):
    sessions, ids = practice_pg
    cid, _baseline = prepare_course(sessions, ids)
    body, queued = queue_paper(sessions, cid)
    calls = []
    synthetic_generator(monkeypatch, calls)
    work = practice_service.claim_practice_task()
    with sessions.begin() as db:
        db.get(PracticePaper, work[0]).lease_expires_at = practice_service.now() - timedelta(seconds=1)
    assert practice_service.claim_practice_task() is None
    practice_service.process_practice_task(*work)
    with sessions() as db:
        assert db.get(PracticePaper, work[0]).error_code == "PRACTICE_INTERRUPTED_NO_RETRY"
    assert not calls and queued["payable_cents"] == 0
    with sessions.begin() as db:
        quoted = db.get(PracticeQuote, body.quote_id)
        quoted.expires_at = practice_service.now() - timedelta(seconds=1)
        # A used quote cannot be reissued as a different task, even after interruption.
        with pytest.raises(HTTPException) as error:
            practice_service.create_paper(db, Principal(trusted_service=True),
                CreateRequest(course_id=cid, quote_id=quoted.id, idempotency_key=uuid4().hex))
        assert error.value.status_code == 409
        assert len(db.scalars(select(PracticePaper).where(PracticePaper.course_id == cid)).all()) == 1


def native_reference(sessions, cid, tmp_path):
    path = tmp_path / "self-authored-reference.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((50, 50), "Past example: let f(x)=x^3. Calculate f'(2) with all intermediate steps.")
        pdf.save(path)
    stored = StoredFile(uuid4(), path.name, path, hashlib.sha256(path.read_bytes()).hexdigest())
    with sessions.begin() as db:
        practice_references.register(db, Principal(trusted_service=True), cid, stored, "PAST_EXAM")
    work = practice_references.claim_reference_task()
    assert work[0] == stored.id
    practice_references.process_reference_task(*work)
    return stored.id


def test_pg_native_reference_is_persistent_and_cannot_create_course_topics(practice_pg, tmp_path):
    sessions, ids = practice_pg
    cid, baseline = prepare_course(sessions, ids)
    with sessions() as db:
        before = {model.__tablename__: db.scalar(select(func.count()).select_from(model).where(model.course_id == cid))
                  for model in (Document, ScopeTopic)}
        before_jobs = db.scalar(select(func.count()).select_from(Job).join(Document, Document.id == Job.document_id).where(Document.course_id == cid))
        scope_hash = practice_service.scope_snapshot(db, cid)[0]
    rid = native_reference(sessions, cid, tmp_path)
    with sessions() as db:
        row = db.get(PracticeReference, rid)
        assert row.status == "SUCCEEDED" and row.page_count == 1 and row.content_hash
        assert row.excerpts and row.usage["cloud_ocr_requests"] == 0 and row.usage["estimated_cost_cny"] == "0"
        assert "path" not in practice_references.view(row)
        after = {model.__tablename__: db.scalar(select(func.count()).select_from(model).where(model.course_id == cid))
                 for model in (Document, ScopeTopic)}
        assert after == before
        assert db.scalar(select(func.count()).select_from(Job).join(Document, Document.id == Job.document_id).where(Document.course_id == cid)) == before_jobs
        assert practice_service.scope_snapshot(db, cid)[0] == scope_hash
        for identifier, expected in baseline.items():
            topic_row = db.get(ScopeTopic, identifier)
            assert (topic_row.status, topic_row.confidence, topic_row.revision) == expected


def test_pg_archived_reference_stops_queued_generation_before_paid_provider(practice_pg, tmp_path, monkeypatch):
    sessions, ids = practice_pg
    cid, _baseline = prepare_course(sessions, ids)
    rid = native_reference(sessions, cid, tmp_path)
    principal = Principal(trusted_service=True)
    with sessions.begin() as db:
        quoted = practice_service.quote(db, principal, QuoteRequest(course_id=cid, tier_id="basic", mode="PRACTICE", question_count=1,
            question_types=["CALCULATION"], difficulty="CHALLENGE", reference_ids=[rid],
            profile={"course_level": "UNDERGRADUATE", "exam_style": "CALCULATION", "instructor_requirements": "Show every step"}))
    with sessions.begin() as db:
        paper = practice_service.create_paper(db, principal,
            CreateRequest(course_id=cid, quote_id=quoted["quote_id"], idempotency_key=uuid4().hex))
        fixed = db.get(PracticeQuote, quoted["quote_id"])
        assert fixed.payload["style_references"][0]["id"] == str(rid)
        assert all(source["document_id"] != str(rid) for topic in fixed.payload["topics"] for source in topic["sources"])
    work = practice_service.claim_practice_task()
    assert str(work[0]) == paper["id"]
    with sessions.begin() as db:
        practice_references.archive(db, principal, rid, ActionRequest(idempotency_key=uuid4().hex))
    calls = []
    synthetic_generator(monkeypatch, calls)
    practice_service.process_practice_task(*work)
    with sessions() as db:
        row = db.get(PracticePaper, work[0])
        assert row.status == "FAILED" and not row.questions and row.paid_stages == []
        assert row.usage["cost_status"] == "NOT_REQUESTED" and row.payable_cents == 0
        assert not db.get(PracticeReference, rid).is_active
    assert calls == [] and practice_service.claim_practice_task() is None


def test_pg_repair_reports_survive_sessions_and_http_reveals_only_safe_summary(practice_pg, monkeypatch):
    sessions, ids = practice_pg
    cid, baseline = prepare_course(sessions, ids)
    _body, queued = queue_paper(sessions, cid)
    synthetic_generator(monkeypatch, [])
    original = practice_generator.generate_practice_paper
    calls = []
    app = FastAPI()
    app.include_router(router)
    def dependency():
        with sessions() as db:
            yield db
    app.dependency_overrides[get_db] = dependency
    app.dependency_overrides[authorize] = lambda: Principal(trusted_service=True)
    def generate(payload, tier, cfg, on_before_request, *, on_quality_update):
        for stage in ("GENERATION", "REVIEW"):
            on_before_request(stage)
            calls.append(stage)
        report = {"policy_version": 4, "round": 0, "max_repair_rounds": 2, "accepted_count": 0, "total": 1,
                  "issues": [{"question_index": 1, "categories": ["ANSWER", "SOLUTION"],
                              "reason": "PRIVATE_CORRECT_ANSWER_6"}],
                  "usage": {"request_count": 2, "prompt_tokens": 120, "estimated_cost_cny": "0.002"}}
        report.update({"delivery_status": None, "selection": {"candidate_count": 2, "reviewed_count": 2,
                       "rejected_count": 1, "selected_count": 0, "weak_model_recommended": True}})
        on_quality_update(report)
        with sessions() as db:
            row = db.get(PracticePaper, queued["id"])
            assert row.quality_report["issues"][0]["reason"] == "PRIVATE_CORRECT_ANSWER_6"
            assert not row.questions and row.status == "RUNNING"
        with TestClient(app) as client:
            response = client.get(f"/practice/papers/{queued['id']}")
            assert response.status_code == 200 and "PRIVATE_" not in response.text
            assert response.json()["quality"]["accepted_count"] == 0
            assert response.json()["questions"] == []
        on_before_request("REPAIR_1")
        with sessions() as db:
            usage = db.get(PracticePaper, queued["id"]).usage
            assert usage["request_count"] == 3 and usage["cost_status"] == "UNKNOWN"
            assert usage["prompt_tokens"] == 120 and usage["known_estimated_cost_cny"] == "0.002"
        on_before_request("REVIEW_1")
        result = original(payload, tier, cfg, on_before_request=lambda _stage: None, on_quality_update=lambda _report: None)
        final = report | {"round": 1, "accepted_count": 1, "issues": [],
                          "delivery_status": "COMPLETED",
                          "usage": {"request_count": 4, "estimated_cost_cny": "0.004"}}
        on_quality_update(final)
        return result | {"quality_report": final, "usage": final["usage"]}
    monkeypatch.setattr(practice_generator, "generate_practice_paper", generate)
    work = practice_service.claim_practice_task()
    practice_service.process_practice_task(*work)
    with sessions() as db:
        row = db.get(PracticePaper, work[0])
        view = practice_service.paper_view(row)
        assert row.status == "SUCCEEDED" and row.quality_report["round"] == 1
        assert row.paid_stages == list(practice_service.PAID_STAGE_ORDER[:4])
        assert row.usage["request_count"] == 4 and row.usage["estimated_cost_cny"] == "0.004"
        assert "answer" not in view["questions"][0] and view["quality"]["accepted_count"] == 1
        for identifier, expected in baseline.items():
            learned = db.get(ScopeTopic, identifier)
            assert (learned.status, learned.confidence, learned.revision) == expected


def test_pg_quality_report_additive_migration_is_present_and_restart_safe(practice_pg, monkeypatch):
    from app import init_db
    sessions, _ids = practice_pg
    with sessions() as db:
        engine = db.get_bind()
    monkeypatch.setattr(init_db, "engine", engine)
    init_db.main()
    init_db.main()
    assert "quality_report" in {column["name"] for column in inspect(engine).get_columns("practice_papers")}
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT COUNT(*) FROM schema_migrations WHERE version='2026-10-practice-quality-repair-v1'")) == 1


def test_pg_final_warning_draft_survives_sessions_and_can_be_submitted_without_objective_mark(practice_pg, monkeypatch):
    sessions, ids = practice_pg
    cid, baseline = prepare_course(sessions, ids)
    _body, queued = queue_paper(sessions, cid)
    synthetic_generator(monkeypatch, [])
    original = practice_generator.generate_practice_paper
    def generate(payload, tier, cfg, on_before_request, *, on_quality_update):
        for stage in practice_service.PAID_STAGE_ORDER:
            on_before_request(stage)
        result = original(payload, tier, cfg, on_before_request=lambda _stage: None, on_quality_update=lambda _report: None)
        result["questions"][0]["verification"] = {"status": "UNVERIFIED", "scope_supported": True, "note": "参考答案仍需核对",
                                                 "review_reason": "PRIVATE_UNRESOLVED_REASON"}
        report = {"policy_version": 4, "round": 2, "max_repair_rounds": 2, "accepted_count": 0, "total": 1,
                  "issues": [{"question_index": 1, "categories": ["ANSWER"], "reason": "PRIVATE_UNRESOLVED_REASON"}],
                  "delivery_status": "COMPLETED_WITH_WARNINGS", "selection": {"candidate_count": 2,
                      "reviewed_count": 2, "rejected_count": 2, "selected_count": 0, "weak_model_recommended": True}}
        on_quality_update(report)
        return result | {"quality_report": report, "usage": {"request_count": 6, "estimated_cost_cny": "0.006"}}
    monkeypatch.setattr(practice_generator, "generate_practice_paper", generate)
    work = practice_service.claim_practice_task()
    practice_service.process_practice_task(*work)
    with sessions.begin() as db:
        paper = db.get(PracticePaper, work[0])
        view = practice_service.paper_view(paper)
        assert paper.status == "SUCCEEDED" and paper.progress["stage"] == "COMPLETED_WITH_WARNINGS"
        assert view["quality"]["delivery_status"] == "COMPLETED_WITH_WARNINGS" and len(view["questions"]) == 1
        assert "PRIVATE_" not in str(view) and "answer" not in view["questions"][0]
        assert "verification" not in view["questions"][0] and paper.usage["request_count"] == 6
        submitted = practice_service.submit_paper(db, Principal(trusted_service=True), work[0],
            SubmitRequest(idempotency_key=uuid4().hex, answers=[{"question_id": view["questions"][0]["id"], "answer": "my answer"}]))
        assert submitted["submission"]["objective_count"] == 0
        assert submitted["questions"][0]["verification"]["status"] == "UNVERIFIED"
        for identifier, expected in baseline.items():
            row = db.get(ScopeTopic, identifier)
            assert (row.status, row.confidence, row.revision) == expected
    assert work[0].hex == queued["id"].replace("-", "")


def test_pg_scope_rejected_candidate_cannot_be_released_by_warning_fallback(practice_pg, monkeypatch):
    sessions, ids = practice_pg
    cid, baseline = prepare_course(sessions, ids)
    _body, queued = queue_paper(sessions, cid)
    synthetic_generator(monkeypatch, [])
    original = practice_generator.generate_practice_paper
    def generate(payload, tier, cfg, on_before_request, *, on_quality_update):
        for stage in practice_service.PAID_STAGE_ORDER:
            on_before_request(stage)
        result = original(payload, tier, cfg, on_before_request=lambda _stage: None, on_quality_update=lambda _report: None)
        result["questions"][0]["verification"] = {"status": "UNVERIFIED", "scope_supported": False,
                                                 "review_reason": "PRIVATE_SCOPE_REASON"}
        identity = practice_generator.question_scope_identity(result["questions"][0])
        report = {"policy_version": 4, "round": 2, "max_repair_rounds": 2, "accepted_count": 0, "total": 1,
                  "issues": [{"question_index": 1, "categories": ["SCOPE"], "reason": "PRIVATE_SCOPE_REASON"}],
                  "delivery_status": "COMPLETED_WITH_WARNINGS", "selection": {"candidate_count": 2,
                      "reviewed_count": 2, "rejected_count": 2, "selected_count": 0, "weak_model_recommended": True},
                  "scope_rejected_identities": [identity]}
        on_quality_update(report)
        return result | {"quality_report": report, "usage": {"request_count": 6, "estimated_cost_cny": "0.006"}}
    monkeypatch.setattr(practice_generator, "generate_practice_paper", generate)
    work = practice_service.claim_practice_task()
    practice_service.process_practice_task(*work)
    with sessions() as db:
        paper = db.get(PracticePaper, work[0])
        view = practice_service.paper_view(paper)
        assert str(paper.id) == queued["id"] and paper.status == "FAILED"
        assert paper.error_code == "PRACTICE_SCOPE_UNSUPPORTED" and not paper.questions
        assert paper.quality_report["scope_rejected_identities"] and paper.quality_report["issues"][0]["categories"] == ["SCOPE"]
        assert view["questions"] == [] and view["quality"]["delivery_status"] is None and "PRIVATE_" not in str(view)
        assert paper.usage["request_count"] == 6 and not paper.answers_revealed
        for identifier, expected in baseline.items():
            row = db.get(ScopeTopic, identifier)
            assert (row.status, row.confidence, row.revision) == expected
    assert practice_service.claim_practice_task() is None
