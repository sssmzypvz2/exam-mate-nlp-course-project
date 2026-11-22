"""Real PostgreSQL planning/answer transactions, with synthetic model responses.

Only TEST_DATABASE_URL is used. These checks prove database locking and durable
state, not real model quality. All fixture courses are removed by exact IDs.
"""
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker

from app import background_planner
from app.api.schemas import CorrectionRequest
from app.config import settings
from app.db import (
    Base,
    Course,
    CourseScopeRecord,
    DocumentLifecycle,
    PlannerDecision,
    QuestionContext,
    QuestionPlanningTask,
    ScopeAnswerItem,
    ScopeCorrection,
    ScopeQuestion,
    ScopeTopic,
    TopicDiscovery,
)
from app.question_agent import AnswerInput
from app.revision_service import correct_topic
from app.scope_engine import answer_question, next_question, set_session_paused
from app.services.course_service import CourseBackendService
from tests.postgres_helpers import cleanup_courses
from tests.scope_sqlite import course, document, topic

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="No disposable PostgreSQL"
)


@pytest.fixture
def pg_planning(monkeypatch):
    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(settings, "ai_question_planning_enabled", True)
    monkeypatch.setattr(settings, "ai_planning_lease_seconds", 120)
    monkeypatch.setattr(background_planner, "SessionLocal", sessions)
    course_ids = []

    def seed():
        with sessions.begin() as db:
            c = course(db, "PG AI review " + uuid4().hex)
            course_ids.append(c.id)
            a = topic(db, c.id, name="IP 寻址", chapter="网络层")
            b = topic(db, c.id, name="子网划分", chapter="网络层")
            assert next_question(db, c.id) is None
            return c.id, a.id, b.id

    try:
        yield sessions, seed
    finally:
        with engine.begin() as connection:
            cleanup_courses(connection, course_ids)
        engine.dispose()


def install_comparison(monkeypatch, ids, during_request=None):
    calls = []

    class DomainPlanner:
        # These transaction tests substitute the public planner contract.
        # test_scope_efficiency_postgres exercises the new SDK option adapter.
        def __init__(self, cfg, on_before_request=None):
            self.guard = on_before_request

        def choose_batch(self, candidates, batch_size=20):
            if self.guard:
                self.guard()
            calls.append(candidates)
            if during_request:
                during_request()
            return {"questions": [{
                "topic_ids": [str(value) for value in ids],
                "question": "不直接采用的模型文案",
                "reason": "自制验收样例：两个同粒度项目可在一次明确回答中核对。",
                "expected_information_gain": .8,
                "selection_method": "AI",
            }]}

    monkeypatch.setattr(background_planner, "AIQuestionPlanner", DomainPlanner)
    return calls


def test_pg_claim_skips_course_lock_and_has_one_owner(pg_planning):
    sessions, seed = pg_planning
    cid, _, _ = seed()
    with sessions.begin() as locked:
        locked.scalar(select(Course).where(Course.id == cid).with_for_update())
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(background_planner.claim_planning_task).result(timeout=4) is None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: background_planner.claim_planning_task(), (0, 1)))
    claimed = [item for item in results if item]
    assert len(claimed) == 1 and claimed[0]["course_id"] == cid
    with sessions() as db:
        task = db.get(QuestionPlanningTask, cid)
        assert task.status == "RUNNING" and task.attempts == 1
        assert task.lease_owner == claimed[0]["owner"]


def test_pg_model_call_releases_course_lock_and_pause_blocks_publication(pg_planning, monkeypatch):
    sessions, seed = pg_planning
    cid, aid, bid = seed()
    work = background_planner.claim_planning_task()

    def pause_from_another_connection():
        with sessions.begin() as db:
            db.execute(text("SET LOCAL lock_timeout = '400ms'"))
            set_session_paused(db, cid, True)

    calls = install_comparison(monkeypatch, [aid, bid], pause_from_another_connection)
    assert not background_planner.process_planning_task(work)
    assert len(calls) == 1
    with sessions() as db:
        assert db.get(PlannerDecision, cid).session_paused
        assert db.get(QuestionPlanningTask, cid).status == "PAUSED"
        assert db.scalar(select(func.count()).select_from(ScopeQuestion)
                         .where(ScopeQuestion.course_id == cid)) == 0


def test_pg_partial_group_answer_replay_progress_and_revoke(pg_planning, monkeypatch):
    sessions, seed = pg_planning
    cid, aid, bid = seed()
    work = background_planner.claim_planning_task()
    calls = install_comparison(monkeypatch, [aid, bid])
    assert background_planner.process_planning_task(work)
    assert len(calls) == 1
    with sessions.begin() as db:
        question = db.scalar(select(ScopeQuestion).where(ScopeQuestion.course_id == cid))
        qid = question.id
        assert db.get(QuestionContext, qid).selection_method == "AI"
        answer = AnswerInput(option="没有讲", selected_topic_ids=[bid], idempotency_key=uuid4())
        result = answer_question(db, cid, qid, answer)
        assert not result.idempotent_replay
    with sessions.begin() as db:
        replay = answer_question(db, cid, qid, answer)
        assert replay.idempotent_replay
        a, b = db.get(ScopeTopic, aid), db.get(ScopeTopic, bid)
        assert (a.status, a.revision, a.retry_after) == ("UNCERTAIN", 0, None)
        assert db.get(TopicDiscovery, aid).paused_hash is None
        assert (b.status, b.confidence, b.revision) == ("NOT_COVERED", 1, 1)
        items = db.scalars(select(ScopeAnswerItem).where(ScopeAnswerItem.course_id == cid)).all()
        assert len(items) == 2 and sum(item.selected for item in items) == 1
        meta = {value: db.get(TopicDiscovery, value) for value in (aid, bid)}
        output = CourseBackendService.build_syllabus(
            db.get(Course, cid), db.get(CourseScopeRecord, cid), [a, b], [], meta)
        assert output.scope_progress.certainty_ratio == pytest.approx(.6)
        assert output.scope_progress.resolved_ratio == .5
        assert output.exam_scope_status == "UNKNOWN"
        b_event = next(item.id for item in items if item.topic_id == bid)
        state, _ = correct_topic(db, CorrectionRequest(
            course_id=cid, topic_id=bid, expected_revision=b.revision,
            action="REVOKE", idempotency_key=uuid4()))
        # This synthetic candidate has no sources: revocation restores UNKNOWN.
        assert state.status.value == "UNKNOWN" and state.confidence == 0
        correction = db.scalar(select(ScopeCorrection).where(ScopeCorrection.topic_id == bid))
        assert correction.supersedes_id == b_event
    with sessions() as db:
        assert db.get(ScopeTopic, aid).revision == 0
        assert db.scalar(select(func.count()).select_from(ScopeAnswerItem)
                         .where(ScopeAnswerItem.course_id == cid)) == 2


def test_pg_interrupted_snapshot_reclaims_with_no_second_provider_call(pg_planning, monkeypatch):
    sessions, seed = pg_planning
    cid, _, _ = seed()
    old = background_planner.claim_planning_task()
    with sessions.begin() as db:
        db.get(QuestionPlanningTask, cid).lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    reclaimed = background_planner.claim_planning_task()
    assert reclaimed["owner"] != old["owner"] and reclaimed["force_fallback"]

    def forbidden_provider(*args, **kwargs):
        raise AssertionError("Interrupted snapshot must not contact a model again")

    monkeypatch.setattr(background_planner, "AIQuestionPlanner", forbidden_provider)
    assert background_planner.process_planning_task(reclaimed)
    with sessions() as db:
        question = db.scalar(select(ScopeQuestion).where(ScopeQuestion.course_id == cid))
        context = db.get(QuestionContext, question.id)
        assert context.selection_method == "RULE_FALLBACK"
        assert db.get(QuestionPlanningTask, cid).error_code == "AI_PLANNER_INTERRUPTED"


@pytest.mark.parametrize("archive_during_request", [False, True])
def test_pg_unknown_chapter_group_requires_current_shared_document(
    pg_planning, monkeypatch, archive_during_request
):
    from app.discovery import refresh_discovery

    sessions, seed = pg_planning
    cid, aid, bid = seed()
    with sessions.begin() as db:
        doc = document(db, cid, filename="Self authored scope fixture.pptx")
        did = doc.id
        for identifier in (aid, bid):
            row = db.get(ScopeTopic, identifier)
            row.chapter = row.chapter_key = "未识别章节"
            sources = [{"document_id": str(did), "source_type": "TEACHER_SLIDES",
                "filename": doc.filename, "slide": 1, "content_role": "EXPLANATION",
                "extraction_quality": .95, "quote": "Self authored test evidence."}]
            refresh_discovery(db, row, sources)
        next_question(db, cid)
    work = background_planner.claim_planning_task()
    assert all(item["sources"][0]["document_id"] == str(did)
               for item in work["payload"]["candidates"])

    def during_request():
        if archive_during_request:
            with sessions.begin() as db:
                db.get(DocumentLifecycle, did).is_active = False

    calls = install_comparison(monkeypatch, [aid, bid], during_request)
    assert background_planner.process_planning_task(work) is not archive_during_request
    assert len(calls) == 1
    with sessions() as db:
        question = db.scalar(select(ScopeQuestion).where(ScopeQuestion.course_id == cid))
        if archive_during_request:
            assert question is None
        else:
            assert question.payload["related_topics"] == [str(aid), str(bid)]
            assert db.get(QuestionContext, question.id).selection_method == "AI"


@pytest.mark.parametrize("invalidate_cached_third", [False, True])
def test_pg_five_question_batch_survives_answers_sessions_and_pause_without_replanning(
    pg_planning, monkeypatch, invalidate_cached_third
):
    """One provider call must service a durable multi-answer question queue."""
    sessions, seed = pg_planning
    monkeypatch.setattr(settings, "ai_question_batch_size", 5)
    cid, aid, bid = seed()
    ids = [aid, bid]
    with sessions.begin() as db:
        for index in range(10):
            ids.append(topic(db, cid, name=f"补充内容 {index:02d}", chapter="网络层").id)
        next_question(db, cid)
    choices = [{"topic_ids": [str(value) for value in ids[index:index + 2]],
        "question": "自制独立成组问题", "reason": "依次核对明确列出的相互独立条目。",
        "expected_information_gain": .9 - index / 20, "selection_method": "AI"} for index in range(0, 10, 2)]
    calls = []

    class BatchPlanner:
        def __init__(self, cfg, on_before_request=None):
            self.guard = on_before_request

        def choose_batch(self, candidates, batch_size=20):
            if self.guard:
                self.guard()
            calls.append(candidates)
            return {"questions": choices}

    monkeypatch.setattr(background_planner, "AIQuestionPlanner", BatchPlanner)
    assert background_planner.process_planning_task(background_planner.claim_planning_task())
    assert len(calls) == 1
    if invalidate_cached_third:
        with sessions.begin() as db:
            # Only this future question changes; the other cached questions remain usable.
            db.get(ScopeTopic, ids[4]).revision += 1
    expected = [0, 1, 3, 4] if invalidate_cached_third else list(range(5))
    seen = []
    for number in expected:
        with sessions.begin() as db:
            q = db.scalar(select(ScopeQuestion).where(
                ScopeQuestion.course_id == cid, ScopeQuestion.status == "OPEN"))
            assert q is not None
            assert q.payload["related_topics"] == choices[number]["topic_ids"]
            assert db.get(QuestionContext, q.id).batch_id is not None
            qid = q.id
        if number == 1:
            with sessions.begin() as db:
                set_session_paused(db, cid, True)
            with sessions.begin() as db:
                assert db.get(PlannerDecision, cid).session_paused
                set_session_paused(db, cid, False)
                current = db.scalar(select(ScopeQuestion).where(
                    ScopeQuestion.course_id == cid, ScopeQuestion.status == "OPEN"))
                assert current.id == qid
        answer = AnswerInput(option="详细讲过", idempotency_key=uuid4())
        with sessions.begin() as db:
            first = answer_question(db, cid, qid, answer)
            assert not first.idempotent_replay
            if number != expected[-1]:
                assert db.get(QuestionPlanningTask, cid).status == "SUCCEEDED"
                assert db.scalar(select(ScopeQuestion.id).where(
                    ScopeQuestion.course_id == cid, ScopeQuestion.status == "OPEN"))
        with sessions.begin() as db:
            # A retried HTTP answer cannot consume another cached question.
            pending_before = db.scalar(select(ScopeQuestion.id).where(
                ScopeQuestion.course_id == cid, ScopeQuestion.status == "OPEN"))
            assert answer_question(db, cid, qid, answer).idempotent_replay
            assert db.scalar(select(ScopeQuestion.id).where(
                ScopeQuestion.course_id == cid, ScopeQuestion.status == "OPEN")) == pending_before
        seen.append(qid)
        assert len(calls) == 1
    assert len(set(seen)) == len(expected)
    with sessions() as db:
        # Other candidates remain; only after the saved batch is exhausted is a new batch queued.
        assert db.get(QuestionPlanningTask, cid).status == "PENDING"
        assert db.get(ScopeTopic, ids[10]).status == "UNCERTAIN"
        if invalidate_cached_third:
            assert db.get(ScopeTopic, ids[4]).status == "UNCERTAIN"
