"""Unknown chapter grouping uses actual document identity, never a filename."""
from uuid import uuid4

import pytest

from app import background_planner
from app.config import settings
from app.db import DocumentLifecycle, QuestionPlanningTask
from app.scope_engine import next_question
from tests.scope_sqlite import course, document, topic
from tests.scope_sqlite import scope_db as scope_db


def setup_group(db):
    c = course(db)
    shared = document(db, c.id, filename="same-name.pdf")
    rows = [topic(db, c.id, name=f"{letter}类地址", chapter="未识别章节",
                  source_refs=[{"document_id": str(shared.id), "filename": shared.filename,
                                "content_role": "EXPLANATION", "extraction_quality": .95}])
            for letter in ("C", "D", "E")]
    work = {"course_id": c.id, "payload": {"candidates": [{"id": str(row.id)} for row in rows]}}
    choice = {"topic_ids": [str(row.id) for row in rows]}
    return c, shared, rows, work, choice


def test_unknown_chapter_same_actual_active_document_is_an_explicit_group(scope_db):
    c, shared, rows, work, choice = setup_group(scope_db)
    assert background_planner._validate_choice(scope_db, work, choice) == rows


@pytest.mark.parametrize("case", ["different_documents_same_filename", "missing_id", "nonexistent_id", "foreign_document", "archived_document"])
def test_unknown_chapter_without_shared_owned_active_document_is_rejected(scope_db, case):
    db = scope_db
    c, shared, rows, work, choice = setup_group(db)
    if case == "different_documents_same_filename":
        other = document(db, c.id, filename=shared.filename)
        rows[-1].source_refs = [{"document_id": str(other.id), "filename": shared.filename}]
    elif case == "missing_id":
        rows[-1].source_refs = [{"filename": shared.filename}]
    elif case == "nonexistent_id":
        missing = str(uuid4())
        for row in rows:
            row.source_refs = [{"document_id": missing, "filename": shared.filename}]
    elif case == "foreign_document":
        foreign = document(db, course(db).id)
        for row in rows:
            row.source_refs = [{"document_id": str(foreign.id), "filename": shared.filename}]
    else:
        db.get(DocumentLifecycle, shared.id).is_active = False
    db.flush()
    with pytest.raises(ValueError, match="shared active course document"):
        background_planner._validate_choice(db, work, choice)


def test_explicit_cross_chapter_and_parent_child_or_conflict_still_rejected(scope_db):
    from app.discovery import ensure_discovery
    db = scope_db
    c, shared, rows, work, choice = setup_group(db)
    rows[-1].chapter, rows[-1].chapter_key = "网络层", "网络层"
    db.flush()
    with pytest.raises(ValueError, match="chapter"):
        background_planner._validate_choice(db, work, choice)
    rows[-1].chapter = rows[-1].chapter_key = "未识别章节"
    ensure_discovery(db, rows[-1]).has_conflict = True
    db.flush()
    with pytest.raises(ValueError, match="Unsafe"):
        background_planner._validate_choice(db, work, choice)
    ensure_discovery(db, rows[-1]).has_conflict = False
    rows[-1].name, rows[-1].name_key = "地址", "地址"
    db.flush()
    with pytest.raises(ValueError, match="Unsafe"):
        background_planner._validate_choice(db, work, choice)


def test_durable_shortlist_preserves_document_identity_for_unknown_chapter(scope_db, monkeypatch):
    db = scope_db
    monkeypatch.setattr(settings, "ai_question_planning_enabled", True)
    c, shared, rows, work, choice = setup_group(db)
    assert next_question(db, c.id) is None
    task = db.get(QuestionPlanningTask, c.id)
    assert len(task.payload["candidates"]) == 3
    for item in task.payload["candidates"]:
        assert item["sources"][0]["document_id"] == str(shared.id)
        assert item["sources"][0]["content_role"] == "EXPLANATION"
        assert item["sources"][0]["extraction_quality"] == .95
