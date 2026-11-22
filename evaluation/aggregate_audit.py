"""Aggregate the retained assistant textual audit separately from model and user results."""

import csv
import hashlib
import json
from pathlib import Path

RESULTS = Path(__file__).resolve().parent / "results"
RUN = RESULTS / "generation-pilot"
AUDIT = RESULTS / "content-audit"
RUBRIC = ("scope_correct", "evidence_supports", "answer_correct", "complete_conditions")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def main():
    annotation_file = load(AUDIT / "annotations.json")
    annotations = annotation_file["annotations"]
    with (RUN / "blind_review.csv").open(encoding="utf-8-sig", newline="") as handle:
        review = list(csv.DictReader(handle))
    key = {item["item_id"]: item for item in load(RUN / "blind_mapping.json")}
    notes = []
    visited = set()
    for row in review:
        digest = hashlib.sha256(row["stem"].encode("utf-8")).hexdigest()[:10]
        if digest in visited:
            raise ValueError("Duplicate stem digest. Use a distinct independently reviewed item ID.")
        visited.add(digest)
        values = annotations[digest]
        if len(values) != 5 or any(value not in (0, 1, "NA") for value in values[:4]):
            raise ValueError(f"Malformed annotation for {row['item_id']}")
        notes.append({"item_id": row["item_id"], "course": row["course"],
                      "method": key[row["item_id"]]["method"], **dict(zip(RUBRIC, values[:4])),
                      "review_note": values[4]})
    if visited != set(annotations):
        raise ValueError("Annotations and blind review set disagree.")
    totals = {}
    generation = load(RUN / "generation_summary.json")
    for method, run in generation["results"].items():
        scored = [item for item in notes if item["method"] == method]
        totals[method] = {"requested": run["requested_questions"], "delivered": len(scored),
                          **{name: {"pass": sum(item[name] == 1 for item in scored),
                                    "fail": sum(item[name] == 0 for item in scored),
                                    "unknown": sum(item[name] == "NA" for item in scored)}
                             for name in RUBRIC}}
    with (AUDIT / "assistant_review.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=("item_id", "course", "method", *RUBRIC, "review_note"))
        writer.writeheader()
        writer.writerows(notes)
    result = {"kind": "METHOD_MASKED_ASSISTANT_CONTENT_AUDIT", "reviewer": annotation_file["reviewer"],
              "human_reviewers": 0, "user_trial_participants": 0, "reviewed_questions": len(notes),
              "request_timeout_seconds": 55, "results": totals, "items": notes}
    summary_path = AUDIT / "assistant_review_summary.json"
    summary_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"reviewed_questions": len(notes), "results": totals}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
