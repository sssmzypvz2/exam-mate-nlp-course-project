"""Real local SQL context reads, isolation and snapshot checks; no provider calls."""
import json
from copy import deepcopy
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException

from app import practice_context as context
from app import practice_service as service
from app.config import settings
from app.db import Chunk, Document, DocumentLifecycle, Job, ScopeTopic
from app.practice_api import CreateRequest, QuoteRequest
from app.practice_db import PracticePaper, PracticeQuote
from tests.scope_sqlite import analysis_job, course, document, topic
from tests.scope_sqlite import scope_db as scope_db  # noqa: PLC0414
from tests.test_practice_service import prepared as prepared  # noqa: PLC0414


@pytest.fixture(autouse=True)
def trial_environment(monkeypatch):
    monkeypatch.setenv("PAYMENT_MODE", "TRIAL")


def chunk(db, cid, did, text, *, job=None, page=1, slide=None, region=None, identifier=None):
    if job is None:
        job = analysis_job(db, db.get(Document, did))
    row = Chunk(id=identifier or uuid4(), job_id=job.id, document_id=did, course_id=cid,
        text=text, locator={key: value for key, value in
            {"page": page, "slide": slide, "region": region, "start_char": 0, "end_char": len(text)}.items()
            if value is not None}, embedding=[0.0] * settings.embedding_dimensions,
        embedding_model="local-test-no-provider")
    db.add(row)
    db.flush()
    return row


def attach(prepared, *, text=None, **values):
    db, _principal, cid, tid, did, *_ = prepared
    row = db.get(ScopeTopic, tid)
    quote = row.source_refs[0]["quote"]
    stored = chunk(db, cid, did, text or f"条件与完整定义。\n{quote}\n补充解释与计算方法。", **values)
    row.source_refs = [dict(row.source_refs[0], chunk_id=str(stored.id))]
    db.flush()
    return stored


def selected(prepared):
    db, _principal, cid, *_ = prepared
    return service.scope_snapshot(db, cid)[1]


def quote(prepared, count=2, **values):
    db, principal, cid, *_ = prepared
    response = service.quote(db, principal, QuoteRequest(course_id=cid, tier_id="basic",
        question_count=count, question_types=["SHORT_ANSWER"], **values))
    return response, db.get(PracticeQuote, UUID(response["quote_id"]))


def create(prepared, quoted):
    db, principal, cid, *_ = prepared
    return service.create_paper(db, principal, CreateRequest(course_id=cid, quote_id=quoted.id,
        idempotency_key=uuid4().hex))


def test_direct_evidence_expansion_is_read_only_and_keeps_quote(prepared):
    db, _principal, cid, tid, *_ = prepared
    stored = attach(prepared)
    original = selected(prepared)
    before = deepcopy(original)
    state = db.get(ScopeTopic, tid)
    original_state = (state.status, state.confidence, state.revision)
    result = context.enrich_topics(db, cid, original)
    assert original == before
    source = result[0]["sources"][0]
    assert source["quote"] == before[0]["sources"][0]["quote"]
    assert source["source_id"] == before[0]["sources"][0]["source_id"]
    assert source["context"] == stored.text
    assert source["locator"]["page"] == 1
    assert "embedding" not in source and "chunk_id" not in source
    assert (state.status, state.confidence, state.revision) == original_state


def test_reparsed_chunk_fallback_requires_same_position_and_real_normalized_quote(prepared):
    db, _principal, cid, tid, *_ = prepared
    stored = attach(prepared, text="课前说明。\n这是 本地自制测试讲解内容。\n完整补充说明。")
    row = db.get(ScopeTopic, tid)
    row.source_refs = [dict(row.source_refs[0], chunk_id=str(uuid4()))]
    db.flush()
    source = context.enrich_topics(db, cid, selected(prepared))[0]["sources"][0]
    assert source["context"] == stored.text


@pytest.mark.parametrize("change", ["page", "region", "unmatched_quote", "source_id", "topic_id"])
def test_unmatched_or_forged_evidence_degrades_to_original_quote(prepared, change):
    db, _principal, cid, *_ = prepared
    attach(prepared)
    topics = selected(prepared)
    source = topics[0]["sources"][0]
    if change == "page":
        source["page"] = 99
    elif change == "region":
        source["region"] = "different-region"
    elif change == "unmatched_quote":
        source["quote"] = "这个引用并不存在于原文中"
    elif change == "source_id":
        source["source_id"] = "untrusted-source-id"
    else:
        topics[0]["id"] = str(uuid4())
    result = context.enrich_topics(db, cid, topics)
    assert result == topics
    assert "context" not in result[0]["sources"][0]


def test_foreign_course_chunk_pointer_cannot_read_foreign_text(prepared):
    db, _principal, cid, tid, *_ = prepared
    foreign = course(db)
    foreign_doc = document(db, foreign.id)
    quote = db.get(ScopeTopic, tid).source_refs[0]["quote"]
    stolen = chunk(db, foreign.id, foreign_doc.id, quote + "不应跨课程读取的私有正文。")
    row = db.get(ScopeTopic, tid)
    row.source_refs = [dict(row.source_refs[0], chunk_id=str(stolen.id))]
    db.flush()
    result = context.enrich_topics(db, cid, selected(prepared))
    assert "context" not in result[0]["sources"][0]


def test_chunk_from_same_course_other_document_is_not_a_direct_pointer(prepared):
    db, _principal, cid, tid, *_ = prepared
    other = document(db, cid, filename="other.pdf")
    quote = db.get(ScopeTopic, tid).source_refs[0]["quote"]
    stolen = chunk(db, cid, other.id, quote + "另一份文件的正文。")
    row = db.get(ScopeTopic, tid)
    row.source_refs = [dict(row.source_refs[0], chunk_id=str(stolen.id))]
    db.flush()
    assert "context" not in context.enrich_topics(db, cid, selected(prepared))[0]["sources"][0]


def test_only_latest_successful_analysis_can_supply_context(prepared):
    db, _principal, cid, _tid, did, *_ = prepared
    old = attach(prepared)
    job = Job(document_id=did, status="SUCCEEDED", result={},
        created_at=service.now() + timedelta(seconds=1))
    db.add(job)
    db.flush()
    chunk(db, cid, did, "新成功版本已不含该引文，不能退回旧分析正文。", job=job)
    assert "context" not in context.enrich_topics(db, cid, selected(prepared))[0]["sources"][0]
    job.status = "FAILED"
    db.flush()
    assert context.enrich_topics(db, cid, selected(prepared))[0]["sources"][0]["context"] == old.text


@pytest.mark.parametrize("change", ["archived", "analyzing", "queued"])
def test_inactive_or_analyzing_documents_never_supply_new_context(prepared, change):
    db, _principal, cid, _tid, did, *_ = prepared
    attach(prepared)
    topics = selected(prepared)
    if change == "archived":
        db.get(DocumentLifecycle, did).is_active = False
    else:
        db.add(Job(document_id=did, status="RUNNING" if change == "analyzing" else "QUEUED"))
    db.flush()
    assert context.enrich_topics(db, cid, topics) == topics


def test_context_does_not_include_adjacent_unknown_topic_evidence(prepared):
    db, _principal, cid, _tid, did, *_ = prepared
    unknown_quote = "未知章节的特殊算法不在本次范围"
    attach(prepared, text=f"这是本地自制测试讲解内容。\n已有授权内容的补充定义。\n{unknown_quote}\n其他资料。")
    topic(db, cid, name="未授权算法", chapter="另外一章", source_refs=[{
        "document_id": str(did), "page": 1, "quote": unknown_quote,
        "content_role": "EXPLANATION", "extraction_quality": .95}])
    result = context.enrich_topics(db, cid, selected(prepared))
    assert "补充定义" in result[0]["sources"][0]["context"]
    assert unknown_quote not in result[0]["sources"][0]["context"]


def test_overlapping_unselected_evidence_retains_short_quote(prepared):
    db, _principal, cid, _tid, did, *_ = prepared
    attach(prepared)
    topic(db, cid, name="有歧义未确认内容", source_refs=[{
        "document_id": str(did), "page": 1, "quote": "这是本地自制测试讲解内容。",
        "content_role": "EXPLANATION", "extraction_quality": .95}])
    assert "context" not in context.enrich_topics(db, cid, selected(prepared))[0]["sources"][0]


def test_windows_are_per_source_capped_and_share_the_whole_paper_budget(prepared):
    db, _principal, cid, tid, did, *_ = prepared
    db.get(ScopeTopic, tid).status = "NOT_COVERED"
    db.get(ScopeTopic, tid).teaching_depth = "NOT_COVERED"
    job = Job(document_id=did, status="SUCCEEDED", result={})
    db.add(job)
    db.flush()
    for index in range(20):
        quote = f"授权概念{index:02d}的唯一完整定义。"
        stored = chunk(db, cid, did, "开始说明。" * 500 + quote + "后续解释。" * 500,
            job=job, page=index + 1)
        topic(db, cid, name=f"概念{index:02d}", status="CONFIRMED", confidence=1,
            teaching_depth="DETAILED", source_refs=[{"document_id": str(did), "page": index + 1,
                "quote": quote, "chunk_id": str(stored.id), "content_role": "EXPLANATION",
                "extraction_quality": .95}])
    result = context.enrich_topics(db, cid, selected(prepared))
    contexts = [source["context"] for item in result for source in item["sources"]]
    assert len(contexts) == 20
    assert max(map(len, contexts)) <= context.MAX_SOURCE_CONTEXT
    assert sum(map(len, contexts)) <= context.TOTAL_CONTEXT_BUDGET
    tiny = context.enrich_topics(db, cid, selected(prepared), total_chars=1)
    assert not any("context" in source for item in tiny for source in item["sources"])


def test_quote_uses_full_scope_and_blueprint_instead_of_the_first_thirty_topics(prepared):
    db, _principal, cid, _tid, did, *_ = prepared
    for index in range(45):
        topic(db, cid, name=f"全课概念{index:02d}", chapter=f"章节{index % 3}",
            status="CONFIRMED", confidence=1, teaching_depth="DETAILED", source_refs=[{
                "document_id": str(did), "page": index + 2, "quote": f"全课概念{index:02d}的讲解依据。",
                "content_role": "EXPLANATION", "extraction_quality": .95}])
    assert len(service.scope_snapshot(db, cid)[1]) == 46
    response, stored = quote(prepared, count=5)
    assert response["topic_count"] == 46
    assert response["coverage"]["chapter_count"] == 4
    assert response["coverage"]["covered_chapter_count"] == 4
    assert response["coverage"]["selected_topic_count"] <= 15
    assert {item["chapter"] for item in stored.payload["topics"]} == {"积分方法", "章节0", "章节1", "章节2"}
    assert len(stored.payload["blueprint"]["slots"]) == 5


def test_uncovered_chapters_are_reported_as_names_and_question_count_warning(prepared):
    db, _principal, cid, _tid, did, *_ = prepared
    topic(db, cid, name="末章概念", chapter="末章", status="CONFIRMED", confidence=1,
        teaching_depth="DETAILED", source_refs=[{"document_id": str(did), "page": 10,
            "quote": "末章概念的完整解释。", "content_role": "EXPLANATION", "extraction_quality": .95}])
    response, _stored = quote(prepared, count=1)
    assert response["coverage"]["chapter_count"] == 2
    assert response["coverage"]["covered_chapter_count"] == 1
    assert len(response["coverage"]["uncovered_chapters"]) == 1
    assert any("无法覆盖全部章节" in warning for warning in response["warnings"])


def test_context_changes_invalidate_quote_even_when_short_quote_does_not_change(prepared):
    db, _principal, _cid, *_ = prepared
    stored = attach(prepared)
    _response, quoted = quote(prepared)
    stored.text += "补充条件改变后必须重新报价。"
    db.flush()
    with pytest.raises(HTTPException, match="PRACTICE_SCOPE_CHANGED"):
        create(prepared, quoted)


def test_same_text_reparsed_under_new_storage_id_keeps_new_quote_valid(prepared):
    db, _principal, cid, tid, did, *_ = prepared
    first = attach(prepared)
    _response, quoted = quote(prepared)
    later = Job(document_id=did, status="SUCCEEDED", result={},
        created_at=service.now() + timedelta(seconds=1))
    db.add(later)
    db.flush()
    second = chunk(db, cid, did, first.text, job=later)
    row = db.get(ScopeTopic, tid)
    row.source_refs = [dict(row.source_refs[0], chunk_id=str(second.id))]
    db.flush()
    created = create(prepared, quoted)
    assert created["status"] == "QUEUED"


def test_context_change_revokes_running_work_before_next_request(prepared):
    db, _principal, _cid, *_ = prepared
    stored = attach(prepared)
    _response, quoted = quote(prepared)
    created = create(prepared, quoted)
    paper = db.get(PracticePaper, UUID(created["id"]))
    paper.status, paper.lease_owner = "RUNNING", uuid4()
    paper.lease_expires_at = service.now() + timedelta(seconds=60)
    paper.progress = {"started_at": service.now().isoformat()}
    db.flush()
    service.valid_work(db, paper, paper.lease_owner)
    stored.text += "任务期间新增的原文条件。"
    db.flush()
    with pytest.raises(service.LeaseLost):
        service.valid_work(db, paper, paper.lease_owner)


def test_historical_quote_with_no_blueprint_keeps_legacy_snapshot_path(prepared):
    db, _principal, cid, *_ = prepared
    attach(prepared)
    _response, quoted = quote(prepared)
    quoted.payload = {key: value for key, value in quoted.payload.items() if key != "blueprint"}
    quoted.snapshot_hash = service.generation_snapshot(db, cid, quoted.payload["include_inferred"])[0]
    db.flush()
    assert create(prepared, quoted)["coverage"] is None


def test_public_sources_do_not_expose_expanded_context(prepared):
    attach(prepared)
    _response, quoted = quote(prepared, count=1)
    source = quoted.payload["topics"][0]["sources"][0]
    assert "context" in source
    question = {"type": "SHORT_ANSWER", "stem": "请解释这一概念。", "options": [],
        "topic_ids": [quoted.payload["topics"][0]["id"]], "source_ids": [source["source_id"]],
        "answer": "参考答案。", "explanation": "依据原文的教学解析。"}
    delivered = service.validated_questions({"questions": [question]}, quoted.payload)
    assert "context" not in delivered[0]["sources"][0]
    assert "locator" not in delivered[0]["sources"][0]
    assert delivered[0]["sources"][0]["quote"] == source["quote"]


def test_sixty_topic_plan_keeps_every_slot_with_long_quotes_and_style_budget(prepared):
    from app.practice_blueprint import build_blueprint
    db, _principal, cid, tid, did, *_ = prepared
    db.get(ScopeTopic, tid).status = "NOT_COVERED"
    db.get(ScopeTopic, tid).teaching_depth = "NOT_COVERED"
    for index in range(60):
        sources = [{"document_id": str(did), "page": index * 2 + offset + 1,
            "quote": f"授权概念{index}的定义。" + "完整讲解证据内容。" * 100,
            "content_role": "EXPLANATION", "extraction_quality": .95} for offset in range(2)]
        topic(db, cid, name=f"长资料概念{index}", chapter=f"章节{index // 3:02d}",
            status="CONFIRMED", confidence=1, teaching_depth="DETAILED", source_refs=sources)
    pool = selected(prepared)
    blueprint = build_blueprint(pool, 20, ["SHORT_ANSWER"])
    styles = [{"id": "sample", "excerpts": ["参考试题文字。" * 1285]}]
    budget = context.topic_budget(blueprint, styles)
    result = context.enrich_topics(db, cid, pool, serialized_chars=budget)
    assert len(result) == 60
    assert all(len(item["sources"]) == 1 for item in result)
    assert all(0 < len(item["sources"][0]["quote"]) <= 500 for item in result)
    # The database copy also retains UI source metadata. The model receives
    # only these explicit fields, leaving room for review/repair requests.
    prepared_topics = [{key: item[key] for key in ("id", "name", "chapter", "scope_basis")} |
        {"sources": [{key: source[key] for key in
            ("source_id", "quote", "document_id", "filename", "page", "slide", "context") if key in source}
            for source in item["sources"]]} for item in result]
    assert len(json.dumps({"topics": prepared_topics, "blueprint": blueprint, "style_references": styles},
        ensure_ascii=False)) < 55000
    assert set(blueprint["selected_topic_ids"]) == {item["id"] for item in result}


def test_service_publication_rejects_a_valid_question_from_the_wrong_planned_chapter(prepared):
    db, _principal, cid, _tid, did, *_ = prepared
    topic(db, cid, name="末章概念", chapter="末章", status="CONFIRMED", confidence=1,
        teaching_depth="DETAILED", source_refs=[{"document_id": str(did), "page": 10,
            "quote": "末章概念的完整解释。", "content_role": "EXPLANATION", "extraction_quality": .95}])
    _response, quoted = quote(prepared, count=2)
    # Both references are legal at course level, but every question must match
    # its own chapter/type slot rather than repeat the same authorised chapter.
    picked = quoted.payload["topics"][0]
    questions = [{"type": "SHORT_ANSWER", "stem": f"有效但同章的题目{index}。", "options": [],
        "topic_ids": [picked["id"]], "source_ids": [picked["sources"][0]["source_id"]],
        "answer": "完整参考答案。", "explanation": "完整教学解析。"} for index in range(2)]
    with pytest.raises(ValueError, match="PRACTICE_OUTPUT_BLUEPRINT_MISMATCH"):
        service.validated_questions({"questions": questions}, quoted.payload)
