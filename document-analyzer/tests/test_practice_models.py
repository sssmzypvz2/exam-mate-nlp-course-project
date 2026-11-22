from copy import deepcopy
from types import SimpleNamespace

import pytest

from app import practice_models as models


@pytest.fixture
def cfg():
    return SimpleNamespace(chat_model="qwen-plus-2025-12-01", model_enable_thinking=False,
                           model_api_key="unit-test-key-never-output", model_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1")


@pytest.fixture(autouse=True)
def isolated_tier_env(monkeypatch):
    original = models.PracticeModelConfig
    monkeypatch.setattr(models, "PracticeModelConfig", lambda: original(_env_file=None))
    for key in original.model_fields:
        monkeypatch.delenv(f"PRACTICE_{key.upper()}", raising=False)


def test_catalog_inherits_current_basic_and_never_exposes_endpoint_or_key(cfg):
    catalog = models.get_practice_tiers(cfg)
    basic = catalog[0]
    assert basic["model"] == cfg.chat_model
    assert basic["thinking"] is False and basic["available"] is True
    assert [item["price_per_question_cents"] for item in catalog] == [20, 60, 150]
    assert all(item["billing_mode"] == "TRIAL" and item["payable_cents"] == 0 for item in catalog)
    assert cfg.model_api_key not in str(catalog) and cfg.model_base_url not in str(catalog)
    assert [item["available"] for item in catalog] == [True, False, False]


def test_unknown_or_disabled_tiers_do_not_silently_fall_back(cfg):
    with pytest.raises(models.PracticeModelError, match="PRACTICE_TIER_UNKNOWN"):
        models.resolve_tier(cfg, "model-from-browser")
    with pytest.raises(models.PracticeModelError, match="PRACTICE_TIER_UNAVAILABLE"):
        models.resolve_tier(cfg, "expert")


def test_configured_unverified_high_tier_is_explicit_and_snapshot_is_fixed(cfg, monkeypatch):
    monkeypatch.setenv("PRACTICE_ADVANCED_ENABLED", "true")
    tier = models.resolve_tier(cfg, "advanced")
    assert tier["model"] == "qwen3.7-plus-2026-05-26"
    assert tier["enable_thinking"] is False and tier["validation_status"] == "CONFIGURED"
    before = deepcopy(tier)
    monkeypatch.setenv("PRACTICE_ADVANCED_MODEL", "operator-new-model")
    monkeypatch.setenv("PRACTICE_ADVANCED_PRICE_PER_QUESTION_CENTS", "90")
    assert tier == before
    assert models.resolve_tier(cfg, "advanced")["model"] == "operator-new-model"
    assert models.resolve_tier(cfg, "advanced")["price_per_question_cents"] == 90


def test_missing_backend_credentials_disables_all_tiers(cfg, monkeypatch):
    cfg.model_api_key = ""
    monkeypatch.setenv("PRACTICE_EXPERT_ENABLED", "true")
    assert all(not item["available"] for item in models.get_practice_tiers(cfg))


def test_expert_uses_explicit_reasoning_and_separate_review_model(cfg, monkeypatch):
    monkeypatch.setenv("PRACTICE_EXPERT_ENABLED", "true")
    monkeypatch.setenv("PRACTICE_EXPERT_VALIDATED", "true")
    tier = models.resolve_tier(cfg, "expert")
    assert tier["model"] == "qwen3.7-max-2026-05-20"
    assert tier["review_model"] == tier["model"] and tier["review_enabled"]
    assert tier["enable_thinking"] and tier["review_enable_thinking"]
    assert tier["validation_status"] == "VERIFIED"


@pytest.mark.parametrize("model,prompt,completion,thinking,cost", [
    ("qwen-plus-2025-12-01", 1000, 1000, False, "0.002800"),
    ("qwen-plus-2025-12-01", 1000, 1000, True, "0.008800"),
    ("qwen3-max-2026-01-23", 1000, 1000, False, "0.012500"),
    ("qwen3-max-2026-01-23", 33_000, 1000, False, "0.148000"),
    ("qwen3.7-max-2026-05-20", 1000, 1000, True, "0.048000"),
    ("qwen3.7-plus-2026-05-26", 1000, 1000, False, "0.010000"),
    ("qwen3.7-plus-2026-05-26", 257_000, 1000, False, "1.566000"),
])
def test_known_beijing_cost_is_only_a_public_list_price_estimate(cfg, model, prompt, completion, thinking, cost):
    result = models.provider_cost_estimate(model, prompt, completion, thinking, cfg.model_base_url)
    assert result["estimated_cost_cny"] == cost
    assert result["billing_is_actual"] is False


@pytest.mark.parametrize("model,endpoint", [
    ("unknown-custom-model", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
    ("qwen3.7-max", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"),
])
def test_unknown_model_or_non_beijing_region_does_not_invent_cost(model, endpoint):
    assert models.provider_cost_estimate(model, 1000, 1000, True, endpoint)["estimated_cost_cny"] is None


def test_repair_policy_is_server_frozen_bounded_and_not_a_client_model_setting(cfg, monkeypatch):
    tier = models.resolve_tier(cfg, "basic")
    assert tier["policy_version"] == 4
    assert tier["max_repair_rounds"] == 2 and tier["task_timeout_seconds"] == 600
    assert tier["candidate_extra_percent"] == 25 and tier["candidate_max_extra"] == 5 and tier["max_candidates"] == 25
    before = deepcopy(tier)
    monkeypatch.setenv("PRACTICE_MAX_REPAIR_ROUNDS", "1")
    monkeypatch.setenv("PRACTICE_TASK_TIMEOUT_SECONDS", "300")
    assert tier == before
    updated = models.resolve_tier(cfg, "basic")
    assert updated["max_repair_rounds"] == 1 and updated["task_timeout_seconds"] == 300
    public = models.get_practice_tiers(cfg)
    assert all("max_repair_rounds" not in item and "task_timeout_seconds" not in item for item in public)
    assert all(not {"candidate_extra_percent", "candidate_max_extra", "max_candidates"} & item.keys() for item in public)


@pytest.mark.parametrize("field,value", [("PRACTICE_MAX_REPAIR_ROUNDS", "3"),
    ("PRACTICE_MAX_REPAIR_ROUNDS", "-1"), ("PRACTICE_TASK_TIMEOUT_SECONDS", "601"),
    ("PRACTICE_TASK_TIMEOUT_SECONDS", "0"), ("PRACTICE_CANDIDATE_EXTRA_PERCENT", "26"),
    ("PRACTICE_CANDIDATE_EXTRA_PERCENT", "-1"), ("PRACTICE_CANDIDATE_MAX_EXTRA", "6"),
    ("PRACTICE_CANDIDATE_MAX_EXTRA", "0")])
def test_operator_cannot_configure_unbounded_paid_repair(cfg, monkeypatch, field, value):
    from pydantic import ValidationError
    monkeypatch.setenv(field, value)
    with pytest.raises(ValidationError):
        models.resolve_tier(cfg, "basic")
