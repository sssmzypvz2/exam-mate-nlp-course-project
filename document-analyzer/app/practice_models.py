"""Server-owned practice model tiers; never accept a browser supplied model or Key.

Retail trial prices are product settings, not the provider's token prices. Model
credentials and the endpoint stay in the existing backend Settings instance.
"""
from copy import deepcopy
from decimal import Decimal
from urllib.parse import urlparse

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class PracticeModelConfig(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PRACTICE_", env_file=".env", extra="ignore")

    basic_enabled: bool = True
    advanced_enabled: bool = False
    expert_enabled: bool = False
    basic_validated: bool = False
    advanced_validated: bool = False
    expert_validated: bool = False
    basic_model: str = ""
    advanced_model: str = "qwen3.7-plus-2026-05-26"
    expert_model: str = "qwen3.7-max-2026-05-20"
    basic_enable_thinking: bool | None = None
    advanced_enable_thinking: bool = False
    expert_enable_thinking: bool = True
    expert_review_model: str = "qwen3.7-max-2026-05-20"
    expert_review_enable_thinking: bool = True
    basic_price_per_question_cents: int = Field(default=20, ge=0, le=100_000)
    advanced_price_per_question_cents: int = Field(default=60, ge=0, le=100_000)
    expert_price_per_question_cents: int = Field(default=150, ge=0, le=100_000)
    max_questions: int = Field(default=20, ge=1, le=20)
    request_timeout_seconds: int = Field(default=180, ge=1, le=240)
    max_output_tokens: int = Field(default=24_000, ge=1024, le=28_000)
    thinking_budget: int = Field(default=4096, ge=128, le=8192)
    max_repair_rounds: int = Field(default=2, ge=0, le=2)
    task_timeout_seconds: int = Field(default=600, ge=1, le=600)
    candidate_extra_percent: int = Field(default=25, ge=0, le=25)
    candidate_max_extra: int = Field(default=5, ge=1, le=5)


class PracticeModelError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


_DESCRIPTIONS = {
    "basic": ("基础", "日常复习、基础概念与常规计算，沿用当前模型生成并复核。"),
    "advanced": ("进阶", "综合应用、较复杂计算与推导，使用高档模型生成并复核。"),
    "expert": ("高阶推理", "复杂数学与证明题，启用思考并增加一次独立模型复核。"),
}


def _configs(cfg):
    options = PracticeModelConfig()
    configured = bool(getattr(cfg, "model_api_key", "") and getattr(cfg, "model_base_url", ""))
    result = []
    for tier_id, (name, description) in _DESCRIPTIONS.items():
        model = getattr(options, f"{tier_id}_model").strip()
        if tier_id == "basic" and not model:
            model = getattr(cfg, "chat_model", "").strip()
        thinking = getattr(options, f"{tier_id}_enable_thinking")
        if tier_id == "basic" and thinking is None:
            thinking = getattr(cfg, "model_enable_thinking", None)
        enabled = getattr(options, f"{tier_id}_enabled")
        verified = getattr(options, f"{tier_id}_validated")
        available = bool(enabled and configured and model and
                         (tier_id != "expert" or options.expert_review_model.strip()))
        reason = None if available else (
            "该档暂未开放" if not enabled else "服务端模型配置尚未完成"
        )
        result.append({
            "id": tier_id, "name": name, "label": name, "description": description,
            "model": model, "enable_thinking": thinking, "thinking": thinking is True,
            "review_enabled": True,
            "review_model": options.expert_review_model.strip() if tier_id == "expert" else model,
            "review_enable_thinking": options.expert_review_enable_thinking if tier_id == "expert" else thinking,
            "enabled": enabled, "available": available, "reason": reason,
            "validation_status": "VERIFIED" if verified else "CONFIGURED",
            "price_per_question_cents": getattr(options, f"{tier_id}_price_per_question_cents"),
            "price_per_question_fen": getattr(options, f"{tier_id}_price_per_question_cents"),
            "max_questions": options.max_questions, "billing_mode": "TRIAL",
            "payable_cents": 0, "currency": "CNY", "policy_version": 4,
            "request_timeout_seconds": options.request_timeout_seconds,
            "max_output_tokens": options.max_output_tokens,
            "thinking_budget": options.thinking_budget,
            "max_repair_rounds": options.max_repair_rounds,
            "task_timeout_seconds": options.task_timeout_seconds,
            "candidate_extra_percent": options.candidate_extra_percent,
            "candidate_max_extra": options.candidate_max_extra,
            "max_candidates": 25,
        })
    return result


def get_practice_tiers(cfg) -> list[dict]:
    """Public catalog. No credential or endpoint is returned."""
    private = {"enable_thinking", "enabled", "review_model", "review_enable_thinking",
               "request_timeout_seconds", "max_output_tokens", "thinking_budget",
               "max_repair_rounds", "task_timeout_seconds", "candidate_extra_percent",
               "candidate_max_extra", "max_candidates"}
    return [{key: value for key, value in item.items() if key not in private}
            for item in _configs(cfg)]


def resolve_tier(cfg, tier_id: str) -> dict:
    if tier_id not in _DESCRIPTIONS:
        raise PracticeModelError("PRACTICE_TIER_UNKNOWN")
    result = next(item for item in _configs(cfg) if item["id"] == tier_id)
    if not result["available"]:
        raise PracticeModelError("PRACTICE_TIER_UNAVAILABLE")
    if result["review_enabled"] and not result["review_model"]:
        raise PracticeModelError("PRACTICE_REVIEW_UNCONFIGURED")
    return deepcopy(result)


tier_catalog = get_practice_tiers


def provider_cost_estimate(model: str, prompt_tokens: int, completion_tokens: int,
                           thinking: bool, base_url: str) -> dict:
    """Public Beijing list-price estimate, not a bill; omit on unknown model/region.

    Includes all completion tokens (including reasoning); ignores free allowances,
    cache discounts and account promotions. Prices checked 2026-10-17.
    """
    hostname = urlparse(base_url).hostname or ""
    beijing = hostname == "dashscope.aliyuncs.com" or hostname.endswith(".cn-beijing.maas.aliyuncs.com")
    rates = None
    if beijing and model in {"qwen-plus", "qwen-plus-2025-12-01"}:
        rates = (("0.8", "8" if thinking else "2") if prompt_tokens <= 128_000 else
                 ("2.4", "24" if thinking else "20") if prompt_tokens <= 256_000 else
                 ("4.8", "64" if thinking else "48"))
    elif beijing and model in {"qwen3-max", "qwen3-max-2026-01-23"}:
        rates = (("2.5", "10") if prompt_tokens <= 32_000 else
                 ("4", "16") if prompt_tokens <= 128_000 else ("7", "28"))
    elif beijing and model in {"qwen3.7-max", "qwen3.7-max-2026-05-20"}:
        rates = ("12", "36")
    elif beijing and model in {"qwen3.7-plus", "qwen3.7-plus-2026-05-26"}:
        rates = ("2", "8") if prompt_tokens <= 256_000 else ("6", "24")
    cost = None
    if rates is not None:
        cost = str(((Decimal(prompt_tokens) * Decimal(rates[0]) +
                     Decimal(completion_tokens) * Decimal(rates[1])) / 1_000_000)
                   .quantize(Decimal("0.000001")))
    return {"estimated_cost_cny": cost, "cost_basis": "PUBLIC_LIST_PRICE_ESTIMATE" if rates else "UNKNOWN",
            "price_checked_at": "2026-10-17", "billing_is_actual": False,
            "price_source": "https://help.aliyun.com/zh/model-studio/model-pricing"}
