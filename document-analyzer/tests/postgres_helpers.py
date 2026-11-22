"""Cleanup current scope extensions in explicitly supplied disposable PostgreSQL tests."""
from sqlalchemy import delete, select

from app.db import (
    Chunk,
    Course,
    CourseScopeRecord,
    Document,
    DocumentLifecycle,
    Job,
    PlannerDecision,
    QuestionBatch,
    QuestionContext,
    QuestionPlanningTask,
    RangeSession,
    ScopeAnswer,
    ScopeAnswerItem,
    ScopeClaim,
    ScopeClaimEvent,
    ScopeCorrection,
    ScopeQuestion,
    ScopeTopic,
    ScopeUnit,
    TopicAlias,
    TopicDiscovery,
    TopicMention,
    WorkspaceEvent,
)
from app.practice_db import PracticePaper, PracticeQuote, PracticeReference


def cleanup_courses(connection, course_ids):
    documents = select(Document.id).where(Document.course_id.in_(course_ids))
    topics = select(ScopeTopic.id).where(ScopeTopic.course_id.in_(course_ids))
    questions = select(ScopeQuestion.id).where(ScopeQuestion.course_id.in_(course_ids))
    for model, condition in (
        (PracticePaper, PracticePaper.course_id.in_(course_ids)),
        (PracticeQuote, PracticeQuote.course_id.in_(course_ids)),
        (PracticeReference, PracticeReference.course_id.in_(course_ids)),
        (WorkspaceEvent, WorkspaceEvent.course_id.in_(course_ids)),
        (ScopeClaimEvent, ScopeClaimEvent.course_id.in_(course_ids)),
        (ScopeClaim, ScopeClaim.course_id.in_(course_ids)),
        (RangeSession, RangeSession.course_id.in_(course_ids)),
        (ScopeUnit, ScopeUnit.course_id.in_(course_ids)),
        (ScopeAnswerItem, ScopeAnswerItem.course_id.in_(course_ids)),
        (QuestionPlanningTask, QuestionPlanningTask.course_id.in_(course_ids)),
        (ScopeCorrection, ScopeCorrection.course_id.in_(course_ids)),
        (PlannerDecision, PlannerDecision.course_id.in_(course_ids)),
        (QuestionContext, QuestionContext.question_id.in_(questions)),
        (QuestionBatch, QuestionBatch.course_id.in_(course_ids)),
        (TopicAlias, TopicAlias.course_id.in_(course_ids)),
        (TopicDiscovery, TopicDiscovery.topic_id.in_(topics)),
        (ScopeAnswer, ScopeAnswer.course_id.in_(course_ids)),
        (ScopeQuestion, ScopeQuestion.course_id.in_(course_ids)),
        (ScopeTopic, ScopeTopic.course_id.in_(course_ids)),
        (CourseScopeRecord, CourseScopeRecord.course_id.in_(course_ids)),
        (TopicMention, TopicMention.document_id.in_(documents)),
        (Chunk, Chunk.course_id.in_(course_ids)),
        (Job, Job.document_id.in_(documents)),
        (DocumentLifecycle, DocumentLifecycle.document_id.in_(documents)),
        (Document, Document.course_id.in_(course_ids)),
        (Course, Course.id.in_(course_ids)),
    ):
        connection.execute(delete(model).where(condition))
