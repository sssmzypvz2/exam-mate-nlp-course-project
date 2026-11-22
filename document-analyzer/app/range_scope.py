"""Evidence-bounded range claims, separate from explicit topic confirmations.

Units and claims are persistent snapshots. An outline answer creates an overlay;
it never writes a member topic's status, confidence, revision or retry metadata.
"""

import hashlib
import json
from uuid import UUID, uuid4

from sqlalchemy import select

from app.config import settings
from app.db import (
    Document,
    Job,
    PlannerDecision,
    QuestionBatch,
    QuestionContext,
    QuestionPlanningTask,
    RangeSession,
    ScopeAnswer,
    ScopeClaim,
    ScopeClaimEvent,
    ScopeQuestion,
    ScopeTopic,
    ScopeUnit,
)
from app.discovery import CLASSROOM_TYPES, STRONG_ROLES, evidence_fingerprint
from app.question_agent import OPTIONS, QuestionPayload
from app.scope_common import AnswerResult, ScopeServiceError, lock_course, topic_state
from app.scope_version import touch_scope


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def session(db, course_id):
    row = db.get(RangeSession, course_id)
    if row is None:
        row = RangeSession(course_id=course_id, detail_mode=False, critical_questions_asked=0,
                           scope_queue=[], diagnostics=[], policy_version=0)
        db.add(row)
        db.flush()
    return row


def sync_scope_units(db, course_id):
    """Called only on write events. Stable evidence produces the same unit hash."""
    from app.scope_engine import active_documents
    documents = active_documents(db, course_id)
    topics = db.scalars(select(ScopeTopic).where(ScopeTopic.course_id == course_id)).all()
    groups = {}
    for row in topics:
        for doc in documents.values():
            if doc.source_type not in CLASSROOM_TYPES:
                continue
            if any(source.get("document_id") == str(doc.id) and source.get("content_role") == "EXPLICIT_SKIP"
                   and source.get("extraction_quality", .95) >= .55
                   for source in row.source_refs):
                continue
            sources = [source for source in row.source_refs
                if source.get("document_id") == str(doc.id)
                and source.get("content_role") in STRONG_ROLES
                and source.get("extraction_quality", .95) >= .55]
            if sources:
                groups.setdefault((doc.id, row.chapter_key), {"doc": doc, "chapter": row.chapter, "members": []})["members"].append((row, sources))
    existing = db.scalars(select(ScopeUnit).where(ScopeUnit.course_id == course_id)).all()
    previous_active = {unit.id for unit in existing if unit.is_active}
    by_key = {(unit.document_id, unit.chapter_key, unit.unit_hash): unit for unit in existing}
    active = set()
    for (document_id, chapter_key), group in groups.items():
        members = sorted(group["members"], key=lambda value: str(value[0].id))
        # Storage chunk IDs, topic decisions and revisions are deliberately absent.
        fingerprint = _hash({"document_id": str(document_id), "sha256": group["doc"].sha256,
            "source_type": group["doc"].source_type, "chapter": chapter_key,
            "members": [(str(row.id), row.name_key, evidence_fingerprint(sources), evidence_fingerprint(row.source_refs))
                        for row, sources in members]})
        unit = by_key.get((document_id, chapter_key, fingerprint))
        if unit is None:
            locators = {}
            kinds = set()
            for row, sources in members:
                found = []
                for source in sources:
                    for kind in ("slide", "page"):
                        position = source.get(kind)
                        if isinstance(position, int) and not isinstance(position, bool) and position > 0:
                            found.append({"kind": kind, "position": position})
                            kinds.add(kind)
                            break
                locators[str(row.id)] = found
            kind = next(iter(kinds)) if len(kinds) == 1 else None
            positions = [item["position"] for values in locators.values() for item in values if item["kind"] == kind]
            chapter = group["chapter"]
            label = group["doc"].filename if chapter_key in ("", "unknown", "未识别章节", "未知章节") else f"{chapter} · {group['doc'].filename}"
            unit = ScopeUnit(id=uuid4(), course_id=course_id, document_id=document_id,
                label=label[:500], chapter=chapter, chapter_key=chapter_key, unit_hash=fingerprint,
                member_topic_ids=[str(row.id) for row, _sources in members], member_locators=locators,
                locator_kind=kind, start=min(positions) if positions else None,
                end=max(positions) if positions else None, is_active=True)
            db.add(unit)
            existing.append(unit)
        unit.is_active = True
        active.add(unit.id)
    for unit in existing:
        if unit.id not in active:
            unit.is_active = False
    for claim in db.scalars(select(ScopeClaim).where(ScopeClaim.course_id == course_id, ScopeClaim.status == "ACTIVE")):
        if claim.unit_id not in active:
            claim.status = "STALE"
            db.add(ScopeClaimEvent(course_id=course_id, claim_id=claim.id, action="STALE",
                request_payload={"reason": "EVIDENCE_CHANGED"}, result_payload={"status": "STALE"}))
    state = db.get(RangeSession, course_id)
    if state and previous_active != active:
        state.critical_questions_asked = 0  # A genuine new evidence stage, not a leaf answer.
    db.flush()
    return [unit for unit in existing if unit.is_active]


def _active_claims(db, course_id):
    return {row.unit_id: row for row in db.scalars(select(ScopeClaim).where(
        ScopeClaim.course_id == course_id, ScopeClaim.status == "ACTIVE")).all()}


def _analyzing_documents(db, course_id):
    return set(db.scalars(select(Job.document_id).join(Document, Document.id == Job.document_id).where(
        Document.course_id == course_id, Job.status.in_(["QUEUED", "RUNNING"]))).all())


def _target(unit):
    return {"unit_id": str(unit.id), "label": unit.label,
        "summary": f"本范围包含 {len(unit.member_topic_ids)} 个有课堂内容支持的候选；整体回答仅形成范围推定，逐项决定保留。",
        "document_id": str(unit.document_id), "chapter": unit.chapter,
        "member_count": len(unit.member_topic_ids), "member_topic_ids": unit.member_topic_ids,
        "locator_kind": unit.locator_kind, "start": unit.start, "end": unit.end}


def build_scope_options(db, course_id):
    claims = _active_claims(db, course_id)
    analyzing = _analyzing_documents(db, course_id)
    rows = db.scalars(select(ScopeUnit).where(ScopeUnit.course_id == course_id, ScopeUnit.is_active.is_(True))
                      .order_by(ScopeUnit.label, ScopeUnit.id)).all()
    topics = {str(row.id): row for row in db.scalars(select(ScopeTopic).where(ScopeTopic.course_id == course_id))}
    options = []
    for unit in rows:
        unresolved = [topics[value] for value in unit.member_topic_ids
                      if value in topics and topics[value].status in ("UNKNOWN", "UNCERTAIN")]
        if unit.id in claims or unit.document_id in analyzing or not unresolved:
            continue
        options.append(_target(unit) | {"unit_hash": unit.unit_hash,
            "representative_topics": [row.name for row in unresolved[:4]],
            "estimated_uncertainty_reduction": sum(max(0, .85 - row.confidence) for row in unresolved),
            "base_priority_sum": sum(row.importance * (1 - row.confidence) for row in unresolved)})
    return options


def range_snapshot(db, course_id):
    from app.scope_engine import planning_snapshot
    base, revision = planning_snapshot(db, course_id)
    state = db.get(RangeSession, course_id)
    units = db.scalars(select(ScopeUnit).where(ScopeUnit.course_id == course_id, ScopeUnit.is_active.is_(True))).all()
    claims = db.scalars(select(ScopeClaim).where(ScopeClaim.course_id == course_id)).all()
    return _hash({"base": base, "detail_mode": state.detail_mode if state else False,
        "units": sorted((str(row.id), row.unit_hash) for row in units),
        "claims": sorted((str(row.id), row.status) for row in claims)}), revision


def publish_scope_question(db, course_id, unit, choice=None):
    from app.scope_engine import _save_plan
    choice = choice or {}
    if not unit.is_active or unit.course_id != course_id or unit.id in _active_claims(db, course_id):
        raise ScopeServiceError("Scope unit is stale or already answered")
    anchor = db.get(ScopeTopic, UUID(unit.member_topic_ids[0]))
    if anchor is None or anchor.course_id != course_id:
        raise ScopeServiceError("Scope anchor not found", 404)
    wording = choice.get("question") or f"对于“{unit.label}”这一范围，老师整体讲到了哪里？可说明全部、部分、未讲或记不清。"
    payload = QuestionPayload(question=wording[:2000], options=OPTIONS.copy(), related_topics=[anchor.id],
        topic_summaries=[{"id": anchor.id, "name": anchor.name, "chapter": anchor.chapter}], scope_target=_target(unit))
    question = ScopeQuestion(id=uuid4(), course_id=course_id, topic_id=anchor.id,
        topic_revision=anchor.revision, priority=1, payload=payload.model_dump(mode="json"), status="OPEN")
    db.add(question)
    db.flush()
    reason = choice.get("reason") or "先定位有真实课堂资料支持的章节或课件范围，不逐个确认其所有成员。"
    db.add(QuestionContext(question_id=question.id, kind="ASK_SCOPE", reason=reason,
        evidence_hash=unit.unit_hash, topic_revisions={}, evidence_hashes={},
        selection_method=choice.get("selection_method", "RULE_FALLBACK"),
        expected_information_gain=choice.get("expected_information_gain")))
    plan = _save_plan(db, course_id, "ASK_SCOPE", reason, question)
    plan.questions_asked += 1
    db.flush()
    return question


def save_scope_queue(db, course_id, choices, diagnostics=None, *, expected_snapshot_hash=None):
    course = lock_course(db, course_id)
    plan = db.get(PlannerDecision, course_id)
    state = session(db, course_id)
    if course.archived or (plan and plan.session_paused) or state.detail_mode:
        raise ScopeServiceError("Range planning is paused or unavailable")
    if expected_snapshot_hash is not None and range_snapshot(db, course_id)[0] != expected_snapshot_hash:
        raise ScopeServiceError("Range planning snapshot changed")
    if not 1 <= len(choices) <= 20:
        raise ScopeServiceError("Range batch must contain 1 to 20 questions", 422)
    options = {row["unit_id"]: row for row in build_scope_options(db, course_id)}
    queue, used = [], set()
    for choice in choices:
        identifier = str(choice.get("scope_unit_id", choice.get("unit_id", "")))
        if identifier not in options or identifier in used:
            raise ScopeServiceError("Range choice is not a current unique unit", 422)
        used.add(identifier)
        queue.append({"unit_id": identifier, "unit_hash": options[identifier]["unit_hash"],
                      "choice": choice, "status": "READY"})
    state.scope_queue = queue
    state.diagnostics = diagnostics or []
    db.flush()
    return state


def consume_scope_queue(db, course_id):
    state = session(db, course_id)
    options = {row["unit_id"]: row for row in build_scope_options(db, course_id)}
    entries = [dict(item) for item in state.scope_queue]
    analyzing = _analyzing_documents(db, course_id)
    for entry in entries:
        if entry.get("status") != "READY":
            continue
        unit = db.get(ScopeUnit, UUID(entry["unit_id"]))
        if unit and unit.is_active and unit.document_id in analyzing:
            continue  # Temporary re-parsing must not discard the saved unit.
        option = options.get(entry["unit_id"])
        if option is None or option["unit_hash"] != entry["unit_hash"]:
            entry["status"] = "STALE"
            continue
        question = publish_scope_question(db, course_id, unit, entry["choice"])
        entry["status"], entry["question_id"] = "PUBLISHED", str(question.id)
        state.scope_queue = entries
        db.flush()
        return question
    state.scope_queue = entries
    db.flush()
    return None


def range_next_question(db, course_id):
    """Return (handled, question). False delegates to the leaf policy."""
    from app.scope_engine import _remaining_question_budget, _save_plan
    units = sync_scope_units(db, course_id)
    state = session(db, course_id)
    fresh = state.policy_version < 1
    pending = db.scalar(select(ScopeQuestion).where(ScopeQuestion.course_id == course_id, ScopeQuestion.status == "OPEN"))
    context = db.get(QuestionContext, pending.id) if pending else None
    if fresh:
        if pending and (context is None or context.kind != "ASK_SCOPE"):
            pending.status = "OBSOLETE"
            plan = db.get(PlannerDecision, course_id)
            if plan:
                plan.questions_asked = max(0, plan.questions_asked - 1)
            pending = context = None
        for batch in db.scalars(select(QuestionBatch).where(QuestionBatch.course_id == course_id, QuestionBatch.status == "ACTIVE")):
            batch.questions = [item | {"status": "SKIPPED", "skip_reason": "POLICY_CHANGED"}
                if item.get("status") == "READY" else item for item in batch.questions]
            batch.cursor, batch.status = len(batch.questions), "EXHAUSTED"
        task = db.get(QuestionPlanningTask, course_id)
        if task:
            task.status, task.lease_owner, task.lease_expires_at = "STALE", None, None
        state.policy_version = 1
        db.flush()
    if pending and context and context.kind == "ASK_SCOPE":
        target = pending.payload.get("scope_target") or {}
        unit = db.get(ScopeUnit, UUID(target["unit_id"])) if target.get("unit_id") else None
        if not state.detail_mode and unit and unit.is_active and unit.unit_hash == context.evidence_hash and unit.id not in _active_claims(db, course_id):
            if unit.document_id in _analyzing_documents(db, course_id):
                _save_plan(db, course_id, "WAIT_ANALYSIS", "当前范围的资料正在重新分析，保留原问题，完成后继续。")
                db.flush()
                return True, None
            _save_plan(db, course_id, "ASK_SCOPE", context.reason, pending)
            return True, pending
        pending.status = "OBSOLETE"
        db.flush()
    elif pending:
        return False, None
    if state.detail_mode:
        return False, None
    if not units:
        if _analyzing_documents(db, course_id):
            _save_plan(db, course_id, "WAIT_ANALYSIS", "等待资料分析后再建立有证据支持的范围。")
            db.flush()
            return True, None
        return False, None
    plan = db.get(PlannerDecision, course_id)
    remaining = _remaining_question_budget(plan)
    if remaining == 0:
        _save_plan(db, course_id, "FINALIZE_PARTIAL", "当前部署提问限额已用完，已有范围推定和逐项决定均保留。")
        return True, None
    cached = consume_scope_queue(db, course_id)
    if cached:
        return True, cached
    options = build_scope_options(db, course_id)
    if not options:
        claims = _active_claims(db, course_id)
        if any(unit.id not in claims and unit.document_id in _analyzing_documents(db, course_id) for unit in units):
            _save_plan(db, course_id, "WAIT_ANALYSIS", "范围问题已保留，等待相关资料分析完成，不重新请求模型。")
            db.flush()
            return True, None
        return False, None
    if not settings.ai_question_planning_enabled:
        from app.range_planner import canonical_scope_choice, prepare_scope_options
        limit = min(20, remaining) if remaining is not None else 20
        choices = [canonical_scope_choice(option, selection_method="RULE",
            reason="当前部署已关闭 AI 问题规划，按真实课堂资料与章节范围直接准备整体问题。")
            for option in prepare_scope_options(options)[:limit]]
        save_scope_queue(db, course_id, choices)
        task = db.get(QuestionPlanningTask, course_id)
        if task and task.payload.get("mode") == "RANGE":
            task.status, task.lease_owner, task.lease_expires_at = "STALE", None, None
        return True, consume_scope_queue(db, course_id)
    # Persist the planner's default round/session fields before hashing the work.
    # Otherwise a new course can differ from its own snapshot after first flush.
    _save_plan(db, course_id, "PLANNING", "AI 正在按章节和真实课件范围规划整体问题。")
    db.flush()
    snapshot_hash, revision = range_snapshot(db, course_id)
    task = db.get(QuestionPlanningTask, course_id)
    if task is None:
        task = QuestionPlanningTask(course_id=course_id, status="PENDING", snapshot_hash=snapshot_hash,
                                    snapshot_revision=revision, payload={}, attempts=0)
        db.add(task)
    if task.snapshot_hash != snapshot_hash or task.status in ("PAUSED", "STALE") or task.payload.get("mode") != "RANGE":
        task.status, task.attempts, task.snapshot_hash, task.snapshot_revision = "PENDING", 0, snapshot_hash, revision
        task.lease_owner = task.lease_expires_at = None
        task.error_code = task.result_payload = None
    task.payload = {"mode": "RANGE", "scope_unit_options": options,
                    "max_questions": min(20, remaining) if remaining is not None else 20}
    _save_plan(db, course_id, "PLANNING", "AI 正在按章节和真实课件范围规划整体问题。")
    db.flush()
    return True, None


def _validate_answer(unit, answer):
    if not set(map(str, answer.exception_topic_ids)).issubset(unit.member_topic_ids):
        raise ScopeServiceError("Exceptions must belong to this exact scope unit", 422)
    if answer.cutoff_position is not None and (unit.locator_kind is None or unit.start is None
            or not unit.start <= answer.cutoff_position <= unit.end):
        raise ScopeServiceError("Cutoff must lie within this unit's actual page or slide range", 422)


def claim_view(db, claim):
    unit = db.get(ScopeUnit, claim.unit_id)
    return {"id": str(claim.id), "unit_id": str(claim.unit_id), "label": unit.label,
        "coverage": claim.coverage, "cutoff_position": claim.cutoff_position,
        "exception_topic_ids": claim.exception_topic_ids, "note": claim.note, "status": claim.status,
        "supersedes_id": str(claim.supersedes_id) if claim.supersedes_id else None,
        "created_at": claim.created_at.isoformat() if claim.created_at else None}


def _new_claim(db, unit, answer, *, answer_id=None, supersedes=None):
    _validate_answer(unit, answer)
    claim = ScopeClaim(id=uuid4(), course_id=unit.course_id, unit_id=unit.id, unit_hash=unit.unit_hash,
        answer_id=answer_id, coverage=answer.coverage, cutoff_position=answer.cutoff_position,
        exception_topic_ids=sorted(map(str, answer.exception_topic_ids)), note=answer.note,
        status="ACTIVE", supersedes_id=supersedes)
    db.add(claim)
    db.flush()
    return claim


def answer_scope_question(db, course_id, question, body, request):
    """The caller already owns Course/Question locks and idempotency checks."""
    from app.scope_engine import next_question
    target = question.payload.get("scope_target") or {}
    unit = db.get(ScopeUnit, UUID(target["unit_id"])) if target.get("unit_id") else None
    context = db.get(QuestionContext, question.id)
    if unit and unit.document_id in _analyzing_documents(db, course_id):
        raise ScopeServiceError("Scope material is being analyzed; wait before answering")
    sync_scope_units(db, course_id)
    if unit is None or unit.course_id != course_id or not unit.is_active or context.evidence_hash != unit.unit_hash:
        raise ScopeServiceError("Scope evidence changed; refresh this range question")
    if body.scope_answer is None:
        raise ScopeServiceError("This range question requires scope_answer", 422)
    if unit.id in _active_claims(db, course_id):
        raise ScopeServiceError("This scope unit has already been answered")
    _validate_answer(unit, body.scope_answer)
    primary = topic_state(db.get(ScopeTopic, question.topic_id)).model_dump(mode="json")
    saved = ScopeAnswer(id=uuid4(), course_id=course_id, question_id=question.id,
        idempotency_key=body.idempotency_key, request_payload=request,
        interpretation={"decision": "SCOPE", "coverage": body.scope_answer.coverage},
        previous_state=primary, result_state=primary)
    db.add(saved)
    question.status = "ANSWERED"
    db.flush()
    claim = _new_claim(db, unit, body.scope_answer, answer_id=saved.id)
    db.add(ScopeClaimEvent(course_id=course_id, claim_id=claim.id, action="CREATED",
        idempotency_key=body.idempotency_key, request_payload=request, result_payload=claim_view(db, claim)))
    touch_scope(db, course_id)
    db.flush()
    next_question(db, course_id)
    return AnswerResult(question_id=question.id, topic=primary, topics=[primary], idempotent_replay=False)


def change_claim(db, course_id, claim_id, body, *, revoke=False):
    from app.scope_engine import next_question
    lock_course(db, course_id)
    request = body.model_dump(mode="json")
    if request.get("scope_answer"):
        request["scope_answer"]["exception_topic_ids"] = sorted(request["scope_answer"]["exception_topic_ids"])
    request.update(claim_id=str(claim_id), action="REVOKE" if revoke else "CORRECT")
    previous = db.scalar(select(ScopeClaimEvent).where(ScopeClaimEvent.course_id == course_id,
        ScopeClaimEvent.idempotency_key == body.idempotency_key))
    if previous:
        if previous.request_payload != request:
            raise ScopeServiceError("Idempotency key already used for a different scope operation")
        return previous.result_payload, True
    sync_scope_units(db, course_id)
    old = db.scalar(select(ScopeClaim).where(ScopeClaim.id == claim_id, ScopeClaim.course_id == course_id).with_for_update())
    if old is None:
        raise ScopeServiceError("Scope claim not found", 404)
    if old.status != "ACTIVE":
        raise ScopeServiceError("Only a current active scope claim can be changed")
    if revoke:
        old.status = "REVOKED"
        result = old
    else:
        unit = db.get(ScopeUnit, old.unit_id)
        if unit.document_id in _analyzing_documents(db, course_id):
            raise ScopeServiceError("Scope material is being analyzed; wait before correcting")
        _validate_answer(unit, body.scope_answer)
        old.status = "SUPERSEDED"
        result = _new_claim(db, unit, body.scope_answer, supersedes=old.id)
    db.flush()
    view = claim_view(db, result)
    session(db, course_id).critical_questions_asked = 0
    db.add(ScopeClaimEvent(course_id=course_id, claim_id=result.id, action=request["action"],
        idempotency_key=body.idempotency_key, request_payload=request, result_payload=view))
    touch_scope(db, course_id)
    db.flush()
    next_question(db, course_id)
    return view, False


def scope_assessments(db, course_id, topics, discoveries):
    """Read-only overlays; explicit states and conflicts always take precedence."""
    units = {row.id: row for row in db.scalars(select(ScopeUnit).where(ScopeUnit.course_id == course_id))}
    claims = db.scalars(select(ScopeClaim).where(ScopeClaim.course_id == course_id)
                       .order_by(ScopeClaim.created_at, ScopeClaim.id)).all()
    from app.scope_engine import active_documents
    documents = active_documents(db, course_id)
    classroom_docs = {str(doc.id) for doc in documents.values() if doc.source_type in CLASSROOM_TYPES}
    memberships = {}
    for unit in units.values():
        if unit.is_active:
            for identifier in unit.member_topic_ids:
                memberships.setdefault(identifier, set()).add(unit.id)
    votes = {}
    rows = {str(row.id): row for row in topics}
    for claim in claims:
        unit = units[claim.unit_id]
        if claim.status != "ACTIVE" or not unit.is_active or claim.unit_hash != unit.unit_hash or claim.coverage == "UNSURE":
            continue
        for identifier in unit.member_topic_ids:
            row = rows.get(identifier)
            meta = discoveries.get(row.id) if row else None
            if row is None or identifier in claim.exception_topic_ids or row.status in ("CONFIRMED", "NOT_COVERED") or (meta and meta.has_conflict):
                continue
            if any(source.get("document_id") in classroom_docs and source.get("content_role") == "EXPLICIT_SKIP"
                   and source.get("extraction_quality", .95) >= .55 for source in row.source_refs):
                continue
            coverage = claim.coverage
            if coverage == "PARTIAL":
                locators = unit.member_locators.get(identifier, [])
                positions = [item["position"] for item in locators if item["kind"] == unit.locator_kind]
                if claim.cutoff_position is None or not positions or min(positions) <= claim.cutoff_position < max(positions):
                    continue
                coverage = "ALL" if max(positions) <= claim.cutoff_position else "NONE"
            status = "LIKELY_COVERED" if coverage == "ALL" else "LIKELY_NOT_COVERED"
            value = {"claim_id": str(claim.id), "unit_id": str(unit.id), "label": unit.label,
                     "inferred_status": status, "confidence": .85, "basis": "RANGE_CLAIM"}
            votes.setdefault(identifier, []).append(value)
    by_topic = {}
    for identifier, values in votes.items():
        positive = [value for value in values if value["inferred_status"] == "LIKELY_COVERED"]
        if positive:
            by_topic[identifier] = positive[-1]  # A real taught source outweighs an unused source.
            continue
        negative_units = {UUID(value["unit_id"]) for value in values}
        negative_documents = {str(units[value].document_id) for value in negative_units}
        related_documents = {source["document_id"] for source in rows[identifier].source_refs
                             if source.get("document_id") in classroom_docs}
        if memberships.get(identifier, set()).issubset(negative_units) and related_documents.issubset(negative_documents):
            by_topic[identifier] = values[-1]
    active = [unit for unit in units.values() if unit.is_active]
    current_claims = [claim for claim in claims if claim.status == "ACTIVE" and units[claim.unit_id].is_active]
    return by_topic, [claim_view(db, claim) for claim in claims], {
        "inferred_count": len(by_topic), "active_scope_count": len(active), "answered_scope_count": len(current_claims),
        "range_certainty_ratio": sum(0 if discoveries.get(row.id) and discoveries[row.id].has_conflict
            else max(row.confidence, by_topic.get(str(row.id), {}).get("confidence", 0)) for row in topics) / len(topics) if topics else None}


def critical_topic_ids(db, course_id, topics, metas):
    from app.scope_engine import active_documents
    classroom_docs = {str(doc.id) for doc in active_documents(db, course_id).values() if doc.source_type in CLASSROOM_TYPES}
    claims = _active_claims(db, course_id)
    critical = {row.id for row in topics if metas[row.id].has_conflict
        or set(metas[row.id].uncertainty_reasons) & {"TEXTBOOK_ONLY", "CLASSROOM_COVERAGE_GAP", "REFERENCE_OR_TITLE_ONLY"}
        or any(source.get("document_id") in classroom_docs and source.get("content_role") == "EXPLICIT_SKIP"
               and source.get("extraction_quality", .95) >= .55 for source in row.source_refs)}
    for unit in db.scalars(select(ScopeUnit).where(ScopeUnit.course_id == course_id, ScopeUnit.is_active.is_(True))):
        claim = claims.get(unit.id)
        if claim and claim.coverage == "PARTIAL":
            # Ask only the closest unresolved boundary candidate, never all members.
            candidates = [row for row in topics if str(row.id) in unit.member_topic_ids and row.status in ("UNKNOWN", "UNCERTAIN")]
            if claim.cutoff_position is not None:
                candidates.sort(key=lambda row: min((abs(item["position"] - claim.cutoff_position)
                    for item in unit.member_locators.get(str(row.id), [])), default=100000))
            if candidates:
                critical.add(candidates[0].id)
        if claim:
            critical.update(UUID(value) for value in claim.exception_topic_ids)
    return critical
