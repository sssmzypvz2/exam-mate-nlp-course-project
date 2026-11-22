"""Compatibility exports for the evidence-driven scope engine."""
from app.scope_common import AnswerResult, ScopeServiceError, assign_state, lock_course, topic_state
from app.scope_engine import answer_question, next_question, obsolete_questions, sync_analysis_topics
from app.scope_version import touch_scope

__all__ = ["AnswerResult", "ScopeServiceError", "assign_state", "lock_course", "topic_state",
           "answer_question", "next_question", "obsolete_questions", "sync_analysis_topics", "touch_scope"]
