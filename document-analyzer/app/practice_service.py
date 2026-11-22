"""Evidence bounded practice generation. Monetary amounts are trial quotes only."""
import hashlib
import json
import logging
import threading
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, select

from app.config import settings
from app.db import (
    AccountUser,
    Course,
    CourseScopeRecord,
    Job,
    ScopeTopic,
    SessionLocal,
    TopicDiscovery,
)
from app.discovery import STRONG_ROLES, evidence_fingerprint
from app.practice_db import PracticePaper, PracticeQuote
from app.security import require_course_access

logger = logging.getLogger(__name__)
LEASE_SECONDS = 300
QUALITY_CATEGORIES = frozenset({"CONDITIONS", "ANSWER", "SOLUTION", "SCOPE", "FORMAT", "DUPLICATE", "UNVERIFIED"})
PAID_STAGE_ORDER = ("GENERATION", "REVIEW", "REPAIR_1", "REVIEW_1", "REPAIR_2", "REVIEW_2")


def now():
    return datetime.now(UTC)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def progress(stage, message, previous=None, current=None, total=None):
    event = {"stage": stage, "message": message, "updated_at": now().isoformat()}
    if current is not None:
        event["current"] = current
    if total is not None:
        event["total"] = total
    result = event | {"events": [*(previous or {}).get("events", []), event][-30:]}
    if (previous or {}).get("started_at"):
        result["started_at"] = previous["started_at"]
    return result


def scope_snapshot(db, course_id, include_inferred=True):
    """Read-only evidence snapshot: never confirms or changes the course's topics."""
    from app.range_scope import scope_assessments
    from app.scope_engine import active_documents
    course = db.get(Course, course_id)
    documents = active_documents(db, course_id)
    analyzing = set(db.scalars(select(Job.document_id).where(Job.document_id.in_(list(documents)),
                                  Job.status.in_(["QUEUED", "RUNNING"]))))
    topics = db.scalars(select(ScopeTopic).where(ScopeTopic.course_id == course_id)).all()
    metas = {meta.topic_id: meta for meta in db.scalars(select(TopicDiscovery).where(TopicDiscovery.topic_id.in_([row.id for row in topics])))}
    assessments, _claims, _progress = scope_assessments(db, course_id, topics, metas)
    candidates = []
    all_states = []
    for row in topics:
        meta = metas.get(row.id)
        overlay = assessments.get(str(row.id))
        all_states.append((str(row.id), row.status, row.revision, evidence_fingerprint(row.source_refs),
                           bool(meta and meta.has_conflict), overlay))
        if meta and meta.has_conflict:
            continue
        if row.status == "CONFIRMED":
            basis = "CONFIRMED"
        elif include_inferred and overlay and overlay["inferred_status"] == "LIKELY_COVERED":
            basis = "RANGE_INFERRED"
        else:
            continue
        sources = []
        for source in row.source_refs:
            try:
                doc = documents.get(UUID(str(source.get("document_id", ""))))
            except ValueError:
                continue
            if (not doc or doc.id in analyzing or source.get("content_role") not in STRONG_ROLES | {"EXERCISE"}
                    or source.get("extraction_quality", .95) < .55 or not str(source.get("quote", "")).strip()):
                continue
            item = {"document_id": str(doc.id), "filename": doc.filename, "source_type": doc.source_type,
                    "quote": str(source["quote"])[:800], "topic_id": str(row.id)}
            for key in ("page", "slide", "region"):
                if source.get(key) is not None:
                    item[key] = source[key]
            item["source_id"] = digest({"topic_id": str(row.id), "evidence": evidence_fingerprint([source])})[:32]
            sources.append(item)
        if sources:
            candidates.append({"id": str(row.id), "name": row.name, "chapter": row.chapter,
                               "scope_basis": basis, "importance": row.importance,
                               "sources": sorted(sources, key=lambda item: item["source_id"])[:2]})
    candidates.sort(key=lambda item: (item["scope_basis"] != "CONFIRMED", -item["importance"], item["id"]))
    record = db.get(CourseScopeRecord, course_id)
    snapshot_hash = digest({"course": str(course_id), "owner": str(course.owner_id),
        "revision": record.revision if record else 0, "include_inferred": include_inferred,
        "documents": sorted((str(doc.id), doc.sha256, doc.source_type) for doc in documents.values()),
        "states": sorted(all_states), "candidates": candidates})
    return snapshot_hash, candidates


def tiers():
    from app.practice_models import get_practice_tiers
    catalog = get_practice_tiers(settings)
    from app.payments_config import billing_mode
    return catalog if isinstance(catalog, dict) else {"billing_mode": billing_mode(), "currency": "CNY", "tiers": catalog}


def generation_snapshot(db, course_id, include_inferred=True, reference_ids=None):
    from app.practice_references import style_snapshot
    snapshot_hash, topics = scope_snapshot(db, course_id, include_inferred)
    style_hash, styles = style_snapshot(db, course_id, reference_ids or [])
    if reference_ids:
        snapshot_hash = digest({"scope": snapshot_hash, "style": style_hash})
    return snapshot_hash, topics, styles


def configured_tier(tier_id):
    from app.practice_models import PracticeModelError, resolve_tier
    try:
        return resolve_tier(settings, tier_id)
    except PracticeModelError as exc:
        raise HTTPException(409, exc.code) from None


def quote(db, principal, body):
    course = require_course_access(db, body.course_id, principal, write=True)
    tier = configured_tier(body.tier_id)
    if not tier.get("available"):
        raise HTTPException(409, "PRACTICE_TIER_UNAVAILABLE")
    if body.question_count > tier.get("max_questions", 20):
        raise HTTPException(422, "PRACTICE_QUESTION_LIMIT")
    if body.question_count < len(body.question_types):
        raise HTTPException(422, "PRACTICE_QUESTION_TYPE_COUNT")
    snapshot_hash, topics, style_references = generation_snapshot(db, course.id, body.include_inferred, body.reference_ids)
    if not topics:
        raise HTTPException(409, "PRACTICE_NO_ELIGIBLE_TOPICS")
    from app.practice_blueprint import build_blueprint
    from app.practice_context import context_fingerprint, enrich_topics, topic_budget
    blueprint = build_blueprint(topics, body.question_count, body.question_types)
    selected_ids = set(blueprint["selected_topic_ids"])
    selected_topics = enrich_topics(db, course.id, [topic for topic in topics if topic["id"] in selected_ids],
                                   serialized_chars=topic_budget(blueprint, style_references))
    snapshot_hash = digest({"scope": snapshot_hash, "context": context_fingerprint(selected_topics)})
    if db.scalar(select(func.count()).select_from(PracticeQuote).where(
            PracticeQuote.course_id == course.id, PracticeQuote.created_at > now() - timedelta(hours=1))) >= 60:
        raise HTTPException(429, "PRACTICE_QUOTE_LIMIT")
    price = int(tier["price_per_question_fen"]) * body.question_count
    payload = body.model_dump(mode="json") | {"course_name": course.name, "topics": selected_topics,
        "blueprint": blueprint, "style_references": style_references}
    # Reject an oversized/invalid plan before creating a payable quote.
    from app.practice_generator import PracticeGenerationError, _prepare_payload
    try:
        _prepare_payload(payload)
    except PracticeGenerationError as exc:
        raise HTTPException(409, exc.code) from None
    from app.payments_config import billing_mode, load_runtime
    bill_mode = billing_mode()
    if bill_mode != "TRIAL":
        runtime = load_runtime()
        payload["payment"] = {"environment": runtime.environment, "app_id": runtime.app_id}
    row = PracticeQuote(course_id=course.id, creator_id=principal.user_id, snapshot_hash=snapshot_hash,
                        payload=payload, tier=tier, price_cents=price, expires_at=now() + timedelta(minutes=10))
    db.add(row)
    db.flush()
    warnings = ["本地试用不收取平台费用；模型调用仍消耗部署者的 API 额度。", "范围来自已识别资料，不能保证等同老师的考试范围。"]
    if bill_mode != "TRIAL":
        warnings[0] = ("支付宝沙箱测试：使用沙箱买家账号，不扣真实资金；实际模型仍消耗部署者 API 额度。"
                       if bill_mode == "ALIPAY_SANDBOX" else "本次支付购买所选题量及模型档次的课程练习服务。")
        warnings.append("模型可能存在错误；生成未交付或最终失败时，可从订单页申请原路全额退款。")
    warnings.append("会适量多生成候选题并筛选；模型请求仍消耗部署者 API 额度，平台展示价格只按最终题数计算。")
    if any(item["scope_basis"] == "RANGE_INFERRED" for item in topics):
        warnings.append("包含章节范围推定；题目会保留推定标记。")
    warnings.append("已选样题仅参考题型、风格与难度，不代表今年考试范围。" if style_references else
                    "未选择样题，将依据所填课程背景、考试形式与难度出题；院校背景不决定题目难度。")
    if blueprint["uncovered_chapters"]:
        warnings.append("本次题量少于可用章节数量，无法覆盖全部章节；增加题量可以扩大覆盖。")
    return {"quote_id": str(row.id), "expires_at": row.expires_at.isoformat(), "price_cents": price,
            "payable_cents": 0 if bill_mode == "TRIAL" else price,
            "billing_mode": bill_mode, "topic_count": len(topics), "warnings": warnings,
            "coverage": coverage_view(blueprint)}


def coverage_view(blueprint):
    """Public counts only: do not expose source excerpts or a private blueprint."""
    if not isinstance(blueprint, dict) or blueprint.get("version") != 1:
        return None
    chapters = blueprint.get("chapters", [])
    uncovered = set(blueprint.get("uncovered_chapters", []))
    return {"chapter_count": blueprint["total_chapters"],
            "covered_chapter_count": len(blueprint["covered_chapters"]),
            "topic_count": blueprint["total_topics"],
            "selected_topic_count": len(blueprint["selected_topic_ids"]),
            "uncovered_chapters": [chapter["name"] for chapter in chapters
                                    if chapter["id"] in uncovered or chapter["name"] in uncovered]}


def quality_view(report, total):
    """Never expose private reviewer text, candidate questions or solutions."""
    if not isinstance(report, dict) or report.get("policy_version") not in (2, 3, 4):
        return None
    fields = ("round", "max_repair_rounds", "accepted_count", "total")
    if any(type(report.get(key)) is not int for key in fields):
        return None
    if (report["total"] != total or not 1 <= total <= 20
            or not 0 <= report["round"] <= report["max_repair_rounds"] <= 2
            or not 0 <= report["accepted_count"] <= total):
        return None
    raw_issues = report.get("issues", [])
    if not isinstance(raw_issues, list) or len(raw_issues) > 100:
        return None
    issues = {}
    for issue in raw_issues:
        if not isinstance(issue, dict):
            return None
        index = issue.get("question_index")
        if type(index) is not int or not 1 <= index <= total:
            return None
        categories = issue.get("categories", [])
        if not isinstance(categories, list) or any(not isinstance(category, str) for category in categories):
            return None
        safe = {category for category in categories if category in QUALITY_CATEGORIES}
        issues.setdefault(index, set()).update(safe or {"UNVERIFIED"})
    if report["accepted_count"] > total - len(issues):
        return None
    result = {key: report[key] for key in fields} | {"issues": [
        {"question_index": index, "categories": sorted(categories)} for index, categories in sorted(issues.items())]}
    if report.get("policy_version") in (3, 4):
        selection = report.get("selection")
        keys = ("candidate_count", "reviewed_count", "rejected_count", "selected_count")
        if (not isinstance(selection, dict) or any(type(selection.get(key)) is not int for key in keys)
                or type(selection.get("weak_model_recommended")) is not bool
                or not 1 <= selection["candidate_count"] <= 25
                or not 0 <= selection["rejected_count"] <= selection["reviewed_count"] <= selection["candidate_count"]
                or not 0 <= selection["selected_count"] <= min(total, selection["reviewed_count"] - selection["rejected_count"])):
            return None
        weak = selection["reviewed_count"] >= 2 and selection["rejected_count"] / selection["reviewed_count"] >= .4
        if selection["weak_model_recommended"] != weak:
            return None
        result["selection"] = {key: selection[key] for key in (*keys, "weak_model_recommended")}
        delivery = report.get("delivery_status")
        if delivery not in (None, "COMPLETED", "COMPLETED_WITH_WARNINGS"):
            return None
        result["delivery_status"] = delivery
    return result


def _usage_snapshot(row, usage):
    """Keep provider accounting separate from free-form private diagnostics."""
    raw = usage if isinstance(usage, dict) else {}
    result = {"billing_is_actual": False}
    for key in ("request_count", "prompt_tokens", "completion_tokens", "total_tokens", "reasoning_tokens"):
        value = raw.get(key)
        if type(value) is int and value >= 0:
            result[key] = value
    paid = list(row.paid_stages or [])
    recorded = result.get("request_count", 0)
    result["request_count"] = max(recorded, len(paid))
    result["request_stages"] = paid
    from decimal import Decimal, InvalidOperation
    for key in ("estimated_cost_cny", "known_estimated_cost_cny"):
        estimate = raw.get(key)
        if isinstance(estimate, str) and len(estimate) <= 40:
            try:
                amount = Decimal(estimate)
                if amount.is_finite() and amount >= 0:
                    result[key] = str(amount)
            except InvalidOperation:
                pass
    result.setdefault("estimated_cost_cny", None)
    if result["estimated_cost_cny"] is not None:
        result["known_estimated_cost_cny"] = result["estimated_cost_cny"]
    result["cost_status"] = ("NOT_REQUESTED" if not paid and not recorded else
                             "ESTIMATED" if result["estimated_cost_cny"] is not None else "UNKNOWN")
    if len(paid) > recorded:
        result["cost_status"], result["estimated_cost_cny"] = "UNKNOWN", None
    if "api_cost_cents" in raw or result["cost_status"] != "ESTIMATED":
        result["api_cost_cents"] = 0 if result["cost_status"] == "NOT_REQUESTED" else None
    calls = []
    for call in raw.get("calls", [])[:6] if isinstance(raw.get("calls"), list) else []:
        if not isinstance(call, dict) or call.get("stage") not in PAID_STAGE_ORDER:
            continue
        safe = {"stage": call["stage"]}
        for key in ("prompt_tokens", "completion_tokens", "total_tokens", "reasoning_tokens"):
            if type(call.get(key)) is int and call[key] >= 0:
                safe[key] = call[key]
        estimate = call.get("estimated_cost_cny")
        if isinstance(estimate, str) and len(estimate) <= 40:
            try:
                amount = Decimal(estimate)
                if amount.is_finite() and amount >= 0:
                    safe["estimated_cost_cny"] = str(amount)
            except InvalidOperation:
                pass
        calls.append(safe)
    if calls:
        result["calls"] = calls
        known = [Decimal(call["estimated_cost_cny"]) for call in calls if "estimated_cost_cny" in call]
        if known:
            result["known_estimated_cost_cny"] = str(sum(known))
    return result


def paper_view(row):
    quality = quality_view(row.quality_report, row.payload["question_count"])
    if quality and row.status != "SUCCEEDED" and "delivery_status" in quality:
        # A generator's intended delivery is not publication permission. Failed
        # source/lease checks must never look like a delivered warning paper.
        quality["delivery_status"] = None
    questions = []
    for source in row.questions:
        # Construct an explicit allowlist, so internal answers can never leak via GET.
        item = {key: source[key] for key in ("id", "type", "stem", "options", "topic_ids", "sources", "scope_basis") if key in source}
        if row.answers_revealed:
            item.update({key: source[key] for key in ("answer", "explanation", "verification", "conditions", "solution_steps") if key in source})
        questions.append(item)
    return {"id": str(row.id), "course_id": str(row.course_id), "title": row.title, "status": row.status,
            "tier_id": row.tier["id"], "model": row.tier["model"], "mode": row.payload["mode"],
            "difficulty": row.payload["difficulty"], "question_count": row.payload["question_count"],
            "profile": row.payload.get("profile", {}), "reference_ids": row.payload.get("reference_ids", []),
            "price_cents": row.price_cents, "payable_cents": row.payable_cents, "billing_mode": row.billing_mode,
            "created_at": row.created_at.isoformat(), "progress": row.progress or {}, "error_code": row.error_code,
            "answers_revealed": row.answers_revealed, "questions": questions,
            "submission": row.submission if row.answers_revealed else None,
            "usage": _usage_snapshot(row, row.usage),
            "quality": quality, "coverage": coverage_view(row.payload.get("blueprint"))}


def paper_library(db, principal, *, course_id=None, q=None, status=None, offset=0, limit=12):
    """SQL-paginated personal history. Never load solutions or call a provider."""
    if not principal.trusted_service and principal.user_id is None:
        raise HTTPException(401, "Sign-in required")
    if course_id is not None:
        # Explicit foreign IDs stay indistinguishable from nonexistent courses.
        require_course_access(db, course_id, principal)
    conditions = []
    if not principal.trusted_service:
        conditions.append(Course.owner_id == principal.user_id)
    if course_id is not None:
        conditions.append(PracticePaper.course_id == course_id)
    if q and q.strip():
        conditions.append(PracticePaper.title.icontains(q.strip(), autoescape=True))
    if status is not None:
        conditions.append(PracticePaper.status == status)
    total = db.scalar(select(func.count()).select_from(PracticePaper).join(Course, Course.id == PracticePaper.course_id)
                      .where(*conditions))
    # Select summary columns, including only approved JSON scalars: the database
    # does not send question bodies, reference excerpts or submissions to Python.
    query = select(PracticePaper.id, PracticePaper.course_id, Course.name.label("course_name"),
        PracticePaper.title, PracticePaper.status, PracticePaper.tier["id"].as_string().label("tier_id"),
        PracticePaper.tier["model"].as_string().label("model"),
        PracticePaper.payload["mode"].as_string().label("mode"),
        PracticePaper.payload["difficulty"].as_string().label("difficulty"),
        PracticePaper.payload["question_count"].as_integer().label("question_count"),
        PracticePaper.created_at, PracticePaper.answers_revealed, PracticePaper.error_code,
        PracticePaper.progress["stage"].as_string().label("progress_stage"),
        PracticePaper.progress["message"].as_string().label("progress_message"),
        PracticePaper.progress["updated_at"].as_string().label("progress_updated_at"),
    ).join(Course, Course.id == PracticePaper.course_id).where(*conditions).order_by(
        PracticePaper.created_at.desc(), PracticePaper.id.desc()).offset(offset).limit(limit)
    papers = []
    for row in db.execute(query).mappings():
        item = {key: row[key] for key in ("course_name", "title", "status", "tier_id", "model", "mode",
                                         "difficulty", "question_count", "answers_revealed", "error_code")}
        item.update({"id": str(row["id"]), "course_id": str(row["course_id"]),
                     "created_at": row["created_at"].isoformat()})
        item["progress"] = {"stage": row["progress_stage"], "message": row["progress_message"],
                            "updated_at": row["progress_updated_at"]} if row["progress_stage"] else None
        papers.append(item)
    return {"papers": papers, "total": total, "offset": offset, "limit": limit}


def get_paper(db, principal, paper_id, write=False):
    row = db.get(PracticePaper, paper_id)
    if row is None:
        raise HTTPException(404, "Paper not found")
    require_course_access(db, row.course_id, principal, write=write)
    if write:
        row = db.scalar(select(PracticePaper).where(PracticePaper.id == paper_id).with_for_update()
                        .execution_options(populate_existing=True))
    return row


def create_paper(db, principal, body):
    course = require_course_access(db, body.course_id, principal, write=True)
    previous = db.scalar(select(PracticePaper).where(PracticePaper.course_id == course.id,
                                                 PracticePaper.idempotency_key == body.idempotency_key))
    if previous:
        if previous.quote_id != body.quote_id:
            raise HTTPException(409, "PRACTICE_IDEMPOTENCY_CONFLICT")
        return paper_view(previous)
    quoted = db.get(PracticeQuote, body.quote_id)
    if not quoted or quoted.course_id != course.id or quoted.creator_id != principal.user_id:
        raise HTTPException(404, "Quote not found")
    purchase = None
    if quoted.payload.get("payment"):
        from app.payments_service import paid_order_for_quote
        purchase = paid_order_for_quote(db, principal, quoted)
    else:
        from app.payments_config import billing_mode
        if billing_mode() != "TRIAL":
            raise HTTPException(402, "PAYMENT_NEW_QUOTE_REQUIRED")
    if not purchase and quoted.expires_at <= now():
        raise HTTPException(409, "PRACTICE_QUOTE_EXPIRED")
    if db.scalar(select(PracticePaper.id).where(PracticePaper.quote_id == quoted.id)):
        raise HTTPException(409, "PRACTICE_QUOTE_USED")
    snapshot_hash, _topics, _styles = generation_snapshot(db, course.id, quoted.payload["include_inferred"],
                                                        [UUID(value) for value in quoted.payload.get("reference_ids", [])])
    from app.practice_context import generation_hash
    snapshot_hash = generation_hash(db, course.id, quoted.payload, snapshot_hash, _topics)
    if snapshot_hash != quoted.snapshot_hash:
        raise HTTPException(409, "PRACTICE_SCOPE_CHANGED")
    if configured_tier(quoted.tier["id"]) != quoted.tier:
        raise HTTPException(409, "PRACTICE_TIER_CHANGED")
    if db.scalar(select(PracticePaper.id).where(PracticePaper.course_id == course.id,
                                               PracticePaper.status.in_(["QUEUED", "RUNNING"]))):
        raise HTTPException(409, "PRACTICE_TASK_ACTIVE")
    if db.scalar(select(func.count()).select_from(PracticePaper).where(PracticePaper.course_id == course.id)) >= 100:
        raise HTTPException(409, "PRACTICE_PAPER_LIMIT")
    if principal.user_id and db.scalar(select(func.count()).select_from(PracticePaper).where(
            PracticePaper.creator_id == principal.user_id, PracticePaper.created_at > now() - timedelta(days=1))) >= 30:
        raise HTTPException(429, "PRACTICE_DAILY_LIMIT")
    row = PracticePaper(course_id=course.id, creator_id=principal.user_id, quote_id=quoted.id,
        idempotency_key=body.idempotency_key, title=f"{course.name} · {'模拟卷' if quoted.payload['mode'] == 'MOCK' else '练习'}",
        status="QUEUED", snapshot_hash=quoted.snapshot_hash, payload=quoted.payload, tier=quoted.tier,
        price_cents=quoted.price_cents, payable_cents=quoted.price_cents if purchase else 0,
        billing_mode=f"ALIPAY_{purchase.environment}" if purchase else "TRIAL", questions=[], paid_stages=[],
        usage={"api_cost_cents": 0, "cost_status": "NOT_REQUESTED", "request_stages": []},
        progress=progress("QUEUED", "等待后台出题", current=0, total=1))
    db.add(row)
    db.flush()
    if purchase:
        purchase.paper_id = row.id
    return paper_view(row)


def submit_paper(db, principal, paper_id, body):
    row = get_paper(db, principal, paper_id, write=True)
    request_hash = digest(sorted((str(item.question_id), item.answer) for item in body.answers))
    if row.submit_key:
        if row.submit_key != body.idempotency_key or row.submit_hash != request_hash:
            raise HTTPException(409, "PRACTICE_SUBMISSION_EXISTS")
        return paper_view(row)
    if row.status != "SUCCEEDED":
        raise HTTPException(409, "PRACTICE_NOT_READY")
    answers = {str(item.question_id): item.answer for item in body.answers}
    if len(answers) != len(body.answers) or set(answers) != {item["id"] for item in row.questions}:
        raise HTTPException(422, "PRACTICE_ANSWER_SET_MISMATCH")
    results = []
    for item in row.questions:
        supplied = answers[item["id"]]
        # Doubtful draft answers cannot honestly be used as an objective mark.
        unresolved = item.get("verification", {}).get("status") == "UNVERIFIED"
        correct = supplied.strip().upper() == item["answer"].strip().upper() if item["type"] == "SINGLE_CHOICE" and not unresolved else None
        results.append({"question_id": item["id"], "answer": supplied, "is_correct": correct,
                        "grading": "EXACT_CHOICE" if correct is not None else "SELF_REVIEW"})
    row.answers_revealed = True
    row.submit_key = body.idempotency_key
    row.submit_hash = request_hash
    row.submission = {"submitted_at": now().isoformat(), "answers": results,
                      "objective_count": sum(item["is_correct"] is not None for item in results),
                      "objective_correct": sum(item["is_correct"] is True for item in results),
                      "message": "选择题按参考答案核对；主观题请结合解析自行核对。"}
    db.flush()
    return paper_view(row)


def cancel_paper(db, principal, paper_id, body):
    row = get_paper(db, principal, paper_id, write=True)
    if row.cancel_key:
        if row.cancel_key != body.idempotency_key:
            raise HTTPException(409, "PRACTICE_IDEMPOTENCY_CONFLICT")
        return paper_view(row)
    if row.status not in ("QUEUED", "RUNNING"):
        raise HTTPException(409, "PRACTICE_NOT_CANCELLABLE")
    row.cancel_key = body.idempotency_key
    row.status = "CANCELLED"
    row.lease_owner = None
    row.lease_expires_at = None
    row.progress = progress("CANCELLED", "已取消；已发出的模型请求可能仍消耗 API 额度", row.progress)
    db.flush()
    return paper_view(row)


class LeaseLost(Exception):
    pass


class WorkStopped(LeaseLost):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _task_budget(row):
    tier = row.tier
    if tier.get("policy_version") != 4:
        raise WorkStopped("PRACTICE_POLICY_CHANGED_REQUOTE")
    repair_rounds, seconds = tier.get("max_repair_rounds"), tier.get("task_timeout_seconds")
    if (type(repair_rounds) is not int or not 0 <= repair_rounds <= 2
            or type(seconds) is not int or not 1 <= seconds <= 600):
        raise WorkStopped("PRACTICE_POLICY_CHANGED_REQUOTE")
    started = (row.progress or {}).get("started_at")
    if started:
        try:
            started_at = datetime.fromisoformat(started)
            if started_at.tzinfo is None:
                raise ValueError("Missing timezone")
        except (TypeError, ValueError):
            raise WorkStopped("PRACTICE_TASK_TIMEOUT") from None
        if now() >= started_at + timedelta(seconds=seconds):
            raise WorkStopped("PRACTICE_TASK_TIMEOUT")
    return repair_rounds


def valid_work(db, row, owner, *, check_snapshot=True):
    if not row or row.status != "RUNNING" or row.lease_owner != owner or row.lease_expires_at <= now():
        raise LeaseLost()
    _task_budget(row)
    course = db.scalar(select(Course).where(Course.id == row.course_id).execution_options(populate_existing=True))
    user = db.get(AccountUser, row.creator_id) if row.creator_id else None
    if (not course or course.archived or (row.creator_id and
            (not user or not user.active or course.owner_id != row.creator_id))):
        raise LeaseLost()
    try:
        current_tier = configured_tier(row.tier["id"])
    except HTTPException as exc:
        raise LeaseLost() from exc
    if not current_tier.get("available") or current_tier != row.tier:
        raise LeaseLost()
    if check_snapshot:
        try:
            current_hash, _topics, _styles = generation_snapshot(db, row.course_id, row.payload["include_inferred"],
                                                                [UUID(value) for value in row.payload.get("reference_ids", [])])
            from app.practice_context import generation_hash
            current_hash = generation_hash(db, row.course_id, row.payload, current_hash, _topics)
        except HTTPException as exc:
            raise LeaseLost() from exc
        if current_hash != row.snapshot_hash:
            raise LeaseLost()


def claim_practice_task():
    with SessionLocal.begin() as db:
        # An expired task is never retried: its provider may already have billed it.
        expired = db.scalars(select(PracticePaper).where(PracticePaper.status == "RUNNING",
            PracticePaper.lease_expires_at <= now()).with_for_update(skip_locked=True)).all()
        for row in expired:
            row.status, row.error_code = "FAILED", "PRACTICE_INTERRUPTED_NO_RETRY"
            row.lease_owner, row.lease_expires_at = None, None
            row.progress = progress("FAILED", "任务中断，未自动重复调用模型；可重新创建试卷", row.progress)
        row = db.scalar(select(PracticePaper).where(PracticePaper.status == "QUEUED")
                        .order_by(PracticePaper.created_at, PracticePaper.id).with_for_update(skip_locked=True).limit(1))
        if row is None:
            return None
        row.status, row.lease_owner = "RUNNING", uuid4()
        row.lease_expires_at = now() + timedelta(seconds=LEASE_SECONDS)
        row.progress = progress("PREPARING", "核对本次出题范围", row.progress, current=0, total=1)
        row.progress = row.progress | {"started_at": now().isoformat()}
        db.flush()
        return row.id, row.lease_owner


def _guard(paper_id, owner, stage=None):
    with SessionLocal.begin() as db:
        row = locked_work(db, paper_id)
        valid_work(db, row, owner)
        if stage is not None:
            previous = row.paid_stages or []
            allowed = PAID_STAGE_ORDER[:2 + 2 * _task_budget(row)]
            # Unparseable authoring output has nothing to review: that review
            # request may be skipped. Stages still move strictly forwards and
            # never repeat a billed request, even if the callback is invoked twice.
            if (stage not in allowed or len(previous) >= len(allowed) or stage in previous
                    or (not previous and stage != "GENERATION")
                    or (previous and allowed.index(stage) <= allowed.index(previous[-1]))
                    or (stage.startswith("REVIEW") and allowed[allowed.index(stage) - 1] not in previous)):
                raise WorkStopped("PRACTICE_REPAIR_BUDGET_EXHAUSTED")
            row.paid_stages = [*previous, stage]
            row.usage = _usage_snapshot(row, row.usage)
            if stage == "GENERATION":
                message = "正在根据资料生成题目"
            elif stage == "REVIEW":
                message = "正在核对题目和解答"
            else:
                summary = quality_view(row.quality_report, row.payload["question_count"])
                kept = summary["accepted_count"] if summary else 0
                message = f"正在优化第{stage[-1]}轮题目，已保留{kept}/{row.payload['question_count']}题"
            row.progress = progress(stage, message, row.progress, current=0, total=1)
        row.lease_expires_at = now() + timedelta(seconds=LEASE_SECONDS)


def _record_quality(paper_id, owner, report):
    # This short transaction ends before any next paid request. The generator's
    # private diagnostics are never passed directly to progress or HTTP output.
    with SessionLocal.begin() as db:
        row = locked_work(db, paper_id)
        valid_work(db, row, owner)
        summary = quality_view(report, row.payload["question_count"])
        if not summary or summary["max_repair_rounds"] != row.tier["max_repair_rounds"]:
            raise WorkStopped("PRACTICE_INVALID_QUALITY_REPORT")
        if row.quality_report and summary["round"] < row.quality_report.get("round", 0):
            raise WorkStopped("PRACTICE_INVALID_QUALITY_REPORT")
        # The report is an application-produced diagnostic, not a new model
        # instruction. Size-bound it to prevent accidental storage of raw output.
        if len(json.dumps(report, ensure_ascii=False)) > 100000:
            raise WorkStopped("PRACTICE_INVALID_QUALITY_REPORT")
        row.quality_report = report
        if isinstance(report.get("usage"), dict):
            row.usage = _usage_snapshot(row, report["usage"])
        message = (f"正在优化第{summary['round']}轮题目，已保留{summary['accepted_count']}/{summary['total']}题"
                   if summary["round"] and summary["accepted_count"] < summary["total"] else
                   f"正在整理题目，已保留{summary['accepted_count']}/{summary['total']}题")
        row.progress = progress("QUALITY", message,
                                row.progress, current=summary["accepted_count"], total=summary["total"])
        row.lease_expires_at = now() + timedelta(seconds=LEASE_SECONDS)


def _heartbeat(paper_id, owner, stop):
    while not stop.wait(10):
        try:
            _guard(paper_id, owner)
        except Exception:  # noqa: BLE001 - heartbeat failure revokes permission to publish
            stop.set()
            return


def locked_work(db, paper_id):
    course_id = db.scalar(select(PracticePaper.course_id).where(PracticePaper.id == paper_id))
    if course_id:
        db.scalar(select(Course).where(Course.id == course_id).with_for_update())
    return db.scalar(select(PracticePaper).where(PracticePaper.id == paper_id).with_for_update()
                     .execution_options(populate_existing=True))


def validated_questions(result, payload):
    """Provider cites IDs; the server supplies all actual source and scope data."""
    source_map = {source["source_id"]: source for topic in payload["topics"] for source in topic["sources"]}
    topic_map = {topic["id"]: topic for topic in payload["topics"]}
    generated = result.get("questions", [])
    if len(generated) != payload["question_count"]:
        raise ValueError("PRACTICE_INVALID_QUESTION_COUNT")
    questions = []
    from app.practice_generator import GeneratedQuestion
    for item in generated:
        # Warning delivery is still a real, complete question. A semantic doubt
        # cannot relax shape, conditions, source authorization or required types.
        validated = GeneratedQuestion.model_validate({key: value for key, value in item.items()
                                                      if key in GeneratedQuestion.model_fields})
        item = item | validated.model_dump()
        topic_ids, source_ids = item.get("topic_ids", []), item.get("source_ids", [])
        if (not topic_ids or not source_ids or not set(topic_ids).issubset(topic_map)
                or not set(source_ids).issubset(source_map)
                or not set(topic_ids).issubset({source_map[key]["topic_id"] for key in source_ids})
                or any(source_map[key]["topic_id"] not in topic_ids for key in source_ids)
                or any(not str(source_map[key].get("quote", "")).strip() for key in source_ids)):
            raise ValueError("PRACTICE_INVALID_CITATION")
        if item.get("type") not in payload["question_types"] or not item.get("stem") or not item.get("answer") or not item.get("explanation"):
            raise ValueError("PRACTICE_INVALID_QUESTION")
        options = item.get("options", [])
        if item["type"] == "SINGLE_CHOICE":
            keys = [option.get("key") for option in options]
            if len(keys) != 4 or len(set(keys)) != 4 or item["answer"] not in keys or any(not option.get("text") for option in options):
                raise ValueError("PRACTICE_INVALID_OPTIONS")
        elif options:
            raise ValueError("PRACTICE_INVALID_OPTIONS")
        question = {"id": str(uuid4()), "type": item["type"], "stem": str(item["stem"])[:12000],
            "options": [{"key": str(option["key"]), "text": str(option["text"])[:4000]} for option in options],
            "topic_ids": topic_ids, "sources": [{field: source_map[key][field] for field in
                ("source_id", "document_id", "filename", "source_type", "quote", "topic_id", "page", "slide", "region")
                if field in source_map[key]} for key in source_ids],
            "scope_basis": "RANGE_INFERRED" if any(topic_map[key]["scope_basis"] == "RANGE_INFERRED" for key in topic_ids) else "CONFIRMED",
            "answer": str(item["answer"])[:12000], "explanation": str(item["explanation"])[:16000],
            "verification": item.get("verification", {"status": "NOT_INDEPENDENTLY_VERIFIED"})}
        for field in ("conditions", "solution_steps"):
            if field in item:
                question[field] = item[field]
        questions.append(question)
    if {item["type"] for item in questions} != set(payload["question_types"]):
        raise ValueError("PRACTICE_INVALID_QUESTION_TYPES")
    from app.agent import normalized
    if len({normalized(item["stem"]) for item in questions}) != len(questions):
        raise ValueError("PRACTICE_DUPLICATE_QUESTION")
    if payload.get("blueprint"):
        from app.practice_blueprint import question_matches_slot
        slots = payload["blueprint"].get("slots", [])
        if len(slots) != len(questions) or any(not question_matches_slot(question, slot)
                for question, slot in zip(questions, slots, strict=True)):
            raise ValueError("PRACTICE_OUTPUT_BLUEPRINT_MISMATCH")
    return questions


def process_practice_task(paper_id, owner):
    from app.practice_generator import generate_practice_paper, question_scope_identity
    stop = threading.Event()
    thread = None
    try:
        with SessionLocal.begin() as db:
            row = db.get(PracticePaper, paper_id)
            valid_work(db, row, owner)
            payload, tier = row.payload, row.tier
        thread = threading.Thread(target=_heartbeat, args=(paper_id, owner, stop), daemon=True)
        thread.start()
        # No Session/transaction survives this provider request.
        result = generate_practice_paper(payload, tier, settings,
            on_before_request=lambda stage="GENERATION": _guard(paper_id, owner, stage),
            on_quality_update=lambda report: _record_quality(paper_id, owner, report))
        # Record known provider usage even if cancellation or validation prevents publication.
        with SessionLocal.begin() as db:
            usage_row = db.scalar(select(PracticePaper).where(PracticePaper.id == paper_id).with_for_update())
            if usage_row:
                usage_row.usage = _usage_snapshot(usage_row, result.get("usage"))
        questions = validated_questions(result, payload)
        with SessionLocal.begin() as db:
            row = locked_work(db, paper_id)
            valid_work(db, row, owner)
            summary = quality_view(result.get("quality_report"), row.payload["question_count"])
            if (not summary or result["quality_report"].get("policy_version") != 4
                    or summary["max_repair_rounds"] != row.tier["max_repair_rounds"]
                    or summary["accepted_count"] + len(summary["issues"]) != summary["total"]
                    or not row.paid_stages
                    or len(json.dumps(result["quality_report"], ensure_ascii=False)) > 100000):
                raise WorkStopped("PRACTICE_INVALID_QUALITY_REPORT")
            delivery = summary["delivery_status"]
            warning = delivery == "COMPLETED_WITH_WARNINGS"
            rejected_identities = result["quality_report"].get("scope_rejected_identities", [])
            if (not isinstance(rejected_identities, list) or len(rejected_identities) > 65
                    or any(not isinstance(value, str) or len(value) != 64
                           or any(character not in "0123456789abcdef" for character in value)
                           for value in rejected_identities)):
                raise WorkStopped("PRACTICE_INVALID_QUALITY_REPORT")
            unsupported = [index for index, question in enumerate(questions, 1)
                           if question.get("verification", {}).get("scope_supported") is False
                           or question_scope_identity(question) in rejected_identities]
            unsupported.extend(issue["question_index"] for issue in summary["issues"] if "SCOPE" in issue["categories"])
            unverified = [index for index, question in enumerate(questions, 1)
                          if question.get("verification", {}).get("scope_supported") is not True and index not in unsupported]
            if unsupported or unverified:
                rejected = WorkStopped("PRACTICE_SCOPE_UNSUPPORTED" if unsupported else "PRACTICE_SCOPE_UNVERIFIED")
                rejected.quality_report = result["quality_report"] | {
                    "server_scope_rejected_indices": sorted(set(unsupported)), "server_scope_unverified_indices": unverified}
                raise rejected
            final_stages = PAID_STAGE_ORDER[summary["round"] * 2:summary["round"] * 2 + 2]
            if (delivery not in ("COMPLETED", "COMPLETED_WITH_WARNINGS")
                    or (warning and (not summary["issues"] or summary["round"] != summary["max_repair_rounds"]
                                     or row.paid_stages[-1] not in final_stages))
                    or (not warning and (summary["issues"] or row.paid_stages[-1] != final_stages[1]))):
                raise WorkStopped("PRACTICE_INVALID_QUALITY_REPORT")
            unresolved = {issue["question_index"] for issue in summary["issues"]}
            if any(question.get("verification", {}).get("status") !=
                   ("UNVERIFIED" if index in unresolved else "MODEL_REVIEWED")
                   for index, question in enumerate(questions, 1)):
                raise WorkStopped("PRACTICE_INVALID_QUALITY_REPORT")
            row.quality_report = result["quality_report"]
            row.questions, row.usage = questions, _usage_snapshot(row, result.get("usage"))
            row.title = str(result.get("title") or row.title)[:240]
            row.status, row.error_code = "SUCCEEDED", None
            message = "试卷已生成，提交作答后查看答案"
            row.progress = progress("COMPLETED_WITH_WARNINGS" if warning else "COMPLETE", message, row.progress, current=1, total=1)
            row.lease_owner, row.lease_expires_at = None, None
    except Exception as exc:  # noqa: BLE001 - terminal queue boundary, no task retries
        code = getattr(exc, "code", "PRACTICE_SCOPE_CHANGED" if isinstance(exc, LeaseLost) else "PRACTICE_GENERATION_FAILED")
        if not isinstance(exc, LeaseLost):
            logger.warning("Practice generation failed for %s (%s)", paper_id, type(exc).__name__)
        with SessionLocal.begin() as db:
            row = db.scalar(select(PracticePaper).where(PracticePaper.id == paper_id).with_for_update())
            if row and getattr(exc, "usage", None):
                # No task is reclaimed, so completed request usage belongs to this paper
                # even if cancellation already removed its publication lease.
                row.usage = _usage_snapshot(row, exc.usage)
            if row and getattr(exc, "quality_report", None):
                # A late provider response must not replace cancelled/expired
                # task diagnostics or persist an untrusted malformed report.
                try:
                    valid_work(db, row, owner)
                except LeaseLost:
                    pass
                else:
                    report = exc.quality_report
                    summary = quality_view(report, row.payload["question_count"])
                    if (summary and summary["max_repair_rounds"] == row.tier["max_repair_rounds"]
                            and len(json.dumps(report, ensure_ascii=False)) <= 100000):
                        row.quality_report = report
            if row and row.status == "RUNNING" and row.lease_owner == owner:
                row.status, row.error_code = "FAILED", code
                row.lease_owner, row.lease_expires_at = None, None
                message = ("已完成自动优化，仍有题目暂未达到要求；本次未收取平台费用" if code == "PRACTICE_REPAIR_BUDGET_EXHAUSTED" else
                           "本次出题已达到处理时限，请稍后重新创建试卷" if code == "PRACTICE_TASK_TIMEOUT" else
                           "出题策略已升级，请重新创建试卷" if code == "PRACTICE_POLICY_CHANGED_REQUOTE" else
                           "模型生成内容偏离课程资料，请重新出题或调整模型档次。" if code == "PRACTICE_SCOPE_UNSUPPORTED" else
                           "暂未确认生成内容与课程资料一致，请重新出题或调整模型档次。" if code == "PRACTICE_SCOPE_UNVERIFIED" else
                           "出题未完成，未收取平台费用；可稍后重新创建试卷")
                row.progress = progress("FAILED", message, row.progress)
    finally:
        stop.set()
        if thread:
            thread.join(timeout=2)


def practice_loop(stop):
    from app.practice_references import claim_reference_task, process_reference_task
    while not stop.is_set():
        try:
            reference_work = claim_reference_task()
            if reference_work:
                process_reference_task(*reference_work)
                continue
            work = claim_practice_task()
            if work:
                process_practice_task(*work)
            else:
                stop.wait(2)
        except Exception:
            logger.exception("Practice queue operation failed")
            stop.wait(5)
