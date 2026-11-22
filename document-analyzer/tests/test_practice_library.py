"""Personal library uses real relational queries and HTTP; no provider is contacted."""
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event

from app import practice_generator, practice_models
from app import practice_service as service
from app.db import AccountUser, get_db
from app.practice_api import router
from app.practice_db import PracticePaper, PracticeQuote
from app.security import Principal, authorize
from tests.scope_sqlite import course
from tests.scope_sqlite import scope_db as scope_db  # noqa: PLC0414 - pytest fixture re-export

PRIVATE_MARKER = "INTERNAL_ANSWER_REFERENCE_AND_PROFILE_DO_NOT_EXPOSE"


def seed_paper(db, owner_id, course_id, title, status="SUCCEEDED", number=1, created_at=None):
    instant = created_at or datetime(2026, 10, 17, 1, 2, tzinfo=UTC) + timedelta(minutes=number)
    quoted = PracticeQuote(course_id=course_id, creator_id=owner_id, snapshot_hash="a" * 64,
        payload={"profile": PRIVATE_MARKER}, tier={"id": "basic", "model": "synthetic-library-model"},
        price_cents=20, expires_at=service.now() + timedelta(minutes=10))
    db.add(quoted)
    db.flush()
    # Include a hexadecimal letter: SQLite's UUID type has numeric affinity and
    # otherwise coerces an all-digit deterministic UUID into an integer.
    row = PracticePaper(id=UUID(int=(0xA << 124) + number), course_id=course_id, creator_id=owner_id, quote_id=quoted.id,
        idempotency_key=uuid4().hex, title=title, status=status, snapshot_hash="b" * 64,
        payload={"mode": "MOCK", "difficulty": "STANDARD", "question_count": 1,
                 "profile": {"instructor_requirements": PRIVATE_MARKER}, "style_references": [{"excerpts": PRIVATE_MARKER}]},
        tier={"id": "basic", "model": "synthetic-library-model"}, price_cents=20, payable_cents=0,
        billing_mode="TRIAL", questions=[{"answer": PRIVATE_MARKER, "explanation": PRIVATE_MARKER}],
        answers_revealed=True, submission={"answer": PRIVATE_MARKER}, usage={"private": PRIVATE_MARKER},
        progress={"stage": status, "message": "试卷进度", "updated_at": instant.isoformat(),
                  "events": [{"message": PRIVATE_MARKER}], "unexpected_internal": PRIVATE_MARKER},
        created_at=instant)
    db.add(row)
    db.flush()
    return row.id


@pytest.fixture
def library(scope_db, monkeypatch):
    db = scope_db
    first = AccountUser(username="library-owner", display_name="本人", password_hash="test-only", role="USER", active=True)
    other = AccountUser(username="library-foreign", display_name="其他人", password_hash="test-only", role="USER", active=True)
    db.add_all([first, other])
    db.flush()
    mine = course(db, "本人当前课程")
    mine.owner_id = first.id
    archived = course(db, "本人已归档课程")
    archived.owner_id, archived.archived = first.id, True
    foreign = course(db, "其他人的课程")
    foreign.owner_id = other.id
    db.flush()
    mine_ids = [seed_paper(db, first.id, mine.id, "微积分 模拟卷", number=1),
                seed_paper(db, first.id, mine.id, "线性代数 练习", status="FAILED", number=2),
                seed_paper(db, first.id, archived.id, "归档课程 模拟卷", status="QUEUED", number=3),
                seed_paper(db, first.id, mine.id, "范围含100%和a_b的题目", status="RUNNING", number=4)]
    foreign_id = seed_paper(db, other.id, foreign.id, "其他人的秘密模拟卷", number=9)
    db.commit()
    calls = []
    def forbidden(*_args, **_kwargs):
        calls.append("provider")
        raise AssertionError("Listing must not invoke any model configuration or provider")
    monkeypatch.setattr(practice_generator, "generate_practice_paper", forbidden)
    monkeypatch.setattr(practice_models, "get_practice_tiers", forbidden)
    monkeypatch.setattr(practice_models, "resolve_tier", forbidden)
    app = FastAPI()
    app.include_router(router)
    principal = Principal(first.id, first.username)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[authorize] = lambda: principal
    with TestClient(app) as client:
        yield {"db": db, "client": client, "app": app, "principal": principal,
               "mine": mine.id, "archived": archived.id, "foreign": foreign.id,
               "mine_ids": mine_ids, "foreign_id": foreign_id, "calls": calls}
    assert calls == []


def test_library_is_cross_course_personal_and_includes_archived_history(library):
    response = library["client"].get("/practice/library")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["total"] == 4 and body["offset"] == 0 and body["limit"] == 12
    assert [row["id"] for row in body["papers"]] == [str(value) for value in reversed(library["mine_ids"])]
    assert {row["course_name"] for row in body["papers"]} == {"本人当前课程", "本人已归档课程"}
    assert all(row["course_id"] != str(library["foreign"]) for row in body["papers"])


def test_library_summary_allowlist_hides_answers_even_after_submission(library):
    response = library["client"].get("/practice/library")
    expected = {"id", "course_id", "course_name", "title", "status", "tier_id", "model", "mode", "difficulty",
                "question_count", "created_at", "answers_revealed", "progress", "error_code"}
    assert PRIVATE_MARKER not in response.text
    for paper in response.json()["papers"]:
        assert set(paper) == expected
        assert set(paper["progress"]) == {"stage", "message", "updated_at"}
        assert paper["answers_revealed"] is True


@pytest.mark.parametrize("role", ["USER", "ADMIN"])
def test_personal_admin_has_no_implicit_cross_user_history_access(library, role):
    original = library["principal"]
    library["app"].dependency_overrides[authorize] = lambda: Principal(original.user_id, original.username, role)
    assert library["client"].get("/practice/library").json()["total"] == 4
    assert library["client"].get("/practice/library", params={"course_id": str(library["foreign"])}).status_code == 404
    assert library["client"].get("/practice/library", params={"course_id": str(uuid4())}).status_code == 404


def test_trusted_service_can_list_all_or_one_foreign_course(library):
    library["app"].dependency_overrides[authorize] = lambda: Principal(trusted_service=True)
    assert library["client"].get("/practice/library").json()["total"] == 5
    response = library["client"].get("/practice/library", params={"course_id": str(library["foreign"])})
    assert response.status_code == 200 and response.json()["total"] == 1
    assert response.json()["papers"][0]["id"] == str(library["foreign_id"])


def test_title_search_status_and_course_filters_share_count_and_page_predicates(library):
    client = library["client"]
    body = client.get("/practice/library", params={"q": " 模拟卷 ", "limit": 1, "offset": 1}).json()
    assert body["total"] == 2 and len(body["papers"]) == 1
    assert body["papers"][0]["title"] == "微积分 模拟卷"
    failed = client.get("/practice/library", params={"status": "FAILED"}).json()
    assert failed["total"] == 1 and failed["papers"][0]["title"] == "线性代数 练习"
    current = client.get("/practice/library", params={"course_id": str(library["mine"])}).json()
    assert current["total"] == 3
    archived = client.get("/practice/library", params={"course_id": str(library["archived"]), "status": "QUEUED"}).json()
    assert archived["total"] == 1 and archived["papers"][0]["course_name"] == "本人已归档课程"
    assert client.get("/practice/library", params={"q": "no such title"}).json()["total"] == 0


@pytest.mark.parametrize("q", ["100%", "a_b", "%", "_"])
def test_title_search_treats_wildcards_as_literal_user_text(library, q):
    body = library["client"].get("/practice/library", params={"q": q}).json()
    assert body["total"] == 1 and body["papers"][0]["title"] == "范围含100%和a_b的题目"


def test_stable_tie_breaking_and_sql_pagination_do_not_load_answer_columns(library):
    db = library["db"]
    newest = db.get(PracticePaper, library["mine_ids"][3])
    tied = db.get(PracticePaper, library["mine_ids"][1])
    tied.created_at = newest.created_at
    db.commit()
    statements = []
    def record(_connection, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement.lower())
    event.listen(db.get_bind(), "before_cursor_execute", record)
    try:
        first = library["client"].get("/practice/library", params={"limit": 1}).json()
        second = library["client"].get("/practice/library", params={"limit": 1, "offset": 1}).json()
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", record)
    assert first["papers"][0]["id"] == str(library["mine_ids"][3])
    assert second["papers"][0]["id"] == str(library["mine_ids"][1])
    assert first["total"] == second["total"] == 4
    assert len(statements) == 4 and sum("count(" in statement for statement in statements) == 2
    pages = [statement for statement in statements if "count(" not in statement]
    assert all("limit" in statement and "offset" in statement for statement in pages)
    assert all("practice_papers.questions" not in statement and "practice_papers.submission" not in statement for statement in statements)
    assert not db.new and not db.dirty and not db.deleted


def test_empty_page_and_live_progress_refresh_are_reads_only(library):
    client, db = library["client"], library["db"]
    body = client.get("/practice/library", params={"offset": 50}).json()
    assert body["total"] == 4 and body["papers"] == []
    running = db.get(PracticePaper, library["mine_ids"][3])
    running.progress = service.progress("REVIEW", "正在复核解答", running.progress)
    db.commit()
    refreshed = client.get("/practice/library", params={"status": "RUNNING"}).json()
    assert refreshed["papers"][0]["progress"]["stage"] == "REVIEW"
    assert not db.new and not db.dirty


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 51}, {"offset": -1}, {"status": "EVERYTHING"},
                                    {"q": "x" * 121}, {"course_id": "invalid-id"}])
def test_library_rejects_invalid_query_parameters(library, params):
    assert library["client"].get("/practice/library", params=params).status_code == 422


def test_missing_personal_identity_does_not_read_unowned_courses(library):
    library["app"].dependency_overrides[authorize] = lambda: Principal()
    assert library["client"].get("/practice/library").status_code == 401
