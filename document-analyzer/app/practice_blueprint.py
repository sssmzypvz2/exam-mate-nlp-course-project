"""Deterministic paper plans over already authorized, evidence-backed topics.

This module does not infer authorization, change scope decisions, or call a model.
The caller must supply the complete eligible topic pool. The chapter overview is
complete; detailed evidence only needs to be supplied for selected_topic_ids.
"""
from collections.abc import Mapping
from hashlib import sha256
from math import isfinite

QUESTION_TYPES = ("SINGLE_CHOICE", "SHORT_ANSWER", "CALCULATION", "PROOF")
UNASSIGNED_CHAPTER = "未分章"


def _field(value, name, default=None):
    return value.get(name, default) if isinstance(value, Mapping) else getattr(value, name, default)


def _text(value):
    return " ".join(str(value or "").split())


def _topic(topic):
    identifier = _text(_field(topic, "id"))
    if not identifier:
        raise ValueError("blueprint topics require a nonblank id")
    try:
        importance = float(_field(topic, "importance", 0) or 0)
    except (TypeError, ValueError):
        raise ValueError("blueprint importance must be finite") from None
    if not isfinite(importance):
        raise ValueError("blueprint importance must be finite")
    return {
        "id": identifier,
        "name": _text(_field(topic, "name")) or identifier,
        "chapter": _text(_field(topic, "chapter")) or UNASSIGNED_CHAPTER,
        "confirmed": _field(topic, "scope_basis") == "CONFIRMED",
        "importance": importance,
    }


def _topic_priority(topic):
    return (not topic["confirmed"], -topic["importance"], topic["id"])


def build_blueprint(topics, question_count, question_types):
    """Return a bounded, repeatable chapter plan for one to twenty final questions.

    Every selected type receives a slot. Chapters receive slots in fair rounds,
    with explicitly confirmed and important chapters first when there are fewer
    questions than chapters. Within a chapter, successive slots rotate through
    groups of up to three authorized topic IDs, keeping detailed context <= 60.
    Duplicate identical topics are ignored; conflicting duplicate IDs fail closed
    rather than accidentally moving an authorized topic across chapters.
    """
    if type(question_count) is not int or not 1 <= question_count <= 20:
        raise ValueError("blueprint question_count must be between 1 and 20")
    if isinstance(question_types, (str, bytes)):
        raise TypeError("blueprint question_types must be a sequence")
    requested = set(question_types)
    if not requested or not requested.issubset(QUESTION_TYPES):
        raise ValueError("blueprint requires supported question_types")
    types = [kind for kind in QUESTION_TYPES if kind in requested]
    if len(types) > question_count:
        raise ValueError("blueprint needs at least one slot per requested type")

    unique = {}
    for raw_topic in topics:
        topic = _topic(raw_topic)
        previous = unique.get(topic["id"])
        if previous is not None and previous != topic:
            raise ValueError("blueprint contains conflicting duplicate topic ids")
        unique[topic["id"]] = topic
    if not unique:
        raise ValueError("blueprint requires eligible topics")

    grouped = {}
    for topic in unique.values():
        grouped.setdefault(topic["chapter"], []).append(topic)
    for members in grouped.values():
        members.sort(key=_topic_priority)

    def chapter_priority(name):
        members = grouped[name]
        return (
            not any(topic["confirmed"] for topic in members),
            -max(topic["importance"] for topic in members),
            -sum(topic["confirmed"] for topic in members),
            name.casefold(), name,
        )

    names = sorted(grouped, key=chapter_priority)
    selected_names = names[:question_count]
    ids = {name: "chapter_" + sha256(name.encode("utf-8")).hexdigest()[:12] for name in names}
    counts = dict.fromkeys(names, 0)
    slots = []
    selected_topic_ids = []
    seen = set()
    for index in range(question_count):
        name = selected_names[index % len(selected_names)]
        members = grouped[name]
        offset = counts[name] * 3
        topic_ids = [members[(offset + step) % len(members)]["id"]
                     for step in range(min(3, len(members)))]
        counts[name] += 1
        slots.append({
            "index": index + 1,
            "chapter_id": ids[name],
            "chapter": name,
            "required_type": types[index % len(types)],
            "topic_ids": topic_ids,
        })
        for identifier in topic_ids:
            if identifier not in seen:
                selected_topic_ids.append(identifier)
                seen.add(identifier)

    chapters = [{
        "id": ids[name],
        "name": name,
        "topic_count": len(grouped[name]),
        "question_count": counts[name],
        "topic_names": [topic["name"] for topic in grouped[name][:3]],
    } for name in names]
    return {
        "version": 1,
        "total_topics": len(unique),
        "total_chapters": len(chapters),
        "chapters": chapters,
        "slots": slots,
        "selected_topic_ids": selected_topic_ids,
        "covered_chapters": [name for name in names if counts[name]],
        "uncovered_chapters": [name for name in names if not counts[name]],
    }


def question_matches_slot(question, slot):
    """Match only declared question type and authorized IDs, never its prose.

    Accepts plain dictionaries and model objects. This is slot matching, not a
    substitute for the generator's full source-ID, scope and answer validation.
    """
    if _field(question, "type") != _field(slot, "required_type"):
        return False
    question_ids = _field(question, "topic_ids", [])
    slot_ids = _field(slot, "topic_ids", [])
    if not isinstance(question_ids, (list, tuple, set, frozenset)):
        return False
    if not isinstance(slot_ids, (list, tuple, set, frozenset)):
        return False
    allowed = {str(identifier) for identifier in slot_ids if identifier is not None}
    return bool(allowed.intersection(str(identifier) for identifier in question_ids if identifier is not None))
