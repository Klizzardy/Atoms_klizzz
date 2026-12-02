"""Runtime configuration, read from .env / environment."""

from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def load_env(path: Path | None = None) -> None:
    path = path or BASE_DIR / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


load_env()


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


class Config:
    SECRET_KEY = env("SECRET_KEY", "dev-only-secret")
    BASE_DIR = BASE_DIR

    DB_HOST = env("DB_HOST", "127.0.0.1")
    DB_PORT = int(env("DB_PORT", "3306"))
    DB_USER = env("DB_USER", "atmos_user")
    DB_PASSWORD = env("DB_PASSWORD", "")
    DB_NAME = env("DB_NAME", "atmos")
    DB_CHARSET = "utf8mb4"

    AGENTSTUDIO_BASE = env("AGENTSTUDIO_BASE")
    DASHSCOPE_API_KEY = env("DASHSCOPE_API_KEY")
    AGENT_ID = env("AGENT_ID")
    ENVIRONMENT_ID = env("ENVIRONMENT_ID")

    PUBLIC_BASE_URL = env("PUBLIC_BASE_URL")
    # seconds a single generation turn may run before the job is failed
    JOB_TIMEOUT_SECONDS = int(env("JOB_TIMEOUT_SECONDS", "1800"))
    # max upload size for generated HTML snapshots kept in MySQL
    MAX_HTML_BYTES = 12 * 1024 * 1024

    # HTTPS 部署时设为 1；本机 http 调试保持 0
    COOKIE_SECURE = env("COOKIE_SECURE", "0") == "1"
    # 旧变量保留兼容；匿名体验改由 ANON_* 控制
    OWNER_HOURLY_LIMIT = int(env("OWNER_HOURLY_LIMIT", "12"))
    # 全站每日任务保险丝，0 = 关闭；持邀请码也不突破这一层
    GLOBAL_DAILY_LIMIT = int(env("GLOBAL_DAILY_LIMIT", "100"))

    # ---- invite-code access ------------------------------------------------
    INVITE_SESSION_DAYS = int(env("INVITE_SESSION_DAYS", "90"))
    SESSION_COOKIE_NAME = "atmos_session"
    # 部署在子路径时设为 /atoms；本地根路径调试用 /
    SESSION_COOKIE_PATH = env("SESSION_COOKIE_PATH", "/")
    SESSION_COOKIE_SECURE = COOKIE_SECURE
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    PERMANENT_SESSION_LIFETIME = timedelta(days=INVITE_SESSION_DAYS)

    # 匿名体验额度；ANON_ENABLED=0 表示必须持邀请码
    ANON_ENABLED = env("ANON_ENABLED", "1") == "1"
    ANON_HOURLY_LIMIT = int(env("ANON_HOURLY_LIMIT", "2"))
    ANON_OWNER_DAILY_LIMIT = int(env("ANON_OWNER_DAILY_LIMIT", "3"))
    ANON_IP_DAILY_LIMIT = int(env("ANON_IP_DAILY_LIMIT", "3"))
    ANON_GLOBAL_DAILY_LIMIT = int(env("ANON_GLOBAL_DAILY_LIMIT", "20"))
    ANON_JOB_TIMEOUT_SECONDS = int(env("ANON_JOB_TIMEOUT_SECONDS", "600"))
    ANON_MAX_PROMPT = int(env("ANON_MAX_PROMPT", "2000"))
    # 兑换接口防爆破：每 IP 的尝试次数
    INVITE_REDEEM_PER_MINUTE = int(env("INVITE_REDEEM_PER_MINUTE", "5"))
    INVITE_REDEEM_PER_HOUR = int(env("INVITE_REDEEM_PER_HOUR", "20"))
    # 只有经过 nginx 时才信任 X-Forwarded-For；直连时无影响
    TRUST_PROXY = env("TRUST_PROXY", "1") == "1"
