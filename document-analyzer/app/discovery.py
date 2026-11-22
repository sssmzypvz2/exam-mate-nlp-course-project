"""Evidence-driven discovery policy, independent of an LLM or retrieval query."""
import hashlib
import json

from app.agent import normalized
from app.db import TopicDiscovery

SOURCE_TYPES = ("TEACHER_SLIDES", "BOARD_PHOTO", "PERSONAL_NOTES", "TEXTBOOK", "ASSIGNMENT", "OTHER", "UNKNOWN")
CLASSROOM_TYPES = {"TEACHER_SLIDES", "BOARD_PHOTO", "PERSONAL_NOTES"}
STRONG_ROLES = {"EXPLANATION", "WORKED_EXAMPLE"}
POLICY_VERSION = "scope-evidence-v1"


def evidence_fingerprint(sources):
    """Exclude storage IDs; re-parsing identical content must not invalidate a question."""
    records = [{key: source.get(key) for key in (
        "document_id", "page", "slide", "region", "quote", "source_type", "content_role"
    )} for source in sources]
    for record in records:
        record["quote"] = normalized(record.get("quote") or "")
    for record, source in zip(records, sources, strict=True):
        # Crossing the quality gate changes whether the evidence can support a question.
        record["low_quality"] = source.get("extraction_quality", 0.95) < 0.55
    canonical = sorted({json.dumps(item, sort_keys=True, ensure_ascii=False) for item in records})
    return hashlib.sha256(json.dumps(canonical, ensure_ascii=False).encode()).hexdigest()


def assess_evidence(sources, classroom_chapter=False):
    kinds = {source.get("source_type", "UNKNOWN") for source in sources}
    classroom = any(kind in CLASSROOM_TYPES for kind in kinds)
    reasons = []
    if not sources:
        confidence, importance = 0.0, 0.5
        reasons.append("NO_EVIDENCE")
    elif kinds == {"TEXTBOOK"}:
        confidence, importance = 0.1, 0.85 if classroom_chapter else 0.35
        reasons.append("TEXTBOOK_ONLY")
        if classroom_chapter:
            reasons.append("CLASSROOM_COVERAGE_GAP")
    elif classroom:
        strong = any(source.get("content_role") in STRONG_ROLES for source in sources
                     if source.get("source_type") in CLASSROOM_TYPES)
        confidence, importance = (0.65, 0.8) if strong else (0.35, 0.65)
        reasons.append("USER_CONFIRMATION_REQUIRED")
    elif kinds <= {"UNKNOWN", "OTHER"}:
        confidence, importance = 0.05, 0.4
        reasons.append("SOURCE_CONTEXT_UNKNOWN")
    else:
        confidence, importance = 0.2, 0.55
        reasons.append("INDIRECT_EVIDENCE")
    if sources and all(source.get("extraction_quality", 0.95) < 0.55 for source in sources):
        confidence = min(confidence, 0.15)
        reasons.append("LOW_EXTRACTION_QUALITY")
    if sources and all(source.get("content_role") in {"REFERENCE", "TITLE"} for source in sources):
        confidence, importance = min(confidence, 0.1), min(importance, 0.25)
        reasons.append("REFERENCE_OR_TITLE_ONLY")
    if "UNKNOWN" in kinds and not classroom and "SOURCE_CONTEXT_UNKNOWN" not in reasons:
        reasons.append("SOURCE_CONTEXT_UNKNOWN")
    return {"confidence": confidence, "importance": importance, "reasons": reasons,
            "basis": {"policy_version": POLICY_VERSION, "source_types": sorted(kinds),
                      "classroom_chapter": classroom_chapter,
                      "meaning": "Heuristic scope certainty; not probability taught or tested"}}


def ensure_discovery(db, row):
    meta = db.get(TopicDiscovery, row.id)
    if meta is None:
        meta = TopicDiscovery(topic_id=row.id, evidence_hash="", acknowledged_hash="",
            paused_hash=None, importance_manual=False, confidence_manual=False,
            has_conflict=False, uncertainty_reasons=[], score_basis={},
            active_confirmation_id=None, unsure_count=0)
        db.add(meta)
    return meta


def conflict_with_confirmation(row, sources, meta, fingerprint):
    if fingerprint == meta.acknowledged_hash:
        return False
    if row.status == "NOT_COVERED":
        return any(source.get("source_type") in CLASSROOM_TYPES
                   and source.get("content_role") in STRONG_ROLES
                   and source.get("extraction_quality", 0.95) >= 0.55 for source in sources)
    if row.status == "CONFIRMED":
        return any(source.get("source_type") in CLASSROOM_TYPES
                   and source.get("content_role") == "EXPLICIT_SKIP" for source in sources)
    return False


def refresh_discovery(db, row, sources, classroom_chapter=False):
    meta = ensure_discovery(db, row)
    score = assess_evidence(sources, classroom_chapter)
    fingerprint = hashlib.sha256((evidence_fingerprint(sources) + str(classroom_chapter)).encode()).hexdigest()
    changed = meta.evidence_hash != fingerprint
    if changed:
        meta.paused_hash = None
        row.retry_after = None
    meta.evidence_hash = fingerprint
    meta.uncertainty_reasons = score["reasons"]
    meta.score_basis = score["basis"]
    if not meta.importance_manual:
        row.importance = score["importance"]
    if row.status in ("UNKNOWN", "UNCERTAIN"):
        row.status = "UNCERTAIN" if sources else "UNKNOWN"
        if not meta.confidence_manual:
            row.confidence = score["confidence"]
    meta.has_conflict = conflict_with_confirmation(row, sources, meta, fingerprint)
    if meta.has_conflict:
        meta.uncertainty_reasons = [*meta.uncertainty_reasons, "CONFLICT"]
    row.source_refs = sources  # Keep current artifact links even when semantic content is unchanged.
    return meta, changed
