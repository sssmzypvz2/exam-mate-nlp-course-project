"""Existing deterministic rule scenarios explicitly run in compatibility mode.

AI integration tests opt into ai_question_planning_enabled and inject a provider.
No test should accidentally reach a real model because a developer has a Key.
"""
import pytest
from app.config import settings


@pytest.fixture(autouse=True)
def explicit_rule_planning_by_default(monkeypatch):
    monkeypatch.setattr(settings, "ai_question_planning_enabled", False)
    # These historical scenarios intentionally exercise the legacy leaf policy.
    # Hierarchical policy tests opt in explicitly and retain the same domain states.
    monkeypatch.setattr(settings, "hierarchical_scope_enabled", False)
