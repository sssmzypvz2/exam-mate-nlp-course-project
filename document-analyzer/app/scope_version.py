from app.db import CourseScopeRecord


def touch_scope(db, course_id):
    """Caller must hold the Course row lock. No commit outside the caller's transaction."""
    record = db.get(CourseScopeRecord, course_id)
    if record is None:
        record = CourseScopeRecord(course_id=course_id, revision=0, material_completeness="UNKNOWN")
        db.add(record)
    record.revision += 1
    db.flush()
    return record.revision
