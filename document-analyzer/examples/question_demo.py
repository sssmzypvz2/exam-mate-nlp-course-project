"""Run: python examples/question_demo.py (no PostgreSQL or model key needed)."""

import json
from uuid import uuid4

from app.question_agent import (
    AnswerInput,
    QuestionGenerator,
    ScopeTopicState,
    apply_answer,
    parse_answer,
    rank_topics,
)


def main():
    topics = [
        ScopeTopicState(
            id=uuid4(),
            name="分部积分法",
            chapter="第三章 积分方法",
            importance=0.9,
            confidence=0.2,
            status="UNCERTAIN",
        ),
        ScopeTopicState(
            id=uuid4(), name="拓展例题", importance=0.3, confidence=0.1, status="UNCERTAIN"
        ),
    ]
    selected = rank_topics(topics)[0]
    payload = QuestionGenerator().generate(selected.topic)
    updated = apply_answer(
        selected.topic,
        parse_answer(
            AnswerInput(
                option="简单提过",
                idempotency_key=uuid4(),
            )
        ),
    )
    print(
        json.dumps(
            {
                "priority": selected.question_priority,
                "question": payload.model_dump(mode="json"),
                "updated_topic": updated.model_dump(mode="json"),
                "remaining_topics": [item.topic.name for item in rank_topics([updated, topics[1]])],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
