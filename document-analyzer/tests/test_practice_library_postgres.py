"""Real PostgreSQL JSON summary projections; no model or OCR requests."""
import os
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select

from app import practice_generator, practice_models
from app import practice_service as service
from app.db import AccountUser, Course
from app.practice_db import PracticePaper
from app.security import Principal
from tests.postgres_helpers import cleanup_courses
from tests.test_practice_postgres import practice_pg as practice_pg  # noqa: PLC0414 - pytest fixture re-export
from tests.test_practice_postgres import prepare_course, queue_paper

pytestmark = pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="No disposable PostgreSQL")


def test_pg_personal_library_projects_json_and_filters_archived_courses_before_pagination(practice_pg, monkeypatch):
    sessions, ids = practice_pg
    users = []
    created = []
    try:
        with sessions.begin() as db:
            for index in range(2):
                row = AccountUser(username=f"library-pg-{uuid4().hex[:12]}", display_name="Synthetic library user",
                                  password_hash="synthetic-only", role="ADMIN" if index == 0 else "USER", active=True)
                db.add(row)
                db.flush()
                users.append(row.id)
        for index in range(3):
            cid, _baseline = prepare_course(sessions, ids)
            with sessions.begin() as db:
                db.get(Course, cid).owner_id = users[0] if index < 2 else users[1]
            _body, queued = queue_paper(sessions, cid)
            with sessions.begin() as db:
                row = db.get(PracticePaper, UUID(queued["id"]))
                row.status = "SUCCEEDED"
                row.title = f"PG library literal %_ {index}"
                row.questions = [{"answer": "DO_NOT_EXPOSE", "explanation": "DO_NOT_EXPOSE"}]
                row.submission = {"answer": "DO_NOT_EXPOSE"}
                row.answers_revealed = True
                row.progress = service.progress("COMPLETE", "Ready")
                if index == 1:
                    db.get(Course, cid).archived = True
                created.append((cid, row.id))
        calls = []
        def forbidden(*_args, **_kwargs):
            calls.append(1)
            raise AssertionError("Library must never call a model")
        monkeypatch.setattr(practice_generator, "generate_practice_paper", forbidden)
        monkeypatch.setattr(practice_models, "resolve_tier", forbidden)
        principal = Principal(users[0], "synthetic-admin", "ADMIN")
        with sessions() as db:
            first = service.paper_library(db, principal, q="%_", limit=1)
            second = service.paper_library(db, principal, q="%_", limit=1, offset=1)
            assert first["total"] == second["total"] == 2
            assert {first["papers"][0]["id"], second["papers"][0]["id"]} == {str(item[1]) for item in created[:2]}
            assert first["papers"][0]["progress"]["stage"] == "COMPLETE"
            assert all(not {"questions", "submission", "profile", "answer"}.intersection(paper)
                       for paper in first["papers"] + second["papers"])
            assert service.paper_library(db, principal, course_id=created[1][0])["total"] == 1
            assert service.paper_library(db, Principal(trusted_service=True))["total"] >= 3
            own_ids = set(db.scalars(select(Course.id).where(Course.owner_id == users[0])))
            assert all(UUID(paper["course_id"]) in own_ids for paper in first["papers"] + second["papers"])
        assert calls == []
    finally:
        with sessions.begin() as db:
            cleanup_courses(db, [item[0] for item in created])
            # The parent fixture cleans any earlier preparation failure as well.
            for cid in ids:
                row = db.get(Course, cid)
                if row and row.owner_id in users:
                    row.owner_id = None
            db.flush()
            db.execute(delete(AccountUser).where(AccountUser.id.in_(users)))
