from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from app.config import settings
from app.db import Base, Chunk, Job, get_db
from app.main import app, latest_successful_jobs


def test_health_auth_and_openapi(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "api_token", "test-token")
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        response = client.post("/v1/courses", json={"name": "高等数学"})
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"
        spec = client.get("/openapi.json").json()
        upload = spec["paths"]["/v1/courses/{course_id}/documents"]["post"]
        assert "multipart/form-data" in upload["requestBody"]["content"]


def test_authorized_course_creation(monkeypatch, tmp_path):
    import uuid

    class FakeSession:
        def add(self, course):
            course.id = uuid.uuid4()

        def commit(self):
            pass

    monkeypatch.setattr(settings, "api_token", "test-token")
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    app.dependency_overrides[get_db] = lambda: FakeSession()
    try:
        with TestClient(app) as client:
            response = client.post(
                "/v1/courses",
                json={"name": "高等数学"},
                headers={"Authorization": "Bearer test-token"},
            )
            assert response.status_code == 201
            assert response.json()["name"] == "高等数学"
    finally:
        app.dependency_overrides.clear()


def test_postgres_schema_and_latest_result_query_compile():
    import uuid

    dialect = postgresql.dialect()
    for table in Base.metadata.sorted_tables:
        assert str(CreateTable(table).compile(dialect=dialect))
        for index in table.indexes:
            assert str(CreateIndex(index).compile(dialect=dialect))
    query = str(latest_successful_jobs(uuid.uuid4()).compile(dialect=dialect))
    assert "row_number() OVER" in query
    assert "SUCCEEDED" not in query  # parameterized, not string-interpolated
    assert "course_id" in query
    assert Chunk.__table__.c.embedding.type.dim == settings.embedding_dimensions
    assert Job.__table__.c.status is not None


def test_upload_rejects_oversized_and_wrong_content(monkeypatch, tmp_path):
    import uuid

    from app.db import Course

    class FakeSession:
        def get(self, model, identifier):
            return Course(id=identifier, name="高等数学")

    monkeypatch.setattr(settings, "api_token", "test-token")
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    monkeypatch.setattr(settings, "max_upload_mb", 1)
    app.dependency_overrides[get_db] = lambda: FakeSession()
    headers = {"Authorization": "Bearer test-token"}
    try:
        with TestClient(app) as client:
            url = f"/v1/courses/{uuid.uuid4()}/documents"
            response = client.post(
                url, headers=headers, files={"file": ("fake.pdf", b"not pdf", "application/pdf")}
            )
            assert response.status_code == 422
            response = client.post(
                url, headers=headers, files={"file": ("large.pdf", b"x" * 1_048_577)}
            )
            assert response.status_code == 413
            assert not list(tmp_path.iterdir())
    finally:
        app.dependency_overrides.clear()


def test_upload_queues_job_and_uses_generated_filename(monkeypatch, tmp_path):
    import uuid

    from app.db import Course, Document

    class FakeSession:
        def __init__(self):
            self.added = []

        def get(self, model, identifier):
            return Course(id=identifier, name="高等数学")

        def scalar(self, statement):
            return None

        def add(self, row):
            self.added.append(row)
            if isinstance(row, Job):
                row.id = uuid.uuid4()

        def flush(self):
            pass

        def commit(self):
            pass

    db = FakeSession()
    monkeypatch.setattr(settings, "api_token", "test-token")
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(app) as client:
            response = client.post(
                f"/v1/courses/{uuid.uuid4()}/documents",
                headers={"Authorization": "Bearer test-token"},
                files={"file": ("../../lecture.pdf", b"%PDF-1.4\n", "application/pdf")},
            )
            assert response.status_code == 202
            assert not response.json()["duplicate"]
            document = next(row for row in db.added if isinstance(row, Document))
            assert document.filename == "lecture.pdf"
            assert len(list(tmp_path.iterdir())) == 1
            assert (tmp_path / f"{document.id}.pdf").exists()
    finally:
        app.dependency_overrides.clear()
