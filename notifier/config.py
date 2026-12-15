"""项目配置：读取 .env、北京时间、飞书卡片文本转义。"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT_ROOT / ".env"


class ConfigError(RuntimeError):
    """配置缺失或格式不对。"""


def load_env(path: Optional[Path] = None) -> None:
    """把 .env 里的 KEY=VALUE 读进环境变量；已存在的环境变量优先。"""
    path = path or ENV_FILE
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, sep, value = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


def get(name: str, default: Optional[str] = None) -> Optional[str]:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def require_webhook() -> str:
    webhook = get("FEISHU_WEBHOOK")
    if not webhook:
        raise ConfigError(
            "没有配置 FEISHU_WEBHOOK。请在项目根目录创建 .env（可从 .env.example 复制），"
            "填入飞书群自定义机器人的 Webhook。"
        )
    if not webhook.startswith("https://"):
        raise ConfigError("FEISHU_WEBHOOK 必须以 https:// 开头。")
    return webhook


def _beijing_tz():
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo("Asia/Shanghai")
    except Exception:
        return timezone(timedelta(hours=8))


BEIJING = _beijing_tz()
WEEKDAYS = "一二三四五六日"


def now_beijing() -> datetime:
    return datetime.now(BEIJING)


def today_beijing() -> str:
    return now_beijing().strftime("%Y-%m-%d")


def md_escape(text: str) -> str:
    """飞书卡片 markdown 里需要转义的字符。"""
    table = str.maketrans(
        {
            "<": "&#60;",
            ">": "&#62;",
            "*": "&#42;",
            "~": "&#126;",
            "[": "&#91;",
            "]": "&#93;",
            "\x60": "&#96;",
            "_": "&#95;",
        }
    )
    return text.translate(table)
