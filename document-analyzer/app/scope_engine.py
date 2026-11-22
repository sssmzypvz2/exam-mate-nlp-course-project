"""Atomic evidence discovery, persistent next-action planning and answer commits."""
import hashlib
import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import select

from app.agent import normalized
from app.config import settings
from app.db import (
    CourseScopeRecord,
    Document,
    DocumentLifecycle,
    Job,
    PlannerDecision,
    QuestionContext,
    ScopeAnswer,
    ScopeAnswerItem,
    ScopeQuestion,
    ScopeTopic,
    TopicAlias,
    QuestionPlanningTask,
    QuestionBatch,
)
from app.discovery import CLASSROOM_TYPES, ensure_discovery, refresh_discovery
from app.question_agent import (OPTIONS, AnswerInput, QuestionGenerator, QuestionPayload,
    apply_answer, parse_answer, rank_topics, question_priority)
from app.schemas import AnalysisResult
from app.scope_audit import record_conflict_transition
from app.scope_common import AnswerResult, ScopeServiceError, assign_state, lock_course, topic_state
from app.scope_version import touch_scope
from app.ai_question_planner import shortlist_candidates


def active_documents(db, course_id):
    rows = db.scalars(select(Document).where(Document.course_id == course_id)).all()
    return {row.id: row for row in rows if not (life := db.get(DocumentLifecycle, row.id)) or life.is_active}


def obsolete_questions(db, course_id, topic_id):
    for question in db.scalars(select(ScopeQuestion).where(
        ScopeQuestion.course_id == course_id, ScopeQuestion.status == "OPEN"
    )):
        if str(topic_id) in question.payload.get("related_topics", [str(question.topic_id)]):
            question.status = "OBSOLETE"


def sync_analysis_topics(db, course_id, successful_job_ids):
    lock_course(db, course_id)
    documents = active_documents(db, course_id)
    rows = db.scalars(select(ScopeTopic).where(ScopeTopic.course_id == course_id)).all()
    existing = {(row.chapter_key, row.name_key): row for row in rows}
    aliases = db.scalars(select(TopicAlias).where(TopicAlias.course_id == course_id)).all()
    alias_map = {(alias.chapter_key, alias.alias_key): alias.topic_id for alias in aliases}
    by_id = {row.id: row for row in rows}
    aggregated = {}
    jobs = db.scalars(select(Job).where(Job.id.in_(successful_job_ids))).all()
    for job in jobs:
        if job.document_id not in documents:
            continue
        document = documents[job.document_id]
        for chapter in AnalysisResult.model_validate(job.result).chapters:
            for topic in chapter.topics:
                key = (normalized(chapter.name), normalized(topic.name))
                canonical = by_id.get(alias_map.get(key)) or existing.get(key)
                # A shared label in a different chapter is not sufficient evidence of identity.
                # Explicit course/chapter aliases preserve identity without merging granularities.
                target_key = (canonical.chapter_key, canonical.name_key) if canonical else key
                item = aggregated.setdefault(target_key, {"name": topic.name, "chapter": chapter.name,
                    "row": canonical, "sources": [], "incoming_keys": set()})
                item["incoming_keys"].add(key)
                for source in topic.source:
                    data = source.model_dump(mode="json")
                    # File classification comes from the server-owned upload/metadata record.
                    data["source_type"] = document.source_type
                    item["sources"].append(data)
    classroom_chapters = {chapter for item in aggregated.values() for chapter, _name in item["incoming_keys"]
        if any(source["source_type"] in CLASSROOM_TYPES for source in item["sources"])}
    created = updated = 0
    for (chapter_key, name_key), item in aggregated.items():
        sources = [json.loads(value) for value in sorted({json.dumps(source, sort_keys=True,
            ensure_ascii=False) for source in item["sources"]})]
        row = item["row"]
        is_new = row is None
        if is_new:
            row = ScopeTopic(id=uuid4(), course_id=course_id, name=item["name"], chapter=item["chapter"],
                name_key=name_key, chapter_key=chapter_key, importance=0.5, confidence=0,
                status="UNCERTAIN", teaching_depth="UNKNOWN", revision=0, source_refs=[])
            db.add(row)
            db.flush()
            existing[(chapter_key, name_key)] = row
            created += 1
        before_conflict = bool(ensure_discovery(db, row).has_conflict)
        before_state = topic_state(row)
        _meta, changed = refresh_discovery(db, row, sources,
            any(chapter in classroom_chapters for chapter, _ in item["incoming_keys"]))
        if changed and not is_new:
            row.revision += 1
            obsolete_questions(db, course_id, row.id)
            updated += 1
        record_conflict_transition(db, row, before_conflict, _meta, "EVIDENCE_CHANGED", before_state)
        for incoming in item["incoming_keys"]:
            if incoming not in alias_map and incoming != (row.chapter_key, row.name_key):
                db.add(TopicAlias(course_id=course_id, topic_id=row.id, name=item["name"],
                    alias_key=incoming[1], chapter_key=incoming[0]))
                alias_map[incoming] = row.id
    for key, row in existing.items():
        if key not in aggregated and row.source_refs:
            before_conflict = bool(ensure_discovery(db, row).has_conflict)
            before_state = topic_state(row)
            _meta, changed = refresh_discovery(db, row, [])
            if changed:
                row.revision += 1
                obsolete_questions(db, course_id, row.id)
                updated += 1
            record_conflict_transition(db, row, before_conflict, _meta, "EVIDENCE_CHANGED", before_state)
    db.flush()
    if created or updated:
        touch_scope(db, course_id)
    next_question(db, course_id)  # Runs on the evidence event, independent of an open frontend.
    return {"created": created, "updated": updated, "total": len(existing)}


def _save_plan(db, course_id, action, reason, question=None, budget_hash=None):
    plan = db.get(PlannerDecision, course_id)
    if plan is None:
        plan = PlannerDecision(course_id=course_id, revision=0, action=action, reason=reason,
            question_id=None, questions_asked=0, budget_hash="", session_paused=False, round_id=0)
        db.add(plan)
    if budget_hash is not None and plan.budget_hash != budget_hash:
        # Evidence changes invalidate planning snapshots, not the user's budget.
        plan.budget_hash = budget_hash
    record = db.get(CourseScopeRecord, course_id)
    plan.revision = record.revision if record else 0
    plan.action, plan.reason, plan.question_id = action, reason, question.id if question else None
    return plan


def planning_snapshot(db, course_id):
    """Compact immutable context and hash used before/after an unlocked AI call."""
    rows = db.scalars(select(ScopeTopic).where(ScopeTopic.course_id == course_id).order_by(ScopeTopic.id)).all()
    record = db.get(CourseScopeRecord, course_id)
    plan = db.get(PlannerDecision, course_id)
    documents = active_documents(db, course_id)
    active_jobs = db.execute(select(Job.id, Job.document_id).where(Job.document_id.in_(list(documents)),
        Job.status.in_(["QUEUED", "RUNNING"]))).all()
    data = {"revision": record.revision if record else 0, "round_id": plan.round_id if plan else 0,
            "topics": [], "documents": sorted((str(doc.id), doc.source_type) for doc in documents.values()),
            "active_jobs": sorted((str(job_id), str(document_id)) for job_id, document_id in active_jobs)}
    for row in rows:
        meta = ensure_discovery(db, row)
        # Assigning an integer to a float column must hash like a fresh DB read.
        data["topics"].append([str(row.id), row.revision, row.status, float(row.confidence),
            meta.evidence_hash, meta.paused_hash, bool(meta.has_conflict),
            row.retry_after.isoformat() if row.retry_after else None])
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest(), data["revision"]


def question_members(db, question):
    ids = [UUID(value) for value in question.payload.get("related_topics", [str(question.topic_id)])]
    rows = db.scalars(select(ScopeTopic).where(ScopeTopic.course_id == question.course_id,
        ScopeTopic.id.in_(ids)).with_for_update()).all()
    by_id = {row.id: row for row in rows}
    return [by_id[value] for value in ids if value in by_id]


def publish_question(db, course_id, selected, *, method="RULE", wording=None, reason="", gain=None,
                     batch_id=None, batch_position=None):
    """Publish one question listing exactly the rows the user may update."""
    if not 1 <= len(selected) <= 8 or len({row.chapter_key for row in selected}) != 1:
        raise ScopeServiceError("Grouped question topics must be explicit and in one chapter", 422)
    metas = {row.id: ensure_discovery(db, row) for row in selected}
    conflicts = any(meta.has_conflict for meta in metas.values())
    if conflicts and len(selected) != 1:
        raise ScopeServiceError("Conflicts require an individual clarification", 422)
    primary = selected[0]
    if wording is None:
        if len(selected) == 1:
            wording = QuestionGenerator().generate(topic_state(primary)).question
        else:
            wording = "关于以下逐项列出的知识点，老师上课是否讲过？请分别选择各项的讲授情况：" + "、".join(row.name for row in selected)
    payload = QuestionPayload(question=wording, options=OPTIONS.copy(), related_topics=[row.id for row in selected],
        topic_summaries=[{"id": row.id, "name": row.name, "chapter": row.chapter} for row in selected])
    kind = "CLARIFY_CONFLICT" if conflicts else "ASK_TOPIC"
    if not reason:
        if conflicts:
            reason = "新课堂证据与先前确认冲突，保留原决定并单独澄清。"
        elif "TEXTBOOK_ONLY" in metas[primary.id].uncertainty_reasons:
            reason = "仅教材证据，尚无课堂支持，优先确认课程边界。"
        else:
            reason = "根据课内重要性与范围确定度确认当前候选。"
    question = ScopeQuestion(id=uuid4(), course_id=course_id, topic_id=primary.id,
        topic_revision=primary.revision, priority=1 + primary.importance if conflicts else
        max(question_priority(topic_state(row)) for row in selected), payload=payload.model_dump(mode="json"), status="OPEN")
    db.add(question)
    db.flush()
    db.add(QuestionContext(question_id=question.id, kind=kind, reason=reason,
        evidence_hash=metas[primary.id].evidence_hash,
        topic_revisions={str(row.id): row.revision for row in selected},
        evidence_hashes={str(row.id): metas[row.id].evidence_hash for row in selected},
        selection_method=method, expected_information_gain=gain,
        batch_id=batch_id, batch_position=batch_position))
    plan = _save_plan(db, course_id, kind, reason, question)
    plan.questions_asked += 1
    if settings.hierarchical_scope_enabled:
        from app.db import RangeSession
        range_state = db.get(RangeSession, course_id)
        if range_state and not range_state.detail_mode and not conflicts:
            range_state.critical_questions_asked += 1
    db.flush()
    return question


def save_question_batch(db, course_id, choices, diagnostics=None, *, expected_snapshot_hash=None):
    """Save immutable per-question snapshots; the global revision is not a queue lease."""
    course = lock_course(db, course_id)
    plan = db.get(PlannerDecision, course_id)
    if course.archived or (plan and plan.session_paused):
        raise ScopeServiceError("Scope confirmation is paused or archived", 409)
    if expected_snapshot_hash is not None and planning_snapshot(db, course_id)[0] != expected_snapshot_hash:
        raise ScopeServiceError("Planning snapshot changed before caching the batch", 409)
    active = active_documents(db, course_id)
    active_ids = {str(value) for value in active}
    pending_ids = {UUID(value) for question in db.scalars(select(ScopeQuestion).where(
        ScopeQuestion.course_id == course_id, ScopeQuestion.status == "OPEN"))
        for value in question.payload.get("related_topics", [str(question.topic_id)])}
    pending_ids.update(UUID(value) for batch in db.scalars(select(QuestionBatch).where(
        QuestionBatch.course_id == course_id, QuestionBatch.status == "ACTIVE"))
        for item in batch.questions if item.get("status") == "READY" for value in item["choice"]["topic_ids"])
    entries = []
    used = set()
    for choice in choices:
        ids = [UUID(str(value)) for value in choice["topic_ids"]]
        if not 1 <= len(ids) <= 8 or len(ids) != len(set(ids)) or used.intersection(ids) or pending_ids.intersection(ids):
            raise ScopeServiceError("Batch topics must be explicit and non-repeating", 422)
        rows = db.scalars(select(ScopeTopic).where(ScopeTopic.course_id == course_id,
            ScopeTopic.id.in_(ids)).with_for_update()).all()
        if len(rows) != len(ids):
            raise ScopeServiceError("Batch topic not found", 404)
        used.update(ids)
        metas = {row.id: ensure_discovery(db, row) for row in rows}
        if any(meta.paused_hash == meta.evidence_hash or (row.retry_after and row.retry_after > datetime.now(UTC))
            or not (row.status in ("UNKNOWN", "UNCERTAIN") or (len(rows) == 1 and meta.has_conflict))
            for row in rows for meta in [metas[row.id]]):
            raise ScopeServiceError("Batch topic is no longer eligible", 409)
        if len({row.chapter_key for row in rows}) != 1:
            raise ScopeServiceError("Grouped topics must belong to one chapter", 422)
        if len(rows) > 1:
            names = [row.name_key for row in rows]
            if any(meta.has_conflict for meta in metas.values()) or any(left in right or right in left
                for index, left in enumerate(names) for right in names[index + 1:]):
                raise ScopeServiceError("Conflicts and different topic granularities cannot be grouped", 422)
            if rows[0].chapter_key in ("未识别章节", "未知章节", "unknown"):
                common = set.intersection(*[{str(source["document_id"]) for source in row.source_refs
                    if source.get("document_id")} for row in rows])
                if not common.intersection(active_ids):
                    raise ScopeServiceError("Unknown-chapter grouping requires a shared active course document", 422)
        entries.append({"choice": choice, "status": "READY", "question_id": None,
            "topic_revisions": {str(row.id): row.revision for row in rows},
            "evidence_hashes": {str(row.id): metas[row.id].evidence_hash for row in rows},
            "conflicts": {str(row.id): bool(metas[row.id].has_conflict) for row in rows},
            "topic_labels": {str(row.id): [row.name, row.chapter] for row in rows},
            "document_ids": sorted({str(source["document_id"]) for row in rows for source in row.source_refs
                                    if source.get("document_id")})})
    if not 1 <= len(entries) <= 20:
        raise ScopeServiceError("A question batch must contain 1 to 20 questions", 422)
    batch = QuestionBatch(id=uuid4(), course_id=course_id, status="ACTIVE", questions=entries,
                          cursor=0, diagnostics=diagnostics or [])
    db.add(batch)
    db.flush()
    return batch


def _cached_question_valid(db, course_id, item, documents, analyzing):
    ids = [UUID(value) for value in item["choice"]["topic_ids"]]
    rows = db.scalars(select(ScopeTopic).where(ScopeTopic.course_id == course_id,
        ScopeTopic.id.in_(ids)).with_for_update()).all()
    by_id = {row.id: row for row in rows}
    if len(rows) != len(ids):
        return None, "TOPIC_MISSING"
    dependencies = set(item.get("document_ids", []))
    if not dependencies.issubset({str(value) for value in documents}):
        return None, "MATERIAL_INACTIVE"
    if dependencies.intersection(analyzing):
        return None, "MATERIAL_ANALYZING"
    for row in rows:
        key = str(row.id)
        meta = ensure_discovery(db, row)
        if (row.revision != item["topic_revisions"].get(key)
                or meta.evidence_hash != item["evidence_hashes"].get(key)
                or bool(meta.has_conflict) != item["conflicts"].get(key)
                or [row.name, row.chapter] != item["topic_labels"].get(key)):
            return None, "TOPIC_CHANGED"
        if (meta.paused_hash == meta.evidence_hash or (row.retry_after and row.retry_after > datetime.now(UTC))
                or not (row.status in ("UNKNOWN", "UNCERTAIN") or (len(rows) == 1 and meta.has_conflict))):
            return None, "TOPIC_INELIGIBLE"
    return [by_id[value] for value in ids], None


def consume_question_batch(db, course_id, documents, analyzing, *, conflicts_only=False):
    batches = db.scalars(select(QuestionBatch).where(QuestionBatch.course_id == course_id,
        QuestionBatch.status == "ACTIVE").order_by(QuestionBatch.created_at, QuestionBatch.id).with_for_update()).all()
    for batch in batches:
        entries = [dict(item) for item in batch.questions]
        for position in range(batch.cursor, len(entries)):
            item = entries[position]
            if item.get("status") != "READY":
                continue
            selected, error = _cached_question_valid(db, course_id, item, documents, analyzing)
            if selected is None:
                if error != "MATERIAL_ANALYZING":
                    item["status"], item["skip_reason"] = "SKIPPED", error
                continue
            if conflicts_only and not any(ensure_discovery(db, row).has_conflict for row in selected):
                continue  # Keep ordinary cached details for explicit deeper inspection.
            choice = item["choice"]
            question = publish_question(db, course_id, selected, method=choice["selection_method"],
                wording=choice["question"], reason=choice["reason"], gain=choice.get("expected_information_gain"),
                batch_id=batch.id, batch_position=position + 1)
            item["status"], item["question_id"] = "PUBLISHED", str(question.id)
            batch.questions = entries
            batch.cursor = next((index for index, value in enumerate(entries) if value["status"] == "READY"), len(entries))
            batch.status = "EXHAUSTED" if batch.cursor == len(entries) else "ACTIVE"
            db.flush()
            return question
        batch.questions = entries
        batch.cursor = next((index for index, value in enumerate(entries) if value["status"] == "READY"), len(entries))
        batch.status = "EXHAUSTED" if batch.cursor == len(entries) else "ACTIVE"
    db.flush()
    return None


def _remaining_question_budget(plan):
    limit = settings.max_questions_per_evidence_round
    return None if limit is None else max(0, limit - (plan.questions_asked if plan else 0))


def next_question(db, course_id):
    course = lock_course(db, course_id)
    plan = db.get(PlannerDecision, course_id)
    if plan and plan.session_paused:
        plan.action, plan.reason = "PAUSED", "已暂停范围确认，可随时继续；当前问题和已有决定均保留。"
        return None
    if course.archived:
        return None
    range_state = None
    range_has_units = False
    if settings.hierarchical_scope_enabled:
        from app.range_scope import range_next_question
        handled, question = range_next_question(db, course_id)
        if handled:
            return question
        from app.db import RangeSession, ScopeUnit
        range_state = db.get(RangeSession, course_id)
        range_has_units = bool(db.scalar(select(ScopeUnit.id).where(ScopeUnit.course_id == course_id, ScopeUnit.is_active.is_(True))))
    documents = active_documents(db, course_id)
    jobs = db.scalars(select(Job).where(Job.document_id.in_(list(documents)),
        Job.status.in_(["QUEUED", "RUNNING"]))).all()
    analyzing = {job.document_id for job in jobs}
    pending = db.scalar(select(ScopeQuestion).where(
        ScopeQuestion.course_id == course_id, ScopeQuestion.status == "OPEN"))
    if pending:
        context = db.get(QuestionContext, pending.id)
        members = question_members(db, pending)
        snapshots = context.topic_revisions if context and context.topic_revisions else {str(pending.topic_id): pending.topic_revision}
        eligible = len(members) == len(snapshots) and all(
            row.revision == snapshots.get(str(row.id)) and (row.status in ("UNKNOWN", "UNCERTAIN")
                or (context and context.kind == "CLARIFY_CONFLICT" and ensure_discovery(db, row).has_conflict)) for row in members)
        upgrade = settings.ai_question_planning_enabled and context and context.selection_method == "RULE" and not context.topic_revisions
        if eligible and not upgrade:
            if any(source.get("document_id") in {str(value) for value in analyzing}
                   for row in members for source in row.source_refs):
                # Keep the question identity while re-parsing; identical evidence can resume it.
                _save_plan(db, course_id, "WAIT_ANALYSIS", "当前问题的资料正在重新分析，完成后继续。")
                db.flush()
                return None
            _save_plan(db, course_id, context.kind if context else "ASK_TOPIC",
                context.reason if context else "等待用户确认当前知识点。", pending)
            db.flush()
            return pending
        if upgrade and plan:
            plan.questions_asked = max(0, plan.questions_asked - 1)  # Replace an unanswered legacy slot once.
        pending.status = "OBSOLETE"
        db.flush()
    remaining_budget = _remaining_question_budget(plan)
    if remaining_budget is None or remaining_budget > 0:
        conflicts_only = bool(range_state and not range_state.detail_mode
            and range_state.critical_questions_asked >= settings.scope_critical_question_limit)
        cached = consume_question_batch(db, course_id, documents, {str(value) for value in analyzing}, conflicts_only=conflicts_only)
        if cached is not None:
            return cached
        if not conflicts_only and db.scalar(select(QuestionBatch.id).where(QuestionBatch.course_id == course_id, QuestionBatch.status == "ACTIVE")):
            _save_plan(db, course_id, "WAIT_ANALYSIS", "本批问题已保存，相关资料分析完毕后继续，不重新生成。")
            db.flush()
            return None
    topics = db.scalars(select(ScopeTopic).where(ScopeTopic.course_id == course_id)).all()
    metas = {row.id: ensure_discovery(db, row) for row in topics}
    episode = hashlib.sha256(json.dumps(sorted(
        [str(row.id) + metas[row.id].evidence_hash for row in topics]
        + [str(doc.id) + doc.source_type for doc in documents.values()]
    )).encode()).hexdigest()
    plan = _save_plan(db, course_id, "WAIT", "正在规划。", budget_hash=episode)
    eligible = []
    for row in topics:
        meta = metas[row.id]
        if meta.paused_hash == meta.evidence_hash:
            continue  # A timer alone is not new information.
        if row.retry_after and row.retry_after > datetime.now(UTC):
            continue
        if any(source.get("document_id") in {str(value) for value in analyzing} for source in row.source_refs):
            continue
        if "SOURCE_CONTEXT_UNKNOWN" in meta.uncertainty_reasons or "LOW_EXTRACTION_QUALITY" in meta.uncertainty_reasons:
            continue
        eligible.append(row)
    if range_state and not range_state.detail_mode:
        from app.range_scope import critical_topic_ids
        critical = critical_topic_ids(db, course_id, topics, metas)
        eligible = [row for row in eligible if row.id in critical]
        if range_state.critical_questions_asked >= settings.scope_critical_question_limit:
            eligible = [row for row in eligible if metas[row.id].has_conflict]
        if not eligible:
            _save_plan(db, course_id, "SCOPE_OUTLINE_READY" if range_has_units else "REQUEST_MATERIAL",
                "阶段性范围已整理；只保留明确的整体推定与未知项，未逐个确认全部知识点，可选择继续细查。" if range_has_units
                else "尚无足够清晰的课堂讲授证据可建立整体范围，请补充课堂课件或笔记；候选和已有决定均保留。")
            db.flush()
            return None
    conflicts = sorted([row for row in eligible if metas[row.id].has_conflict],
                       key=lambda row: (-row.importance, str(row.id)))
    ranked = rank_topics([topic_state(row) for row in eligible])
    selected = conflicts[0] if conflicts else next((row for row in eligible if ranked and row.id == ranked[0].topic.id), None)
    remaining_budget = _remaining_question_budget(plan)
    if selected and (remaining_budget is None or remaining_budget > 0):
        if settings.ai_question_planning_enabled:
            candidates = [row for row in eligible if metas[row.id].has_conflict or (
                row.status in ("UNKNOWN", "UNCERTAIN") and question_priority(topic_state(row)) > 0)]
            candidates.sort(key=lambda row: (not metas[row.id].has_conflict, -question_priority(topic_state(row)), str(row.id)))
            snapshot_hash, revision = planning_snapshot(db, course_id)
            task = db.get(QuestionPlanningTask, course_id)
            if task is None:
                task = QuestionPlanningTask(course_id=course_id, status="PENDING", snapshot_hash=snapshot_hash,
                    snapshot_revision=revision, payload={}, attempts=0)
                db.add(task)
            if task.snapshot_hash != snapshot_hash or task.status in ("PAUSED", "STALE"):
                task.status, task.attempts, task.snapshot_hash, task.snapshot_revision = "PENDING", 0, snapshot_hash, revision
                task.lease_owner = task.lease_expires_at = None
                task.error_code, task.result_payload = None, None
            batch_cap = min(20, settings.ai_question_batch_size)
            if remaining_budget is not None:
                batch_cap = min(batch_cap, remaining_budget)
            if range_state and not range_state.detail_mode:
                ordinary_left = max(0, settings.scope_critical_question_limit - range_state.critical_questions_asked)
                batch_cap = min(batch_cap, max(1, ordinary_left + len(conflicts)))
            task.payload = {"batch_size": batch_cap,
                "candidates": shortlist_candidates([{"id": str(row.id), "name": row.name, "chapter": row.chapter,
                "importance": row.importance, "confidence": row.confidence, "revision": row.revision,
                "has_conflict": bool(metas[row.id].has_conflict), "uncertainty_reasons": metas[row.id].uncertainty_reasons,
                "sources": [{key: source.get(key) for key in ("document_id", "source_type", "page", "slide", "filename", "content_role", "extraction_quality")}
                    | {"quote": str(source.get("quote", ""))[:400]} for source in row.source_refs[:3]]}
                for row in candidates[:10000]])}
            _save_plan(db, course_id, "PLANNING", "AI 正在比较哪些明确候选最值得一次确认。")
            db.flush()
            return None
        meta = metas[selected.id]
        payload = QuestionGenerator().generate(topic_state(selected))
        if conflicts:
            payload.question = f"你之前对“{selected.name}”的确认与新课堂资料存在差异。老师实际上有没有讲过，或只是简单提过？"
            reason = "新课堂讲授/跳过证据与先前确认冲突，需要澄清；保留先前决定直到用户回答。"
        elif "TEXTBOOK_ONLY" in meta.uncertainty_reasons:
            payload.question = f"教材中出现了“{selected.name}”，但目前课堂资料缺少对应线索。老师上课有没有讲过？"
            reason = "仅教材证据，尚无课堂支持，优先确认课程边界。"
        else:
            reason = "根据课内重要性与范围确定度，当前问题最值得确认。"
        return publish_question(db, course_id, [selected], wording=payload.question, reason=reason)
    if selected:
        action, reason = "FINALIZE_PARTIAL", "本轮提问预算已用完，保留未知项并输出阶段性考纲。"
    elif any(meta.paused_hash == meta.evidence_hash or "LOW_EXTRACTION_QUALITY" in meta.uncertainty_reasons for meta in metas.values()):
        action, reason = "REQUEST_MATERIAL", "当前内容仍记不清或识别质量不足，请补充课堂记录；没有新线索时不重复询问。"
    elif any("SOURCE_CONTEXT_UNKNOWN" in meta.uncertainty_reasons for meta in metas.values()):
        action, reason = "REQUEST_SOURCE_CONTEXT", "请先说明资料是课堂课件、课堂笔记还是教材，再定位讲授范围。"
    elif analyzing:
        action, reason = "WAIT_ANALYSIS", "受影响资料正在分析，完成后将自动规划。"
    elif any(db.scalar(select(Job.status).where(Job.document_id == doc.id)
                      .order_by(Job.created_at.desc(), Job.id.desc()).limit(1)) == "FAILED"
             for doc in documents.values()):
        action, reason = "ANALYSIS_FAILED", "部分活动资料分析失败，请重试或替换资料；成功部分和已有确认已保留。"
    elif any(not db.scalar(select(Job.id).where(Job.document_id == doc.id).limit(1)) for doc in documents.values()):
        action, reason = "REQUEST_ANALYSIS", "已有资料尚未分析，请先开始分析。"
    elif not topics:
        action, reason = "REQUEST_MATERIAL", "尚无可定位知识点，请补充更明确的课堂资料。"
    elif any(row.status in ("UNKNOWN", "UNCERTAIN") and row.retry_after
             and row.retry_after > datetime.now(UTC) for row in topics):
        action, reason = "WAIT_COOLDOWN", "当前候选暂缓确认，已有未知内容保留。"
    elif any(row.status in ("UNKNOWN", "UNCERTAIN") for row in topics):
        action, reason = "ZERO_PRIORITY", "剩余候选当前优先级为零，保留未知内容。"
    else:
        action, reason = "FINALIZE", "当前候选范围已经确认，可以查看考纲；考试范围仍需独立确认。"
    _save_plan(db, course_id, action, reason)
    db.flush()
    return None


def answer_question(db, course_id, question_id, body, cooldown_seconds=86400):
    lock_course(db, course_id)
    request = body.model_dump(mode="json")
    if request.get("scope_answer") is None:
        request.pop("scope_answer", None)
    else:
        request["scope_answer"]["exception_topic_ids"] = sorted(request["scope_answer"]["exception_topic_ids"])
        for field in ("option", "text", "selected_topic_ids", "topic_answers"):
            request.pop(field, None)
    if request.get("topic_answers") is None:
        request.pop("topic_answers", None)  # New optional fields cannot alter old replay payloads.
    else:
        request["topic_answers"] = sorted(request["topic_answers"], key=lambda item: item["topic_id"])
        request.pop("option", None)
        request.pop("text", None)
    if request.get("selected_topic_ids") is None:
        request.pop("selected_topic_ids", None)  # Preserve legacy idempotency payloads.
    else:
        request["selected_topic_ids"] = sorted(request["selected_topic_ids"])
    previous = db.scalar(select(ScopeAnswer).where(ScopeAnswer.course_id == course_id,
        ScopeAnswer.idempotency_key == body.idempotency_key))
    if previous:
        if previous.question_id != question_id or previous.request_payload != request:
            raise ScopeServiceError("Idempotency key already used for a different answer")
        items = db.scalars(select(ScopeAnswerItem).where(ScopeAnswerItem.answer_id == previous.id)
                           .order_by(ScopeAnswerItem.position)).all()
        return AnswerResult(question_id=question_id, topic=previous.result_state, idempotent_replay=True,
                            topics=[item.result_state for item in items] or [previous.result_state])
    plan = db.get(PlannerDecision, course_id)
    if plan and plan.session_paused:
        raise ScopeServiceError("Scope confirmation is paused; resume before answering")
    question = db.scalar(select(ScopeQuestion).where(ScopeQuestion.course_id == course_id,
        ScopeQuestion.id == question_id).with_for_update())
    if question is None:
        raise ScopeServiceError("Question not found", 404)
    if question.status != "OPEN":
        raise ScopeServiceError("Question is already answered or obsolete")
    context = db.get(QuestionContext, question.id)
    if context and context.kind == "ASK_SCOPE":
        from app.range_scope import answer_scope_question
        return answer_scope_question(db, course_id, question, body, request)
    if body.scope_answer is not None:
        raise ScopeServiceError("A topic question cannot accept a scope answer", 422)
    members = question_members(db, question)
    snapshots = context.topic_revisions if context and context.topic_revisions else {str(question.topic_id): question.topic_revision}
    if len(members) != len(snapshots) or any(row.revision != snapshots.get(str(row.id)) for row in members):
        raise ScopeServiceError("Topic changed; refresh the whole listed group before answering")
    if context and context.evidence_hashes and any(ensure_discovery(db, row).evidence_hash
        != context.evidence_hashes.get(str(row.id)) for row in members):
        raise ScopeServiceError("Evidence for a listed topic changed; refresh the question")
    listed = {row.id for row in members}
    if body.topic_answers is not None:
        selected = {item.topic_id for item in body.topic_answers}
        if selected != listed:
            raise ScopeServiceError("topic_answers must exactly cover every explicitly listed topic", 422)
        interpretations = {item.topic_id: parse_answer(AnswerInput(option=item.option,
            idempotency_key=body.idempotency_key)) for item in body.topic_answers}
    else:
        selected = set(body.selected_topic_ids) if body.selected_topic_ids is not None else listed
        if not selected.issubset(listed):
            raise ScopeServiceError("Only explicitly listed topic IDs may be selected", 422)
        if not selected:
            raise ScopeServiceError("Select at least one explicitly listed topic", 422)
        interpretation = parse_answer(body)
        interpretations = {identifier: interpretation for identifier in selected}
    batch_id = uuid4()
    items = []
    for position, row in enumerate(members):
        before = topic_state(row)
        if row.id not in selected:
            items.append(ScopeAnswerItem(id=uuid4(), answer_id=batch_id, course_id=course_id, topic_id=row.id,
                position=position, selected=False, interpretation={"decision": "UNSELECTED", "teaching_depth": "UNKNOWN"},
                previous_state=before.model_dump(mode="json"), result_state=before.model_dump(mode="json")))
            continue
        decision = interpretations[row.id]
        after = apply_answer(before, decision, datetime.now(UTC), cooldown_seconds)
        assign_state(row, after)
        meta = ensure_discovery(db, row)
        before_conflict = bool(meta.has_conflict)
        event_id = batch_id if row.id == question.topic_id else uuid4()
        if decision.decision == "UNSURE":
            meta.unsure_count += 1
            meta.paused_hash = meta.evidence_hash
        else:
            meta.acknowledged_hash, meta.has_conflict = meta.evidence_hash, False
            meta.active_confirmation_id, meta.paused_hash = event_id, None
        record_conflict_transition(db, row, before_conflict, meta, "USER_ANSWER", before, event_id)
        items.append(ScopeAnswerItem(id=event_id, answer_id=batch_id, course_id=course_id, topic_id=row.id,
            position=position, selected=row.id in selected, interpretation=decision.model_dump(mode="json"),
            previous_state=before.model_dump(mode="json"), result_state=after.model_dump(mode="json")))
    question.status = "ANSWERED"
    primary = next(item for item in items if item.topic_id == question.topic_id)
    db.add(ScopeAnswer(id=batch_id, course_id=course_id, question_id=question_id,
        idempotency_key=body.idempotency_key, request_payload=request,
        interpretation=primary.interpretation, previous_state=primary.previous_state,
        result_state=primary.result_state))
    db.flush()
    db.add_all(items)
    db.flush()
    touch_scope(db, course_id)
    next_question(db, course_id)
    return AnswerResult(question_id=question_id, topic=primary.result_state, idempotent_replay=False,
                        topics=[item.result_state for item in items])


def set_session_paused(db, course_id, paused):
    lock_course(db, course_id)
    plan = db.get(PlannerDecision, course_id)
    if plan is None:
        plan = _save_plan(db, course_id, "WAIT", "")
    plan.session_paused = paused
    task = db.get(QuestionPlanningTask, course_id)
    if paused:
        plan.action, plan.reason = "PAUSED", "已暂停；当前问题、未知项和用户决定均保留。"
        if task and task.status in ("PENDING", "RUNNING"):
            task.status, task.lease_owner, task.lease_expires_at = "PAUSED", None, None
    else:
        if _remaining_question_budget(plan) == 0:
            plan.questions_asked = 0
            plan.round_id += 1
        next_question(db, course_id)
    db.flush()
    return plan
