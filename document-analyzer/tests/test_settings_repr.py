"""Configuration diagnostics must not echo credentials (fake values only)."""
import pytest
from pydantic import ValidationError

from app.config import Settings

SENSITIVE = {
    "model_api_key": "fake-model-key-for-redaction-test",
    "api_token": "fake-service-token-for-redaction-test",
    "database_url": "postgresql+psycopg://tester:fake-database-password@127.0.0.1/test",
    "web_preview_code": "fake-shared-preview-code-for-redaction-test",
}


def assert_redacted(message):
    for value in SENSITIVE.values():
        assert value not in message
    assert "fake-database-password" not in message


def test_settings_representation_omits_sensitive_fields():
    config = Settings(_env_file=None, **SENSITIVE)
    assert_redacted(repr(config))
    assert_redacted(str(config))
    # Redaction must not change the real runtime configuration values.
    assert all(getattr(config, key) == value for key, value in SENSITIVE.items())


@pytest.mark.parametrize("invalid", [
    {"embedding_dimensions": 0},
    {"max_upload_mb": "invalid-integer"},
    {"model_api_key": [SENSITIVE["model_api_key"]]},
    {"database_url": [SENSITIVE["database_url"]]},
])
def test_settings_validation_error_text_hides_raw_input(invalid):
    with pytest.raises(ValidationError) as caught:
        Settings(_env_file=None, **(SENSITIVE | invalid))
    assert_redacted(str(caught.value))
    assert_redacted(repr(caught.value))


def test_attribute_error_cannot_embed_credentials_via_settings_repr(monkeypatch):
    config = Settings(_env_file=None, **SENSITIVE)
    with pytest.raises(AttributeError) as caught:
        monkeypatch.setattr(config, "nonexistent_payment_setting", "test")
    assert_redacted(str(caught.value))
