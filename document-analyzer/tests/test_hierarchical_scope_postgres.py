"""Real PG hierarchy contracts with self-authored data and a synthetic provider."""
import json
import os
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import background_planner, background_range_planner
from app.api.schemas import (
    AnswerRequest,
    CorrectionRequest,
    ScopeClaimActionRequest,
    ScopeClaimCorrectionRequest,
)
from app.config import settings
from app.db import (
    Base,
    DocumentLifecycle,
    PlannerDecision,
    QuestionContext,
    QuestionPlanningTask,
    RangeSession,
    ScopeClaim,
    ScopeQuestion,
    ScopeTopic,
    ScopeUnit,
)
from app.discovery import refresh_discovery
from app.range_planner import AIRangePlanner
from app.range_scope import publish_scope_question, range_snapshot, sync_scope_units
from app.revision_service import correct_topic
from app.scope_common import ScopeServiceError
from app.scope_engine import next_question, set_session_paused
from app.services.course_service import CourseBackendService
from tests.postgres_helpers import cleanup_courses
from tests.scope_sqlite import analysis_job, course, document, topic

pytestmark = pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="No disposable PostgreSQL")


@pytest.fixture
def hierarchy_pg(monkeypatch):
    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    course_ids = []
    monkeypatch.setattr(settings, "hierarchical_scope_enabled", True)
    monkeypatch.setattr(settings, "ai_question_planning_enabled", True)
    monkeypatch.setattr(settings, "max_questions_per_evidence_round", None)
    monkeypatch.setattr(background_planner, "SessionLocal", sessions)
    try:
        yield sessions, course_ids
    finally:
        with engine.begin() as db:
            cleanup_courses(db, course_ids)
        engine.dispose()


def teaching_doc(db, cid, filename, source_type="TEACHER_SLIDES"):
    doc = document(db, cid, filename=filename, source_type=source_type)
    analysis_job(db, doc)
    return doc


def sourced_topic(db, cid, name, chapter, doc, position=1, role="EXPLANATION", quality=.95, extra_sources=None):
    row = topic(db, cid, name=name, chapter=chapter)
    refs = [{"document_id": str(doc.id), "source_type": doc.source_type, "filename": doc.filename,
        "page": position, "content_role": role, "extraction_quality": quality, "quote": "Self authored course evidence: " + name}]
    refresh_discovery(db, row, refs + (extra_sources or []), classroom_chapter=True)
    return row


def read_syllabus(sessions, cid):
    with sessions() as db:
        return CourseBackendService(db).syllabus(cid)


def answer_scope(sessions, cid, qid, coverage="ALL", **kwargs):
    body = AnswerRequest(course_id=cid, question_id=qid, idempotency_key=uuid4(),
                         scope_answer={"coverage": coverage, **kwargs})
    with sessions() as db:
        response = CourseBackendService(db).answer(body)
    return body, response


def synthetic_range_provider(monkeypatch):
    calls = []

    class Chain:
        def invoke(self, messages):
            payload = json.loads(messages[-1][1])
            calls.append(payload)
            return {"questions": [{"unit_id": item["unit_id"], "label": "Synthetic scope label",
                "reason": "One broad source boundary covers many explicit candidates without confirming them.",
                "expected_information_gain": .9} for item in payload["scope_unit_options"][:payload["max_question_count"]]]}

    monkeypatch.setattr(background_range_planner, "AIRangePlanner",
        lambda cfg, **kwargs: AIRangePlanner(cfg, chain=Chain(), **kwargs))
    return calls


def test_pg_three_scope_answers_cover_large_units_without_confirming_every_topic(hierarchy_pg, monkeypatch):
    sessions, courses = hierarchy_pg
    with sessions.begin() as db:
        c = course(db, "Self authored hierarchy " + uuid4().hex)
        cid = c.id
        courses.append(cid)
        linear = teaching_doc(db, cid, "lecture1-linear.pdf")
        trees = teaching_doc(db, cid, "lecture2-trees.pdf")
        graph = teaching_doc(db, cid, "lecture3-graph.pdf")
        textbook = teaching_doc(db, cid, "textbook.pdf", "TEXTBOOK")
        rows = [sourced_topic(db, cid, f"线性表专题 {index:02d}", "线性表", linear, index + 1) for index in range(24)]
        before_cutoff = sourced_topic(db, cid, "树的遍历", "树", trees, 1)
        at_cutoff = sourced_topic(db, cid, "二叉搜索树", "树", trees, 5)
        after_cutoff = sourced_topic(db, cid, "平衡树旋转", "树", trees, 9)
        explicit = sourced_topic(db, cid, "先前明确未讲的 AVL 扩展", "树", trees, 7)
        explicit.status, explicit.teaching_depth, explicit.confidence = "NOT_COVERED", "NOT_COVERED", 1
        red_black = sourced_topic(db, cid, "红黑树", "树", textbook, 4)
        reference = sourced_topic(db, cid, "课后参考的 B 树", "树", trees, 10, role="REFERENCE")
        poor = sourced_topic(db, cid, "低质量识别项", "树", trees, 11, quality=.3)
        skipped = sourced_topic(db, cid, "课件明确跳过项", "树", trees, 12, role="EXPLICIT_SKIP")
        rows += [before_cutoff, at_cutoff, after_cutoff, explicit, red_black, reference, poor, skipped,
                 sourced_topic(db, cid, "图遍历", "图", graph, 2), sourced_topic(db, cid, "Dijkstra", "图", graph, 6)]
        baseline = {row.id: (row.status, row.confidence, row.teaching_depth, row.revision) for row in rows}
        assert next_question(db, cid) is None
        ids = {"before": str(before_cutoff.id), "at": str(at_cutoff.id), "after": str(after_cutoff.id),
               "explicit": str(explicit.id), "red_black": str(red_black.id), "reference": str(reference.id),
               "poor": str(poor.id), "skipped": str(skipped.id)}
    calls = synthetic_range_provider(monkeypatch)
    with sessions() as db:
        task = db.get(QuestionPlanningTask, cid)
        assert task.status == "PENDING"
        assert task.snapshot_hash == range_snapshot(db, cid)[0]
    work = background_planner.claim_planning_task()
    assert work is not None
    assert work["course_id"] == cid
    assert background_planner.process_planning_task(work)
    assert len(calls) == 1 and len(calls[0]["scope_unit_options"]) == 3
    largest_option = max(calls[0]["scope_unit_options"], key=lambda item: item["member_count"])
    assert largest_option["estimated_uncertainty_reduction"] == pytest.approx(4.8)
    assert largest_option["base_priority_sum"] == pytest.approx(6.72)
    observed = []
    for _ in range(3):
        with sessions() as db:
            q = db.scalar(select(ScopeQuestion).where(ScopeQuestion.course_id == cid, ScopeQuestion.status == "OPEN"))
            assert db.get(QuestionContext, q.id).kind == "ASK_SCOPE"
            target = q.payload["scope_target"]
            observed.append(target["member_count"])
            qid = q.id
        coverage = "PARTIAL" if target["chapter"] == "树" else "NONE" if target["chapter"] == "图" else "ALL"
        body, _ = answer_scope(sessions, cid, qid, coverage, **({"cutoff_position": 5} if coverage == "PARTIAL" else {}))
        with sessions() as db:
            assert CourseBackendService(db).answer(body).idempotent_replay
        assert len(calls) == 1
    assert max(observed) == 24
    data = read_syllabus(sessions, cid)
    output = {str(row.id): row for chapter in data.chapters for row in chapter.topics}
    for key in ("red_black", "reference", "poor", "skipped", "explicit"):
        assert output[ids[key]].scope_assessment is None
    assert output[ids["before"]].scope_assessment["inferred_status"] == "LIKELY_COVERED"
    assert output[ids["at"]].scope_assessment["inferred_status"] == "LIKELY_COVERED"
    assert output[ids["after"]].scope_assessment["inferred_status"] == "LIKELY_NOT_COVERED"
    assert data.scope_progress.inferred_count >= 24
    assert data.scope_progress.range_certainty_ratio > data.scope_progress.certainty_ratio
    assert data.completion_status == "PARTIAL" and data.exam_scope_status == "UNKNOWN"
    with sessions() as db:
        for identifier, original in baseline.items():
            row = db.get(ScopeTopic, identifier)
            assert (row.status, row.confidence, row.teaching_depth, row.revision) == original
        assert len(db.get(RangeSession, cid).scope_queue) == 3


def test_pg_range_hash_survives_explicit_details_but_real_evidence_retires_claim(hierarchy_pg):
    sessions, courses = hierarchy_pg
    with sessions.begin() as db:
        c = course(db)
        cid = c.id
        courses.append(cid)
        doc = teaching_doc(db, cid, "self-authored-hash.pdf")
        first = sourced_topic(db, cid, "第一细节", "固定范围", doc, 1)
        second = sourced_topic(db, cid, "第二细节", "固定范围", doc, 2)
        units = sync_scope_units(db, cid)
        unit_id, unit_hash = units[0].id, units[0].unit_hash
        qid = publish_scope_question(db, cid, units[0]).id
        first_id, second_id = first.id, second.id
    answer_scope(sessions, cid, qid)
    with sessions.begin() as db:
        set_session_paused(db, cid, True)
        correct_topic(db, CorrectionRequest(course_id=cid, topic_id=first_id, expected_revision=0,
            action="SET", option="详细讲过", idempotency_key=uuid4()))
        assert sync_scope_units(db, cid)[0].unit_hash == unit_hash
        assert db.scalar(select(ScopeClaim).where(ScopeClaim.course_id == cid)).status == "ACTIVE"
        second = db.get(ScopeTopic, second_id)
        refs = [dict(source) for source in second.source_refs]
        refs[0]["chunk_id"] = str(uuid4())
        refresh_discovery(db, second, refs, classroom_chapter=True)
        assert sync_scope_units(db, cid)[0].id == unit_id
        refs[0]["quote"] += " New actual evidence."
        refresh_discovery(db, second, refs, classroom_chapter=True)
        second.revision += 1
        fresh = sync_scope_units(db, cid)
        assert fresh[0].unit_hash != unit_hash
        assert db.scalar(select(ScopeClaim).where(ScopeClaim.course_id == cid)).status == "STALE"
        assert db.get(ScopeTopic, first_id).status == "CONFIRMED"
    data = read_syllabus(sessions, cid)
    second_output = next(row for chapter in data.chapters for row in chapter.topics if row.id == second_id)
    assert second_output.scope_assessment is None


def test_pg_correct_then_revoke_scope_does_not_resurrect_superseded_claim(hierarchy_pg):
    sessions, courses = hierarchy_pg
    with sessions.begin() as db:
        c = course(db)
        cid = c.id
        courses.append(cid)
        doc = teaching_doc(db, cid, "self-authored-claims.pdf")
        row = sourced_topic(db, cid, "单个待推定项", "固定范围", doc, 1)
        tid = row.id
        qid = publish_scope_question(db, cid, sync_scope_units(db, cid)[0]).id
    answer_scope(sessions, cid, qid)
    original = read_syllabus(sessions, cid).scope_claims[0]
    with sessions.begin() as db:
        set_session_paused(db, cid, True)
    correction = ScopeClaimCorrectionRequest(course_id=cid, idempotency_key=uuid4(), scope_answer={"coverage": "NONE"})
    with sessions() as db:
        CourseBackendService(db).change_scope_claim(UUID(original["id"]), correction)
    data = read_syllabus(sessions, cid)
    active = next(claim for claim in data.scope_claims if claim["status"] == "ACTIVE")
    assert data.chapters[0].topics[0].scope_assessment["inferred_status"] == "LIKELY_NOT_COVERED"
    revoke = ScopeClaimActionRequest(course_id=cid, idempotency_key=uuid4())
    with sessions() as db:
        CourseBackendService(db).change_scope_claim(UUID(active["id"]), revoke, revoke=True)
    data = read_syllabus(sessions, cid)
    assert {claim["status"] for claim in data.scope_claims} == {"SUPERSEDED", "REVOKED"}
    assert data.chapters[0].topics[0].scope_assessment is None
    with sessions() as db:
        assert db.get(ScopeTopic, tid).status == "UNCERTAIN"
        assert db.get(PlannerDecision, cid).session_paused


def test_pg_negative_single_document_cannot_exclude_a_shared_topic_from_the_whole_course(hierarchy_pg):
    sessions, courses = hierarchy_pg
    with sessions.begin() as db:
        c = course(db)
        cid = c.id
        courses.append(cid)
        a = teaching_doc(db, cid, "shared-a.pdf")
        b = teaching_doc(db, cid, "shared-b.pdf")
        sourced_topic(db, cid, "跨课件重复的同一知识点", "共同专题", a, 1, extra_sources=[{
            "document_id": str(b.id), "source_type": "TEACHER_SLIDES", "filename": b.filename,
            "page": 2, "content_role": "EXPLANATION", "extraction_quality": .95, "quote": "Second real source."}])
        units = sync_scope_units(db, cid)
        ua = next(unit for unit in units if unit.document_id == a.id)
        ub_id = next(unit.id for unit in units if unit.document_id == b.id)
        qid = publish_scope_question(db, cid, ua).id
    answer_scope(sessions, cid, qid, "NONE")
    data = read_syllabus(sessions, cid)
    assert data.chapters[0].topics[0].scope_assessment is None
    with sessions.begin() as db:
        qid = publish_scope_question(db, cid, db.get(ScopeUnit, ub_id)).id
    answer_scope(sessions, cid, qid, "ALL")
    data = read_syllabus(sessions, cid)
    assert data.chapters[0].topics[0].scope_assessment["inferred_status"] == "LIKELY_COVERED"
    assert data.chapters[0].topics[0].status == "UNCERTAIN"


def test_pg_last_classroom_source_removed_obsoletes_old_range_question(hierarchy_pg):
    sessions, courses = hierarchy_pg
    with sessions.begin() as db:
        c = course(db)
        cid = c.id
        courses.append(cid)
        doc = teaching_doc(db, cid, "archived-classroom.pdf")
        sourced_topic(db, cid, "旧范围中的条目", "固定范围", doc)
        qid = publish_scope_question(db, cid, sync_scope_units(db, cid)[0]).id
        db.get(DocumentLifecycle, doc.id).is_active = False
        replacement = next_question(db, cid)
        assert db.get(ScopeQuestion, qid).status == "OBSOLETE"
        assert db.get(RangeSession, cid) is not None
        assert replacement is None or db.get(QuestionContext, replacement.id).kind != "ASK_SCOPE"


def test_pg_textbook_only_course_does_not_fall_back_to_endless_point_questions(hierarchy_pg, monkeypatch):
    sessions, courses = hierarchy_pg
    monkeypatch.setattr(settings, "ai_question_planning_enabled", False)
    with sessions.begin() as db:
        c = course(db)
        cid = c.id
        courses.append(cid)
        doc = teaching_doc(db, cid, "textbook-only.pdf", "TEXTBOOK")
        for index in range(25):
            sourced_topic(db, cid, f"教材扩展 {index:02d}", "教材范围", doc, index * 10 + 1)
        q = next_question(db, cid)
        for _index in range(3):
            if q is None:
                break
            from app.question_agent import AnswerInput
            from app.scope_engine import answer_question
            answer_question(db, cid, q.id, AnswerInput(option="不确定", idempotency_key=uuid4()))
            q = db.scalar(select(ScopeQuestion).where(ScopeQuestion.course_id == cid, ScopeQuestion.status == "OPEN"))
        assert q is None
        assert db.get(RangeSession, cid) is not None
        assert db.get(RangeSession, cid).critical_questions_asked <= 3
        assert all(row.status in ("UNKNOWN", "UNCERTAIN") for row in db.scalars(
            select(ScopeTopic).where(ScopeTopic.course_id == cid)))


def test_pg_scope_reanalysis_preserves_question_but_blocks_answer_until_ready(hierarchy_pg):
    sessions, courses = hierarchy_pg
    with sessions.begin() as db:
        c = course(db)
        cid = c.id
        courses.append(cid)
        doc = teaching_doc(db, cid, "reanalysis-range.pdf")
        sourced_topic(db, cid, "待重新解析的内容", "固定范围", doc)
        qid = publish_scope_question(db, cid, sync_scope_units(db, cid)[0]).id
        job = analysis_job(db, doc, status="RUNNING")
        job_id = job.id
        assert next_question(db, cid) is None
        assert db.get(ScopeQuestion, qid).status == "OPEN"
    with pytest.raises(ScopeServiceError):
        answer_scope(sessions, cid, qid)
    with sessions.begin() as db:
        from app.db import Job
        job = db.get(Job, job_id)
        job.status, job.result = "SUCCEEDED", {"course": "自制解析", "chapters": []}
        assert next_question(db, cid).id == qid
