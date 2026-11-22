"""Validate the frozen server plan and match reviewed questions to its slots."""
from copy import deepcopy

from app.practice_blueprint import UNASSIGNED_CHAPTER, question_matches_slot


def validated_blueprint(raw, topics, count, types):
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise ValueError("invalid blueprint version")
    slots, chapters = raw.get("slots"), raw.get("chapters")
    if not isinstance(slots, list) or len(slots) != count or not isinstance(chapters, list) or not chapters:
        raise ValueError("invalid blueprint size")
    topic_map = {t["id"]: t for t in topics}
    chapter_map = {}
    for chapter in chapters:
        if (not isinstance(chapter, dict) or not isinstance(chapter.get("id"), str)
                or not isinstance(chapter.get("name"), str) or len(chapter["name"]) > 200
                or chapter["id"] in chapter_map or type(chapter.get("topic_count")) is not int
                or chapter["topic_count"] < 1 or type(chapter.get("question_count")) is not int
                or not 0 <= chapter["question_count"] <= count):
            raise ValueError("invalid chapter")
        names = chapter.get("topic_names", [])
        if (not isinstance(names, list) or len(names) > 3
                or any(not isinstance(x, str) or len(x) > 200 for x in names)):
            raise ValueError("invalid chapter examples")
        chapter_map[chapter["id"]] = {k: deepcopy(chapter[k]) for k in
            ("id", "name", "topic_count", "question_count", "topic_names")}
    counts = dict.fromkeys(chapter_map, 0)
    planned = set()
    clean_slots = []
    for index, slot in enumerate(slots, 1):
        if not isinstance(slot, dict) or type(slot.get("index")) is not int or slot["index"] != index:
            raise ValueError("invalid slot index")
        ids, chapter = slot.get("topic_ids"), chapter_map.get(slot.get("chapter_id"))
        if (not chapter or slot.get("chapter") != chapter["name"] or slot.get("required_type") not in types
                or not isinstance(ids, list) or not 1 <= len(ids) <= 3
                or len(set(ids)) != len(ids) or any(x not in topic_map for x in ids)
                or any((" ".join(topic_map[x]["chapter"].split()) or UNASSIGNED_CHAPTER) != chapter["name"] for x in ids)):
            raise ValueError("invalid slot authority")
        clean_slots.append({k: deepcopy(slot[k]) for k in
            ("index", "chapter_id", "chapter", "required_type", "topic_ids")})
        counts[slot["chapter_id"]] += 1
        planned.update(ids)
    if ({s["required_type"] for s in clean_slots} != set(types)
            or any(chapter_map[key]["question_count"] != value for key, value in counts.items())
            or raw.get("total_chapters") != len(chapters)
            or type(raw.get("total_topics")) is not int
            or raw["total_topics"] != sum(x["topic_count"] for x in chapters)
            or raw["total_topics"] < len(topic_map) or planned != set(topic_map)):
        raise ValueError("invalid blueprint totals")
    return {"version": 1, "total_topics": raw["total_topics"], "total_chapters": len(chapters),
            "chapters": list(chapter_map.values()), "slots": clean_slots,
            "selected_topic_ids": sorted(planned),
            "covered_chapters": [x["name"] for x in chapters if x["question_count"]],
            "uncovered_chapters": [x["name"] for x in chapters if not x["question_count"]]}


def candidate_slots(blueprint, pool_count):
    slots = blueprint["slots"]
    return [{**deepcopy(slots[i % len(slots)]), "candidate_index": i + 1,
             "final_slot": slots[i % len(slots)]["index"]} for i in range(pool_count)]


def match_passed(slots, candidates, passed):
    """Maximum bipartite matching prevents overlapping topic sets starving a slot."""
    owners, matched = {}, {}

    def assign(slot, seen):
        for index in sorted(passed):
            if index in seen or not question_matches_slot(candidates[index], slot):
                continue
            seen.add(index)
            previous = owners.get(index)
            if previous is None or assign(previous, seen):
                owners[index], matched[slot["index"]] = slot, index
                return True
        return False

    for slot in slots:
        assign(slot, set())
    return matched
