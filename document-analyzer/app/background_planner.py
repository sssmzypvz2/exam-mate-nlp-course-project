"""Durable question selection. Model calls run outside all database transactions."""
import logging
import threading
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import or_, select, update

from app.ai_question_planner import AIPlannerError, AIQuestionPlanner, build_question_options
from app.config import settings
from app.db import Course, PlannerDecision, QuestionPlanningTask, ScopeQuestion, ScopeTopic, SessionLocal
from app.discovery import ensure_discovery
from app.scope_engine import (active_documents, consume_question_batch, next_question,
                              planning_snapshot, save_question_batch)

logger = logging.getLogger(__name__)


class PlanningLost(RuntimeError):
    pass


def now():
    return datetime.now(UTC)


def _active(db, course_id, owner, snapshot_hash):
    task = db.get(QuestionPlanningTask, course_id)
    course = db.get(Course, course_id)
    plan = db.get(PlannerDecision, course_id)
    if (task is None or task.status != "RUNNING" or task.lease_owner != owner
            or task.lease_expires_at is None or task.lease_expires_at <= now()
            or task.snapshot_hash != snapshot_hash or course is None or course.archived
            or plan is None or plan.session_paused or planning_snapshot(db, course_id)[0] != snapshot_hash):
        raise PlanningLost("Question planning lease or scope snapshot changed")
    return task


def claim_planning_task():
    if not settings.ai_question_planning_enabled:
        return None
    with SessionLocal.begin() as db:
        ids = db.scalars(select(QuestionPlanningTask.course_id).where(or_(
            QuestionPlanningTask.status == "PENDING",
            (QuestionPlanningTask.status == "RUNNING") & (QuestionPlanningTask.lease_expires_at < now()),
        )).order_by(QuestionPlanningTask.updated_at).limit(10)).all()
        for course_id in ids:
            course = db.scalar(select(Course).where(Course.id == course_id).with_for_update(skip_locked=True))
            if course is None:
                continue
            task = db.scalar(select(QuestionPlanningTask).where(QuestionPlanningTask.course_id == course_id)
                             .with_for_update(skip_locked=True).execution_options(populate_existing=True))
            if task is None or task.status not in ("PENDING", "RUNNING"):
                continue
            if task.status == "RUNNING" and task.lease_expires_at is not None and task.lease_expires_at > now():
                continue
            plan = db.get(PlannerDecision, course_id)
            if course.archived or (plan and plan.session_paused):
                task.status, task.lease_owner, task.lease_expires_at = "PAUSED", None, None
                continue
            if task.payload.get("mode") == "RANGE":
                from app.range_scope import range_snapshot
                current_hash, _ = range_snapshot(db, course_id)
            else:
                current_hash, _ = planning_snapshot(db, course_id)
            if current_hash != task.snapshot_hash:
                task.status = "STALE"
                next_question(db, course_id)
                continue
            force_fallback = task.attempts >= 1
            task.status, task.lease_owner = "RUNNING", uuid4()
            task.lease_expires_at = now() + timedelta(seconds=settings.ai_planning_lease_seconds)
            task.attempts = max(1, task.attempts)
            return {"course_id": course_id, "owner": task.lease_owner, "snapshot_hash": task.snapshot_hash,
                    "payload": task.payload, "force_fallback": force_fallback}
    return None


def _heartbeat(work, stop):
    while not stop.wait(max(1, settings.ai_planning_lease_seconds / 3)):
        try:
            with SessionLocal.begin() as db:
                changed = db.execute(update(QuestionPlanningTask).where(
                    QuestionPlanningTask.course_id == work["course_id"],
                    QuestionPlanningTask.status == "RUNNING", QuestionPlanningTask.lease_owner == work["owner"],
                    QuestionPlanningTask.lease_expires_at > now(),
                ).values(lease_expires_at=now() + timedelta(seconds=settings.ai_planning_lease_seconds)))
                if not changed.rowcount:
                    return
        except Exception:
            logger.warning("Question planning heartbeat failed for course %s", work["course_id"])


def _fallback_batch(candidates, code, size):
    # Reuse the AI's explicit safe options: nearby evidence can save user actions,
    # without broadening an answer to any unlisted topic or merging granularities.
    options = build_question_options(candidates)
    ranked = sorted(options, key=lambda item: (not item["has_conflict"],
        -item["estimated_uncertainty_reduction"], -item["base_priority_sum"], item["id"]))
    if not ranked:
        raise PlanningLost("No eligible question candidate remains")
    return {"questions": [{"topic_ids": option["topic_ids"], "question": option["question"],
        "reason": f"AI 规划暂不可用（{code}），本题使用规则回退，按明确来源组比较不确定性减少量与重要性。",
        "expected_information_gain": None, "selection_method": "RULE_FALLBACK"}
        for option in ranked[:min(20, size)]], "diagnostics": []}


def _validate_choice(db, work, choice):
    ids = [UUID(str(value)) for value in choice["topic_ids"]]
    allowed = {UUID(item["id"]) for item in work["payload"]["candidates"]}
    if not 1 <= len(ids) <= 8 or len(ids) != len(set(ids)) or not set(ids).issubset(allowed):
        raise ValueError("Invalid explicit selection")
    rows = db.scalars(select(ScopeTopic).where(ScopeTopic.course_id == work["course_id"],
        ScopeTopic.id.in_(ids)).with_for_update()).all()
    by_id = {row.id: row for row in rows}
    if len(rows) != len(ids) or len({row.chapter_key for row in rows}) != 1:
        raise ValueError("Invalid chapter or ownership")
    if len(rows) > 1:
        names = [row.name_key for row in rows]
        if (any(ensure_discovery(db, row).has_conflict for row in rows)
                or any(left in right or right in left for index, left in enumerate(names) for right in names[index + 1:])):
            raise ValueError("Unsafe grouping")
        if rows[0].chapter_key in ("未识别章节", "未知章节", "unknown"):
            common = set.intersection(*[
                {str(source["document_id"]) for source in row.source_refs if source.get("document_id")}
                for row in rows])
            owned_active = {str(value) for value in active_documents(db, work["course_id"])}
            if not common.intersection(owned_active):
                raise ValueError("Unknown-chapter grouping requires one shared active course document")
    return [by_id[value] for value in ids]


def process_planning_task(work):
    if work["payload"].get("mode") == "RANGE":
        from app.background_range_planner import process_range_planning_task
        return process_range_planning_task(work)
    stop = threading.Event()
    heartbeat = threading.Thread(target=_heartbeat, args=(work, stop), daemon=True)
    heartbeat.start()
    def guard():
        with SessionLocal() as db:
            _active(db, work["course_id"], work["owner"], work["snapshot_hash"])
    error_code = None
    size = min(20, max(1, int(work["payload"].get("batch_size", settings.ai_question_batch_size))))
    try:
        guard()
        if work["force_fallback"]:
            error_code = "AI_PLANNER_INTERRUPTED"
            response = _fallback_batch(work["payload"]["candidates"], error_code, size)
        else:
            try:
                response = AIQuestionPlanner(settings, on_before_request=guard).choose_batch(
                    work["payload"]["candidates"], batch_size=size)
            except PlanningLost:
                raise
            except AIPlannerError as error:
                error_code = error.code
                response = _fallback_batch(work["payload"]["candidates"], error_code, size)
            except Exception:
                error_code = "AI_PLANNER_RESPONSE_INVALID"
                response = _fallback_batch(work["payload"]["candidates"], error_code, size)
        with SessionLocal.begin() as db:
            # Publication follows the domain lock order. The AI call above owns no transaction.
            db.scalar(select(Course).where(Course.id == work["course_id"]).with_for_update())
            task = db.scalar(select(QuestionPlanningTask).where(QuestionPlanningTask.course_id == work["course_id"])
                             .with_for_update())
            try:
                _active(db, work["course_id"], work["owner"], work["snapshot_hash"])
            except PlanningLost:
                if task and task.lease_owner == work["owner"]:
                    course = db.get(Course, work["course_id"])
                    plan = db.get(PlannerDecision, work["course_id"])
                    if course.archived or plan.session_paused:
                        task.status, task.lease_owner, task.lease_expires_at = "PAUSED", None, None
                    elif planning_snapshot(db, work["course_id"])[0] != work["snapshot_hash"]:
                        task.status, task.lease_owner, task.lease_expires_at = "STALE", None, None
                        next_question(db, work["course_id"])
                    # An expired owner on the SAME snapshot remains recoverable.
                    # claim_planning_task will use a rule fallback, never pay twice.
                return False
            if db.scalar(select(ScopeQuestion.id).where(ScopeQuestion.course_id == work["course_id"], ScopeQuestion.status == "OPEN")):
                task.status, task.lease_owner, task.lease_expires_at = "STALE", None, None
                next_question(db, work["course_id"])
                return False
            valid, used = [], set()
            diagnostics = list(response.get("diagnostics", [])) if isinstance(response, dict) else []
            proposed = response.get("questions", []) if isinstance(response, dict) else []
            if not isinstance(proposed, list):
                proposed = []
            for index, choice in enumerate(proposed[:size]):
                try:
                    selected = _validate_choice(db, work, choice)
                    identifiers = {row.id for row in selected}
                    if used.intersection(identifiers):
                        raise ValueError("Duplicate batch topic")
                    used.update(identifiers)
                    valid.append(choice)
                except (ValueError, KeyError, TypeError):
                    diagnostics.append({"index": index, "code": "BATCH_SELECTION_INVALID"})
            if not valid:
                error_code = "AI_PLANNER_RESPONSE_INVALID"
                valid = _fallback_batch(work["payload"]["candidates"], error_code, size)["questions"]
            batch = save_question_batch(db, work["course_id"], valid, diagnostics,
                                        expected_snapshot_hash=work["snapshot_hash"])
            documents = active_documents(db, work["course_id"])
            from app.db import Job
            analyzing = {str(value) for value in db.scalars(select(Job.document_id).where(
                Job.document_id.in_(list(documents)), Job.status.in_(["QUEUED", "RUNNING"]))).all()}
            from app.db import RangeSession
            range_state = db.get(RangeSession, work["course_id"]) if settings.hierarchical_scope_enabled else None
            conflicts_only = bool(range_state and not range_state.detail_mode
                and range_state.critical_questions_asked >= settings.scope_critical_question_limit)
            consume_question_batch(db, work["course_id"], documents, analyzing, conflicts_only=conflicts_only)
            task.status, task.error_code = "FAILED" if error_code else "SUCCEEDED", error_code
            task.result_payload = {"batch_id": str(batch.id), "questions": valid, "diagnostics": diagnostics}
            task.lease_owner = task.lease_expires_at = None
        return True
    except PlanningLost:
        return False
    finally:
        stop.set()
        heartbeat.join(timeout=5)


def planning_loop(stop):
    while not stop.is_set():
        try:
            work = claim_planning_task()
            if work:
                process_planning_task(work)
                continue
        except Exception:
            logger.warning("Background question planning failed; its durable task can be recovered")
        stop.wait(1)
