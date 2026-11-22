"""Local, bounded source expansion for an immutable practice quote.

This reads existing analysis text only. It never embeds a query, calls a model,
changes scope, follows neighbouring pages, or treats surrounding text as another
authorised topic. Missing/stale/ambiguous evidence simply retains the old quote.
"""
import hashlib
import json
import unicodedata

from sqlalchemy import select

from app.agent import normalized
from app.db import Chunk, Job, ScopeTopic
from app.discovery import evidence_fingerprint

MAX_SOURCE_CONTEXT = 1800
TOTAL_CONTEXT_BUDGET = 22000
TOTAL_EVIDENCE_TEXT_BUDGET = 35000
TOPICS_SERIALIZED_BUDGET = 50000
LOCATOR_KEYS = ("page", "slide", "region", "start_char", "end_char")


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _span(text, quote):
    """Find a real NFKC/whitespace-insensitive match while retaining offsets."""
    needle = normalized(quote)
    if len(needle) < 5:
        return None
    characters, offsets = [], []
    for index, character in enumerate(text):
        for canonical in unicodedata.normalize("NFKC", character).casefold():
            if not canonical.isspace():
                characters.append(canonical)
                offsets.append(index)
    start = "".join(characters).find(needle)
    return (offsets[start], offsets[start + len(needle) - 1] + 1) if start >= 0 else None


def _same_position(source, locator, *, require_position=False):
    positions = [key for key in ("page", "slide") if source.get(key) is not None]
    if require_position and not positions:
        return False
    if any(source[key] != locator.get(key) for key in positions):
        return False
    return source.get("region") is None or source["region"] == locator.get("region")


def _raw_source(source, topic):
    for reference in topic.source_refs if topic else []:
        source_id = _digest({"topic_id": str(topic.id), "evidence": evidence_fingerprint([reference])})[:32]
        if source_id == source.get("source_id"):
            return reference
    return None


def _window(text, quote, limit, blockers):
    anchor = _span(text, quote)
    if anchor is None or anchor[1] - anchor[0] > limit:
        return None
    lower, upper = 0, len(text)
    for blocker in blockers:
        span = _span(text, blocker)
        if span is None:
            continue
        if span[1] <= anchor[0]:
            lower = max(lower, span[1])
        elif span[0] >= anchor[1]:
            upper = min(upper, span[0])
        else:
            # Overlapping evidence for an unselected/unknown/different-chapter
            # topic cannot safely supply additional context.
            return None
    room = limit - (anchor[1] - anchor[0])
    start = max(lower, anchor[0] - room // 2)
    end = min(upper, start + limit)
    start = max(lower, min(start, end - limit))
    result = text[start:end].strip()
    if _span(result, quote) is None or len(normalized(result)) <= len(normalized(quote)):
        return None
    return result


def topic_budget(blueprint, style_references):
    """Leave room for the complete chapter plan and optional style samples."""
    overhead = len(json.dumps({"blueprint": blueprint, "style_references": style_references}, ensure_ascii=False))
    return max(0, TOPICS_SERIALIZED_BUDGET - overhead - 2000)


def enrich_topics(db, course_id, topics, *, max_source_chars=MAX_SOURCE_CONTEXT,
                  total_chars=TOTAL_CONTEXT_BUDGET, serialized_chars=TOPICS_SERIALIZED_BUDGET):
    """Copy selected topics with validated source windows within a shared budget."""
    from app.repositories.course_repository import latest_successful_jobs
    from app.scope_engine import active_documents

    # Each selected topic keeps one independently authorised citation. This
    # preserves every slot's evidence instead of spending the budget on early
    # chapters and silently dropping later ones.
    result = [{**topic, "sources": [dict(source) for source in topic["sources"][:1]]} for topic in topics]
    # A fresh quote must not inherit unvalidated context supplied by a caller.
    for topic in result:
        for source in topic["sources"]:
            source.pop("context", None)
            source.pop("locator", None)
    serialized_limit = min(TOPICS_SERIALIZED_BUDGET, max(0, serialized_chars))
    # scope_snapshot and its hash retain the complete original evidence. Only
    # this bounded authoring copy is compressed; stable citation IDs survive.
    for quote_limit in (500, 400, 300, 240):
        for topic in result:
            for source in topic["sources"]:
                source["quote"] = str(source.get("quote") or "")[:quote_limit]
        if len(json.dumps(result, ensure_ascii=False)) <= serialized_limit:
            break
    if not result or max_source_chars <= 0 or total_chars <= 0:
        return result
    maximum = min(MAX_SOURCE_CONTEXT, max_source_chars)
    quoted_chars = sum(len(source["quote"]) for topic in result for source in topic["sources"])
    budget = max(0, min(TOTAL_CONTEXT_BUDGET, total_chars,
        TOTAL_EVIDENCE_TEXT_BUDGET - quoted_chars,
        serialized_limit - len(json.dumps(result, ensure_ascii=False))))
    source_count = sum(len(topic["sources"]) for topic in result)
    allowance = min(maximum, budget // max(1, source_count))
    if allowance < 5:
        return result
    documents = active_documents(db, course_id)
    live = set(db.scalars(select(Job.document_id).where(Job.document_id.in_(list(documents)),
        Job.status.in_(["QUEUED", "RUNNING"]))))
    requested_docs = {source.get("document_id") for topic in result for source in topic["sources"]}
    valid_docs = [key for key in documents if str(key) in requested_docs and key not in live]
    if not valid_docs:
        return result
    # Do not select embedding vectors; this is a local evidence lookup, not RAG.
    chunks = db.execute(select(Chunk.id, Chunk.document_id, Chunk.text, Chunk.locator)
        .join(Job, (Chunk.job_id == Job.id) & (Chunk.document_id == Job.document_id))
        .where(Chunk.course_id == course_id, Chunk.document_id.in_(valid_docs),
               Chunk.job_id.in_(latest_successful_jobs(course_id)))
        .order_by(Chunk.document_id, Chunk.id)).all()
    by_document, by_id = {}, {}
    for chunk in chunks:
        # The ID is only a preferred pointer; course/document/job/quote and
        # location must all still match before its text is used.
        by_id[str(chunk.id)] = chunk
        by_document.setdefault(str(chunk.document_id), []).append(chunk)
    rows = db.scalars(select(ScopeTopic).where(ScopeTopic.course_id == course_id)).all()
    by_topic = {str(row.id): row for row in rows}
    selected_ids = {topic["id"] for topic in result}
    for topic in result:
        for source in topic["sources"]:
            reference = _raw_source(source, by_topic.get(topic["id"]))
            if (reference is None or str(reference.get("document_id")) != source.get("document_id")
                    or not normalized(str(reference.get("quote") or "")[:800]).startswith(normalized(source["quote"]))):
                continue
            quote = source["quote"]
            direct = by_id.get(str(reference.get("chunk_id", "")))
            candidates = []
            if (direct is not None and str(direct.document_id) == source.get("document_id")
                    and _same_position(source, direct.locator or {}) and _span(direct.text, quote)):
                candidates.append(direct)
            # Storage identities may change on an identical re-analysis. Match
            # a real quote at the same page/slide; never search a different page.
            candidates.extend(chunk for chunk in by_document.get(source.get("document_id"), [])
                if (direct is None or chunk.id != direct.id)
                and _same_position(source, chunk.locator or {}, require_position=True)
                and _span(chunk.text, quote))
            if not candidates:
                continue
            # Select by semantic content rather than a regenerated random UUID.
            chunk = min(candidates, key=lambda value: (0 if direct is not None and value.id == direct.id else 1,
                _digest({"text": value.text, "locator": value.locator})))
            blockers = []
            for row in rows:
                if str(row.id) in selected_ids and normalized(row.chapter) == normalized(topic.get("chapter", "")):
                    continue
                for other in row.source_refs:
                    if (str(other.get("document_id")) == source.get("document_id")
                            and _same_position(other, chunk.locator or {}, require_position=True)):
                        blockers.append(str(other.get("quote") or ""))
            context = _window(chunk.text, quote, min(allowance, budget), blockers)
            if context:
                source["context"] = context
                source["locator"] = {key: chunk.locator[key] for key in LOCATOR_KEYS
                                     if chunk.locator.get(key) is not None}
                if len(json.dumps(result, ensure_ascii=False)) > serialized_limit:
                    source.pop("context")
                    source.pop("locator")
                else:
                    budget -= len(context)
    return result


def context_fingerprint(topics):
    """Semantic context checksum: re-parsing storage UUIDs is irrelevant."""
    return _digest(sorted((topic["id"], source["source_id"], source.get("quote"), source.get("context"),
                           source.get("locator")) for topic in topics for source in topic["sources"]))


def generation_hash(db, course_id, payload, base_hash, all_topics):
    """New quotes freeze context too; historical quotes keep their original hash."""
    if payload.get("blueprint", {}).get("version") != 1:
        return base_hash
    selected_ids = set(payload["blueprint"].get("selected_topic_ids", []))
    selected = [topic for topic in all_topics if topic["id"] in selected_ids]
    budget = topic_budget(payload["blueprint"], payload.get("style_references", []))
    return _digest({"scope": base_hash, "context": context_fingerprint(
        enrich_topics(db, course_id, selected, serialized_chars=budget))})
