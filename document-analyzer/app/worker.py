"""Durable PostgreSQL job queue with leases and atomic result publication."""

import logging
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, or_, select, update

from app.agent import EmbeddingService, KnowledgeExtractor, make_chunks
from app.config import settings
from app.db import Chunk, Course, Document, DocumentLifecycle, Job, SessionLocal, TopicMention
from app.parsers import AnalysisError, DocumentParser
from app.question_service import lock_course, next_question, sync_analysis_topics
from app.repositories.course_repository import latest_successful_jobs

logger = logging.getLogger(__name__)


def now():
    return datetime.now(UTC)


class LeaseLost(RuntimeError):
    """Stop work without overwriting the job's newer owner or terminal state."""


def progress_payload(stage, current=None, total=None, unit=None, message="", previous=None):
    event = {"stage": stage, "current": current, "total": total, "unit": unit,
             "message": message, "updated_at": now().isoformat()}
    history = (previous or {}).get("events", [])
    return {**event, "events": [*history[-29:], event]}


def update_progress(job_id, owner, *, stage, current=None, total=None, unit=None, message=""):
    """A small committed progress write also gates every subsequent paid request.

    Do not lock Course here: the active-scope predicates are checked in this SQL
    statement, and publication separately follows the Course -> Job lock order.
    An HTTP request already in flight cannot be cancelled by this check.
    """
    active_documents = (
        select(Document.id).join(Course, Course.id == Document.course_id)
        .outerjoin(DocumentLifecycle, DocumentLifecycle.document_id == Document.id)
        .where(Course.archived.is_(False),
               or_(DocumentLifecycle.document_id.is_(None), DocumentLifecycle.is_active.is_(True)))
    )
    with SessionLocal.begin() as db:
        snapshot = db.scalar(select(Job).where(Job.id == job_id).with_for_update())
        if snapshot is None:
            raise LeaseLost("Analysis job no longer exists")
        changed = db.execute(update(Job).where(
            Job.id == job_id, Job.status == "RUNNING", Job.lease_owner == owner,
            Job.lease_expires_at > now(), Job.document_id.in_(active_documents),
        ).values(progress=progress_payload(stage, current, total, unit, message, snapshot.progress)))
        if changed.rowcount != 1:
            raise LeaseLost("Analysis lease or active material scope changed")


def claim_job():
    with SessionLocal.begin() as db:
        # Crashed workers exceeding the retry limit no longer block future analysis.
        exhausted = db.scalars(select(Document.course_id).join(Job, Job.document_id == Document.id)
            .where(Job.status == "RUNNING", Job.lease_expires_at < now(),
                   Job.attempts >= settings.max_job_attempts)
            .distinct().order_by(Document.course_id)).all()
        for course_id in exhausted:
            # Match publication/archive lock order: Course first, then its Jobs.
            lock_course(db, course_id)
            expired = db.scalars(select(Job).where(
                Job.document_id.in_(select(Document.id).where(Document.course_id == course_id)),
                Job.status == "RUNNING", Job.lease_expires_at < now(),
                Job.attempts >= settings.max_job_attempts,
            ).with_for_update()).all()
            for row in expired:
                row.status, row.error_code = "FAILED", "WORKER_RETRY_LIMIT"
                row.progress = progress_payload("FAILED", message="任务中断并达到重试上限", previous=row.progress)
                row.lease_owner = row.lease_expires_at = None
            if expired:
                next_question(db, course_id)
        job = db.scalar(
            select(Job)
            .join(Document, Document.id == Job.document_id)
            .join(Course, Course.id == Document.course_id)
            .outerjoin(DocumentLifecycle, DocumentLifecycle.document_id == Document.id)
            .where(
                Course.archived.is_(False),
                or_(DocumentLifecycle.document_id.is_(None), DocumentLifecycle.is_active.is_(True)),
                or_(
                    Job.status == "QUEUED",
                    (Job.status == "RUNNING") & (Job.lease_expires_at < now()),
                ),
                Job.attempts < settings.max_job_attempts,
            )
            .order_by(Job.created_at)
            .with_for_update(skip_locked=True, of=Job)
            .limit(1)
        )
        if job is None:
            return None
        job.status = "RUNNING"
        job.attempts += 1
        job.lease_owner = uuid.uuid4()
        job.lease_expires_at = now() + timedelta(seconds=settings.lease_seconds)
        job.error_code = None
        job.progress = progress_payload("PARSING", message="任务已认领，正在准备资料", previous=job.progress)
        return job.id, job.lease_owner


def fail_job(job_id, owner, code, warnings):
    """Publish a terminal failure and its next plan atomically, only for the current lease."""
    with SessionLocal.begin() as db:
        snapshot = db.get(Job, job_id)
        if snapshot is None:
            return False
        document = db.get(Document, snapshot.document_id)
        if document is None:
            return False
        course = lock_course(db, document.course_id)
        job = db.scalar(select(Job).where(Job.id == job_id).with_for_update()
                        .execution_options(populate_existing=True))
        lifecycle = db.get(DocumentLifecycle, document.id)
        if (job is None or job.status != "RUNNING" or job.lease_owner != owner
                or job.lease_expires_at <= now() or course.archived
                or (lifecycle is not None and not lifecycle.is_active)):
            return False
        job.status, job.error_code, job.warnings = "FAILED", code, warnings
        job.progress = progress_payload("FAILED", message="分析未完成，请查看任务错误提示", previous=job.progress)
        job.lease_owner = job.lease_expires_at = None
        db.flush()
        next_question(db, document.course_id)
        return True


def heartbeat(job_id, owner, stop):
    while not stop.wait(max(1, settings.lease_seconds / 3)):
        try:
            with SessionLocal.begin() as db:
                changed = db.execute(
                    update(Job)
                    .where(
                        Job.id == job_id,
                        Job.status == "RUNNING",
                        Job.lease_owner == owner,
                        Job.lease_expires_at > now(),
                    )
                    .values(lease_expires_at=now() + timedelta(seconds=settings.lease_seconds))
                )
                if not changed.rowcount:
                    return
        except Exception:
            logger.exception("Lease heartbeat failed for %s", job_id)


def process_job(job_id, owner):
    stop = threading.Event()
    parsed_warnings = []
    thread = threading.Thread(target=heartbeat, args=(job_id, owner, stop), daemon=True)
    thread.start()
    def report(**values):
        update_progress(job_id, owner, **values)
    try:
        with SessionLocal() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "RUNNING" or job.lease_owner != owner:
                return
            document = db.get(Document, job.document_id)
            if document is None:
                return
            course = db.get(Course, document.course_id)
            if course is None or course.archived:
                return
        report(stage="PARSING", message="正在读取资料内容")
        parsed = DocumentParser(settings, on_progress=report).parse(Path(document.path))
        parsed_warnings = parsed.warnings
        if not parsed.segments:
            raise AnalysisError("NO_READABLE_TEXT")
        report(stage="CHUNKING", message="正在准备知识点分析片段")
        chunks = make_chunks(parsed, settings)
        result, warnings = KnowledgeExtractor(settings, on_progress=report).extract(
            course.name,
            document.id,
            document.filename,
            chunks,
        )
        # Check even when a provider substitute does not implement callbacks.
        report(stage="EMBEDDING", current=0, total=len(chunks), unit="片段", message="正在准备检索索引")
        vectors = EmbeddingService(settings, on_progress=report).embed_documents([chunk.text for chunk in chunks])
        report(stage="PUBLISHING", message="正在保存结果并规划范围问题")
        # A reclaimed job cannot publish stale results after losing its lease.
        with SessionLocal.begin() as db:
            # All course-level writers acquire locks in the same order: Course then Job.
            locked_course = db.scalar(select(Course).where(Course.id == course.id).with_for_update()
                                      .execution_options(populate_existing=True))
            job = db.scalar(select(Job).where(Job.id == job_id).with_for_update())
            if (locked_course is None or locked_course.archived or job is None
                    or job.status != "RUNNING" or job.lease_owner != owner or job.lease_expires_at <= now()):
                return
            lifecycle = db.get(DocumentLifecycle, document.id)
            if lifecycle is not None and not lifecycle.is_active:
                return
            db.execute(delete(TopicMention).where(TopicMention.job_id == job_id))
            db.execute(delete(Chunk).where(Chunk.job_id == job_id))
            for chunk, vector in zip(chunks, vectors, strict=True):
                db.add(
                    Chunk(
                        id=chunk.id,
                        job_id=job_id,
                        document_id=document.id,
                        course_id=course.id,
                        text=chunk.text,
                        locator={
                            **chunk.locator,
                            "method": chunk.method,
                            "start_char": chunk.start_char,
                            "end_char": chunk.end_char,
                        },
                        embedding=vector,
                        embedding_model=settings.embedding_model,
                    )
                )
            for chapter in result.chapters:
                for topic in chapter.topics:
                    db.add(
                        TopicMention(
                            job_id=job_id,
                            document_id=document.id,
                            chapter=chapter.name,
                            name=topic.name,
                            extraction_confidence=topic.confidence,
                            sources=[source.model_dump(mode="json") for source in topic.source],
                        )
                    )
            job.result = result.model_dump(mode="json")
            job.warnings = parsed.warnings + warnings
            job.status = "SUCCEEDED"
            job.error_code = None
            job.lease_owner = None
            job.lease_expires_at = None
            job.progress = progress_payload("COMPLETE", current=1, total=1, unit="任务", message="分析完成", previous=job.progress)
            db.flush()
            sync_analysis_topics(db, course.id, latest_successful_jobs(course.id))
    except LeaseLost:
        logger.info("Stopped job %s after its lease or active scope changed", job_id)
    except Exception as exc:
        logger.exception("Analysis failed for job %s", job_id)
        code = exc.code if isinstance(exc, AnalysisError) else "ANALYSIS_FAILED"
        fail_job(job_id, owner, code, parsed_warnings)
    finally:
        stop.set()
        thread.join(timeout=5)


def main():
    logging.basicConfig(level=logging.INFO)
    from app.background_planner import planning_loop
    planning_stop = threading.Event()
    planner_thread = threading.Thread(target=planning_loop, args=(planning_stop,), daemon=True,
                                      name="question-planner")
    planner_thread.start()
    from app.practice_service import practice_loop
    practice_thread = threading.Thread(target=practice_loop, args=(planning_stop,), daemon=True,
                                       name="practice-generator")
    practice_thread.start()
    try:
        while True:
            try:
                claimed = claim_job()
                if claimed:
                    process_job(*claimed)
                else:
                    planning_stop.wait(2)
            except KeyboardInterrupt:
                return
            except Exception:
                logger.exception("Worker queue operation failed")
                planning_stop.wait(5)
    finally:
        planning_stop.set()
        planner_thread.join(timeout=5)
        practice_thread.join(timeout=5)


if __name__ == "__main__":
    main()
