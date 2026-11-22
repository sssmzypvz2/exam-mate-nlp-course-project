"""SMTP transport; credentials and one-use links never enter application logs."""
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr
from typing import Literal
from urllib.parse import urlencode, urlsplit

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class EmailConfig(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    smtp_host: str = ""
    smtp_port: int = Field(default=465, ge=1, le=65535)
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_security: Literal["SSL", "STARTTLS"] = "SSL"
    smtp_timeout_seconds: int = Field(default=10, ge=1, le=20)
    email_from: str = ""
    email_from_name: str = "考前搭子"
    web_public_url: str = "http://127.0.0.1:5174"
    email_verify_ttl_seconds: int = Field(default=1800, ge=300, le=3600)
    email_reset_ttl_seconds: int = Field(default=1200, ge=300, le=3600)
    email_rate_window_seconds: int = Field(default=900, ge=60, le=86400)
    email_bind_max_attempts: int = Field(default=3, ge=1, le=10)
    email_reset_max_attempts: int = Field(default=5, ge=1, le=10)


def normalized_email(value):
    value = value.strip().casefold()
    if (len(value) > 254 or not re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?\.[a-z]{2,63}", value)
            or ".." in value or value.startswith(".") or ".@" in value):
        raise ValueError("请输入有效邮箱地址")
    return value


def public_base_url(cfg):
    value = cfg.web_public_url.strip().rstrip("/")
    parsed = urlsplit(value)
    if (parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password
            or parsed.path or parsed.query or parsed.fragment or len(value) > 300):
        raise ValueError("Invalid server public URL")
    if parsed.scheme == "http" and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("Public recovery links require HTTPS")
    # Accessing port also validates malformed or out-of-range configured ports.
    _ = parsed.port
    return value


def configured(cfg):
    try:
        normalized_email(cfg.email_from)
        public_base_url(cfg)
        return bool(cfg.smtp_host.strip() and cfg.smtp_username.strip() and cfg.smtp_password.get_secret_value()
                    and "\r" not in cfg.smtp_host and "\n" not in cfg.smtp_host
                    and "\r" not in cfg.email_from_name and "\n" not in cfg.email_from_name)
    except ValueError:
        return False


def send_email(cfg, destination, purpose, token):
    """One connection/send attempt, TLS required, bounded socket timeout."""
    if not configured(cfg):
        raise ValueError("EMAIL_NOT_CONFIGURED")
    action = "verify-email" if purpose == "VERIFY_EMAIL" else "reset-password"
    # A fragment is read by the app but is never sent in an ordinary website GET
    # or Referer header. The action name itself is safe to appear in a URL query.
    url = public_base_url(cfg) + "/?" + urlencode({"auth_action": action}) + "#" + urlencode({"token": token})
    message = EmailMessage()
    message["From"] = formataddr((cfg.email_from_name, normalized_email(cfg.email_from)))
    message["To"] = normalized_email(destination)
    message["Subject"] = "验证你的考前搭子邮箱" if purpose == "VERIFY_EMAIL" else "重设你的考前搭子密码"
    message.set_content(("你申请了绑定或修改考前搭子账号邮箱。" if purpose == "VERIFY_EMAIL" else "你申请了重设考前搭子账号密码。")
        + "\n\n请打开以下一次性链接完成操作：\n" + url
        + "\n\n链接有时效且仅能使用一次。如果这不是你的操作，请忽略本邮件。不要把链接转发给他人。")
    context = ssl.create_default_context()
    if cfg.smtp_security == "SSL":
        with smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, timeout=cfg.smtp_timeout_seconds, context=context) as server:
            server.login(cfg.smtp_username, cfg.smtp_password.get_secret_value())
            server.send_message(message)
    else:
        with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=cfg.smtp_timeout_seconds) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(cfg.smtp_username, cfg.smtp_password.get_secret_value())
            server.send_message(message)
