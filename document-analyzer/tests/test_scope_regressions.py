"""Course-range stories through production services on SQLite (not PostgreSQL).

No model/OCR is called here. Stored extraction payloads are controlled fixtures;
scope synchronization, constraints, revision/history and planning are actual code.
"""

import copy
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.api.schemas import AliasRequest, AnswerRequest, CorrectionRequest, DocumentUpdate
from app.config import settings
from app.db import (
    CourseScopeRecord,
    DocumentLifecycle,
    PlannerDecision,
    QuestionContext,
    ScopeAnswer,
    ScopeCorrection,
    ScopeQuestion,
    ScopeTopic,
    TopicDiscovery,
)
from app.question_agent import AnswerInput
from app.repositories.course_repository import CourseRepository, latest_successful_jobs
from app.revision_service import add_alias, correct_topic, update_document
from app.scope_common import ScopeServiceError
from app.scope_engine import answer_question, next_question
from app.services.course_service import CourseBackendService
from tests.scope_sqlite import analysis_job, course, document, sync, topic, topic_named
from tests.scope_sqlite import scope_db as scope_db  # noqa: PLC0414 - pytest fixture re-export


def correction(c, target, option=None, action="SET", **changes):
    return CorrectionRequest(
        course_id=c.id,
        topic_id=target.id,
        expected_revision=target.revision,
        action=action,
        option=option,
        idempotency_key=uuid4(),
        **changes,
    )


def stored_upload(filename="replacement.pdf", sha256=None):
    return SimpleNamespace(
        id=uuid4(),
        filename=filename,
        path=Path("test-only-upload.pdf"),
        sha256=sha256 or uuid4().hex * 2,
        retained=False,
    )


def data_structures(db):
    c = course(db)
    for filename, chapter, name in [
        ("lecture1.pdf", "线性表", "线性表"),
        ("lecture2.pdf", "树", "树"),
        ("lecture3.pdf", "图", "图"),
    ]:
        doc = document(db, c.id, filename)
        analysis_job(
            db, doc, [(chapter, [(name, "EXPLANATION", f"课堂详细介绍{name}的基本结构。")])]
        )
    book = document(db, c.id, "textbook.pdf", "TEXTBOOK")
    analysis_job(db, book, [("树", [("红黑树", "EXPLANATION", "红黑树通过颜色和旋转保持平衡。")])])
    sync(db, c.id)
    return c, book


def test_textbook_only_red_black_tree_is_prioritized_and_parent_does_not_propagate(scope_db):
    db = scope_db
    c, _book = data_structures(db)
    red = topic_named(db, c.id, "红黑树")
    parent = topic_named(db, c.id, "树")
    meta = db.get(TopicDiscovery, red.id)
    assert red.status == "UNCERTAIN"
    assert {"TEXTBOOK_ONLY", "CLASSROOM_COVERAGE_GAP"} <= set(meta.uncertainty_reasons)
    pending = next_question(db, c.id)
    assert pending.topic_id == red.id
    assert "课堂资料缺少对应线索" in pending.payload["question"]
    correct_topic(db, correction(c, parent, "详细讲过"))
    assert parent.status == "CONFIRMED"
    assert red.status == "UNCERTAIN"
    answer_question(db, c.id, pending.id, AnswerInput(option="没有讲", idempotency_key=uuid4()))
    assert red.status == "NOT_COVERED" and red.confidence == 1
    syllabus = CourseBackendService(db).syllabus(c.id)
    assert syllabus.exam_scope_status == "UNKNOWN"
    assert syllabus.completion_status == "PARTIAL"
    assert any(
        t.id == red.id and t.status == "NOT_COVERED" for ch in syllabus.chapters for t in ch.topics
    )


def test_correction_revoke_preserve_history_and_replay_original_snapshots(scope_db):
    db = scope_db
    c = course(db)
    target = topic(db, c.id)
    pending = next_question(db, c.id)
    answer_question(db, c.id, pending.id, AnswerInput(option="没有讲", idempotency_key=uuid4()))
    first_answer = db.scalar(select(ScopeAnswer))
    set_body = correction(c, target, "简单提过")
    confirmed, replay = correct_topic(db, set_body)
    assert not replay and confirmed.status == "CONFIRMED"
    set_event = db.scalar(select(ScopeCorrection))
    assert set_event.supersedes_id == first_answer.id
    assert set_event.previous_state["status"] == "NOT_COVERED"
    revoke_body = correction(c, target, action="REVOKE")
    revoked, replay = correct_topic(db, revoke_body)
    assert not replay and revoked.status == "UNKNOWN" and revoked.confidence == 0
    assert db.get(TopicDiscovery, target.id).active_confirmation_id is None
    replayed, replay = correct_topic(db, set_body)
    assert replay and replayed == confirmed
    assert target.status == "UNKNOWN"
    assert db.scalar(select(func.count()).select_from(ScopeAnswer)) == 1
    assert db.scalar(select(func.count()).select_from(ScopeCorrection)) == 2
    later = db.scalar(select(ScopeCorrection).where(ScopeCorrection.id != set_event.id))
    assert later.supersedes_id == set_event.id
    with pytest.raises(ScopeServiceError, match="different correction"):
        correct_topic(db, set_body.model_copy(update={"option": "详细讲过"}))
    with pytest.raises(ScopeServiceError, match="Topic changed"):
        correct_topic(
            db, correction(c, target, "详细讲过").model_copy(update={"expected_revision": 0})
        )


def test_cross_course_ids_are_rejected_without_mutation(scope_db):
    db = scope_db
    first, second = course(db), course(db, "另一门课")
    target = topic(db, first.id)
    doc = document(db, first.id)
    pending = next_question(db, first.id)
    with pytest.raises(ScopeServiceError, match="Question not found"):
        answer_question(
            db, second.id, pending.id, AnswerInput(option="没有讲", idempotency_key=uuid4())
        )
    with pytest.raises(ScopeServiceError, match="Topic not found"):
        correct_topic(
            db, correction(first, target, "详细讲过").model_copy(update={"course_id": second.id})
        )
    with pytest.raises(ScopeServiceError, match="Topic not found"):
        add_alias(db, AliasRequest(course_id=second.id, topic_id=target.id, name="别名"), [])
    with pytest.raises(ScopeServiceError, match="Document not found"):
        update_document(db, doc.id, DocumentUpdate(course_id=second.id, is_active=False), [])
    assert target.status == "UNCERTAIN" and target.revision == 0
    assert db.get(DocumentLifecycle, doc.id).is_active
    assert db.scalar(select(func.count()).select_from(ScopeAnswer)) == 0
    assert db.scalar(select(func.count()).select_from(ScopeCorrection)) == 0


def test_new_classroom_conflict_keeps_decision_until_clarified_and_acknowledges_evidence(scope_db):
    db = scope_db
    c = course(db)
    book = document(db, c.id, "textbook.pdf", "TEXTBOOK")
    analysis_job(db, book, [("树", [("红黑树", "EXPLANATION", "红黑树维持高度平衡。")])])
    sync(db, c.id)
    first = next_question(db, c.id)
    answer_question(db, c.id, first.id, AnswerInput(option="没有讲", idempotency_key=uuid4()))
    target = topic_named(db, c.id, "红黑树")
    lecture = document(db, c.id, "lecture4.pdf")
    analysis_job(
        db, lecture, [("树", [("红黑树", "EXPLANATION", "今天演示红黑树的插入和旋转操作。")])]
    )
    sync(db, c.id)
    conflict = next_question(db, c.id)
    assert target.status == "NOT_COVERED" and target.confidence == 1
    assert db.get(TopicDiscovery, target.id).has_conflict
    assert db.get(QuestionContext, conflict.id).kind == "CLARIFY_CONFLICT"
    syllabus = CourseBackendService(db).syllabus(c.id)
    assert target.id in syllabus.unresolved_topic_ids
    assert syllabus.chapters[0].coverage.conflict_count == 1
    answer_question(db, c.id, conflict.id, AnswerInput(option="简单提过", idempotency_key=uuid4()))
    assert target.status == "CONFIRMED" and target.teaching_depth == "BRIEF"
    assert not db.get(TopicDiscovery, target.id).has_conflict
    sync(db, c.id)
    assert next_question(db, c.id) is None
    assert db.scalar(select(func.count()).select_from(ScopeQuestion)) == 2


def test_identical_reparse_new_chunk_and_display_name_preserve_question_and_revision(scope_db):
    db = scope_db
    c = course(db)
    doc = document(db, c.id, "lecture-old.pdf")
    previous = analysis_job(db, doc, [("树", [("树", "EXPLANATION", "树是结点组成的层次结构。")])])
    sync(db, c.id)
    pending = next_question(db, c.id)
    target = topic_named(db, c.id, "树")
    revision = target.revision
    old_hash = db.get(TopicDiscovery, target.id).evidence_hash
    doc.filename = "lecture-renamed.pdf"
    reparse = analysis_job(db, doc, status="RUNNING")
    assert next_question(db, c.id) is None
    assert pending.status == "OPEN"
    assert db.get(PlannerDecision, c.id).action == "WAIT_ANALYSIS"
    assert CourseBackendService(db).questions(c.id).question is None
    payload = copy.deepcopy(previous.result)
    source = payload["chapters"][0]["topics"][0]["source"][0]
    source["chunk_id"], source["filename"] = str(uuid4()), doc.filename
    reparse.status, reparse.result = "SUCCEEDED", payload
    db.flush()
    sync(db, c.id)
    assert target.revision == revision
    assert db.get(TopicDiscovery, target.id).evidence_hash == old_hash
    assert next_question(db, c.id).id == pending.id
    assert target.source_refs[0]["filename"] == doc.filename
    assert target.source_refs[0]["chunk_id"] == source["chunk_id"]


def test_explicit_alias_stays_stable_without_merging_problem_and_algorithm(scope_db):
    db = scope_db
    c = course(db)
    doc = document(db, c.id)
    analysis_job(
        db,
        doc,
        [
            (
                "图",
                [
                    ("Dijkstra", "EXPLANATION", "Dijkstra 算法处理非负边的最短路径。"),
                    ("单源最短路径", "EXPLANATION", "单源最短路径是一类图优化问题。"),
                ],
            )
        ],
    )
    sync(db, c.id)
    algorithm = topic_named(db, c.id, "Dijkstra")
    problem = topic_named(db, c.id, "单源最短路径")
    assert algorithm.id != problem.id
    with pytest.raises(ScopeServiceError, match="independent Topic"):
        add_alias(
            db,
            AliasRequest(course_id=c.id, topic_id=algorithm.id, name="单源最短路径"),
            latest_successful_jobs(c.id),
        )
    add_alias(
        db,
        AliasRequest(course_id=c.id, topic_id=algorithm.id, name="狄克斯特拉算法"),
        latest_successful_jobs(c.id),
    )
    analysis_job(
        db,
        doc,
        [
            (
                "图",
                [
                    ("狄克斯特拉算法", "EXPLANATION", "Dijkstra 算法处理非负边的最短路径。"),
                    ("单源最短路径", "EXPLANATION", "单源最短路径是一类图优化问题。"),
                ],
            )
        ],
    )
    sync(db, c.id)
    assert topic_named(db, c.id, "Dijkstra").id == algorithm.id
    assert db.scalar(select(func.count()).select_from(ScopeTopic)) == 2


def test_same_label_in_different_chapters_remains_independent(scope_db):
    db = scope_db
    c = course(db)
    doc = document(db, c.id)
    analysis_job(db, doc, [("排序算法", [("树", "EXPLANATION", "使用排序比较树解释下界。")])])
    sync(db, c.id)
    analysis_job(
        db,
        doc,
        [
            ("排序算法", [("树", "EXPLANATION", "使用排序比较树解释下界。")]),
            ("数据结构", [("树", "EXPLANATION", "树作为层次数据结构。")]),
        ],
    )
    sync(db, c.id)
    rows = db.scalars(select(ScopeTopic).where(ScopeTopic.course_id == c.id)).all()
    assert len(rows) == 2
    assert {row.chapter for row in rows} == {"排序算法", "数据结构"}


def test_archiving_removes_active_evidence_and_cancels_running_jobs(scope_db):
    db = scope_db
    c = course(db)
    doc = document(db, c.id)
    analysis_job(db, doc, [("树", [("树", "EXPLANATION", "树作为层次数据结构。")])])
    sync(db, c.id)
    pending = next_question(db, c.id)
    running = analysis_job(db, doc, status="RUNNING", lease_owner=uuid4())
    output = update_document(
        db,
        doc.id,
        DocumentUpdate(course_id=c.id, is_active=False, expected_revision=0),
        latest_successful_jobs(c.id),
    )
    target = topic_named(db, c.id, "树")
    assert not output["is_active"] and output["revision"] == 1
    assert running.status == "FAILED" and running.error_code == "DOCUMENT_ARCHIVED"
    assert running.lease_owner is None
    assert target.source_refs == [] and target.status == "UNKNOWN"
    assert pending.status == "OBSOLETE"
    assert CourseRepository(db).list_documents(c.id) == []
    assert db.scalars(latest_successful_jobs(c.id)).all() == []
    with pytest.raises(ScopeServiceError, match="Document changed"):
        update_document(
            db, doc.id, DocumentUpdate(course_id=c.id, is_active=True, expected_revision=0), []
        )


def test_replacement_archive_and_same_sha_source_recovery(scope_db):
    db = scope_db
    c = course(db)
    old = document(db, c.id, "old.pdf", "UNKNOWN")
    analysis_job(db, old, [("树", [("树", "EXPLANATION", "树作为层次数据结构。")])])
    sync(db, c.id)
    db.commit()
    service = CourseBackendService(db)
    duplicate = service.register_upload(
        stored_upload(sha256=old.sha256), c.id, None, "TEACHER_SLIDES"
    )
    assert duplicate.duplicate and duplicate.document_id == old.id
    assert old.source_type == "TEACHER_SLIDES"
    assert db.get(PlannerDecision, c.id).action == "ASK_TOPIC"
    service.register_upload(stored_upload(sha256=old.sha256), c.id, None)
    assert old.source_type == "TEACHER_SLIDES"
    replacement = service.register_upload(stored_upload(), c.id, None, "TEACHER_SLIDES", old.id)
    assert not replacement.duplicate
    assert not db.get(DocumentLifecycle, old.id).is_active
    assert db.get(DocumentLifecycle, replacement.document_id).supersedes_id == old.id
    assert {doc.id for doc in CourseRepository(db).list_documents(c.id)} == {
        replacement.document_id
    }
    restored = service.register_upload(stored_upload(sha256=old.sha256), c.id, None)
    assert restored.document_id == old.id and restored.duplicate
    assert db.get(DocumentLifecycle, old.id).is_active
    assert old.source_type == "TEACHER_SLIDES"
    assert db.get(CourseScopeRecord, c.id).material_completeness == "UNKNOWN"


def test_unsure_requires_new_evidence_and_not_just_new_chunk_or_time(scope_db):
    db = scope_db
    c = course(db)
    doc = document(db, c.id)
    analysis_job(db, doc, [("树", [("树", "EXPLANATION", "树作为层次数据结构。")])])
    sync(db, c.id)
    pending = next_question(db, c.id)
    answer_question(db, c.id, pending.id, AnswerInput(option="不确定", idempotency_key=uuid4()))
    target = topic_named(db, c.id, "树")
    target.retry_after = datetime(2000, 1, 1, tzinfo=UTC)
    analysis_job(db, doc, [("树", [("树", "EXPLANATION", "树作为层次数据结构。")])])
    sync(db, c.id)
    assert next_question(db, c.id) is None
    assert db.get(PlannerDecision, c.id).action == "REQUEST_MATERIAL"
    analysis_job(db, doc, [("树", [("树", "WORKED_EXAMPLE", "新课堂例题展示二叉树的遍历。")])])
    sync(db, c.id)
    resumed = next_question(db, c.id)
    assert resumed.id != pending.id
    assert resumed.topic_id == target.id
    assert target.status == "UNCERTAIN"


def test_quality_recovery_is_new_decision_evidence_without_importing_quality_as_certainty(scope_db):
    db = scope_db
    c = course(db)
    doc = document(db, c.id)
    low_quality = analysis_job(db, doc, [("树", [("树", "EXPLANATION", "树作为层次数据结构。")])])
    payload = copy.deepcopy(low_quality.result)
    payload["chapters"][0]["topics"][0]["source"][0]["extraction_quality"] = 0.4
    low_quality.result = payload
    db.flush()
    sync(db, c.id)
    target = topic_named(db, c.id, "树")
    low_hash = db.get(TopicDiscovery, target.id).evidence_hash
    assert next_question(db, c.id) is None
    assert db.get(PlannerDecision, c.id).action == "REQUEST_MATERIAL"
    assert "LOW_EXTRACTION_QUALITY" in db.get(TopicDiscovery, target.id).uncertainty_reasons
    recovered = analysis_job(db, doc, [("树", [("树", "EXPLANATION", "树作为层次数据结构。")])])
    sync(db, c.id)
    assert db.get(TopicDiscovery, target.id).evidence_hash != low_hash
    assert "LOW_EXTRACTION_QUALITY" not in db.get(TopicDiscovery, target.id).uncertainty_reasons
    assert next_question(db, c.id).topic_id == target.id
    assert target.confidence == pytest.approx(0.65)
    assert recovered.result["chapters"][0]["topics"][0]["confidence"] == 0.95


def test_answer_history_topic_and_plan_rollback_together_when_followup_planning_fails(
    scope_db, monkeypatch
):
    db = scope_db
    c = course(db)
    target = topic(db, c.id)
    pending = next_question(db, c.id)
    db.commit()
    previous_revision = db.get(CourseScopeRecord, c.id).revision
    previous_plan = db.get(PlannerDecision, c.id).question_id

    def fail_after_answer(*_args):
        raise RuntimeError("controlled planner failure")

    monkeypatch.setattr("app.scope_engine.next_question", fail_after_answer)
    body = AnswerRequest(
        course_id=c.id, question_id=pending.id, option="没有讲", idempotency_key=uuid4()
    )
    with pytest.raises(RuntimeError, match="controlled planner failure"):
        CourseBackendService(db).answer(body)
    db.expire_all()
    assert db.get(ScopeTopic, target.id).status == "UNCERTAIN"
    assert db.get(ScopeTopic, target.id).revision == 0
    assert db.get(ScopeQuestion, pending.id).status == "OPEN"
    assert db.scalar(select(func.count()).select_from(ScopeAnswer)) == 0
    assert db.get(CourseScopeRecord, c.id).revision == previous_revision
    assert db.get(PlannerDecision, c.id).question_id == previous_plan


def test_event_planning_persists_and_get_does_not_generate(scope_db, monkeypatch):
    db = scope_db
    c = course(db)
    doc = document(db, c.id)
    analysis_job(db, doc, [("树", [("树", "EXPLANATION", "树作为层次数据结构。")])])
    sync(db, c.id)  # The evidence event creates the question without any GET.
    plan = db.get(PlannerDecision, c.id)
    pending = db.get(ScopeQuestion, plan.question_id)
    db.commit()
    monkeypatch.setattr(
        "app.services.course_service.next_question",
        lambda *a: pytest.fail("GET planned a question"),
    )
    monkeypatch.setattr(
        CourseRepository,
        "synchronize_successful_analyses",
        lambda *a: pytest.fail("GET synchronized evidence"),
    )
    before = (plan.questions_asked, plan.revision)
    for _ in range(3):
        result = CourseBackendService(db).questions(c.id)
        assert result.question.id == pending.id
        assert result.reason == "AWAITING_ANSWER"
    assert (plan.questions_asked, plan.revision) == before
    assert db.scalar(select(func.count()).select_from(ScopeQuestion)) == 1


def test_question_budget_cannot_be_reset_by_reads_or_repeat_planning(scope_db, monkeypatch):
    db = scope_db
    monkeypatch.setattr(settings, "max_questions_per_evidence_round", 1)
    c = course(db)
    topic(db, c.id, name="树")
    topic(db, c.id, name="图", importance=0.3)
    pending = next_question(db, c.id)
    answer_question(db, c.id, pending.id, AnswerInput(option="没有讲", idempotency_key=uuid4()))
    plan = db.get(PlannerDecision, c.id)
    assert plan.action == "FINALIZE_PARTIAL" and plan.questions_asked == 1
    db.commit()
    service = CourseBackendService(db)
    for _ in range(3):
        assert service.questions(c.id).reason == "QUESTION_BUDGET"
        assert service.plan(c.id).reason == "QUESTION_BUDGET"
    assert db.get(PlannerDecision, c.id).questions_asked == 1
    assert db.scalar(select(func.count()).select_from(ScopeQuestion)) == 1


def test_sqlite_partial_indexes_keep_history_but_reject_two_open_rows(scope_db):
    db = scope_db
    c = course(db)
    doc = document(db, c.id)
    # Multiple successful historical jobs are legal; only active jobs are unique.
    analysis_job(db, doc)
    analysis_job(db, doc)
    analysis_job(db, doc, status="RUNNING")
    with db.begin_nested(), pytest.raises(IntegrityError), db.begin_nested():
        analysis_job(db, doc, status="QUEUED")
    target = topic(db, c.id)
    pending = next_question(db, c.id)
    duplicate = ScopeQuestion(
        id=uuid4(),
        course_id=c.id,
        topic_id=target.id,
        topic_revision=target.revision,
        priority=0.1,
        payload=pending.payload,
        status="OPEN",
    )
    with pytest.raises(IntegrityError), db.begin_nested():
        db.add(duplicate)
        db.flush()
