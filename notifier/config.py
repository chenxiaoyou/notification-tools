"""项目配置：读取 .env、北京时间、飞书卡片文本转义。"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT_ROOT / ".env"

# 配置项单一清单：(变量名, 默认值, 说明)；doctor、.env.example 同步测试都从这里校对
ENV_SPECS: Tuple[Tuple[str, str, str], ...] = (
    ("FEISHU_WEBHOOK", "", "飞书群自定义机器人 Webhook（必填，或只配 DIGEST_PUSH_CHAT_ID）"),
    ("FEISHU_SECRET", "", "飞书机器人签名校验密钥"),
    ("X_PROXY", "", "访问 X / 海外新闻的代理"),
    ("ZCODE_DAILY_REMINDER", "0", "智谱每日提醒开关，1 开启"),
    ("HOT_TRANSLATE", "1", "海外热点标题机翻开关"),
    ("DIGEST_LLM_BASE_URL", "", "OpenAI 兼容摘要接口 base URL"),
    ("DIGEST_LLM_API_KEY", "", "摘要接口 API Key"),
    ("DIGEST_LLM_MODEL", "deepseek-v4.1-flash", "摘要模型"),
    ("LARK_CLI", "", "lark-cli 可执行文件路径"),
    ("DIGEST_GROUPS_FILE", "groupdigest.json", "群配置文件"),
    ("DIGEST_WINDOW_HOURS", "24", "日报时间窗口小时数"),
    ("DIGEST_ALERT_OPEN_ID", "", "日报失败时私聊告警的 open_id"),
    ("DIGEST_PUSH_CHAT_ID", "", "日报占位卡通知群 chat_id"),
    ("DIGEST_PUSH_AS", "user", "占位卡发送身份 user|bot"),
    ("DIGEST_GROUP_AUTOSYNC", "0", "按标签自动核对并改写群配置（默认关闭）"),
    ("GROUPWATCH_ENABLED", "0", "群关键词提醒开关（默认关闭；设为 1 才手动/定时运行）"),
    ("GROUPWATCH_KEYWORDS", "", "关键词提醒列表，逗号分隔"),
    ("GROUPWATCH_EXCLUDE", "", "关键词提醒排除词，逗号分隔"),
    ("GROUPWATCH_SMART_MATCH", "1", "发布/上线/恢复等宽泛词按语境匹配"),
    ("CODEX_X_HANDLES", "thsottiaux", "Codex 监控的 X 账号列表"),
    ("CODEX_NEWS_FALLBACK", "1", "X 不可用时改用 Google News 备用源"),
    ("CRON_DELAY", "19", "cron 统一延迟秒数（run.sh）"),
    ("LOG_MAX_BYTES", "1048576", "单任务日志截断阈值（run.sh）"),
    ("PYTHON", "", "run.sh 使用的 Python 可执行文件"),
)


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
