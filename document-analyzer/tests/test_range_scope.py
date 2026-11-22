"""Hierarchical range claims on SQLite, distinct from PostgreSQL/model QA."""

import json
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app import background_planner
from app.ai_question_planner import AIQuestionPlanner
from app.api.schemas import ScopeClaimActionRequest, ScopeClaimCorrectionRequest
from app.config import Settings, settings
from app.db import (
    DocumentLifecycle,
    PlannerDecision,
    QuestionContext,
    QuestionPlanningTask,
    RangeSession,
    ScopeAnswer,
    ScopeClaim,
    ScopeQuestion,
)
from app.discovery import ensure_discovery
from app.question_agent import AnswerInput
from app.range_scope import (
    build_scope_options,
    change_claim,
    publish_scope_question,
    save_scope_queue,
    scope_assessments,
    sync_scope_units,
)
from app.scope_common import ScopeServiceError
from app.scope_engine import (
    answer_question,
    next_question,
    publish_question,
    save_question_batch,
    set_session_paused,
)
from tests.scope_sqlite import analysis_job, course, document, topic
from tests.scope_sqlite import scope_db as scope_db  # noqa: PLC0414 - pytest fixture re-export
from tests.test_ai_workspace_api import account_api as account_api  # noqa: PLC0414 - pytest fixture re-export
from tests.test_ai_workspace_api import owned_course


@pytest.fixture(autouse=True)
def hierarchical_policy(monkeypatch):
    monkeypatch.setattr(settings, "hierarchical_scope_enabled", True)
    monkeypatch.setattr(settings, "ai_question_planning_enabled", True)
    monkeypatch.setattr(settings, "max_questions_per_evidence_round", None)


def material(db, c, *, doc=None, name="课堂课件.pdf", chapter="树", names=("二叉搜索树", "堆", "字典树")):
    doc = doc or document(db, c.id, filename=name)
    rows = [topic(db, c.id, name=label, chapter=chapter, source_refs=[{
        "document_id": str(doc.id), "source_type": doc.source_type, "page": index * 4 + 1,
        "content_role": "EXPLANATION", "extraction_quality": .95, "quote": f"课堂实际讲解{label}的自制测试原文。"}])
        for index, label in enumerate(names)]
    return doc, rows


def assessments(db, cid):
    from app.db import ScopeTopic
    rows = db.scalars(select(ScopeTopic).where(ScopeTopic.course_id == cid)).all()
    return scope_assessments(db, cid, rows, {row.id: ensure_discovery(db, row) for row in rows})


def answer_scope(db, cid, unit, coverage="ALL", **kwargs):
    q = publish_scope_question(db, cid, unit, {"selection_method": "AI"})
    body = AnswerInput(scope_answer={"coverage": coverage, **kwargs}, idempotency_key=uuid4())
    answer_question(db, cid, q.id, body)
    answer_id = db.scalar(select(ScopeAnswer.id).where(ScopeAnswer.question_id == q.id))
    return q, db.scalar(select(ScopeClaim).where(ScopeClaim.answer_id == answer_id))


def test_hierarchical_policy_is_production_default():
    assert Settings(_env_file=None).hierarchical_scope_enabled


def test_all_claim_is_only_overlay_and_never_confirms_children_or_textbook_only(scope_db):
    db = scope_db
    c = course(db)
    doc, rows = material(db, c)
    textbook = document(db, c.id, filename="教材.pdf", source_type="TEXTBOOK")
    red_black = topic(db, c.id, name="红黑树", chapter="树", source_refs=[{
        "document_id": str(textbook.id), "source_type": "TEXTBOOK", "content_role": "EXPLANATION", "quote": "教材中的红黑树。"}])
    reference = topic(db, c.id, name="参考附录", chapter="树", source_refs=[{
        "document_id": str(doc.id), "content_role": "REFERENCE", "extraction_quality": .95}])
    low = topic(db, c.id, name="低质量候选", source_refs=[{
        "document_id": str(doc.id), "content_role": "EXPLANATION", "extraction_quality": .2}])
    units = sync_scope_units(db, c.id)
    assert len(units) == 1 and set(units[0].member_topic_ids) == {str(row.id) for row in rows}
    before = [(row.status, row.confidence, row.revision, row.retry_after) for row in rows]
    q, claim = answer_scope(db, c.id, units[0])
    inferred, _claims, progress = assessments(db, c.id)
    assert [(row.status, row.confidence, row.revision, row.retry_after) for row in rows] == before
    assert set(inferred) == {str(row.id) for row in rows}
    assert all(value["confidence"] == .85 and value["inferred_status"] == "LIKELY_COVERED" for value in inferred.values())
    assert all(str(row.id) not in inferred and row.status == "UNCERTAIN" for row in (red_black, reference, low))
    assert claim.coverage == "ALL" and db.get(QuestionContext, q.id).kind == "ASK_SCOPE"
    assert progress["inferred_count"] == 3 and progress["answered_scope_count"] == 1


def test_cutoff_and_exceptions_are_explicit_and_partial_without_cutoff_infers_nothing(scope_db):
    db = scope_db
    c = course(db)
    _doc, rows = material(db, c)
    unit = sync_scope_units(db, c.id)[0]
    _q, claim = answer_scope(db, c.id, unit, "PARTIAL", cutoff_position=5, exception_topic_ids=[rows[1].id])
    inferred, _claims, _stats = assessments(db, c.id)
    assert inferred[str(rows[0].id)]["inferred_status"] == "LIKELY_COVERED"
    assert str(rows[1].id) not in inferred
    assert inferred[str(rows[2].id)]["inferred_status"] == "LIKELY_NOT_COVERED"
    corrected, _replay = change_claim(db, c.id, claim.id, ScopeClaimCorrectionRequest(course_id=c.id,
        idempotency_key=uuid4(), scope_answer={"coverage": "PARTIAL"}))
    assert corrected["coverage"] == "PARTIAL" and assessments(db, c.id)[0] == {}


def test_explicit_topic_decisions_and_conflicts_override_overlay_without_expiring_claim(scope_db):
    db = scope_db
    c = course(db)
    _doc, rows = material(db, c)
    unit = sync_scope_units(db, c.id)[0]
    _q, claim = answer_scope(db, c.id, unit)
    rows[0].status, rows[0].teaching_depth, rows[0].confidence = "NOT_COVERED", "NOT_COVERED", 1
    rows[0].revision += 1
    ensure_discovery(db, rows[1]).has_conflict = True
    sync_scope_units(db, c.id)
    inferred, _claims, _stats = assessments(db, c.id)
    assert str(rows[0].id) not in inferred and str(rows[1].id) not in inferred
    assert str(rows[2].id) in inferred and claim.status == "ACTIVE" and unit.is_active


def test_same_content_reparse_and_leaf_revision_keep_claim_but_real_evidence_stales_it(scope_db):
    db = scope_db
    c = course(db)
    _doc, rows = material(db, c)
    unit = sync_scope_units(db, c.id)[0]
    _q, claim = answer_scope(db, c.id, unit)
    for row in rows:
        row.source_refs = [source | {"chunk_id": str(uuid4())} for source in row.source_refs]
        row.revision += 1
    assert sync_scope_units(db, c.id)[0].id == unit.id and claim.status == "ACTIVE"
    rows[0].source_refs = [source | {"quote": "确实改变后的课堂原文。"} for source in rows[0].source_refs]
    new_unit = sync_scope_units(db, c.id)[0]
    assert new_unit.id != unit.id and claim.status == "STALE" and not unit.is_active
    assert assessments(db, c.id)[0] == {}


def test_unsure_scope_does_not_reask_or_pause_every_child(scope_db):
    db = scope_db
    c = course(db)
    _doc, rows = material(db, c)
    unit = sync_scope_units(db, c.id)[0]
    q, claim = answer_scope(db, c.id, unit, "UNSURE")
    assert claim.status == "ACTIVE" and not build_scope_options(db, c.id)
    assert next_question(db, c.id) is None and db.get(PlannerDecision, c.id).action == "SCOPE_OUTLINE_READY"
    assert db.get(ScopeQuestion, q.id).status == "ANSWERED"
    assert all(row.revision == 0 and row.retry_after is None and ensure_discovery(db, row).paused_hash is None for row in rows)


def test_correct_then_revoke_never_resurrects_superseded_claim_and_is_idempotent(scope_db):
    db = scope_db
    c = course(db)
    _doc, _rows = material(db, c)
    unit = sync_scope_units(db, c.id)[0]
    _q, first = answer_scope(db, c.id, unit, "ALL")
    correction = ScopeClaimCorrectionRequest(course_id=c.id, idempotency_key=uuid4(), scope_answer={"coverage": "NONE"})
    changed, replay = change_claim(db, c.id, first.id, correction)
    assert not replay and first.status == "SUPERSEDED"
    assert all(value["inferred_status"] == "LIKELY_NOT_COVERED" for value in assessments(db, c.id)[0].values())
    assert change_claim(db, c.id, first.id, correction) == (changed, True)
    second = db.get(ScopeClaim, UUID(changed["id"]))
    revoke = ScopeClaimActionRequest(course_id=c.id, idempotency_key=uuid4())
    removed, replay = change_claim(db, c.id, second.id, revoke, revoke=True)
    assert removed["status"] == "REVOKED" and not replay and first.status == "SUPERSEDED"
    assert assessments(db, c.id)[0] == {}
    assert change_claim(db, c.id, second.id, revoke, revoke=True) == (removed, True)


def test_multisource_negative_is_not_global_and_any_positive_source_supports_coverage(scope_db):
    db = scope_db
    c = course(db)
    doc1, rows = material(db, c, names=("共享知识点",))
    doc2 = document(db, c.id, filename="另一份课堂课件.pdf")
    rows[0].source_refs = rows[0].source_refs + [rows[0].source_refs[0] | {"document_id": str(doc2.id)}]
    units = sync_scope_units(db, c.id)
    first = next(unit for unit in units if unit.document_id == doc1.id)
    second = next(unit for unit in units if unit.document_id == doc2.id)
    answer_scope(db, c.id, first, "NONE")
    assert assessments(db, c.id)[0] == {}
    # The previous answer has queued range planning, not published a second OPEN.
    _q, positive = answer_scope(db, c.id, second, "ALL")
    assert assessments(db, c.id)[0][str(rows[0].id)]["inferred_status"] == "LIKELY_COVERED"
    change_claim(db, c.id, positive.id, ScopeClaimCorrectionRequest(course_id=c.id,
        idempotency_key=uuid4(), scope_answer={"coverage": "NONE"}))
    assert assessments(db, c.id)[0][str(rows[0].id)]["inferred_status"] == "LIKELY_NOT_COVERED"


def test_reanalysis_preserves_current_and_deferred_scope_queue(scope_db):
    db = scope_db
    c = course(db)
    doc1, _rows1 = material(db, c, names=("前一范围",))
    doc2, _rows2 = material(db, c, name="第二份.pdf", chapter="图", names=("后续范围",))
    units = sync_scope_units(db, c.id)
    first = next(unit for unit in units if unit.document_id == doc1.id)
    second = next(unit for unit in units if unit.document_id == doc2.id)
    q = publish_scope_question(db, c.id, first)
    save_scope_queue(db, c.id, [{"scope_unit_id": str(second.id), "selection_method": "AI"}])
    job1 = analysis_job(db, doc1, status="RUNNING")
    assert next_question(db, c.id) is None and q.status == "OPEN"
    with pytest.raises(ScopeServiceError, match="being analyzed"):
        answer_question(db, c.id, q.id, AnswerInput(scope_answer={"coverage": "ALL"}, idempotency_key=uuid4()))
    job1.status = "SUCCEEDED"
    db.flush()
    assert next_question(db, c.id).id == q.id
    job2 = analysis_job(db, doc2, status="RUNNING")
    answer_question(db, c.id, q.id, AnswerInput(scope_answer={"coverage": "ALL"}, idempotency_key=uuid4()))
    state = db.get(RangeSession, c.id)
    assert state.scope_queue[0]["status"] == "READY" and db.get(PlannerDecision, c.id).action == "WAIT_ANALYSIS"
    job2.status = "SUCCEEDED"
    db.flush()
    resumed = next_question(db, c.id)
    assert resumed.payload["scope_target"]["unit_id"] == str(second.id)
    assert state.scope_queue[0]["status"] == "PUBLISHED"


def test_scope_answer_exclusive_and_invalid_exceptions_or_cutoff_are_atomic(scope_db):
    db = scope_db
    c = course(db)
    _doc, rows = material(db, c)
    unit = sync_scope_units(db, c.id)[0]
    q = publish_scope_question(db, c.id, unit)
    with pytest.raises(ValidationError):
        AnswerInput(option="没有讲", scope_answer={"coverage": "ALL"}, idempotency_key=uuid4())
    for payload in ({"coverage": "ALL", "exception_topic_ids": [str(uuid4())]}, {"coverage": "PARTIAL", "cutoff_position": 999}):
        with pytest.raises(ScopeServiceError) as error:
            answer_question(db, c.id, q.id, AnswerInput(scope_answer=payload, idempotency_key=uuid4()))
        assert error.value.status_code == 422
    assert q.status == "OPEN" and all(row.revision == 0 for row in rows)
    assert db.scalar(select(func.count()).select_from(ScopeClaim)) == 0
    assert db.scalar(select(func.count()).select_from(ScopeAnswer)) == 0


def test_http_range_claims_progress_history_revoke_and_explicit_detail_mode(account_api):
    client, db, user = account_api
    c = owned_course(db, user)
    _doc, rows = material(db, c)
    unit = sync_scope_units(db, c.id)[0]
    q = publish_scope_question(db, c.id, unit, {"selection_method": "AI"})
    db.commit()
    payload = {"course_id": str(c.id), "question_id": str(q.id), "idempotency_key": str(uuid4()), "scope_answer": {"coverage": "ALL"}}
    assert client.post("/answer", json=payload).status_code == 200
    assert client.post("/answer", json=payload).json()["idempotent_replay"]
    syllabus = client.get(f"/syllabus?course_id={c.id}").json()
    assert syllabus["scope_progress"]["certainty_ratio"] == pytest.approx(.2)
    assert syllabus["scope_progress"]["range_certainty_ratio"] == pytest.approx(.85)
    assert syllabus["scope_progress"]["inferred_count"] == 3 and syllabus["exam_scope_status"] == "UNKNOWN"
    assert all(item["status"] == "UNCERTAIN" and item["scope_assessment"] for chapter in syllabus["chapters"] for item in chapter["topics"])
    assert client.get(f"/questions?course_id={c.id}").json()["reason"] == "SCOPE_OUTLINE_READY"
    events = client.get(f"/courses/{c.id}/history").json()["events"]
    assert len([item for item in events if item["kind"] == "SCOPE_CLAIM"]) == 1
    assert not any(item["kind"] == "ANSWER" for item in events)
    response = client.post("/continue-details", json={"course_id": str(c.id)})
    assert response.status_code == 200 and db.get(RangeSession, c.id).detail_mode
    assert db.get(QuestionPlanningTask, c.id).payload.get("mode") != "RANGE"
    assert all(row.revision == 0 for row in rows)


def test_textbook_only_course_still_limits_automatic_boundary_questions(scope_db, monkeypatch):
    monkeypatch.setattr(settings, "ai_question_planning_enabled", False)
    db = scope_db
    c = course(db)
    doc = document(db, c.id, source_type="TEXTBOOK")
    rows = [topic(db, c.id, name=f"教材边界{index}", source_refs=[{
        "document_id": str(doc.id), "source_type": "TEXTBOOK", "content_role": "EXPLANATION"}]) for index in range(10)]
    for row in rows:
        ensure_discovery(db, row).uncertainty_reasons = ["TEXTBOOK_ONLY"]
    for _index in range(3):
        q = next_question(db, c.id)
        assert q is not None and not q.payload.get("scope_target")
        answer_question(db, c.id, q.id, AnswerInput(option="没有讲", idempotency_key=uuid4()))
    assert next_question(db, c.id) is None
    assert db.get(RangeSession, c.id).critical_questions_asked == 3
    assert db.get(PlannerDecision, c.id).action == "REQUEST_MATERIAL"
    assert sum(row.revision == 0 for row in rows) == 7


def test_last_scope_disappearing_obsoletes_old_question_instead_of_stranding_it(scope_db):
    db = scope_db
    c = course(db)
    doc, _rows = material(db, c)
    unit = sync_scope_units(db, c.id)[0]
    q = publish_scope_question(db, c.id, unit)
    db.get(DocumentLifecycle, doc.id).is_active = False
    assert next_question(db, c.id) is None
    assert q.status == "OBSOLETE" and not unit.is_active
    assert db.get(PlannerDecision, c.id).action == "REQUEST_MATERIAL"
    with pytest.raises(ScopeServiceError, match="obsolete"):
        answer_question(db, c.id, q.id, AnswerInput(scope_answer={"coverage": "ALL"}, idempotency_key=uuid4()))


def test_conflicts_remain_askable_at_detail_limit_and_only_real_evidence_resets_it(scope_db, monkeypatch):
    db = scope_db
    c = course(db)
    _doc, rows = material(db, c)
    unit = sync_scope_units(db, c.id)[0]
    _q, claim = answer_scope(db, c.id, unit)
    state = db.get(RangeSession, c.id)
    state.critical_questions_asked = 3
    rows[0].status, rows[0].confidence, rows[0].teaching_depth = "CONFIRMED", 1, "DETAILED"
    ensure_discovery(db, rows[0]).has_conflict = True
    assert next_question(db, c.id) is None
    task = db.get(QuestionPlanningTask, c.id)
    assert db.get(PlannerDecision, c.id).action == "PLANNING" and task.payload["batch_size"] >= 1
    assert task.payload["candidates"][0]["has_conflict"] and state.critical_questions_asked == 3
    monkeypatch.setattr(settings, "ai_question_planning_enabled", False)
    q = next_question(db, c.id)
    assert db.get(QuestionContext, q.id).kind == "CLARIFY_CONFLICT" and state.critical_questions_asked == 3
    answer_question(db, c.id, q.id, AnswerInput(option="不确定", idempotency_key=uuid4()))
    assert next_question(db, c.id) is None  # Same-evidence unsure does not loop.
    assert state.critical_questions_asked == 3 and claim.status == "ACTIVE"
    for row in rows:
        row.source_refs = [source | {"chunk_id": str(uuid4())} for source in row.source_refs]
    next_question(db, c.id)
    assert state.critical_questions_asked == 3 and claim.status == "ACTIVE"
    rows[1].source_refs = [source | {"quote": "更新后的真实课堂范围证据。"} for source in rows[1].source_refs]
    next_question(db, c.id)
    assert state.critical_questions_asked == 0 and claim.status == "STALE"


def test_ordinary_cached_detail_waits_for_explicit_continue_after_critical_limit(scope_db):
    from app.scope_engine import save_question_batch
    db = scope_db
    c = course(db)
    _doc, rows = material(db, c)
    unit = sync_scope_units(db, c.id)[0]
    answer_scope(db, c.id, unit)
    state = db.get(RangeSession, c.id)
    batch = save_question_batch(db, c.id, [{"topic_ids": [str(rows[0].id)], "question": "核对明确候选。",
        "reason": "自制缓存", "selection_method": "AI", "expected_information_gain": .8}])
    state.critical_questions_asked = 3
    assert next_question(db, c.id) is None and db.get(PlannerDecision, c.id).action == "SCOPE_OUTLINE_READY"
    assert batch.questions[0]["status"] == "READY"
    state.detail_mode = True
    assert next_question(db, c.id).payload["related_topics"] == [str(rows[0].id)]


def test_cross_document_explicit_skip_blocks_overlay_and_becomes_a_key_boundary(scope_db):
    db = scope_db
    c = course(db)
    _doc, rows = material(db, c)
    skipped_doc = document(db, c.id, filename="明确跳过的课堂记录.pdf")
    rows[0].source_refs = rows[0].source_refs + [{"document_id": str(skipped_doc.id), "source_type": "TEACHER_SLIDES",
        "content_role": "EXPLICIT_SKIP", "extraction_quality": .95, "quote": "课堂明确说这一部分跳过。"}]
    unit = sync_scope_units(db, c.id)[0]
    answer_scope(db, c.id, unit)
    inferred, _claims, _progress = assessments(db, c.id)
    assert str(rows[0].id) not in inferred and str(rows[1].id) in inferred
    task = db.get(QuestionPlanningTask, c.id)
    assert task.payload.get("mode") != "RANGE"
    assert [item["id"] for item in task.payload["candidates"]] == [str(rows[0].id)]
    assert rows[0].status == "UNCERTAIN" and rows[0].revision == 0


def test_worker_publishes_conflict_before_old_ordinary_cache_at_detail_limit(scope_db, monkeypatch):
    db = scope_db
    c = course(db)
    _doc, rows = material(db, c)
    unit = sync_scope_units(db, c.id)[0]
    answer_scope(db, c.id, unit)
    old = save_question_batch(db, c.id, [{"topic_ids": [str(rows[0].id)], "question": "普通缓存。",
        "reason": "缓存", "selection_method": "AI", "expected_information_gain": .5}])
    state = db.get(RangeSession, c.id)
    state.critical_questions_asked = 3
    rows[1].status, rows[1].confidence, rows[1].teaching_depth = "CONFIRMED", 1, "BRIEF"
    ensure_discovery(db, rows[1]).has_conflict = True
    next_question(db, c.id)
    db.commit()
    sessions = sessionmaker(db.get_bind(), expire_on_commit=False)
    monkeypatch.setattr(background_planner, "SessionLocal", sessions)
    calls = []

    class Chain:
        def invoke(self, messages):
            calls.append(True)
            option = json.loads(messages[-1][1])["question_options"][0]
            return {"questions": [{"group_id": option["id"], "reason": "先澄清真实冲突。", "expected_information_gain": .9}]}

    monkeypatch.setattr(background_planner, "AIQuestionPlanner", lambda cfg, **kwargs:
        AIQuestionPlanner(cfg, chain=Chain(), **kwargs))
    assert background_planner.process_planning_task(background_planner.claim_planning_task())
    db.expire_all()
    q = db.scalar(select(ScopeQuestion).where(ScopeQuestion.course_id == c.id, ScopeQuestion.status == "OPEN"))
    assert q.topic_id == rows[1].id and db.get(QuestionContext, q.id).kind == "CLARIFY_CONFLICT"
    assert old.questions[0]["status"] == "READY" and state.critical_questions_asked == 3 and len(calls) == 1


def test_policy_upgrade_preserves_answers_and_manual_pause_but_replaces_unanswered_leaf_queue(scope_db, monkeypatch):
    db = scope_db
    c = course(db)
    _doc, rows = material(db, c)
    monkeypatch.setattr(settings, "hierarchical_scope_enabled", False)
    q = publish_question(db, c.id, [rows[0]], method="AI")
    batch = save_question_batch(db, c.id, [{"topic_ids": [str(row.id)], "question": "旧细节题。", "reason": "旧规划",
        "selection_method": "AI", "expected_information_gain": .5} for row in rows[1:]])
    answer_question(db, c.id, q.id, AnswerInput(option="不确定", idempotency_key=uuid4()))
    old_pending = db.scalar(select(ScopeQuestion).where(ScopeQuestion.course_id == c.id, ScopeQuestion.status == "OPEN"))
    saved_pause = ensure_discovery(db, rows[0]).paused_hash
    set_session_paused(db, c.id, True)
    monkeypatch.setattr(settings, "hierarchical_scope_enabled", True)
    assert next_question(db, c.id) is None and old_pending.status == "OPEN"
    assert db.get(RangeSession, c.id) is None
    set_session_paused(db, c.id, False)
    assert old_pending.status == "OBSOLETE" and batch.status == "EXHAUSTED"
    assert batch.questions[-1]["skip_reason"] == "POLICY_CHANGED"
    assert db.scalar(select(func.count()).select_from(ScopeAnswer)) == 1
    assert db.get(ScopeQuestion, q.id).status == "ANSWERED"
    assert ensure_discovery(db, rows[0]).paused_hash == saved_pause and rows[0].revision == 1
    assert db.get(QuestionPlanningTask, c.id).payload["mode"] == "RANGE"


def test_disabled_ai_uses_persistent_rule_scope_queue_without_worker_or_model(scope_db, monkeypatch):
    from unittest.mock import Mock

    from app import background_range_planner
    monkeypatch.setattr(settings, "ai_question_planning_enabled", False)
    forbidden = Mock(side_effect=AssertionError("Disabled AI configuration called a model"))
    monkeypatch.setattr(background_range_planner, "AIRangePlanner", forbidden)
    db = scope_db
    c = course(db)
    material(db, c, chapter="树", names=("树范围",))
    material(db, c, name="图课件.pdf", chapter="图", names=("图范围",))
    first = next_question(db, c.id)
    assert db.get(QuestionContext, first.id).selection_method == "RULE"
    assert first.payload["scope_target"]["member_count"] == 1
    state = db.get(RangeSession, c.id)
    assert len(state.scope_queue) == 2 and state.scope_queue[1]["status"] == "READY"
    answer_question(db, c.id, first.id, AnswerInput(scope_answer={"coverage": "ALL"}, idempotency_key=uuid4()))
    second = db.scalar(select(ScopeQuestion).where(ScopeQuestion.course_id == c.id, ScopeQuestion.status == "OPEN"))
    assert second.id != first.id and db.get(QuestionContext, second.id).selection_method == "RULE"
    assert db.get(QuestionPlanningTask, c.id) is None
    forbidden.assert_not_called()
