"""Durable range batches; provider calls run outside all DB transactions."""
import threading

from sqlalchemy import select

from app import background_planner as legacy
from app.ai_question_planner import AIPlannerError
from app.config import settings
from app.db import Course, PlannerDecision, QuestionPlanningTask, RangeSession, ScopeQuestion
from app.range_planner import AIRangePlanner, canonical_scope_choice, prepare_scope_options
from app.range_scope import consume_scope_queue, range_snapshot, save_scope_queue
from app.scope_engine import next_question


def _active(db, work):
    course_id = work["course_id"]
    task = db.get(QuestionPlanningTask, course_id)
    course = db.get(Course, course_id)
    plan = db.get(PlannerDecision, course_id)
    state = db.get(RangeSession, course_id)
    if (task is None or task.status != "RUNNING" or task.lease_owner != work["owner"]
            or task.lease_expires_at is None or task.lease_expires_at <= legacy.now()
            or task.snapshot_hash != work["snapshot_hash"] or task.payload.get("mode") != "RANGE"
            or course is None or course.archived or plan is None or plan.session_paused
            or state is None or state.detail_mode
            or range_snapshot(db, course_id)[0] != work["snapshot_hash"]):
        raise legacy.PlanningLost("Range planning lease or scope snapshot changed")
    return task


def _fallback(work, code, size):
    options = prepare_scope_options(work["payload"]["scope_unit_options"])
    return {"questions": [canonical_scope_choice(option,
        reason=f"AI 范围规划暂不可用（{code}），本题明确使用资料与章节范围的规则回退。",
        selection_method="RULE_FALLBACK") for option in options[:size]], "diagnostics": []}


def _invalidate_owned_task(db, work, task):
    """An old worker cannot clear a new owner or pay twice for an expired lease."""
    if task is None or task.lease_owner != work["owner"]:
        return
    course = db.get(Course, work["course_id"])
    plan = db.get(PlannerDecision, work["course_id"])
    state = db.get(RangeSession, work["course_id"])
    if course is None or course.archived or (plan and plan.session_paused) or (state and state.detail_mode):
        task.status, task.lease_owner, task.lease_expires_at = "PAUSED", None, None
    elif task.payload.get("mode") != "RANGE" or range_snapshot(db, work["course_id"])[0] != work["snapshot_hash"]:
        task.status, task.lease_owner, task.lease_expires_at = "STALE", None, None
        next_question(db, work["course_id"])
    # Same-snapshot expiry remains RUNNING+expired. The claim path uses a rule
    # fallback on recovery instead of another paid provider request.


def process_range_planning_task(work):
    size = work["payload"].get("max_questions", 20)
    if isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= 20:
        raise legacy.PlanningLost("Invalid range question cap")
    stop = threading.Event()
    heartbeat = threading.Thread(target=legacy._heartbeat, args=(work, stop), daemon=True)
    heartbeat.start()

    def guard():
        with legacy.SessionLocal() as db:
            _active(db, work)

    error_code = None
    try:
        guard()
        if work["force_fallback"]:
            error_code = "AI_PLANNER_INTERRUPTED"
            response = _fallback(work, error_code, size)
        else:
            try:
                response = AIRangePlanner(settings, on_before_request=guard).choose_batch(
                    work["payload"]["scope_unit_options"], max_questions=size)
            except AIPlannerError as error:
                error_code = error.code
                response = _fallback(work, error_code, size)
                response["diagnostics"] = list(getattr(error, "diagnostics", []))
        with legacy.SessionLocal.begin() as db:
            db.scalar(select(Course).where(Course.id == work["course_id"]).with_for_update())
            task = db.scalar(select(QuestionPlanningTask).where(
                QuestionPlanningTask.course_id == work["course_id"]).with_for_update())
            try:
                _active(db, work)
            except legacy.PlanningLost:
                _invalidate_owned_task(db, work, task)
                return False
            if db.scalar(select(ScopeQuestion.id).where(
                ScopeQuestion.course_id == work["course_id"], ScopeQuestion.status == "OPEN")):
                task.status, task.lease_owner, task.lease_expires_at = "STALE", None, None
                next_question(db, work["course_id"])
                return False
            save_scope_queue(db, work["course_id"], response["questions"], response.get("diagnostics", []),
                             expected_snapshot_hash=work["snapshot_hash"])
            consume_scope_queue(db, work["course_id"])
            task.result_payload = {"mode": "RANGE", **response}
            task.status, task.error_code = "FAILED" if error_code else "SUCCEEDED", error_code
            task.lease_owner = task.lease_expires_at = None
        return True
    except legacy.PlanningLost:
        return False
    finally:
        stop.set()
        heartbeat.join(timeout=5)
