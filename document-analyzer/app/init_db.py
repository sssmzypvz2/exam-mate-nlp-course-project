"""Create the schema and apply additive, restart-safe local upgrades.

Existing material, decisions and analysis jobs are never recreated. Run this
before starting API/Worker after an upgrade; PostgreSQL serializes migrations.
"""

from sqlalchemy import inspect, text

from app import email_db as _email_db  # noqa: F401 - register additive tables
from app import payments_db as _payments_db  # noqa: F401 - register additive tables
from app import practice_db as _practice_db  # noqa: F401 - register additive tables
from app.db import Base, engine


def main():
    with engine.begin() as connection:
        connection.execute(text("SELECT pg_advisory_xact_lock(641937284)"))
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        Base.metadata.create_all(connection)
        columns = {column["name"] for column in inspect(connection).get_columns("courses")}
        if "owner_id" not in columns:
            connection.execute(text(
                "ALTER TABLE courses ADD COLUMN owner_id UUID REFERENCES account_users(id)"
            ))
        if "archived" not in columns:
            connection.execute(text(
                "ALTER TABLE courses ADD COLUMN archived BOOLEAN NOT NULL DEFAULT FALSE"
            ))
        if "created_at" not in columns:
            connection.execute(text(
                "ALTER TABLE courses ADD COLUMN created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()"
            ))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_courses_owner_id ON courses(owner_id)"))
        job_columns = {column["name"] for column in inspect(connection).get_columns("analysis_jobs")}
        if "progress" not in job_columns:
            connection.execute(text("ALTER TABLE analysis_jobs ADD COLUMN progress JSONB"))
        upgrades = {
            "payment_refunds": {
                "attempted_at": "TIMESTAMPTZ",
            },
            "practice_papers": {
                "quality_report": "JSONB",
            },
            "planner_decisions": {
                "session_paused": "BOOLEAN NOT NULL DEFAULT FALSE",
                "round_id": "INTEGER NOT NULL DEFAULT 0",
            },
            "question_context": {
                "topic_revisions": "JSONB NOT NULL DEFAULT '{}'::jsonb",
                "evidence_hashes": "JSONB NOT NULL DEFAULT '{}'::jsonb",
                "selection_method": "VARCHAR(20) NOT NULL DEFAULT 'RULE'",
                "expected_information_gain": "DOUBLE PRECISION",
                "batch_id": "UUID REFERENCES question_batches(id)",
                "batch_position": "INTEGER",
            },
        }
        for table, definitions in upgrades.items():
            existing = {column["name"] for column in inspect(connection).get_columns(table)}
            for column, definition in definitions.items():
                if column not in existing:
                    # Identifiers/DDL are internal constants, never request data.
                    connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {definition}"))
        connection.execute(text(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(version VARCHAR(80) PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW())"
        ))
        connection.execute(text(
            "INSERT INTO schema_migrations(version) VALUES ('2026-10-personal-accounts-v1') "
            "ON CONFLICT (version) DO NOTHING"
        ))
        connection.execute(text(
            "INSERT INTO schema_migrations(version) VALUES ('2026-10-analysis-progress-v1') "
            "ON CONFLICT (version) DO NOTHING"
        ))
        connection.execute(text(
            "INSERT INTO schema_migrations(version) VALUES ('2026-10-ai-group-planning-v1') "
            "ON CONFLICT (version) DO NOTHING"
        ))
        connection.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_question_context_batch_id ON question_context(batch_id)"
        ))
        connection.execute(text(
            "INSERT INTO schema_migrations(version) VALUES ('2026-10-question-batches-v1') "
            "ON CONFLICT (version) DO NOTHING"
        ))
        connection.execute(text(
            "INSERT INTO schema_migrations(version) VALUES ('2026-10-range-scope-v1') "
            "ON CONFLICT (version) DO NOTHING"
        ))
        connection.execute(text(
            "INSERT INTO schema_migrations(version) VALUES ('2026-10-practice-papers-v1') "
            "ON CONFLICT (version) DO NOTHING"
        ))
        connection.execute(text(
            "INSERT INTO schema_migrations(version) VALUES ('2026-10-practice-style-references-v1') "
            "ON CONFLICT (version) DO NOTHING"
        ))
        connection.execute(text(
            "INSERT INTO schema_migrations(version) VALUES ('2026-10-account-email-recovery-v1') "
            "ON CONFLICT (version) DO NOTHING"
        ))
        connection.execute(text(
            "INSERT INTO schema_migrations(version) VALUES ('2026-10-practice-quality-repair-v1') "
            "ON CONFLICT (version) DO NOTHING"
        ))
        connection.execute(text(
            "INSERT INTO schema_migrations(version) VALUES ('2026-10-alipay-orders-v1') "
            "ON CONFLICT (version) DO NOTHING"
        ))


if __name__ == "__main__":
    main()
