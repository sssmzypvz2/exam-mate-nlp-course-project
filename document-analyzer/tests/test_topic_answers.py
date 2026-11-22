"""Atomic mixed answers on SQLite and HTTP; no model or paid provider calls."""

from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from app import scope_engine
from app.db import PlannerDecision, ScopeAnswer, ScopeAnswerItem, ScopeCorrection, ScopeQuestion
from app.discovery import ensure_discovery
from app.question_agent import AnswerInput
from app.scope_common import ScopeServiceError
from app.scope_engine import answer_question, publish_question, set_session_paused
from tests.scope_sqlite import course, topic
from tests.scope_sqlite import scope_db as scope_db  # noqa: PLC0414 - pytest fixture re-export
from tests.test_ai_workspace_api import account_api as account_api  # noqa: PLC0414 - pytest fixture re-export
from tests.test_ai_workspace_api import owned_course

OPTIONS = ["详细讲过", "简单提过", "没有讲", "不确定"]


def mixed_body(rows, key=None):
    return AnswerInput(idempotency_key=key or uuid4(), topic_answers=[
        {"topic_id": row.id, "option": option} for row, option in zip(rows, OPTIONS, strict=True)])


@pytest.mark.parametrize("other", [{"option": "没有讲"}, {"text": "没有讲"}, {"selected_topic_ids": []}])
def test_mixed_protocol_is_exclusive_with_old_answer_fields(other):
    with pytest.raises(ValidationError, match="cannot be combined"):
        AnswerInput(idempotency_key=uuid4(), topic_answers=[{"topic_id": uuid4(), "option": "不确定"}], **other)


@pytest.mark.parametrize("count", [0, 9])
def test_mixed_protocol_rejects_empty_or_oversized_groups(count):
    with pytest.raises(ValidationError):
        AnswerInput(idempotency_key=uuid4(), topic_answers=[{"topic_id": uuid4(), "option": "不确定"} for _ in range(count)])


def test_mixed_protocol_rejects_duplicate_ids_and_unknown_options():
    identifier = uuid4()
    with pytest.raises(ValidationError, match="duplicate topic IDs"):
        AnswerInput(idempotency_key=uuid4(), topic_answers=[
            {"topic_id": identifier, "option": "没有讲"}, {"topic_id": identifier, "option": "不确定"}])
    with pytest.raises(ValidationError):
        AnswerInput(idempotency_key=uuid4(), topic_answers=[{"topic_id": identifier, "option": "掌握了"}])


def test_mixed_answers_apply_each_option_atomically_and_plan_only_once(scope_db, monkeypatch):
    db = scope_db
    c = course(db)
    rows = [topic(db, c.id, name=name) for name in ("IP 地址", "子网划分", "路由转发", "域名解析")]
    unlisted = topic(db, c.id, name="IPv6 地址")
    q = publish_question(db, c.id, rows, method="AI")
    calls = []
    original = scope_engine.next_question

    def observed(*args):
        calls.append(True)
        return original(*args)

    monkeypatch.setattr(scope_engine, "next_question", observed)
    body = mixed_body(rows)
    result = answer_question(db, c.id, q.id, body)
    assert len(calls) == 1 and len(result.topics) == 4 and not result.idempotent_replay
    assert [(row.status, row.teaching_depth) for row in rows] == [
        ("CONFIRMED", "DETAILED"), ("CONFIRMED", "BRIEF"), ("NOT_COVERED", "NOT_COVERED"), ("UNCERTAIN", "UNKNOWN")]
    assert [row.confidence for row in rows] == [1, 1, 1, .2]
    assert all(row.revision == 1 for row in rows)
    assert all(ensure_discovery(db, row).paused_hash is None for row in rows[:3])
    assert ensure_discovery(db, rows[3]).paused_hash == ensure_discovery(db, rows[3]).evidence_hash
    assert rows[3].retry_after is not None and all(row.retry_after is None for row in rows[:3])
    assert unlisted.status == "UNCERTAIN" and unlisted.revision == 0
    saved = db.scalar(select(ScopeAnswer))
    items = db.scalars(select(ScopeAnswerItem).where(ScopeAnswerItem.answer_id == saved.id)
                       .order_by(ScopeAnswerItem.position)).all()
    assert all(item.selected for item in items)
    assert [item.interpretation["decision"] for item in items] == ["TAUGHT", "TAUGHT", "NOT_TAUGHT", "UNSURE"]
    assert saved.interpretation == items[0].interpretation and saved.result_state == items[0].result_state
    assert ensure_discovery(db, rows[1]).active_confirmation_id == items[1].id
    assert list(saved.request_payload) == ["idempotency_key", "topic_answers"]
    assert saved.request_payload["topic_answers"] == sorted(saved.request_payload["topic_answers"], key=lambda item: item["topic_id"])

    replay = AnswerInput(idempotency_key=body.idempotency_key, topic_answers=list(reversed(body.topic_answers)))
    assert answer_question(db, c.id, q.id, replay).idempotent_replay
    assert len(calls) == 1 and db.scalar(select(func.count()).select_from(ScopeAnswer)) == 1
    changed = body.model_dump()
    changed["topic_answers"][0]["option"] = "没有讲"
    with pytest.raises(ScopeServiceError, match="Idempotency"):
        answer_question(db, c.id, q.id, AnswerInput.model_validate(changed))
    assert len(calls) == 1


@pytest.mark.parametrize("invalid", ["missing", "unlisted", "revision", "evidence", "paused"])
def test_invalid_mixed_submission_changes_no_member_or_history(scope_db, invalid):
    db = scope_db
    c = course(db)
    rows = [topic(db, c.id, name=name) for name in ("IP 地址", "子网划分", "路由转发", "域名解析")]
    q = publish_question(db, c.id, rows, method="AI")
    payload = mixed_body(rows).model_dump()
    if invalid == "missing":
        payload["topic_answers"].pop()
    elif invalid == "unlisted":
        payload["topic_answers"][-1]["topic_id"] = uuid4()
    elif invalid == "revision":
        rows[-1].revision += 1
    elif invalid == "evidence":
        ensure_discovery(db, rows[-1]).evidence_hash = "new-evidence-without-version-change"
    else:
        set_session_paused(db, c.id, True)
    before = [(row.status, row.confidence, row.revision, row.retry_after) for row in rows]
    with pytest.raises(ScopeServiceError) as error:
        answer_question(db, c.id, q.id, AnswerInput.model_validate(payload))
    assert error.value.status_code == (422 if invalid in ("missing", "unlisted") else 409)
    assert [(row.status, row.confidence, row.revision, row.retry_after) for row in rows] == before
    assert q.status == "OPEN" and db.scalar(select(func.count()).select_from(ScopeAnswer)) == 0
    assert db.scalar(select(func.count()).select_from(ScopeAnswerItem)) == 0


def test_legacy_replay_payload_does_not_gain_the_new_none_field(scope_db):
    db = scope_db
    c = course(db)
    row = topic(db, c.id)
    q = publish_question(db, c.id, [row])
    key = uuid4()
    body = AnswerInput(option="没有讲", idempotency_key=key)
    answer_question(db, c.id, q.id, body)
    saved = db.scalar(select(ScopeAnswer))
    assert saved.request_payload == {"option": "没有讲", "text": None, "idempotency_key": str(key)}
    assert answer_question(db, c.id, q.id, body).idempotent_replay


@pytest.mark.parametrize("legacy", [False, True])
def test_http_mixed_answers_history_and_corrections_preserve_per_item_choices(account_api, legacy):
    client, db, user = account_api
    c = owned_course(db, user)
    rows = [topic(db, c.id, name=name) for name in ("IP 地址", "子网划分", "路由转发", "域名解析")]
    q = publish_question(db, c.id, rows, method="AI")
    db.commit()
    body = mixed_body(rows).model_dump(mode="json", exclude_none=True)
    path = f"/v1/courses/{c.id}/questions/{q.id}/answer" if legacy else "/answer"
    if not legacy:
        body.update(course_id=str(c.id), question_id=str(q.id))
    bad = dict(body, topic_answers=body["topic_answers"][:-1])
    assert client.post(path, json=bad).status_code == 422
    assert db.scalar(select(func.count()).select_from(ScopeAnswer)) == 0
    response = client.post(path, json=body)
    assert response.status_code == 200, response.text
    assert [item["teaching_depth"] for item in response.json()["topics"]] == ["DETAILED", "BRIEF", "NOT_COVERED", "UNKNOWN"]
    assert client.post(path, json=dict(body, topic_answers=list(reversed(body["topic_answers"])))).json()["idempotent_replay"]
    saved = db.scalar(select(ScopeAnswer))
    history = client.get(f"/courses/{c.id}/history").json()["events"]
    answers = [item for item in history if item["kind"] == "ANSWER"]
    assert len(answers) == 4 and {item["batch_id"] for item in answers} == {str(saved.id)}
    unsure = next(item for item in answers if item["topic_id"] == str(rows[3].id))
    assert unsure["title"] == "暂缓范围确认" and unsure["after"]["status"] == "UNCERTAIN"
    event = db.scalar(select(ScopeAnswerItem).where(ScopeAnswerItem.topic_id == rows[1].id))
    correction = {"course_id": str(c.id), "topic_id": str(rows[1].id), "expected_revision": rows[1].revision,
                  "action": "SET", "option": "没有讲", "idempotency_key": str(uuid4())}
    assert client.post("/correction", json=correction).status_code == 200
    assert db.scalar(select(ScopeCorrection)).supersedes_id == event.id
    assert client.post("/correction", json={"course_id": str(c.id), "topic_id": str(rows[1].id),
        "expected_revision": rows[1].revision, "action": "REVOKE", "idempotency_key": str(uuid4())}).status_code == 200
    assert db.get(ScopeQuestion, q.id).status == "ANSWERED"
    assert db.get(PlannerDecision, c.id).questions_asked >= 1
