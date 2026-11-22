"""SQLAlchemy operations. Transaction boundaries belong to the service layer."""

from uuid import uuid4

from sqlalchemy import func, or_, select

from app.db import (
    Course,
    CourseScopeRecord,
    Document,
    DocumentLifecycle,
    Job,
    PlannerDecision,
    QuestionContext,
    ScopeQuestion,
    ScopeTopic,
    TopicDiscovery,
)
from app.question_service import ScopeServiceError, sync_analysis_topics


def latest_successful_jobs(course_id):
    ranked = (
        select(
            Job.id,
            func.row_number()
            .over(partition_by=Job.document_id, order_by=(Job.created_at.desc(), Job.id.desc()))
            .label("rank"),
        )
        .join(Document, Job.document_id == Document.id)
        .outerjoin(DocumentLifecycle, DocumentLifecycle.document_id == Document.id)
        .where(Document.course_id == course_id, Job.status == "SUCCEEDED")
        .where(or_(DocumentLifecycle.document_id.is_(None), DocumentLifecycle.is_active.is_(True)))
        .subquery()
    )
    return select(ranked.c.id).where(ranked.c.rank == 1)


class CourseRepository:
    def __init__(self, db):
        self.db = db

    def lock_course(self, course_id):
        course = self.db.scalar(select(Course).where(Course.id == course_id).with_for_update())
        if course is None:
            raise ScopeServiceError("Course not found", 404)
        return course

    def create_course(self, name):
        course = Course(id=uuid4(), name=name)
        self.db.add(course)
        self.db.flush()
        self.ensure_scope(course.id)
        return course

    def ensure_scope(self, course_id):
        row = self.db.get(CourseScopeRecord, course_id)
        if row is None:
            row = CourseScopeRecord(
                course_id=course_id, revision=0, material_completeness="UNKNOWN"
            )
            self.db.add(row)
            self.db.flush()
        return row

    def get_scope(self, course_id):
        return self.db.get(CourseScopeRecord, course_id)

    def find_document(self, course_id, digest):
        return self.db.scalar(
            select(Document).where(
                Document.course_id == course_id,
                Document.sha256 == digest,
            )
        )

    def insert_document(self, course_id, stored, source_type="UNKNOWN", supersedes_id=None):
        row = Document(
            id=stored.id,
            course_id=course_id,
            filename=stored.filename,
            path=str(stored.path),
            sha256=stored.sha256,
            source_type=source_type,
        )
        self.db.add(row)
        self.db.flush()
        self.db.add(DocumentLifecycle(document_id=row.id, is_active=True, supersedes_id=supersedes_id, revision=0))
        return row

    def list_documents(self, course_id, document_ids=None, lock=False):
        statement = select(Document).outerjoin(DocumentLifecycle, DocumentLifecycle.document_id == Document.id).where(
            Document.course_id == course_id,
            or_(DocumentLifecycle.document_id.is_(None), DocumentLifecycle.is_active.is_(True)))
        if document_ids is not None:
            statement = statement.where(Document.id.in_(document_ids))
        statement = statement.order_by(Document.id)
        if lock:
            # Lifecycle is the nullable side of an outer join; PostgreSQL cannot lock it here.
            statement = statement.with_for_update(of=Document)
        rows = self.db.scalars(statement).all()
        if document_ids is not None and {row.id for row in rows} != set(document_ids):
            raise ScopeServiceError("One or more documents do not belong to this course", 404)
        return rows

    def latest_job(self, document_id):
        return self.db.scalar(
            select(Job)
            .where(Job.document_id == document_id)
            .order_by(Job.created_at.desc(), Job.id.desc())
            .limit(1)
        )

    def active_job(self, document_id):
        return self.db.scalar(
            select(Job).where(Job.document_id == document_id, Job.status.in_(["QUEUED", "RUNNING"]))
        )

    def insert_job(self, document_id):
        job = Job(id=uuid4(), document_id=document_id, status="QUEUED", attempts=0, warnings=[])
        self.db.add(job)
        self.db.flush()
        return job

    def get_job(self, job_id):
        job = self.db.get(Job, job_id)
        if job is None:
            raise ScopeServiceError("Job not found", 404)
        return job

    def synchronize_successful_analyses(self, course_id):
        return sync_analysis_topics(self.db, course_id, latest_successful_jobs(course_id))

    def list_topics(self, course_id):
        return self.db.scalars(
            select(ScopeTopic)
            .where(ScopeTopic.course_id == course_id)
            .order_by(ScopeTopic.chapter, ScopeTopic.name, ScopeTopic.id)
        ).all()

    def discovery(self, topic_id):
        return self.db.get(TopicDiscovery, topic_id)

    def plan(self, course_id):
        return self.db.get(PlannerDecision, course_id)

    def context(self, question_id):
        return self.db.get(QuestionContext, question_id)

    def document_lifecycle(self, document_id):
        return self.db.get(DocumentLifecycle, document_id)

    def pending_question(self, course_id):
        return self.db.scalar(
            select(ScopeQuestion).where(
                ScopeQuestion.course_id == course_id, ScopeQuestion.status == "OPEN"
            )
        )
