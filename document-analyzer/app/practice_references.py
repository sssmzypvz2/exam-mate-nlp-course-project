"""Reference papers are style-only documents, isolated from course scope discovery."""
import logging
import threading
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, select

from app import practice_service as practice
from app.config import settings
from app.db import AccountUser, Course
from app.parsers import DashScopeOCR, DocumentParser, TesseractOCR
from app.practice_db import PracticeReference
from app.security import require_course_access

logger = logging.getLogger(__name__)
REFERENCE_MAX_PAGES = 40
REFERENCE_MAX_OCR = 20


def view(row):
    return {"id": str(row.id), "course_id": str(row.course_id), "filename": row.filename,
            "kind": row.kind, "status": row.status, "is_active": row.is_active,
            "progress": row.progress, "error_code": row.error_code, "page_count": row.page_count,
            "created_at": row.created_at.isoformat(), "summary": row.summary,
            "warnings": row.warnings, "usage": row.usage}


def register(db, principal, course_id, stored, kind):
    require_course_access(db, course_id, principal, write=True)
    previous = db.scalar(select(PracticeReference).where(PracticeReference.course_id == course_id,
        PracticeReference.sha256 == stored.sha256, PracticeReference.kind == kind))
    if previous:
        if not previous.is_active:
            if previous.status != "SUCCEEDED":
                raise HTTPException(409, "PRACTICE_REFERENCE_PREVIOUS_FAILED")
            previous.is_active, previous.archive_key = True, None
        db.flush()
        return view(previous)
    if db.scalar(select(func.count()).select_from(PracticeReference).where(
            PracticeReference.course_id == course_id)) >= 20:
        raise HTTPException(409, "PRACTICE_REFERENCE_LIMIT")
    if db.scalar(select(func.count()).select_from(PracticeReference).where(
            PracticeReference.course_id == course_id, PracticeReference.status.in_(["QUEUED", "RUNNING"]))) >= 3:
        raise HTTPException(409, "PRACTICE_REFERENCE_TASK_LIMIT")
    row = PracticeReference(id=stored.id, course_id=course_id, creator_id=principal.user_id,
        filename=stored.filename, path=str(stored.path), sha256=stored.sha256, kind=kind,
        status="QUEUED", is_active=True, page_count=0, excerpts=[], warnings=[],
        usage={"ocr_requests": 0, "cloud_ocr_requests": 0, "estimated_cost_cny": "0", "cost_status": "NOT_REQUESTED", "billing_is_actual": False},
        progress=practice.progress("QUEUED", "参考题等待解析；仅用于题型与难度，不加入授课范围", current=0, total=1))
    db.add(row)
    db.flush()
    return view(row)


def get_reference(db, principal, reference_id, write=False):
    row = db.get(PracticeReference, reference_id)
    if row is None:
        raise HTTPException(404, "Reference not found")
    require_course_access(db, row.course_id, principal, write=write)
    if write:
        row = db.scalar(select(PracticeReference).where(PracticeReference.id == reference_id)
                        .with_for_update().execution_options(populate_existing=True))
    return row


def archive(db, principal, reference_id, body):
    row = get_reference(db, principal, reference_id, write=True)
    if row.archive_key:
        if row.archive_key != body.idempotency_key:
            raise HTTPException(409, "PRACTICE_IDEMPOTENCY_CONFLICT")
        return view(row)
    row.is_active, row.archive_key = False, body.idempotency_key
    if row.status in ("QUEUED", "RUNNING"):
        row.status, row.error_code = "FAILED", "PRACTICE_REFERENCE_ARCHIVED"
        row.lease_owner, row.lease_expires_at = None, None
    row.progress = practice.progress("ARCHIVED", "参考题已停用；已发出的 OCR 请求可能仍消耗 API 额度", row.progress)
    db.flush()
    return view(row)


def style_snapshot(db, course_id, reference_ids):
    """Bounded context and fingerprint, never a source of Topic scope claims."""
    results, fingerprints, remaining = [], [], 9000
    for reference_id in sorted(reference_ids, key=str):
        row = db.get(PracticeReference, reference_id)
        if not row or row.course_id != course_id:
            raise HTTPException(404, "PRACTICE_REFERENCE_NOT_FOUND")
        if not row.is_active or row.status != "SUCCEEDED" or not row.content_hash:
            raise HTTPException(409, "PRACTICE_REFERENCE_NOT_READY")
        excerpts, local_remaining = [], min(3000, remaining)
        # Spread excerpts across the paper so a cover page does not consume all style context.
        count = min(6, len(row.excerpts))
        indices = sorted({round(index * (len(row.excerpts) - 1) / max(1, count - 1)) for index in range(count)})
        for index in indices:
            item = row.excerpts[index]
            if local_remaining <= 0:
                break
            text = item["text"][:min(500, local_remaining)]
            excerpts.append(dict(item, text=text))
            local_remaining -= len(text)
            remaining -= len(text)
        if not excerpts:
            raise HTTPException(409, "PRACTICE_REFERENCE_EMPTY")
        results.append({"id": str(row.id), "filename": row.filename, "kind": row.kind,
            "sha256": row.sha256, "page_count": row.page_count, "excerpts": excerpts})
        fingerprints.append((str(row.id), row.sha256, row.content_hash, row.kind, row.status, row.is_active))
    return practice.digest(fingerprints), results


class ReferenceLeaseLost(Exception):
    code = "PRACTICE_REFERENCE_INACTIVE"


class ReferenceBudgetExceeded(Exception):
    code = "PRACTICE_REFERENCE_OCR_LIMIT"


def locked_reference(db, reference_id):
    course_id = db.scalar(select(PracticeReference.course_id).where(PracticeReference.id == reference_id))
    if course_id:
        db.scalar(select(Course).where(Course.id == course_id).with_for_update())
    return db.scalar(select(PracticeReference).where(PracticeReference.id == reference_id).with_for_update()
                     .execution_options(populate_existing=True))


def valid(db, row, owner):
    if (not row or not row.is_active or row.status != "RUNNING" or row.lease_owner != owner
            or row.lease_expires_at <= practice.now()):
        raise ReferenceLeaseLost()
    course = db.get(Course, row.course_id)
    user = db.get(AccountUser, row.creator_id) if row.creator_id else None
    if (not course or course.archived or (row.creator_id and
            (not user or not user.active or course.owner_id != row.creator_id))):
        raise ReferenceLeaseLost()


def claim_reference_task():
    with practice.SessionLocal.begin() as db:
        for row in db.scalars(select(PracticeReference).where(PracticeReference.status == "RUNNING",
                PracticeReference.lease_expires_at <= practice.now()).with_for_update(skip_locked=True)):
            row.status, row.error_code = "FAILED", "PRACTICE_REFERENCE_INTERRUPTED_NO_RETRY"
            row.lease_owner, row.lease_expires_at = None, None
            row.progress = practice.progress("FAILED", "解析中断，未自动重复 OCR", row.progress)
        row = db.scalar(select(PracticeReference).where(PracticeReference.status == "QUEUED", PracticeReference.is_active.is_(True))
                        .order_by(PracticeReference.created_at, PracticeReference.id).with_for_update(skip_locked=True).limit(1))
        if row is None:
            return None
        row.status, row.lease_owner = "RUNNING", uuid4()
        row.lease_expires_at = practice.now() + timedelta(seconds=practice.LEASE_SECONDS)
        row.progress = practice.progress("PARSING", "读取参考题；不会更新课程考纲或知识点", row.progress)
        db.flush()
        return row.id, row.lease_owner


def update_reference(reference_id, owner, *, stage=None, message="", current=None, total=None, unit=None, paid=False, ocr_request=False):
    with practice.SessionLocal.begin() as db:
        row = locked_reference(db, reference_id)
        valid(db, row, owner)
        if ocr_request:
            count = row.usage.get("ocr_requests", 0)
            if count >= REFERENCE_MAX_OCR:
                raise ReferenceBudgetExceeded()
            cloud_count = row.usage.get("cloud_ocr_requests", 0) + int(paid)
            row.usage = {"ocr_requests": count + 1, "cloud_ocr_requests": cloud_count,
                         "estimated_cost_cny": None if cloud_count else "0",
                         "cost_status": "UNKNOWN" if cloud_count else "LOCAL_ONLY", "billing_is_actual": False,
                         "note": "云 OCR 费用请以供应商账单为准。" if cloud_count else "使用本地 OCR，不产生模型 API 费用。"}
        if stage:
            row.progress = practice.progress(stage, message, row.progress, current, total)
        if total and unit in ("页", "幻灯片", "张"):
            row.page_count = max(row.page_count, total)
        row.lease_expires_at = practice.now() + timedelta(seconds=practice.LEASE_SECONDS)


def heartbeat(reference_id, owner, stop):
    while not stop.wait(10):
        try:
            update_reference(reference_id, owner)
        except Exception:  # noqa: BLE001 - a failed guard stops permission to publish
            stop.set()
            return


def process_reference_task(reference_id, owner):
    stop, thread = threading.Event(), None
    try:
        with practice.SessionLocal.begin() as db:
            row = db.get(PracticeReference, reference_id)
            valid(db, row, owner)
            path, expected_sha = Path(row.path), row.sha256
        # Verify the retained input before any OCR call; never follow a remote URL.
        import hashlib
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected_sha:
            raise ValueError("Reference file changed")
        cfg = settings.model_copy(update={"max_pages": min(REFERENCE_MAX_PAGES, settings.max_pages), "ocr_max_retries": 0})
        original_ocr = DashScopeOCR(cfg) if cfg.ocr_provider == "dashscope" else TesseractOCR(cfg)
        class GuardedOCR:
            warning_code = getattr(original_ocr, "warning_code", None)
            def read(self, image):
                update_reference(reference_id, owner, ocr_request=True, paid=cfg.ocr_provider == "dashscope")
                return original_ocr.read(image)
        thread = threading.Thread(target=heartbeat, args=(reference_id, owner, stop), daemon=True)
        thread.start()
        parsed = DocumentParser(cfg, ocr=GuardedOCR(), on_progress=lambda **kwargs:
            update_reference(reference_id, owner, **kwargs)).parse(path)
        excerpts, remaining = [], 80000
        for segment in parsed.segments:
            if remaining <= 0:
                break
            if not segment.text.strip() or segment.quality < .55:
                continue
            text = segment.text.strip()[:min(4000, remaining)]
            excerpts.append({"text": text, "locator": segment.locator, "method": segment.method, "quality": segment.quality})
            remaining -= len(text)
        if not excerpts:
            raise ValueError("No usable reference content")
        with practice.SessionLocal.begin() as db:
            row = locked_reference(db, reference_id)
            valid(db, row, owner)
            row.excerpts, row.content_hash, row.warnings = excerpts, practice.digest(excerpts), parsed.warnings
            positions = [value for item in excerpts for key, value in item["locator"].items()
                         if key in ("page", "slide") and isinstance(value, int)]
            row.page_count = max([row.page_count, *positions], default=1) or 1
            row.summary = f"已提取 {len(excerpts)} 段可读内容，识别到 {row.page_count} 页/张。仅参考题型、风格与难度，不代表本学期授课或考试范围。"
            row.status, row.error_code = "SUCCEEDED", None
            row.lease_owner, row.lease_expires_at = None, None
            row.progress = practice.progress("COMPLETE", "参考题已就绪，可在出题时选用", row.progress, 1, 1)
    except Exception as exc:  # noqa: BLE001 - terminal queue boundary, no OCR retry
        with practice.SessionLocal.begin() as db:
            row = db.scalar(select(PracticeReference).where(PracticeReference.id == reference_id).with_for_update())
            if row and row.status == "RUNNING" and row.lease_owner == owner:
                row.status, row.error_code = "FAILED", getattr(exc, "code", "PRACTICE_REFERENCE_PARSE_FAILED")
                row.lease_owner, row.lease_expires_at = None, None
                row.progress = practice.progress("FAILED", "参考题解析未完成；未自动重复 OCR，可停用后改用其他资料", row.progress)
        logger.info("Reference parsing stopped for %s (%s)", reference_id, type(exc).__name__)
    finally:
        stop.set()
        if thread:
            thread.join(timeout=2)
