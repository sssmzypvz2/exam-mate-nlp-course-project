"""Relational and HTTP practice checks on SQLite; all model calls are substitutes."""
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app import practice_generator, practice_models
from app import practice_service as service
from app.config import settings
from app.db import (
    AccountUser,
    Course,
    DocumentLifecycle,
    Job,
    ScopeTopic,
    TopicDiscovery,
    get_db,
)
from app.practice_api import ActionRequest, CreateRequest, QuoteRequest, SubmitRequest, router
from app.practice_db import PracticePaper, PracticeQuote
from app.question_agent import AnswerInput
from app.range_scope import publish_scope_question
from app.scope_engine import answer_question
from app.security import Principal, authorize
from tests.scope_sqlite import course, document, topic
from tests.scope_sqlite import scope_db as scope_db  # noqa: PLC0414


@pytest.fixture
def prepared(scope_db, monkeypatch):
    db = scope_db
    user = AccountUser(username=f"practice-{uuid4().hex[:12]}", display_name="练习自制测试", password_hash="not-a-real-password", role="USER", active=True)
    db.add(user)
    db.flush()
    c = course(db)
    c.owner_id = user.id
    doc = document(db, c.id)
    row = topic(db, c.id, name="自制概念", status="CONFIRMED", confidence=1, teaching_depth="DETAILED",
        source_refs=[{"document_id": str(doc.id), "page": 1, "quote": "这是本地自制测试讲解内容。", "content_role": "EXPLANATION", "extraction_quality": .95, "chunk_id": str(uuid4())}])
    tier = {"id": "basic", "label": "基础", "model": "fake-test-model", "enable_thinking": False,
            "review_model": None, "review_enable_thinking": None, "price_per_question_fen": 20,
            "policy_version": 4, "max_repair_rounds": 2, "task_timeout_seconds": 600,
            "candidate_extra_percent": 25, "candidate_max_extra": 5, "max_candidates": 25,
            "enabled": True, "available": True, "validation_status": "TEST_STUB"}
    monkeypatch.setattr(practice_models, "resolve_tier", lambda _cfg, _tier: dict(tier))
    monkeypatch.setattr(practice_models, "get_practice_tiers", lambda _cfg: [{"id": "basic", "model": "fake-test-model"}])
    sessions = sessionmaker(db.get_bind(), expire_on_commit=False)
    monkeypatch.setattr(service, "SessionLocal", sessions)
    db.commit()
    return db, Principal(user.id, user.username), c.id, row.id, doc.id, tier, sessions


def make_quote(prepared, **values):
    db, principal, cid, *_ = prepared
    return service.quote(db, principal, QuoteRequest(course_id=cid, tier_id="basic", question_count=2,
        question_types=["SINGLE_CHOICE", "SHORT_ANSWER"], **values))


def make_paper(prepared):
    db, principal, cid, *_ = prepared
    quote = make_quote(prepared)
    result = service.create_paper(db, principal, CreateRequest(course_id=cid, quote_id=quote["quote_id"], idempotency_key=uuid4().hex))
    db.commit()
    return UUID(result["id"])


def fake_generation(monkeypatch, during=None, fail=False, bad_source=False):
    calls = []
    def generate(payload, tier, _cfg, on_before_request=None, *, on_quality_update=None):
        on_before_request("GENERATION")
        calls.append(tier["model"])
        if during:
            during()
        if fail:
            raise RuntimeError("not-a-secret")
        on_before_request("REVIEW")
        report = quality_report(accepted=2)
        on_quality_update(report)
        first = payload["topics"][0]
        return {"title": "自制测试练习", "questions": [
            {"type": "SINGLE_CHOICE", "stem": "自制选择题", "options": [{"key": key, "text": f"选项{key}"} for key in "ABCD"],
             "topic_ids": [first["id"]], "source_ids": ["outside-course" if bad_source else first["sources"][0]["source_id"]], "answer": "B", "explanation": "自制参考解析", "verification": {"status": "MODEL_REVIEWED", "scope_supported": True}},
            {"type": "SHORT_ANSWER", "stem": "自制简答题", "options": [], "topic_ids": [first["id"]],
             "source_ids": [first["sources"][0]["source_id"]], "answer": "自制参考答案", "explanation": "自制完整解析", "verification": {"status": "MODEL_REVIEWED", "scope_supported": True}}],
            "quality_report": report,
            "usage": {"request_count": 2, "estimated_cost_cny": "0.001", "billing_is_actual": False}}
    monkeypatch.setattr(practice_generator, "generate_practice_paper", generate)
    return calls


def test_quote_and_generation_do_not_change_topic_state_and_hide_solutions(prepared, monkeypatch):
    db, principal, _cid, tid, *_ = prepared
    original = db.get(ScopeTopic, tid)
    before = original.status, original.confidence, original.revision
    pid = make_paper(prepared)
    calls = fake_generation(monkeypatch)
    db.rollback()
    work = service.claim_practice_task()
    service.process_practice_task(*work)
    db.expire_all()
    row = db.get(PracticePaper, pid)
    view = service.paper_view(row)
    assert row.status == "SUCCEEDED" and calls == ["fake-test-model"]
    assert view["payable_cents"] == 0 and view["price_cents"] == 40 and view["billing_mode"] == "TRIAL"
    assert all(not {"answer", "explanation", "verification"}.intersection(item) for item in view["questions"])
    assert view["submission"] is None and not view["answers_revealed"]
    assert [event["stage"] for event in view["progress"]["events"]] == ["QUEUED", "PREPARING", "GENERATION", "REVIEW", "QUALITY", "COMPLETE"]
    after = db.get(ScopeTopic, tid)
    assert (after.status, after.confidence, after.revision) == before
    body = SubmitRequest(idempotency_key="submit-test-001", answers=[{"question_id": q["id"], "answer": "B" if q["type"] == "SINGLE_CHOICE" else "我的回答"} for q in row.questions])
    revealed = service.submit_paper(db, principal, pid, body)
    assert revealed["answers_revealed"] and all("answer" in q and "explanation" in q for q in revealed["questions"])
    assert revealed["submission"]["objective_correct"] == 1
    assert revealed["submission"]["answers"][1]["is_correct"] is None
    assert service.submit_paper(db, principal, pid, body) == revealed
    with pytest.raises(HTTPException) as caught:
        service.submit_paper(db, principal, pid, body.model_copy(update={"idempotency_key": "different-key"}))
    assert caught.value.status_code == 409


@pytest.mark.parametrize("change", ["status", "archive_source", "evidence", "tier", "expired"])
def test_quote_rejects_changes_instead_of_silently_using_new_scope(prepared, change):
    db, principal, cid, tid, did, tier, _ = prepared
    quoted = make_quote(prepared)
    if change == "status":
        row = db.get(ScopeTopic, tid)
        row.status, row.confidence, row.teaching_depth = "NOT_COVERED", 1, "NOT_COVERED"
    elif change == "archive_source":
        db.get(DocumentLifecycle, did).is_active = False
    elif change == "evidence":
        row = db.get(ScopeTopic, tid)
        row.source_refs = [dict(row.source_refs[0], quote="新的真实语义内容")]
    elif change == "tier":
        tier["model"] = "different-model"
    else:
        db.get(PracticeQuote, UUID(quoted["quote_id"])).expires_at = service.now() - timedelta(seconds=1)
    db.flush()
    with pytest.raises(HTTPException) as caught:
        service.create_paper(db, principal, CreateRequest(course_id=cid, quote_id=quoted["quote_id"], idempotency_key=uuid4().hex))
    assert caught.value.status_code == 409
    assert db.scalar(select(PracticePaper.id)) is None


def test_storage_chunk_identity_does_not_change_quote_snapshot(prepared):
    db, principal, cid, tid, *_ = prepared
    quoted = make_quote(prepared)
    row = db.get(ScopeTopic, tid)
    row.source_refs = [dict(row.source_refs[0], chunk_id=str(uuid4()))]
    db.flush()
    result = service.create_paper(db, principal, CreateRequest(course_id=cid, quote_id=quoted["quote_id"], idempotency_key="stable-source-id"))
    assert result["status"] == "QUEUED"


def test_create_idempotency_and_single_active_task(prepared):
    db, principal, cid, *_ = prepared
    quoted = make_quote(prepared)
    body = CreateRequest(course_id=cid, quote_id=quoted["quote_id"], idempotency_key="create-test-001")
    first = service.create_paper(db, principal, body)
    assert service.create_paper(db, principal, body)["id"] == first["id"]
    another = make_quote(prepared)
    with pytest.raises(HTTPException, match="PRACTICE_IDEMPOTENCY_CONFLICT"):
        service.create_paper(db, principal, body.model_copy(update={"quote_id": UUID(another["quote_id"])}))
    with pytest.raises(HTTPException, match="PRACTICE_TASK_ACTIVE"):
        service.create_paper(db, principal, body.model_copy(update={"quote_id": UUID(another["quote_id"]), "idempotency_key": "new-create-key"}))


@pytest.mark.parametrize("status,conflict,role,quality", [
    ("UNCERTAIN", False, "EXPLANATION", .95), ("NOT_COVERED", False, "EXPLANATION", .95),
    ("CONFIRMED", True, "EXPLANATION", .95), ("CONFIRMED", False, "REFERENCE", .95),
    ("CONFIRMED", False, "TITLE", .95), ("CONFIRMED", False, "EXPLICIT_SKIP", .95),
    ("CONFIRMED", False, "EXPLANATION", .2),
])
def test_ineligible_topics_cannot_be_used(prepared, status, conflict, role, quality):
    db, _principal, cid, tid, *_ = prepared
    row = db.get(ScopeTopic, tid)
    row.status = status
    row.confidence = .2 if status == "UNCERTAIN" else 1
    row.teaching_depth = "UNKNOWN" if status == "UNCERTAIN" else "NOT_COVERED" if status == "NOT_COVERED" else "DETAILED"
    row.source_refs = [dict(row.source_refs[0], content_role=role, extraction_quality=quality)]
    db.add(TopicDiscovery(topic_id=tid, has_conflict=conflict))
    db.flush()
    assert service.scope_snapshot(db, cid)[1] == []


def test_inferred_scope_is_eligible_without_confirming_topic(prepared, monkeypatch):
    db, _principal, cid, tid, _did, *_ = prepared
    monkeypatch.setattr(settings, "hierarchical_scope_enabled", True)
    row = db.get(ScopeTopic, tid)
    row.status, row.confidence, row.teaching_depth = "UNCERTAIN", .65, "UNKNOWN"
    db.flush()
    from app.range_scope import sync_scope_units
    unit = sync_scope_units(db, cid)[0]
    question = publish_scope_question(db, cid, unit)
    answer_question(db, cid, question.id, AnswerInput(scope_answer={"coverage": "ALL"}, idempotency_key=uuid4()))
    db.flush()
    assert service.scope_snapshot(db, cid)[1][0]["scope_basis"] == "RANGE_INFERRED"
    assert service.scope_snapshot(db, cid, include_inferred=False)[1] == []
    assert row.status == "UNCERTAIN" and row.confidence == .65


def test_analyzing_unrelated_material_does_not_block_eligible_source(prepared):
    db, _principal, cid, _tid, did, *_ = prepared
    unrelated = document(db, cid, filename="unrelated.pdf")
    db.add(Job(document_id=unrelated.id, status="RUNNING"))
    db.flush()
    assert len(service.scope_snapshot(db, cid)[1]) == 1
    db.add(Job(document_id=did, status="RUNNING"))
    db.flush()
    assert service.scope_snapshot(db, cid)[1] == []


@pytest.mark.parametrize("during", ["cancel", "archive", "disabled", "scope"])
def test_changed_authority_or_scope_while_provider_runs_prevents_publication(prepared, monkeypatch, during):
    db, principal, cid, tid, _did, _tier, sessions = prepared
    pid = make_paper(prepared)
    def change():
        with sessions.begin() as other:
            if during == "cancel":
                service.cancel_paper(other, principal, pid, ActionRequest(idempotency_key="cancel-midflight"))
            elif during == "archive":
                other.get(Course, cid).archived = True
            elif during == "disabled":
                other.get(AccountUser, principal.user_id).active = False
            else:
                row = other.get(ScopeTopic, tid)
                row.source_refs = [dict(row.source_refs[0], quote="变更后的资料内容")]
    calls = fake_generation(monkeypatch, during=change)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    assert row.status == ("CANCELLED" if during == "cancel" else "FAILED")
    assert not row.questions and calls == ["fake-test-model"] and row.usage["request_count"] == 1
    assert service.claim_practice_task() is None


def test_expired_running_task_is_failed_without_second_paid_request(prepared, monkeypatch):
    db, *_ = prepared
    pid = make_paper(prepared)
    calls = fake_generation(monkeypatch)
    db.rollback()
    work = service.claim_practice_task()
    service._guard(*work, "GENERATION")
    db.expire_all()
    row = db.get(PracticePaper, pid)
    row.lease_expires_at = service.now() - timedelta(seconds=1)
    db.commit()
    assert service.claim_practice_task() is None
    db.expire_all()
    assert db.get(PracticePaper, pid).error_code == "PRACTICE_INTERRUPTED_NO_RETRY" and calls == []
    assert db.get(PracticePaper, pid).usage["api_cost_cents"] is None


@pytest.mark.parametrize("change", ["disabled", "model"])
def test_tier_changed_after_queue_prevents_any_paid_request(prepared, monkeypatch, change):
    db, _principal, _cid, _tid, _did, tier, _ = prepared
    pid = make_paper(prepared)
    if change == "disabled":
        tier["available"] = False
    else:
        tier["model"] = "changed-model"
    calls = fake_generation(monkeypatch)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    assert row.status == "FAILED" and row.usage["cost_status"] == "NOT_REQUESTED" and calls == []


def test_tier_disabled_after_generation_prevents_review_request(prepared, monkeypatch):
    db, _principal, _cid, _tid, _did, tier, _ = prepared
    pid = make_paper(prepared)
    calls = []
    def generate(_payload, _tier, _cfg, on_before_request=None, *, on_quality_update=None):
        on_before_request("GENERATION")
        calls.append("GENERATION")
        tier["available"] = False
        on_before_request("REVIEW")
        calls.append("REVIEW")
        raise AssertionError("The second paid request must never start")
    monkeypatch.setattr(practice_generator, "generate_practice_paper", generate)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    assert row.status == "FAILED" and calls == ["GENERATION"]
    assert row.usage["api_cost_cents"] is None and row.paid_stages == ["GENERATION"]


def test_review_cancel_preserves_known_generation_usage_on_cancelled_paper(prepared, monkeypatch):
    db, principal, _cid, _tid, _did, _tier, sessions = prepared
    pid = make_paper(prepared)
    def generate(_payload, _tier, _cfg, on_before_request=None, *, on_quality_update=None):
        on_before_request("GENERATION")
        with sessions.begin() as other:
            service.cancel_paper(other, principal, pid, ActionRequest(idempotency_key="cancel-before-review"))
        try:
            on_before_request("REVIEW")
        except service.LeaseLost as exc:
            exc.usage = {"request_count": 1, "estimated_cost_cny": "0.001", "cost_status": "ESTIMATED", "billing_is_actual": False}
            raise
        raise AssertionError("Review must not run")
    monkeypatch.setattr(practice_generator, "generate_practice_paper", generate)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    assert row.status == "CANCELLED" and row.usage["estimated_cost_cny"] == "0.001"
    assert row.paid_stages == ["GENERATION"] and row.questions == []


def test_provider_never_runs_with_open_worker_transaction(prepared, monkeypatch):
    db, *_ = prepared
    make_paper(prepared)
    opened = []
    class TrackedSession(Session):
        def __enter__(self):
            opened.append(self)
            return super().__enter__()
        def __exit__(self, *args):
            try:
                return super().__exit__(*args)
            finally:
                opened.remove(self)
    monkeypatch.setattr(service, "SessionLocal", sessionmaker(db.get_bind(), class_=TrackedSession, expire_on_commit=False))
    def assert_closed():
        assert opened == [] and not db.in_transaction()
    fake_generation(monkeypatch, during=assert_closed)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())


@pytest.mark.parametrize("failure", ["provider", "citation"])
def test_invalid_or_failed_model_response_is_terminal_and_cost_is_not_invented(prepared, monkeypatch, failure):
    db, *_ = prepared
    pid = make_paper(prepared)
    calls = fake_generation(monkeypatch, fail=failure == "provider", bad_source=failure == "citation")
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    assert row.status == "FAILED" and row.questions == [] and row.payable_cents == 0
    assert row.usage["cost_status"] == "UNKNOWN" if failure == "provider" else row.usage["request_count"] == 2
    assert len(calls) == 1 and service.claim_practice_task() is None


def test_cross_course_and_foreign_user_access_are_hidden_and_http_never_leaks_answers(prepared, monkeypatch):
    db, principal, cid, *_ = prepared
    pid = make_paper(prepared)
    fake_generation(monkeypatch)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[authorize] = lambda: principal
    with TestClient(app) as client:
        response = client.get(f"/practice/papers/{pid}")
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert '"answer"' not in response.text and '"explanation"' not in response.text and '"verification"' not in response.text
        assert client.get(f"/practice/papers?course_id={cid}").json()["papers"][0]["answers_revealed"] is False
        app.dependency_overrides[authorize] = lambda: Principal(uuid4(), "other")
        assert client.get(f"/practice/papers/{pid}").status_code == 404
        assert client.post(f"/practice/papers/{pid}/cancel", json={"idempotency_key": "cross-user-cancel"}).status_code == 404


def quality_report(total=2, accepted=1, round=0, **extra):
    return {"policy_version": 4, "round": round, "max_repair_rounds": 2, "accepted_count": accepted,
            "total": total, "issues": [] if accepted == total else [{"question_index": 2,
                "categories": ["ANSWER"], "reason": "PRIVATE_RECOMPUTED_ANSWER"}],
            "selection": {"candidate_count": total + 1, "reviewed_count": total + 1, "rejected_count": 0,
                          "selected_count": accepted, "weak_model_recommended": False},
            "delivery_status": "COMPLETED" if accepted == total else None, **extra}


def test_partial_pass_persists_diagnostics_then_repairs_without_publishing_drafts(prepared, monkeypatch):
    db, _principal, _cid, _tid, _did, _tier, sessions = prepared
    pid = make_paper(prepared)
    fake_generation(monkeypatch)
    original = practice_generator.generate_practice_paper
    seen = []
    def generate(payload, tier, cfg, on_before_request, *, on_quality_update):
        on_before_request("GENERATION")
        on_before_request("REVIEW")
        report = quality_report(usage={"request_count": 2, "estimated_cost_cny": "0.002"})
        on_quality_update(report)
        with sessions() as other:
            row = other.get(PracticePaper, pid)
            seen.append(service.paper_view(row))
            assert row.quality_report["issues"][0]["reason"] == "PRIVATE_RECOMPUTED_ANSWER"
            assert not row.questions
        on_before_request("REPAIR_1")
        on_before_request("REVIEW_1")
        # Reuse only the test material, without making extra stage callbacks.
        result = original(payload, tier, cfg, on_before_request=lambda _stage: None, on_quality_update=lambda _report: None)
        final = quality_report(accepted=2, round=1, events=[{"reason": "PRIVATE_FINAL_SOLUTION"}])
        on_quality_update(final)
        return result | {"quality_report": final, "usage": {"request_count": 4, "estimated_cost_cny": "0.004"}}
    monkeypatch.setattr(practice_generator, "generate_practice_paper", generate)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    assert row.status == "SUCCEEDED" and row.paid_stages == list(service.PAID_STAGE_ORDER[:4])
    assert row.usage["request_count"] == 4 and row.usage["cost_status"] == "ESTIMATED"
    assert seen[0]["quality"]["accepted_count"] == 1
    assert "PRIVATE_" not in str(seen[0]) and not seen[0]["questions"]
    assert service.paper_view(row)["quality"] == {"round": 1, "max_repair_rounds": 2, "accepted_count": 2, "total": 2, "issues": [],
        "delivery_status": "COMPLETED", "selection": {"candidate_count": 3, "reviewed_count": 3, "rejected_count": 0,
            "selected_count": 2, "weak_model_recommended": False}}
    assert "PRIVATE_" not in str(service.paper_view(row))
    assert any("优化第1轮" in event["message"] for event in row.progress["events"])


@pytest.mark.parametrize("stop", ["cancel", "expired", "disabled", "scope"])
def test_authority_checked_again_before_each_repair_and_late_report_is_rejected(prepared, monkeypatch, stop):
    db, principal, _cid, tid, _did, _tier, sessions = prepared
    pid = make_paper(prepared)
    calls = []
    def generate(_payload, _tier, _cfg, on_before_request, *, on_quality_update):
        for stage in ("GENERATION", "REVIEW"):
            on_before_request(stage)
            calls.append(stage)
        on_quality_update(quality_report(usage={"request_count": 2, "estimated_cost_cny": "0.002"}))
        with sessions.begin() as other:
            if stop == "cancel":
                service.cancel_paper(other, principal, pid, ActionRequest(idempotency_key="cancel-repair-boundary"))
            elif stop == "expired":
                other.get(PracticePaper, pid).lease_expires_at = service.now() - timedelta(seconds=1)
            elif stop == "disabled":
                other.get(AccountUser, principal.user_id).active = False
            else:
                other.get(ScopeTopic, tid).revision += 1
        with pytest.raises(service.LeaseLost):
            on_quality_update(quality_report(accepted=2, round=1))
        on_before_request("REPAIR_1")
        raise AssertionError("No repair request may start")
    monkeypatch.setattr(practice_generator, "generate_practice_paper", generate)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    assert row.status == ("CANCELLED" if stop == "cancel" else "FAILED")
    assert calls == ["GENERATION", "REVIEW"] and row.paid_stages == calls
    assert row.quality_report["accepted_count"] == 1 and not row.questions
    assert row.usage["request_count"] == 2 and service.claim_practice_task() is None


@pytest.mark.parametrize("invalid", [{"total": 3}, {"accepted_count": 3}, {"round": 3},
    {"issues": [{"question_index": 0, "categories": ["ANSWER"]}]},
    {"issues": [{"question_index": 3, "categories": ["ANSWER"]}]},
    {"issues": [{"question_index": 2, "categories": ["ANSWER"]}], "accepted_count": 2}])
def test_malformed_quality_report_cannot_replace_private_or_public_diagnostics(prepared, monkeypatch, invalid):
    db, *_ = prepared
    pid = make_paper(prepared)
    def generate(_payload, _tier, _cfg, on_before_request, *, on_quality_update):
        on_before_request("GENERATION")
        on_before_request("REVIEW")
        on_quality_update(quality_report() | invalid)
        raise AssertionError("Malformed report must be rejected")
    monkeypatch.setattr(practice_generator, "generate_practice_paper", generate)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    assert row.status == "FAILED" and row.error_code == "PRACTICE_INVALID_QUALITY_REPORT"
    assert row.quality_report is None and service.paper_view(row)["quality"] is None
    assert row.usage["request_count"] == 2 and row.usage["cost_status"] == "UNKNOWN"


def test_stage_guard_caps_requests_and_never_reports_unknown_paid_calls_as_zero(prepared, monkeypatch):
    db, *_ = prepared
    pid = make_paper(prepared)
    calls = []
    def generate(_payload, _tier, _cfg, on_before_request, *, on_quality_update):
        for stage in (*service.PAID_STAGE_ORDER, "REPAIR_3"):
            on_before_request(stage)
            calls.append(stage)
        raise AssertionError("The seventh request must never start")
    monkeypatch.setattr(practice_generator, "generate_practice_paper", generate)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    assert row.error_code == "PRACTICE_REPAIR_BUDGET_EXHAUSTED" and calls == list(service.PAID_STAGE_ORDER)
    assert row.usage["request_count"] == 6 and row.usage["cost_status"] == "UNKNOWN"
    assert row.usage["api_cost_cents"] is None and not row.questions
    assert service.claim_practice_task() is None


def test_task_elapsed_budget_stops_before_next_paid_request(prepared, monkeypatch):
    db, _principal, _cid, _tid, _did, _tier, sessions = prepared
    pid = make_paper(prepared)
    def generate(_payload, _tier, _cfg, on_before_request, *, on_quality_update):
        on_before_request("GENERATION")
        with sessions.begin() as other:
            row = other.get(PracticePaper, pid)
            row.progress = row.progress | {"started_at": (service.now() - timedelta(seconds=601)).isoformat()}
        on_before_request("REVIEW")
        raise AssertionError("No review after the task deadline")
    monkeypatch.setattr(practice_generator, "generate_practice_paper", generate)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    assert row.error_code == "PRACTICE_TASK_TIMEOUT" and row.paid_stages == ["GENERATION"]
    assert row.usage["request_count"] == 1 and row.usage["cost_status"] == "UNKNOWN"


def test_http_failed_report_summary_never_leaks_private_answer_or_free_model_json(prepared):
    db, principal, cid, *_ = prepared
    pid = make_paper(prepared)
    row = db.get(PracticePaper, pid)
    row.status = "FAILED"
    row.quality_report = quality_report(extra={"answer": "PRIVATE_ANSWER"}, events=[{"reason": "PRIVATE_REVIEW"}])
    row.usage = {"request_count": 2, "answer": "PRIVATE_USAGE_ANSWER", "estimated_cost_cny": "PRIVATE_BAD_AMOUNT",
                 "calls": [{"stage": "REVIEW", "answer": "PRIVATE_CALL_ANSWER"}]}
    db.commit()
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[authorize] = lambda: principal
    with TestClient(app) as client:
        for path in (f"/practice/papers/{pid}", f"/practice/papers?course_id={cid}", "/practice/library"):
            response = client.get(path)
            assert response.status_code == 200 and "PRIVATE_" not in response.text
            assert "reason" not in response.text and "recomputed_answer" not in response.text
        quality = client.get(f"/practice/papers/{pid}").json()["quality"]
        assert quality["issues"] == [{"question_index": 2, "categories": ["ANSWER"]}]


def test_old_policy_queued_task_requires_new_quote_without_calls(prepared, monkeypatch):
    db, _principal, _cid, _tid, _did, _tier, _sessions = prepared
    pid = make_paper(prepared)
    row = db.get(PracticePaper, pid)
    row.tier = {key: value for key, value in row.tier.items() if key != "policy_version"}
    db.commit()
    calls = fake_generation(monkeypatch)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    assert row.error_code == "PRACTICE_POLICY_CHANGED_REQUOTE" and not calls
    assert row.quality_report is None and service.paper_view(row)["quality"] is None


def test_unparseable_first_draft_can_skip_paid_review_and_repair_directly(prepared, monkeypatch):
    db, *_ = prepared
    pid = make_paper(prepared)
    fake_generation(monkeypatch)
    original = practice_generator.generate_practice_paper
    def generate(payload, tier, cfg, on_before_request, *, on_quality_update):
        on_before_request("GENERATION")
        on_quality_update(quality_report(accepted=0))
        on_before_request("REPAIR_1")
        on_before_request("REVIEW_1")
        result = original(payload, tier, cfg, on_before_request=lambda _stage: None, on_quality_update=lambda _report: None)
        report = quality_report(accepted=2, round=1)
        on_quality_update(report)
        return result | {"quality_report": report, "usage": {"request_count": 3, "estimated_cost_cny": "0.003"}}
    monkeypatch.setattr(practice_generator, "generate_practice_paper", generate)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    assert row.status == "SUCCEEDED" and row.paid_stages == ["GENERATION", "REPAIR_1", "REVIEW_1"]
    assert row.usage["request_count"] == 3


def test_initial_candidate_selection_publishes_only_requested_count_and_prices_that_count(prepared, monkeypatch):
    db, principal, cid, *_ = prepared
    quote = make_quote(prepared)
    assert quote["price_cents"] == 40 and quote["payable_cents"] == 0
    assert any("候选题" in warning for warning in quote["warnings"])
    paper = service.create_paper(db, principal, CreateRequest(course_id=cid, quote_id=quote["quote_id"], idempotency_key=uuid4().hex))
    db.commit()
    fake_generation(monkeypatch)
    original = practice_generator.generate_practice_paper
    def generate(payload, tier, cfg, on_before_request, *, on_quality_update):
        result = original(payload, tier, cfg, on_before_request=on_before_request, on_quality_update=lambda _report: None)
        report = quality_report(accepted=2, selection={"candidate_count": 3, "reviewed_count": 3,
            "rejected_count": 1, "selected_count": 2, "weak_model_recommended": False})
        on_quality_update(report)
        return result | {"quality_report": report}
    monkeypatch.setattr(practice_generator, "generate_practice_paper", generate)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, UUID(paper["id"]))
    assert row.status == "SUCCEEDED" and len(row.questions) == 2 and row.price_cents == 40
    assert service.paper_view(row)["quality"]["selection"]["candidate_count"] == 3
    assert row.paid_stages == ["GENERATION", "REVIEW"]


def warning_generator(monkeypatch, *, mutate=None, during=None, skip_last_review=False):
    fake_generation(monkeypatch)
    original = practice_generator.generate_practice_paper
    def generate(payload, tier, cfg, on_before_request, *, on_quality_update):
        for stage in service.PAID_STAGE_ORDER[:5 if skip_last_review else 6]:
            on_before_request(stage)
        result = original(payload, tier, cfg, on_before_request=lambda _stage: None, on_quality_update=lambda _report: None)
        result["questions"][0]["verification"] = {"status": "UNVERIFIED", "scope_supported": True, "note": "参考答案仍需核对",
                                                "review_reason": "PRIVATE_REVIEW_REASON"}
        report = quality_report(accepted=1, round=2, delivery_status="COMPLETED_WITH_WARNINGS",
            issues=[{"question_index": 1, "categories": ["ANSWER"], "reason": "PRIVATE_REVIEW_REASON"}],
            selection={"candidate_count": 3, "reviewed_count": 3, "rejected_count": 2,
                       "selected_count": 1, "weak_model_recommended": True})
        on_quality_update(report)
        result |= {"quality_report": report, "usage": {"request_count": 5 if skip_last_review else 6,
                                                       "estimated_cost_cny": "0.006"}}
        if mutate:
            mutate(result)
        if during:
            during()
        return result
    monkeypatch.setattr(practice_generator, "generate_practice_paper", generate)


def test_warning_paper_is_usable_without_revealing_answers_and_unverified_choice_is_self_review(prepared, monkeypatch):
    db, principal, cid, *_ = prepared
    pid = make_paper(prepared)
    warning_generator(monkeypatch)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    view = service.paper_view(row)
    assert row.status == "SUCCEEDED" and row.error_code is None and len(view["questions"]) == 2
    assert row.progress["stage"] == "COMPLETED_WITH_WARNINGS"
    assert view["quality"]["accepted_count"] == 1 and view["quality"]["delivery_status"] == "COMPLETED_WITH_WARNINGS"
    assert view["quality"]["selection"]["weak_model_recommended"] is True
    assert "PRIVATE_" not in str(view)
    assert all(not {"answer", "explanation", "verification", "solution_steps"}.intersection(question) for question in view["questions"])
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[authorize] = lambda: principal
    with TestClient(app) as client:
        for path in (f"/practice/papers/{pid}", f"/practice/papers?course_id={cid}", "/practice/library"):
            response = client.get(path)
            assert response.status_code == 200 and "PRIVATE_" not in response.text
            assert '"answer"' not in response.text and '"verification"' not in response.text
    revealed = service.submit_paper(db, principal, pid, SubmitRequest(idempotency_key=uuid4().hex,
        answers=[{"question_id": question["id"], "answer": "B"} for question in row.questions]))
    assert revealed["submission"]["objective_count"] == 0
    assert revealed["submission"]["answers"][0]["is_correct"] is None
    assert revealed["submission"]["answers"][0]["grading"] == "SELF_REVIEW"
    assert revealed["questions"][0]["verification"]["status"] == "UNVERIFIED"
    assert revealed["questions"][0]["answer"] == "B"


@pytest.mark.parametrize("bad", ["source", "missing_slot", "blank_answer", "duplicate", "status_mismatch", "premature", "wrong_delivery"])
def test_warning_delivery_does_not_relax_structure_source_or_final_report_validation(prepared, monkeypatch, bad):
    db, *_ = prepared
    pid = make_paper(prepared)
    def mutate(result):
        if bad == "source":
            result["questions"][0]["source_ids"] = ["outside-course"]
        elif bad == "missing_slot":
            result["questions"].pop()
        elif bad == "blank_answer":
            result["questions"][0]["answer"] = " "
        elif bad == "duplicate":
            result["questions"][1]["stem"] = result["questions"][0]["stem"]
        elif bad == "status_mismatch":
            result["questions"][0]["verification"]["status"] = "MODEL_REVIEWED"
        elif bad == "premature":
            result["quality_report"]["round"] = 1
        else:
            result["quality_report"]["delivery_status"] = "COMPLETED"
    warning_generator(monkeypatch, mutate=mutate)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    assert row.status == "FAILED" and not row.questions
    assert row.usage["request_count"] == 6


def test_cancelled_warning_result_is_never_published(prepared, monkeypatch):
    db, principal, _cid, _tid, _did, _tier, sessions = prepared
    pid = make_paper(prepared)
    def cancel():
        with sessions.begin() as other:
            service.cancel_paper(other, principal, pid, ActionRequest(idempotency_key="cancel-warning-result"))
    warning_generator(monkeypatch, during=cancel)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    assert row.status == "CANCELLED" and not row.questions and row.usage["request_count"] == 6


def test_warning_may_use_last_valid_draft_when_final_repair_is_unparseable(prepared, monkeypatch):
    db, *_ = prepared
    pid = make_paper(prepared)
    warning_generator(monkeypatch, skip_last_review=True)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    assert row.status == "SUCCEEDED" and len(row.questions) == 2
    assert row.paid_stages[-1] == "REPAIR_2" and row.usage["request_count"] == 5


def test_weak_recommendation_uses_only_reviewed_semantic_counts_and_safe_fields():
    stats = {"candidate_count": 5, "reviewed_count": 5, "rejected_count": 4,
             "selected_count": 1, "weak_model_recommended": True, "reason": "PRIVATE_ANSWER"}
    report = quality_report(selection=stats)
    public = service.quality_view(report, 2)
    assert public["selection"]["weak_model_recommended"] is True and "PRIVATE_" not in str(public)
    assert service.quality_view(report | {"selection": stats | {"weak_model_recommended": False}}, 2) is None
    pending = stats | {"reviewed_count": 0, "rejected_count": 0, "selected_count": 0, "weak_model_recommended": False}
    assert service.quality_view(report | {"selection": pending}, 2)["selection"]["weak_model_recommended"] is False


def test_historical_policy_two_paper_quality_remains_readable_without_new_fields(prepared):
    db, *_ = prepared
    pid = make_paper(prepared)
    row = db.get(PracticePaper, pid)
    row.status = "SUCCEEDED"
    row.quality_report = {"policy_version": 2, "round": 1, "max_repair_rounds": 2, "accepted_count": 2, "total": 2, "issues": []}
    before = row.status, row.answers_revealed, row.questions, row.quality_report
    assert service.paper_view(row)["quality"] == {"round": 1, "max_repair_rounds": 2, "accepted_count": 2, "total": 2, "issues": []}
    assert (row.status, row.answers_revealed, row.questions, row.quality_report) == before


def test_historical_policy_three_paper_retains_quality_selection_and_warning_status(prepared):
    db, *_ = prepared
    pid = make_paper(prepared)
    row = db.get(PracticePaper, pid)
    row.status = "SUCCEEDED"
    row.tier = row.tier | {"policy_version": 3}
    row.quality_report = quality_report(accepted=1, round=2, policy_version=3,
                                       delivery_status="COMPLETED_WITH_WARNINGS",
                                       issues=[{"question_index": 2, "categories": ["SCOPE"]}])
    before = row.status, row.answers_revealed, row.questions, row.quality_report
    view = service.paper_view(row)
    assert view["quality"]["delivery_status"] == "COMPLETED_WITH_WARNINGS"
    assert view["quality"]["selection"]["candidate_count"] == 3
    assert view["quality"]["issues"][0]["categories"] == ["SCOPE"]
    assert (row.status, row.answers_revealed, row.questions, row.quality_report) == before


def test_scope_rejected_final_draft_cannot_be_delivered_as_warning(prepared, monkeypatch):
    db, *_ = prepared
    pid = make_paper(prepared)
    def scope_reject(result):
        result["quality_report"]["issues"][0]["categories"] = ["SCOPE", "ANSWER"]
    warning_generator(monkeypatch, mutate=scope_reject)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    assert row.status == "FAILED" and row.error_code == "PRACTICE_SCOPE_UNSUPPORTED"
    assert not row.questions and not row.answers_revealed
    assert "SCOPE" in row.quality_report["issues"][0]["categories"]
    assert service.paper_view(row)["quality"]["delivery_status"] is None
    assert row.usage["request_count"] == 6 and service.claim_practice_task() is None


def test_topic_citation_without_actual_evidence_cannot_be_a_delivered_question():
    payload = {"question_count": 1, "question_types": ["SHORT_ANSWER"], "topics": [
        {"id": "topic", "scope_basis": "CONFIRMED", "sources": [
            {"source_id": "source", "topic_id": "topic", "quote": " "}]}]}
    result = {"questions": [{"type": "SHORT_ANSWER", "stem": "A complete-looking question", "answer": "A draft answer",
        "explanation": "A draft explanation", "topic_ids": ["topic"], "source_ids": ["source"],
        "verification": {"status": "UNVERIFIED"}}]}
    with pytest.raises(ValueError, match="PRACTICE_INVALID_CITATION"):
        service.validated_questions(result, payload)


def test_old_policy_three_queued_task_is_failed_without_automatic_new_requests(prepared, monkeypatch):
    db, *_ = prepared
    pid = make_paper(prepared)
    row = db.get(PracticePaper, pid)
    row.tier = row.tier | {"policy_version": 3}
    db.commit()
    calls = fake_generation(monkeypatch)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    assert row.status == "FAILED" and row.error_code == "PRACTICE_POLICY_CHANGED_REQUOTE"
    assert not row.questions and not calls and row.usage["cost_status"] == "NOT_REQUESTED"


@pytest.mark.parametrize("scope_supported", [None, False, "true"])
def test_unknown_or_false_scope_cannot_fall_back_as_answer_only_warning(prepared, monkeypatch, scope_supported):
    db, *_ = prepared
    pid = make_paper(prepared)
    def unknown(result):
        result["questions"][0]["verification"]["scope_supported"] = scope_supported
    warning_generator(monkeypatch, mutate=unknown)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    expected_code = "PRACTICE_SCOPE_UNSUPPORTED" if scope_supported is False else "PRACTICE_SCOPE_UNVERIFIED"
    assert row.status == "FAILED" and row.error_code == expected_code and not row.questions
    diagnostic = "server_scope_rejected_indices" if scope_supported is False else "server_scope_unverified_indices"
    assert row.quality_report[diagnostic] == [1]
    assert service.paper_view(row)["quality"]["delivery_status"] is None


def test_known_cross_scope_identity_cannot_be_laundered_by_a_changed_answer_and_missing_review(prepared, monkeypatch):
    db, *_ = prepared
    pid = make_paper(prepared)
    def launder(result):
        rejected = practice_generator.question_scope_identity(result["questions"][0])
        result["quality_report"]["scope_rejected_identities"] = [rejected]
        result["quality_report"]["issues"][0]["categories"] = ["UNVERIFIED"]
        result["questions"][0]["answer"] = "C"
    warning_generator(monkeypatch, mutate=launder, skip_last_review=True)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    assert row.status == "FAILED" and row.error_code == "PRACTICE_SCOPE_UNSUPPORTED" and not row.questions
    assert row.quality_report["server_scope_rejected_indices"] == [1]
    assert row.paid_stages[-1] == "REPAIR_2"


def test_scope_supported_is_mandatory_even_for_claimed_all_pass_delivery(prepared, monkeypatch):
    db, *_ = prepared
    pid = make_paper(prepared)
    fake_generation(monkeypatch)
    original = practice_generator.generate_practice_paper
    def generate(*args, **kwargs):
        result = original(*args, **kwargs)
        result["questions"][0]["verification"]["scope_supported"] = False
        return result
    monkeypatch.setattr(practice_generator, "generate_practice_paper", generate)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    assert row.status == "FAILED" and row.error_code == "PRACTICE_SCOPE_UNSUPPORTED" and not row.questions
    assert row.usage["request_count"] == 2


def test_replacement_question_supported_by_scope_may_still_deliver_answer_uncertainty(prepared, monkeypatch):
    db, *_ = prepared
    pid = make_paper(prepared)
    def different_identity(result):
        old = result["questions"][0] | {"stem": "A different out-of-course question that was rejected"}
        result["quality_report"]["scope_rejected_identities"] = [practice_generator.question_scope_identity(old)]
    warning_generator(monkeypatch, mutate=different_identity)
    db.rollback()
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    row = db.get(PracticePaper, pid)
    assert row.status == "SUCCEEDED" and len(row.questions) == 2
    assert row.quality_report["delivery_status"] == "COMPLETED_WITH_WARNINGS"
    assert row.questions[0]["verification"]["scope_supported"] is True
