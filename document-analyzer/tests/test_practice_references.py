"""Reference-paper isolation, bounded parsing and style snapshots; no real OCR/model."""
import hashlib
from datetime import timedelta
from uuid import UUID, uuid4

import pymupdf
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import practice_references as references
from app import practice_service as service
from app.config import settings
from app.db import Document, Job, ScopeTopic, get_db
from app.practice_api import ActionRequest, CreateRequest, PracticeProfile, QuoteRequest, router
from app.practice_db import PracticePaper, PracticeQuote, PracticeReference
from app.security import Principal, authorize
from app.services.file_storage import StoredFile
from tests.scope_sqlite import course
from tests.scope_sqlite import scope_db as scope_db  # noqa: PLC0414 - pytest fixture re-export
from tests.test_practice_service import fake_generation
from tests.test_practice_service import prepared as prepared  # noqa: PLC0414 - pytest fixture re-export


def store_reference(prepared, tmp_path, text="Practice reference: compute 2 plus 2 and explain every step."):
    db, principal, cid, *_ = prepared
    path = tmp_path / f"reference-{uuid4().hex}.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((50, 50), text)
        pdf.save(path)
    stored = StoredFile(uuid4(), "self-authored-reference.pdf", path, hashlib.sha256(path.read_bytes()).hexdigest())
    result = references.register(db, principal, cid, stored, "PAST_EXAM")
    db.commit()
    return UUID(result["id"]), stored


def parse_reference(prepared, tmp_path):
    rid, stored = store_reference(prepared, tmp_path)
    db, *_ = prepared
    db.rollback()
    references.process_reference_task(*references.claim_reference_task())
    db.expire_all()
    assert db.get(PracticeReference, rid).status == "SUCCEEDED"
    return rid, stored


def reference_quote(prepared, rid, **values):
    db, principal, cid, *_ = prepared
    return service.quote(db, principal, QuoteRequest(course_id=cid, tier_id="basic", question_count=1,
        question_types=["SHORT_ANSWER"], reference_ids=[rid], **values))


def test_actual_native_reference_parse_is_isolated_from_teaching_scope(prepared, tmp_path):
    db, principal, cid, *_ = prepared
    counts = [db.scalar(select(func.count()).select_from(model)) for model in (Document, Job, ScopeTopic)]
    before_hash = service.scope_snapshot(db, cid)[0]
    db.commit()
    rid, _ = parse_reference(prepared, tmp_path)
    row = db.get(PracticeReference, rid)
    assert row.page_count == 1 and row.excerpts and row.content_hash
    assert row.usage["ocr_requests"] == 0 and row.usage["estimated_cost_cny"] == "0"
    assert row.progress["events"][0]["stage"] == "QUEUED"
    assert row.progress["events"][-1]["stage"] == "COMPLETE"
    assert [db.scalar(select(func.count()).select_from(model)) for model in (Document, Job, ScopeTopic)] == counts
    assert service.scope_snapshot(db, cid)[0] == before_hash
    public = references.view(references.get_reference(db, principal, rid))
    assert "path" not in public and "excerpts" not in public and public["summary"]


def test_reference_profile_is_quoted_separately_and_does_not_broaden_sources(prepared, tmp_path):
    db, _principal, _cid, tid, *_ = prepared
    rid, _ = parse_reference(prepared, tmp_path)
    profile = {"course_level": "ADVANCED", "exam_style": "PROOF", "institution_context": "用户自述的课程背景",
               "instructor_requirements": "证明需要写全步骤", "duration_minutes": 120}
    quoted = reference_quote(prepared, rid, profile=profile, difficulty="CHALLENGE")
    stored = db.get(PracticeQuote, UUID(quoted["quote_id"]))
    assert stored.payload["profile"] == profile
    assert stored.payload["difficulty"] == "CHALLENGE" and stored.tier["id"] == "basic"
    assert len(stored.payload["style_references"]) == 1
    assert stored.payload["style_references"][0]["id"] == str(rid)
    assert [topic["id"] for topic in stored.payload["topics"]] == [str(tid)]
    assert all(source["document_id"] != str(rid) for topic in stored.payload["topics"] for source in topic["sources"])
    assert any("今年考试范围" in warning for warning in quoted["warnings"])


@pytest.mark.parametrize("change", ["archived", "running", "content"])
def test_reference_change_invalidates_quote_before_creating_paper(prepared, tmp_path, change):
    db, principal, cid, *_ = prepared
    rid, _ = parse_reference(prepared, tmp_path)
    quoted = reference_quote(prepared, rid)
    row = db.get(PracticeReference, rid)
    if change == "archived":
        references.archive(db, principal, rid, ActionRequest(idempotency_key="archive-quoted-reference"))
    elif change == "running":
        row.status = "RUNNING"
    else:
        row.content_hash = "b" * 64
    db.flush()
    with pytest.raises(HTTPException) as caught:
        service.create_paper(db, principal, CreateRequest(course_id=cid, quote_id=quoted["quote_id"], idempotency_key="changed-reference-quote"))
    assert caught.value.status_code == 409 and db.scalar(select(PracticePaper.id)) is None


def test_queued_paper_reference_archive_prevents_any_paid_generation(prepared, tmp_path, monkeypatch):
    db, principal, cid, *_ = prepared
    rid, _ = parse_reference(prepared, tmp_path)
    quoted = reference_quote(prepared, rid)
    created = service.create_paper(db, principal, CreateRequest(course_id=cid, quote_id=quoted["quote_id"], idempotency_key="archive-before-generation"))
    references.archive(db, principal, rid, ActionRequest(idempotency_key="archive-after-queue"))
    db.commit()
    calls = fake_generation(monkeypatch)
    service.process_practice_task(*service.claim_practice_task())
    db.expire_all()
    assert calls == [] and db.get(PracticePaper, UUID(created["id"])).status == "FAILED"


def test_reference_unknown_foreign_not_ready_and_duplicate_selection_are_rejected(prepared, tmp_path):
    db, _principal, cid, *_ = prepared
    rid, _ = store_reference(prepared, tmp_path)
    with pytest.raises(HTTPException) as not_ready:
        reference_quote(prepared, rid)
    assert not_ready.value.status_code == 409
    with pytest.raises(HTTPException) as hidden:
        reference_quote(prepared, uuid4())
    assert hidden.value.status_code == 404
    another = course(db)
    db.get(PracticeReference, rid).course_id = another.id
    db.flush()
    with pytest.raises(HTTPException) as foreign:
        reference_quote(prepared, rid)
    assert foreign.value.status_code == 404
    with pytest.raises(ValueError):
        QuoteRequest(course_id=cid, tier_id="basic", question_count=1, question_types=["SINGLE_CHOICE"], reference_ids=[rid, rid])
    with pytest.raises(HTTPException) as denied:
        references.get_reference(db, Principal(uuid4(), "unrelated"), rid)
    assert denied.value.status_code == 404


def test_reference_style_text_is_bounded_and_spread_across_document(prepared, tmp_path):
    db, _principal, cid, *_ = prepared
    rid, _ = parse_reference(prepared, tmp_path)
    row = db.get(PracticeReference, rid)
    row.excerpts = [{"text": f"PAGE {number}: " + "X" * 5000, "locator": {"page": number}, "method": "native", "quality": .95} for number in range(1, 41)]
    row.content_hash = service.digest(row.excerpts)
    db.flush()
    _, styles = references.style_snapshot(db, cid, [rid])
    assert sum(len(item["text"]) for item in styles[0]["excerpts"]) <= 3000
    assert styles[0]["excerpts"][0]["locator"]["page"] == 1
    assert styles[0]["excerpts"][-1]["locator"]["page"] == 40


def test_reference_ocr_budget_is_terminal_and_never_automatically_retries(prepared, tmp_path, monkeypatch):
    db, *_ = prepared
    rid, _ = store_reference(prepared, tmp_path)
    monkeypatch.setattr(settings, "ocr_provider", "dashscope")
    calls = []
    class OCR:
        def read(self, _image):
            calls.append("substitute-cloud-ocr")
            return "自制参考内容", .6
    monkeypatch.setattr(references, "DashScopeOCR", lambda _cfg: OCR())
    class Parser:
        def __init__(self, _cfg, ocr, on_progress):
            self.ocr = ocr
        def parse(self, _path):
            for _ in range(21):
                self.ocr.read(object())
            raise AssertionError("21st call must never run")
    monkeypatch.setattr(references, "DocumentParser", Parser)
    db.rollback()
    references.process_reference_task(*references.claim_reference_task())
    db.expire_all()
    row = db.get(PracticeReference, rid)
    assert row.status == "FAILED" and row.error_code == "PRACTICE_REFERENCE_OCR_LIMIT"
    assert row.usage["cloud_ocr_requests"] == 20 and row.usage["estimated_cost_cny"] is None
    assert len(calls) == 20 and references.claim_reference_task() is None


def test_reference_archive_between_ocr_requests_stops_more_spending(prepared, tmp_path, monkeypatch):
    db, principal, _cid, _tid, _did, _tier, sessions = prepared
    rid, _ = store_reference(prepared, tmp_path)
    monkeypatch.setattr(settings, "ocr_provider", "dashscope")
    calls = []
    class OCR:
        def read(self, _image):
            calls.append(1)
            with sessions.begin() as other:
                references.archive(other, principal, rid, ActionRequest(idempotency_key="archive-during-ocr"))
            return "自制参考内容", .6
    monkeypatch.setattr(references, "DashScopeOCR", lambda _cfg: OCR())
    class Parser:
        def __init__(self, _cfg, ocr, on_progress):
            self.ocr = ocr
        def parse(self, _path):
            self.ocr.read(object())
            self.ocr.read(object())
            raise AssertionError("second request must never run")
    monkeypatch.setattr(references, "DocumentParser", Parser)
    db.rollback()
    references.process_reference_task(*references.claim_reference_task())
    db.expire_all()
    row = db.get(PracticeReference, rid)
    assert row.status == "FAILED" and not row.is_active and row.error_code == "PRACTICE_REFERENCE_ARCHIVED"
    assert calls == [1] and row.usage["cloud_ocr_requests"] == 1 and not row.excerpts


def test_reference_expired_lease_fails_without_repeating_ocr(prepared, tmp_path):
    db, *_ = prepared
    rid, _ = store_reference(prepared, tmp_path)
    work = references.claim_reference_task()
    references.update_reference(*work, ocr_request=True, paid=True)
    db.expire_all()
    row = db.get(PracticeReference, rid)
    row.lease_expires_at = service.now() - timedelta(seconds=1)
    db.commit()
    assert references.claim_reference_task() is None
    db.expire_all()
    assert db.get(PracticeReference, rid).error_code == "PRACTICE_REFERENCE_INTERRUPTED_NO_RETRY"
    assert db.get(PracticeReference, rid).usage["cloud_ocr_requests"] == 1


def test_http_upload_deduplicates_preserves_file_and_does_not_leak_paths(prepared, tmp_path, monkeypatch):
    db, principal, cid, *_ = prepared
    monkeypatch.setattr(settings, "upload_dir", tmp_path / "uploads")
    path = tmp_path / "self-authored.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((50, 50), "Self authored example exam question for testing.")
        pdf.save(path)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[authorize] = lambda: principal
    with TestClient(app) as client:
        first = client.post("/practice/references", data={"course_id": str(cid), "kind": "PAST_EXAM"}, files={"file": ("sample.pdf", path.read_bytes(), "application/pdf")})
        assert first.status_code == 202 and first.json()["status"] == "QUEUED" and "path" not in first.json()
        second = client.post("/practice/references", data={"course_id": str(cid), "kind": "PAST_EXAM"}, files={"file": ("sample.pdf", path.read_bytes(), "application/pdf")})
        assert second.status_code == 202 and second.json()["id"] == first.json()["id"]
        assert len(list((tmp_path / "uploads").iterdir())) == 1
        listed = client.get(f"/practice/references?course_id={cid}")
        assert listed.headers["cache-control"] == "no-store" and len(listed.json()["references"]) == 1
        app.dependency_overrides[authorize] = lambda: Principal(uuid4(), "foreign-user")
        assert client.get(f"/practice/references/{first.json()['id']}").status_code == 404
        assert client.post(f"/practice/references/{first.json()['id']}/archive", json={"idempotency_key": "foreign-reference-archive"}).status_code == 404


def test_profile_validation_bounds_and_difficulty_remains_independent_of_model():
    assert PracticeProfile().model_dump()["course_level"] == "UNDERGRADUATE"
    assert PracticeProfile().exam_style == "MIXED"
    for values in ({"institution_context": "x" * 121}, {"instructor_requirements": "x" * 1001}, {"duration_minutes": 1}, {"course_level": "TOP_SCHOOL"}):
        with pytest.raises(ValueError):
            PracticeProfile(**values)
