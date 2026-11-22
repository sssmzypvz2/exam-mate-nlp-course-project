"""Use cases for the five public endpoints; no SQL in routers or this module."""

from contextlib import contextmanager
from datetime import UTC, datetime

from app.api.schemas import (
    AnalyzeResponse,
    AnswerResponse,
    CorrectionResponse,
    Coverage,
    DocumentProgress,
    QuestionsResponse,
    SyllabusChapter,
    SyllabusResponse,
    SyllabusTopic,
    ScopeProgress,
    QuestionBatchMetadata,
    UploadResponse,
)
from app.config import settings
from app.question_agent import AnswerInput
from app.question_schemas import QuestionEnvelope
from app.question_service import ScopeServiceError, answer_question, next_question, topic_state
from app.repositories.course_repository import CourseRepository, latest_successful_jobs
from app.revision_service import add_alias, correct_topic, update_document
from app.schemas import JobOut
from app.scope_version import touch_scope


@contextmanager
def transaction(db):
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def job_output(job):
    return JobOut(
        id=job.id,
        document_id=job.document_id,
        status=job.status,
        attempts=job.attempts,
        warnings=job.warnings,
        error_code=job.error_code,
        progress=getattr(job, "progress", None),
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


class CourseBackendService:
    def __init__(self, db, repository=None, cfg=None, principal=None):
        self.db = db
        self.repo = repository or CourseRepository(db)
        self.cfg = cfg or settings
        self.principal = principal

    def check_course_access(self, course_id, write=False):
        if self.principal is not None:
            from app.security import require_course_access
            return require_course_access(self.db, course_id, self.principal, write)

    def register_upload(self, stored, course_id, course_name, source_type="UNKNOWN", supersedes_id=None):
        with transaction(self.db):
            if course_id is not None:
                self.check_course_access(course_id, write=True)
            if supersedes_id is not None and course_id is None:
                raise ScopeServiceError("Replacing a document requires course_id", 422)
            if course_id is None:
                if self.principal is not None:
                    from app.workspace_limits import check_course_capacity
                    check_course_capacity(self.db, self.principal, self.cfg)
                name = (course_name or "未命名课程").strip()
                if not name or len(name) > 200:
                    raise ScopeServiceError("Course name must contain 1 to 200 characters", 422)
                course = self.repo.create_course(name)
                if self.principal is not None:
                    course.owner_id = self.principal.user_id
            else:
                course = self.repo.lock_course(course_id)
                if course_name is not None and course_name.strip() != course.name:
                    raise ScopeServiceError("course_name does not match course_id", 422)
                self.repo.ensure_scope(course.id)
            existing = self.repo.find_document(course.id, stored.sha256)
            if existing is None and self.principal is not None and not self.principal.trusted_service:
                from sqlalchemy import func, select
                from fastapi import HTTPException
                from app.db import Document
                count = self.db.scalar(select(func.count()).select_from(Document).where(Document.course_id == course.id))
                if count >= self.cfg.max_documents_per_course:
                    raise HTTPException(409, "Document capacity reached for this course")
            refresh_evidence = False
            if supersedes_id is not None:
                if existing and existing.id == supersedes_id:
                    raise ScopeServiceError("The replacement is identical; update metadata instead")
                from app.api.schemas import DocumentUpdate
                update_document(self.db, supersedes_id, DocumentUpdate(course_id=course.id, is_active=False),
                                latest_successful_jobs(course.id), replan=False)
                refresh_evidence = True
            if existing:
                from app.api.schemas import DocumentUpdate
                # An explicit known classification updates a duplicate. The default UNKNOWN
                # on older clients must not erase an existing user-provided classification.
                life = self.repo.document_lifecycle(existing.id)
                source_change = source_type != "UNKNOWN" and source_type != existing.source_type
                inactive = life is not None and not life.is_active
                if source_change or inactive:
                    update_document(self.db, existing.id, DocumentUpdate(
                        course_id=course.id,
                        source_type=source_type if source_change else None,
                        is_active=True if inactive else None,
                    ), latest_successful_jobs(course.id), replan=False)
                    refresh_evidence = True
                    if inactive:
                        record = self.repo.ensure_scope(course.id)
                        record.material_completeness = "UNKNOWN"
                job = self.repo.latest_job(existing.id)
                result = UploadResponse(
                    course_id=course.id,
                    document_id=existing.id,
                    filename=existing.filename,
                    duplicate=True,
                    analysis_state=job.status if job else "UPLOADED",
                )
            else:
                document = self.repo.insert_document(course.id, stored, source_type, supersedes_id)
                record = self.repo.ensure_scope(course.id)
                if record.material_completeness == "COMPLETE":
                    record.material_completeness = "UNKNOWN"
                touch_scope(self.db, course.id)
                result = UploadResponse(
                    course_id=course.id,
                    document_id=document.id,
                    filename=document.filename,
                    duplicate=False,
                    analysis_state="UPLOADED",
                )
                # Keep the blob if commit outcome is ambiguous; orphan cleanup can run later.
                stored.retained = True
            if refresh_evidence:
                self.repo.synchronize_successful_analyses(course.id)
            else:
                next_question(self.db, course.id)
        return result

    def analyze(self, body):
        with transaction(self.db):
            self.check_course_access(body.course_id, write=True)
            self.repo.lock_course(body.course_id)
            record = self.repo.ensure_scope(body.course_id)
            documents = self.repo.list_documents(body.course_id, body.document_ids, lock=True)
            if not documents:
                raise ScopeServiceError("Upload at least one document before analysis", 409)
            if (
                body.material_completeness is not None
                and record.material_completeness != body.material_completeness
            ):
                record.material_completeness = body.material_completeness
                touch_scope(self.db, body.course_id)
            jobs = []
            for document in documents:
                job = self.repo.active_job(document.id)
                if job is None:
                    latest = self.repo.latest_job(document.id)
                    if latest and latest.status == "SUCCEEDED" and not body.force:
                        job = latest
                    else:
                        job = self.repo.insert_job(document.id)
                jobs.append(job_output(job))
            if any(job.status == "SUCCEEDED" for job in jobs):
                # Also imports successful analyses produced before automatic synchronization existed.
                self.repo.synchronize_successful_analyses(body.course_id)
            response = AnalyzeResponse(course_id=body.course_id, jobs=jobs)
            next_question(self.db, body.course_id)
        return response

    def document_progress(self, course_id):
        return [
            DocumentProgress(
                document_id=document.id,
                filename=document.filename,
                latest_job=job_output(job) if (job := self.repo.latest_job(document.id)) else None,
                source_type=document.source_type,
                revision=life.revision if (life := self.repo.document_lifecycle(document.id)) else 0,
            )
            for document in self.repo.list_documents(course_id)
        ]

    def syllabus(self, course_id):
        with transaction(self.db):
            self.check_course_access(course_id)
            course = self.repo.lock_course(course_id)
            record = self.repo.get_scope(course_id)
            topics = self.repo.list_topics(course_id)
            progress = self.document_progress(course_id)
            discoveries = {row.id: self.repo.discovery(row.id) for row in topics}
            from app.range_scope import scope_assessments
            assessments, claims, range_progress = scope_assessments(self.db, course_id, topics, discoveries)
            response = self.build_syllabus(course, record, topics, progress,
                                          discoveries, assessments, claims, range_progress)
        return response

    @staticmethod
    def build_syllabus(course, record, topics, progress, discoveries=None, assessments=None, claims=None, range_progress=None):
        grouped = {}
        unresolved = []
        for row in topics:
            state = topic_state(row)
            meta = (discoveries or {}).get(row.id)
            if state.status in ("UNKNOWN", "UNCERTAIN") or (meta and meta.has_conflict):
                unresolved.append(state.id)
            _name, items = grouped.setdefault(row.chapter_key, (row.chapter, []))
            items.append(
                SyllabusTopic(
                    id=state.id,
                    name=state.name,
                    standard_name=state.name,
                    importance=state.importance,
                    confidence=state.confidence,
                    status=state.status.value,
                    teaching_depth=state.teaching_depth.value,
                    revision=state.revision,
                    retry_after=state.retry_after,
                    source=row.source_refs,
                    has_conflict=meta.has_conflict if meta else False,
                    uncertainty_reasons=meta.uncertainty_reasons if meta else [],
                    score_basis=meta.score_basis if meta else {},
                    active_confirmation_id=meta.active_confirmation_id if meta else None,
                    needs_materials=bool(meta and meta.paused_hash == meta.evidence_hash),
                    scope_assessment=(assessments or {}).get(str(row.id)),
                )
            )
        chapters = []
        for name, items in grouped.values():
            counts = {
                status: sum(item.status == status for item in items)
                for status in ("CONFIRMED", "NOT_COVERED", "UNKNOWN", "UNCERTAIN")
            }
            chapters.append(
                SyllabusChapter(
                    name=name,
                    topics=items,
                    coverage=Coverage(
                        candidate_count=len(items),
                        confirmed_count=counts["CONFIRMED"],
                        not_covered_count=counts["NOT_COVERED"],
                        unknown_count=counts["UNKNOWN"],
                        uncertain_count=counts["UNCERTAIN"],
                        resolved_ratio=(counts["CONFIRMED"] + counts["NOT_COVERED"]
                            - sum(item.has_conflict and item.status in ("CONFIRMED", "NOT_COVERED") for item in items)) / len(items),
                        conflict_count=sum(item.has_conflict for item in items),
                    ),
                )
            )
        completeness = record.material_completeness if record else "UNKNOWN"
        analyzed = bool(progress) and all(
            item.latest_job
            and item.latest_job.status == "SUCCEEDED"
            and not item.latest_job.warnings
            for item in progress
        )
        complete = bool(topics) and not unresolved and completeness == "COMPLETE" and analyzed
        return SyllabusResponse(
            course_id=course.id,
            course=course.name,
            revision=record.revision if record else 0,
            material_completeness=completeness,
            completion_status="COMPLETE" if complete else "PARTIAL",
            completion_basis="IDENTIFIED_CANDIDATE_TOPICS",
            exam_scope_status="UNKNOWN",
            chapters=chapters,
            unresolved_topic_ids=unresolved,
            documents=progress,
            scope_claims=claims or [],
            scope_progress=ScopeProgress(candidate_count=len(topics), resolved_count=len(topics) - len(unresolved),
                unresolved_count=len(unresolved), conflict_count=sum(bool((discoveries or {}).get(row.id)
                    and discoveries[row.id].has_conflict) for row in topics),
                resolved_ratio=(len(topics) - len(unresolved)) / len(topics) if topics else None,
                certainty_ratio=sum(0 if ((discoveries or {}).get(row.id) and discoveries[row.id].has_conflict)
                    else row.confidence for row in topics) / len(topics) if topics else None,
                **(range_progress or {})),
        )

    def questions(self, course_id):
        self.check_course_access(course_id)
        with transaction(self.db):
            self.repo.lock_course(course_id)
            record = self.repo.get_scope(course_id)
            revision = record.revision if record else 0
            progress = self.document_progress(course_id)
            plan = self.repo.plan(course_id)
            if plan is not None:
                pending = self.repo.pending_question(course_id) if plan.question_id else None
                context = self.repo.context(pending.id) if pending else None
                reasons = {"WAIT_ANALYSIS": "ANALYSIS_PENDING", "REQUEST_ANALYSIS": "ANALYSIS_REQUIRED",
                    "ANALYSIS_FAILED": "ANALYSIS_FAILED",
                    "WAIT_COOLDOWN": "COOLDOWN", "ZERO_PRIORITY": "ZERO_PRIORITY",
                    "REQUEST_SOURCE_CONTEXT": "SOURCE_CONTEXT", "REQUEST_MATERIAL": "NEEDS_MATERIAL",
                    "FINALIZE_PARTIAL": "QUESTION_BUDGET", "FINALIZE": "CURRENT_TOPICS_RESOLVED",
                    "PAUSED": "PAUSED", "PLANNING": "PLANNING", "PLANNING_FAILED": "PLANNING_FAILED"}
                reasons["SCOPE_OUTLINE_READY"] = "SCOPE_OUTLINE_READY"
                result = QuestionsResponse(course_id=course_id, revision=revision,
                    question=QuestionEnvelope(id=pending.id, priority=pending.priority, payload=pending.payload,
                        kind=context.kind if context else "ASK_TOPIC", reason=context.reason if context else "",
                        selection_method=context.selection_method if context else "RULE",
                        expected_information_gain=context.expected_information_gain if context else None) if pending else None,
                    reason="PAUSED" if plan.session_paused else "AWAITING_ANSWER" if pending else reasons.get(plan.action, "PLANNING_REQUIRED"),
                    plan_action=plan.action, plan_reason=plan.reason, session_paused=plan.session_paused)
                if context and context.batch_id:
                    from app.db import QuestionBatch
                    batch = self.db.get(QuestionBatch, context.batch_id)
                    if batch:
                        result.question_batch = QuestionBatchMetadata(batch_id=batch.id, position=context.batch_position,
                            total=len(batch.questions), remaining=sum(item.get("status") == "READY"
                                for item in batch.questions[batch.cursor:]))
            elif any(
                item.latest_job and item.latest_job.status in ("QUEUED", "RUNNING")
                for item in progress
            ):
                result = QuestionsResponse(
                    course_id=course_id, revision=revision, question=None, reason="ANALYSIS_PENDING"
                )
            else:
                pending = None  # GET is read-only; event handlers/POST /plan persist decisions.
                if pending:
                    result = QuestionsResponse(
                        course_id=course_id,
                        revision=revision,
                        question=QuestionEnvelope(
                            id=pending.id, priority=pending.priority, payload=pending.payload
                        ),
                        reason="AWAITING_ANSWER",
                    )
                else:
                    topics = self.repo.list_topics(course_id)
                    if not topics:
                        if any(item.latest_job is None for item in progress):
                            reason = "ANALYSIS_REQUIRED"
                        elif any(
                            item.latest_job and item.latest_job.status == "FAILED"
                            for item in progress
                        ):
                            reason = "ANALYSIS_FAILED"
                        else:
                            reason = "NO_TOPICS"
                    elif any(row.status in ("UNKNOWN", "UNCERTAIN") for row in topics):
                        at = datetime.now(UTC)
                        reason = (
                            "COOLDOWN"
                            if any(row.retry_after and row.retry_after > at for row in topics)
                            else "PLANNING_REQUIRED"
                        )
                    else:
                        reason = "CURRENT_TOPICS_RESOLVED"
                    result = QuestionsResponse(
                        course_id=course_id, revision=revision, question=None, reason=reason
                    )
        return result

    def answer(self, body):
        with transaction(self.db):
            self.check_course_access(body.course_id, write=True)
            parsed = AnswerInput(
                option=body.option, text=body.text, idempotency_key=body.idempotency_key,
                selected_topic_ids=body.selected_topic_ids,
                topic_answers=body.topic_answers,
                scope_answer=body.scope_answer,
            )
            result = answer_question(
                self.db,
                body.course_id,
                body.question_id,
                parsed,
                self.cfg.question_cooldown_seconds,
            )
            record = self.repo.get_scope(body.course_id)
            response = AnswerResponse(
                course_id=body.course_id,
                revision=record.revision if record else 0,
                question_id=result.question_id,
                topic=result.topic,
                idempotent_replay=result.idempotent_replay,
                topics=result.topics or [result.topic],
            )
        return response

    def task(self, job_id):
        if self.principal is not None:
            from app.security import require_job_access
            require_job_access(self.db, job_id, self.principal)
        return job_output(self.repo.get_job(job_id))

    def correction(self, body):
        with transaction(self.db):
            self.check_course_access(body.course_id, write=True)
            state, replay = correct_topic(self.db, body)
            record = self.repo.get_scope(body.course_id)
            result = CorrectionResponse(course_id=body.course_id, revision=record.revision if record else 0,
                                        topic=state, idempotent_replay=replay)
        return result

    def document_update(self, document_id, body):
        with transaction(self.db):
            self.check_course_access(body.course_id, write=True)
            result = update_document(self.db, document_id, body, latest_successful_jobs(body.course_id))
        return result

    def alias(self, body):
        with transaction(self.db):
            self.check_course_access(body.course_id, write=True)
            result = add_alias(self.db, body, latest_successful_jobs(body.course_id))
        return result

    def plan(self, course_id):
        with transaction(self.db):
            self.check_course_access(course_id, write=True)
            self.repo.lock_course(course_id)
            self.repo.synchronize_successful_analyses(course_id)
            next_question(self.db, course_id)
        return self.questions(course_id)

    def change_scope_claim(self, claim_id, body, *, revoke=False):
        from app.api.schemas import ScopeClaimActionResponse
        from app.range_scope import change_claim
        with transaction(self.db):
            self.check_course_access(body.course_id, write=True)
            claim, replay = change_claim(self.db, body.course_id, claim_id, body, revoke=revoke)
        return ScopeClaimActionResponse(claim=claim, idempotent_replay=replay)

    def continue_details(self, course_id):
        from app.range_scope import session
        with transaction(self.db):
            self.check_course_access(course_id, write=True)
            self.repo.lock_course(course_id)
            pending = self.repo.pending_question(course_id)
            context = self.repo.context(pending.id) if pending else None
            if context and context.kind == "ASK_SCOPE":
                raise ScopeServiceError("Answer or pause the current scope question before continuing details")
            session(self.db, course_id).detail_mode = True
            from app.db import QuestionPlanningTask
            task = self.db.get(QuestionPlanningTask, course_id)
            if task and task.payload.get("mode") == "RANGE":
                task.status, task.lease_owner, task.lease_expires_at = "STALE", None, None
            next_question(self.db, course_id)
        return self.questions(course_id)

    def pause(self, course_id, paused=True):
        from app.scope_engine import set_session_paused
        with transaction(self.db):
            self.check_course_access(course_id, write=True)
            set_session_paused(self.db, course_id, paused)
        return self.questions(course_id)
