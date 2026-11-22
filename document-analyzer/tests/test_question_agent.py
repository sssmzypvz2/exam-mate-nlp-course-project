from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from app.question_agent import (
    OPTIONS,
    QUESTION_PROMPT,
    AmbiguousAnswer,
    AnswerInput,
    QuestionGenerator,
    ScopeTopicState,
    TeachingDepth,
    TopicStatus,
    apply_answer,
    parse_answer,
    question_priority,
    rank_topics,
)


def topic(**overrides):
    values = {
        "id": uuid4(),
        "name": "分部积分法",
        "importance": 0.9,
        "confidence": 0.2,
        "status": "UNCERTAIN",
    }
    return ScopeTopicState(**{**values, **overrides})


def answer(option=None, text=None):
    return AnswerInput(option=option, text=text, idempotency_key=uuid4())


def test_requested_priority_formula_and_order():
    important = topic(name="分部积分法", importance=0.9, confidence=0.2)
    certain = topic(name="换元积分法", importance=1, confidence=0.9)
    minor = topic(name="拓展例题", importance=0.3, confidence=0)
    assert question_priority(important) == pytest.approx(0.72)
    assert [r.topic.name for r in rank_topics([certain, minor, important])] == [
        "分部积分法",
        "拓展例题",
        "换元积分法",
    ]


def test_confirmed_and_not_covered_are_not_asked():
    confirmed = topic(status="CONFIRMED", confidence=1, teaching_depth="DETAILED")
    excluded = topic(status="NOT_COVERED", confidence=1, teaching_depth="NOT_COVERED")
    assert question_priority(excluded) == 0
    assert rank_topics([confirmed, excluded, topic(importance=0)]) == []


def test_tie_break_is_deterministic():
    first = topic(id=UUID(int=1))
    second = topic(id=UUID(int=2))
    assert [r.topic.id for r in rank_topics([second, first])] == [first.id, second.id]


def test_exact_question_format():
    current = topic()
    payload = QuestionGenerator().generate(current)
    assert set(payload.model_dump()) == {"question", "options", "related_topics", "topic_summaries"}
    assert payload.scope_target is None
    assert payload.options == ["详细讲过", "简单提过", "没有讲", "不确定"]
    assert payload.related_topics == [current.id]
    assert current.name in payload.question
    assert "有没有讲过" in payload.question
    assert "请告诉我课程大纲" not in payload.question


@pytest.mark.parametrize(
    "option,status,depth",
    [
        ("详细讲过", "CONFIRMED", "DETAILED"),
        ("简单提过", "CONFIRMED", "BRIEF"),
        ("没有讲", "NOT_COVERED", "NOT_COVERED"),
    ],
)
def test_explicit_answers_update_scope(option, status, depth):
    before = topic()
    after = apply_answer(before, parse_answer(answer(option)))
    assert after.status == status
    assert after.teaching_depth == depth
    assert after.confidence == 1
    assert after.revision == before.revision + 1
    assert before.status == "UNCERTAIN"  # immutable transition
    assert rank_topics([after]) == []


@pytest.mark.parametrize("status,confidence", [("UNKNOWN", 0), ("UNCERTAIN", 0.3)])
def test_unsure_does_not_invent_scope_evidence(status, confidence):
    at = datetime(2026, 10, 11, 0, 0, tzinfo=UTC)
    before = topic(status=status, confidence=confidence)
    after = apply_answer(before, parse_answer(answer("不确定")), at, cooldown_seconds=60)
    assert after.status == before.status
    assert after.confidence == confidence
    assert not rank_topics([after], at)
    assert rank_topics([after], at + timedelta(seconds=61))


@pytest.mark.parametrize(
    "text,decision,depth",
    [
        ("老师讲过", "TAUGHT", "UNKNOWN"),
        ("老师没讲。", "NOT_TAUGHT", "NOT_COVERED"),
        ("记不清", "UNSURE", "UNKNOWN"),
        ("简单提了一下", "TAUGHT", "BRIEF"),
    ],
)
def test_conservative_free_text_parser(text, decision, depth):
    result = parse_answer(answer(text=text))
    assert result.decision == decision
    assert result.teaching_depth == depth


@pytest.mark.parametrize(
    "text",
    [
        "我不会",
        "我掌握得很好",
        "应该讲过吧",
        "公式讲过但证明没讲",
        "没讲过吗？",
    ],
)
def test_ambiguous_or_ability_answers_do_not_update(text):
    with pytest.raises(AmbiguousAnswer):
        parse_answer(answer(text=text))


def test_option_is_authoritative_over_explanatory_text():
    result = parse_answer(answer(option="简单提过", text="我记不清具体例题"))
    assert result.teaching_depth == TeachingDepth.BRIEF


def test_invalid_state_or_nonfinite_scores_are_rejected():
    for overrides in (
        {"importance": -1},
        {"confidence": float("nan")},
        {"status": "NOT_COVERED", "confidence": 0},
        {"status": "UNCERTAIN", "confidence": 1},
    ):
        with pytest.raises(ValidationError):
            topic(**overrides)


def test_optional_llm_prompt_and_broad_question_fallback():
    class FakeChain:
        def invoke(self, messages):
            assert messages[0] == ("system", QUESTION_PROMPT)
            return {"question": "分部积分法老师讲过吗？请告诉我课程大纲"}

    payload = QuestionGenerator(FakeChain()).generate(topic())
    assert "大纲" not in payload.question


def test_optional_llm_wording_keeps_targets_and_options():
    class FakeChain:
        def invoke(self, messages):
            return {"question": "老师有没有讲过分部积分法？"}

    current = topic()
    payload = QuestionGenerator(FakeChain()).generate(current)
    assert payload.question == "老师有没有讲过分部积分法？"
    assert payload.options == OPTIONS
    assert payload.related_topics == [current.id]


def test_generic_taught_does_not_infer_detailed_teaching():
    after = apply_answer(topic(), parse_answer(answer(text="讲过")))
    assert after.status == TopicStatus.CONFIRMED
    assert after.teaching_depth == TeachingDepth.UNKNOWN
