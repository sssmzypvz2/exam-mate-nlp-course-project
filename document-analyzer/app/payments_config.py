"""Private, server-only Alipay configuration. No credentials enter public schemas."""
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from fastapi import HTTPException
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SANDBOX_GATEWAY = "https://openapi-sandbox.dl.alipaydev.com/gateway.do"
PRODUCTION_GATEWAY = "https://openapi.alipay.com/gateway.do"


class PaymentSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PAYMENT_", env_file=PROJECT_ROOT / ".env", extra="ignore")
    mode: Literal["TRIAL", "SANDBOX", "PRODUCTION"] = "TRIAL"
    production_enabled: bool = False
    production_config_file: str = ""
    public_base_url: str = "http://127.0.0.1:5174"
    public_api_prefix: str = "/api"
    notify_url: str = ""


def billing_mode():
    mode = PaymentSettings().mode
    return "TRIAL" if mode == "TRIAL" else f"ALIPAY_{mode}"


@dataclass(frozen=True)
class AlipayRuntime:
    environment: str
    app_id: str
    seller_id: str
    gateway: str
    return_url: str
    notify_url: str
    public_base_url: str
    public_api_prefix: str
    app_private_key: str = field(repr=False)
    alipay_public_key: str = field(repr=False)


def load_runtime():
    cfg = PaymentSettings()
    if cfg.mode == "TRIAL":
        raise HTTPException(409, "PAYMENT_NOT_ENABLED")
    origin = urlparse(cfg.public_base_url)
    if (origin.scheme not in ("http", "https") or not origin.netloc or origin.username
            or origin.password or origin.query or origin.fragment or origin.path not in ("", "/")
            or cfg.public_api_prefix not in ("", "/api")):
        raise HTTPException(503, "PAYMENT_CONFIG_INVALID")
    if cfg.mode == "PRODUCTION" and (not cfg.production_enabled or origin.scheme != "https"
                                      or not cfg.notify_url):
        raise HTTPException(503, "PAYMENT_PRODUCTION_NOT_READY")
    if cfg.notify_url:
        notify = urlparse(cfg.notify_url)
        if notify.scheme != "https" or not notify.hostname or notify.username or notify.fragment:
            raise HTTPException(503, "PAYMENT_CONFIG_INVALID")
    try:
        if cfg.mode == "SANDBOX":
            # Read the verified project file directly; never reconstruct its secrets in .env.
            path = PROJECT_ROOT / ".alipay-sandbox.json"
            if path.is_symlink():
                raise ValueError("unsafe config path")
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw.get("appIds"), list) or len(raw["appIds"]) != 1:
                raise ValueError("ambiguous sandbox application")
            app = raw["appIds"][0]
        else:
            path = Path(cfg.production_config_file)
            if not path.is_absolute() or path.is_symlink():
                raise ValueError("invalid production path")
            app = json.loads(path.read_text(encoding="utf-8"))
        values = [app[key] for key in ("appId", "pid", "appPrivatePkcsKey", "alipayPublicKey")]
        if any(not isinstance(value, str) or not value or value != value.strip() for value in values):
            raise ValueError("missing configuration")
        if not values[0].isdigit() or not values[1].isdigit():
            raise ValueError("invalid identity")
    except (OSError, ValueError, KeyError, TypeError):
        raise HTTPException(503, "PAYMENT_CONFIG_INVALID") from None
    base = cfg.public_base_url.rstrip("/")
    return AlipayRuntime(cfg.mode, values[0], values[1],
        SANDBOX_GATEWAY if cfg.mode == "SANDBOX" else PRODUCTION_GATEWAY,
        base + cfg.public_api_prefix + "/payments/return", cfg.notify_url,
        base, cfg.public_api_prefix, values[2], values[3])
