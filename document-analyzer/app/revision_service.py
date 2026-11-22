"""User-authorized corrections, aliases and material lifecycle, with version checks."""
from uuid import uuid4

from sqlalchemy import select

from app.agent import normalized
from app.db import (
    Document,
    DocumentLifecycle,
    Job,
    PlannerDecision,
    ScopeCorrection,
    ScopeTopic,
    TopicAlias,
    WorkspaceEvent,
)
from app.discovery import assess_evidence, ensure_discovery
from app.question_agent import AnswerInput, apply_answer, parse_answer
from app.scope_common import ScopeServiceError, assign_state, lock_course, topic_state
from app.scope_audit import record_conflict_transition
from app.scope_engine import next_question, obsolete_questions, sync_analysis_topics
from app.scope_version import touch_scope


def correct_topic(db, body):
    lock_course(db, body.course_id)
    request = body.model_dump(mode="json")
    prior = db.scalar(select(ScopeCorrection).where(ScopeCorrection.course_id == body.course_id,
        ScopeCorrection.idempotency_key == body.idempotency_key))
    if prior:
        if prior.request_payload != request:
            raise ScopeServiceError("Idempotency key already used for a different correction")
        return topic_state_from_snapshot(prior.result_state), True
    row = db.scalar(select(ScopeTopic).where(ScopeTopic.course_id == body.course_id,
        ScopeTopic.id == body.topic_id).with_for_update())
    if row is None:
        raise ScopeServiceError("Topic not found", 404)
    if row.revision != body.expected_revision:
        raise ScopeServiceError("Topic changed; reload before correcting")
    before = topic_state(row)
    meta = ensure_discovery(db, row)
    before_conflict = bool(meta.has_conflict)
    event_id = uuid4()
    supersedes = meta.active_confirmation_id
    if body.action == "REVOKE":
        score = assess_evidence(row.source_refs, meta.score_basis.get("classroom_chapter", False))
        row.status = "UNCERTAIN" if row.source_refs else "UNKNOWN"
        row.teaching_depth, row.confidence = "UNKNOWN", score["confidence"]
        row.revision += 1
        row.retry_after = None
        meta.active_confirmation_id = None
        meta.paused_hash = meta.evidence_hash
    else:
        interpretation = parse_answer(AnswerInput(option=body.option, idempotency_key=body.idempotency_key))
        assign_state(row, apply_answer(before, interpretation))
        meta.active_confirmation_id = event_id
        meta.paused_hash = None
    meta.acknowledged_hash, meta.has_conflict = meta.evidence_hash, False
    record_conflict_transition(db, row, before_conflict, meta,
        "USER_REVOKED" if body.action == "REVOKE" else "USER_CORRECTION", before, event_id)
    meta.confidence_manual = False
    obsolete_questions(db, body.course_id, row.id)
    after = topic_state(row)
    db.add(ScopeCorrection(id=event_id, course_id=body.course_id, topic_id=row.id,
        idempotency_key=body.idempotency_key, supersedes_id=supersedes, request_payload=request,
        previous_state=before.model_dump(mode="json"), result_state=after.model_dump(mode="json")))
    db.flush()
    touch_scope(db, body.course_id)
    next_question(db, body.course_id)
    return after, False


def topic_state_from_snapshot(snapshot):
    from app.question_agent import ScopeTopicState
    return ScopeTopicState.model_validate(snapshot)


def add_alias(db, body, successful_jobs):
    lock_course(db, body.course_id)
    row = db.scalar(select(ScopeTopic).where(ScopeTopic.course_id == body.course_id,
        ScopeTopic.id == body.topic_id).with_for_update())
    if row is None:
        raise ScopeServiceError("Topic not found", 404)
    chapter_key, name_key = normalized(body.chapter or row.chapter), normalized(body.name)
    other = db.scalar(select(ScopeTopic).where(ScopeTopic.course_id == body.course_id,
        ScopeTopic.chapter_key == chapter_key, ScopeTopic.name_key == name_key))
    if other and other.id != row.id:
        raise ScopeServiceError("Alias is an existing independent Topic; review granularity before merging")
    alias = db.scalar(select(TopicAlias).where(TopicAlias.course_id == body.course_id,
        TopicAlias.chapter_key == chapter_key, TopicAlias.alias_key == name_key))
    if alias and alias.topic_id != row.id:
        raise ScopeServiceError("Alias already belongs to another Topic")
    if not alias:
        db.add(TopicAlias(course_id=body.course_id, topic_id=row.id, name=body.name,
            alias_key=name_key, chapter_key=chapter_key))
        db.flush()
        touch_scope(db, body.course_id)
        sync_analysis_topics(db, body.course_id, successful_jobs)
    return {"topic_id": row.id, "alias": body.name}


def update_document(db, document_id, body, successful_jobs, *, replan=True):
    lock_course(db, body.course_id)
    row = db.scalar(select(Document).where(Document.id == document_id,
        Document.course_id == body.course_id).with_for_update())
    if row is None:
        raise ScopeServiceError("Document not found", 404)
    life = db.get(DocumentLifecycle, row.id)
    if life is None:
        life = DocumentLifecycle(document_id=row.id, is_active=True, revision=0)
        db.add(life)
    if body.expected_revision is not None and life.revision != body.expected_revision:
        raise ScopeServiceError("Document changed; reload before updating")
    before = {"source_type": row.source_type, "is_active": life.is_active,
              "revision": life.revision}
    changed = False
    if body.source_type is not None and row.source_type != body.source_type:
        row.source_type, changed = body.source_type, True
    if body.is_active is not None and life.is_active != body.is_active:
        life.is_active, changed = body.is_active, True
        if not life.is_active:
            for job in db.scalars(select(Job).where(Job.document_id == row.id,
                Job.status.in_(["QUEUED", "RUNNING"]))):
                job.status, job.error_code, job.lease_owner = "FAILED", "DOCUMENT_ARCHIVED", None
                job.lease_expires_at = None
    if changed:
        life.revision += 1
        after = {"source_type": row.source_type, "is_active": life.is_active,
                 "revision": life.revision}
        if before["is_active"] != after["is_active"]:
            title = "恢复资料" if life.is_active else "归档资料"
        else:
            title = "修改资料来源"
        db.add(WorkspaceEvent(course_id=body.course_id, kind="MATERIAL", title=title,
                             detail={"document_id": str(row.id), "filename": row.filename,
                                     "before": before, "after": after}))
        db.flush()
        touch_scope(db, body.course_id)
        if replan:
            sync_analysis_topics(db, body.course_id, successful_jobs)
    return {"document_id": row.id, "source_type": row.source_type,
            "is_active": life.is_active, "revision": life.revision}
