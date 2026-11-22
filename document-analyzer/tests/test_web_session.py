"""Browser preview auth tests use an in-process API, not a live database/model."""

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.web_session import COOKIE, _failures, _new_session

ORIGIN = {"Origin": "http://127.0.0.1:5173"}


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "account_auth_enabled", False)
    monkeypatch.setattr(settings, "api_token", "test-backend-token-do-not-publish")
    monkeypatch.setattr(settings, "web_preview_code", "test-preview-code")
    monkeypatch.setattr(settings, "web_allowed_origins", "http://127.0.0.1:5173")
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    _failures.clear()
    with TestClient(app) as value:
        yield value
    _failures.clear()


def login(client):
    return client.post("/auth/session", json={"invite_code": "test-preview-code"}, headers=ORIGIN)


def test_browser_session_is_http_only_and_does_not_expose_server_token(client):
    assert client.get("/auth/session").json()["authenticated"] is False
    response = login(client)
    assert response.status_code == 200
    assert "HttpOnly" in response.headers["set-cookie"]
    assert "SameSite=strict" in response.headers["set-cookie"]
    assert settings.api_token not in response.text + response.headers["set-cookie"]
    assert client.get("/auth/session").json()["authenticated"] is True
    assert client.get("/auth/session").headers["cache-control"] == "no-store"
    assert client.delete("/auth/session", headers=ORIGIN).status_code == 200
    assert client.get("/auth/session").json()["authenticated"] is False


def test_cross_origin_login_and_cookie_mutation_are_denied(client):
    response = client.post("/auth/session", json={"invite_code": "test-preview-code"},
                           headers={"Origin": "https://other.example"})
    assert response.status_code == 403
    assert login(client).status_code == 200
    # This endpoint would need the database if authorization were to succeed.
    response = client.post("/v1/courses", json={"name": "CS"},
                           headers={"Origin": "https://other.example"})
    assert response.status_code == 403
    assert client.delete("/auth/session").status_code == 403


def test_expired_and_tampered_cookies_do_not_authenticate(client, monkeypatch):
    token = _new_session()
    client.cookies.set(COOKIE, token + "tampered")
    assert client.get("/auth/session").json()["authenticated"] is False
    client.cookies.set(COOKIE, token)
    # A fixed future clock tests expiry without waiting.
    monkeypatch.setattr("app.web_session.time.time", lambda: 99_999_999_999)
    assert client.get("/auth/session").json()["authenticated"] is False


def test_sign_in_disabled_by_default_and_invalid_codes_are_rate_limited(client, monkeypatch):
    monkeypatch.setattr(settings, "web_preview_code", "")
    assert login(client).status_code == 503
    monkeypatch.setattr(settings, "web_preview_code", "test-preview-code")
    for _ in range(6):
        assert client.post("/auth/session", json={"invite_code": "wrong"}, headers=ORIGIN).status_code == 401
    assert login(client).status_code == 429
