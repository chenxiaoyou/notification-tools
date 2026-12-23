"""「coding plan」标签下四个飞书群的消息摘要（AI 总结），汇总成一张飞书卡片。

用法：
    ./run.sh groupdigest --dry-run   # 读取并生成摘要预览, 不发送
    ./run.sh groupdigest             # 每天 12:00 定时推送（run.sh --cron 延迟到 12:00:19）
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import feishu, state
from .config import ConfigError, PROJECT_ROOT, WEEKDAYS, get, md_escape, now_beijing
from .httpclient import USER_AGENT

# 默认配置；可用 DIGEST_GROUPS_FILE 指向 JSON 文件覆盖，格式见 groupdigest.json.example。
GROUPS: Tuple[Tuple[str, str, str], ...] = (
    ("Kimi Code", "Kimi Code用户群 3️⃣", "oc_069e03a8a67c0386cd7ca54f2c0b6904"),
    ("GLM Coding", "GLM Coding 用户交流群 4️⃣｜官方", "oc_28174dc0169dacc06e3e4ccde302c2a2"),
    ("MiniMax", "MiniMax开放平台用户交流群4⃣️", "oc_903578a714ddd8285d9619c0391fd193"),
    ("OpenCode", "OpenCode 交流群（3群）", "oc_2be33de2e0560d10ff97e25851318c6b"),
)
WINDOW_HOURS = 24
MESSAGE_LEN = 140
REPLY_LEN = 80
GROUP_CHARS_BUDGET = 36000
TOTAL_CHARS_BUDGET = 144000
MIN_GROUP_CHARS_BUDGET = 8000
MAX_GROUP_CHARS_BUDGET = 52000
CHUNK_CHARS = 24000
COMPRESS_TRIGGER_CHARS = 38000
SECTION_MAX_POINTS = 3
POINT_MAX_CHARS = 60
POINT_CUT_CHARS = 110
OFFICIAL_MAX_ITEMS = 2
OFFICIAL_MAX_CHARS = 100
HALLUCINATION_MIN_SUPPORT = 0.45
LARK_TIMEOUT = 180
LLM_TIMEOUT = 180
LLM_MAX_TOKENS = 8000
LLM_MAX_TOKENS_CAP = 32000
REASONING_EFFORT = "none"  # 该任务只需抽取要点，关闭推理可大幅降低耗时与空输出
COMPRESS_MAX_TOKENS = 5000
DEFAULT_LLM_MODEL = "deepseek-v4.1-flash"
DEFAULT_ALERT_OPEN_ID = "ou_5667a99b6a0648437b1b270623935555"
CARD_BYTES_LIMIT = 28000
PROMPT_VERSION = "digest-v2"
CACHE_STATE_KEY = "groupdigest_cache"
CACHE_MAX_ENTRIES = 40

SECTIONS: Tuple[Tuple[str, str], ...] = (
    ("releases", "新模型与发布"),
    ("tests", "实测与踩坑"),
    ("controversy", "争议与吐槽"),
    ("resources", "实用资源"),
    ("general", "其他讨论"),
)

SYSTEM_PROMPT = (
    "你是飞书群聊日报助手。用户关注 AI 编程工具群聊，需要每天快速了解各群的讨论重点。\n"
    "请根据给出的群聊记录，为每个群写中文摘要。只输出严格 JSON，不要 Markdown 代码块或额外文字：\n"
    '{"groups":[{"index":0,"releases":[],"tests":[],"controversy":[],"resources":[],"general":[]}]}\n'
    "规则：\n"
    "1. 按固定维度输出，每个维度 0-3 条，没有就返回空数组："
    "releases=新模型、产品发布与版本更新；tests=实测体验与踩坑；controversy=争议、吐槽与价格/额度政策讨论；"
    "resources=实用资源、工具与技巧；general=其他有信息量的内容。\n"
    "2. 每条正文不超过 %d 字，并且必须以括号注明来源时间和说话人结尾，例如（12-23 14:05 张三），不得省略，且必须来自记录中真实存在的内容；不要编造。\n"
    "3. 官方公告已由系统单独展示，不要复述或改写公告内容；转发自其他群或其他产品的公告不算本群官方公告，"
    "归入相应讨论维度，并写明“群内转发 XX 公告”。\n"
    "4. 区分事实与传闻：已确认的用陈述句；未证实的写“传闻/未证实/有用户称”；少数意见写“部分用户/个别用户”，不要写成群体共识。\n"
    "5. 合并同一话题；忽略纯表情、刷屏和无信息量的寒暄；禁止“大家讨论了…”“群内氛围…”等空话，每条要有具体主体和结论或数据。\n"
    "6. 产品与模型名称保持与原文一致，不要混用或改写：Kimi Code、Kimi K3.2 Flash、K2.8、K3.1 Pro、"
    "GLM Coding、GLM-5.3 Flash、GLM-5.4、GLM-5.5、MiniMax、M4、M4.1、M5、OpenCode、OpenCode Go、DeepSeek V4.1 Flash。\n"
    "7. index 必须与输入中的群序号一致，并覆盖每个有消息的群。"
) % POINT_MAX_CHARS

COMPRESS_PROMPT = (
    "你是群聊记录压缩助手。把下面这一时间段的群聊记录压缩成 8-14 行要点，供后续写日报使用。\n"
    "保留：官方公告原文关键信息、新模型或发布、实测数据与踩坑、争议与吐槽、价格与额度、实用资源链接、说话人与时间；"
    "忽略寒暄和刷屏，不要编造。\n"
    "每行格式：[MM-DD HH:MM] 说话人: 内容要点，时间和说话人不得省略；只输出这些行，不要输出 JSON。"
)

_TAG_LABELS = {"file": "文件", "video": "视频", "audio": "语音", "media": "视频"}
_LINK_RE = re.compile(r"https?://\S+")
_STAT_WORDS = (
    "额度", "套餐", "退款", "重置", "周限", "月限", "价格", "订阅", "涨价", "降价",
    "发布", "上线", "更新", "降智", "降速", "限流", "免费", "模型", "缓存", "工具", "报错",
)
_STOP_WORDS = {
    "http", "https", "www", "com", "cn", "the", "and", "for", "with", "this", "that", "you",
    "are", "not", "from", "img", "file", "key", "name", "has", "have", "will", "can", "but",
    "was", "were", "its", "their", "our", "your", "all",
}
_ENTITY_RULES = (
    (re.compile(r"(?i)\bopencode\s+go\b"), "OpenCode Go"),
    (re.compile(r"(?i)\bopen\s*code\s+go\b"), "OpenCode Go"),
    (re.compile(r"(?i)\bopencode\b"), "OpenCode"),
    (re.compile(r"(?i)\bopen\s*code\b"), "OpenCode"),
    (re.compile(r"(?i)\bkimi\s+code\b"), "Kimi Code"),
    (re.compile(r"(?i)\bglm\s+coding\b"), "GLM Coding"),
    (re.compile(r"(?i)\bglm(?=-\s?\d)"), "GLM"),
    (re.compile(r"(?i)\bminimax\b"), "MiniMax"),
    (re.compile(r"(?i)\bdeepseek\b"), "DeepSeek"),
)
_SECRET_QUERY_RE = re.compile(
    r"(?i)([?&](?:api[_-]?key|access[_-]?token|token|secret|sign|signature|app[_-]?secret)=)[^&#\s]+"
)
_SECRET_ASSIGN_RE = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|app[_-]?secret|secret|token|password|authorization)\s*[:=]\s*(?:bearer\s+)?[^\s,;，；&]+"
)
_SECRET_VALUE_RE = re.compile(
    r"(?i)\b(?:oc_)?sk[-_][A-Za-z0-9_.-]{8,}|\bAKIA[A-Z0-9]{12,}|\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
)


def cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def window_hours() -> int:
    try:
        value = int(get("DIGEST_WINDOW_HOURS", str(WINDOW_HOURS)) or WINDOW_HOURS)
    except ValueError:
        raise ConfigError("DIGEST_WINDOW_HOURS 必须是正整数") from None
    if value <= 0:
        raise ConfigError("DIGEST_WINDOW_HOURS 必须是正整数")
    return value


def group_specs() -> List[Dict[str, Any]]:
    configured = get("DIGEST_GROUPS_FILE")
    if not configured:
        return [
            {"name": name, "title": title, "chat_id": chat_id, "official_senders": []}
            for name, title, chat_id in GROUPS
        ]
    path = Path(configured)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))["groups"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise ConfigError("群配置文件 %s 读取失败：%s" % (path, e)) from None
    specs = []
    for row in rows:
        if not all(row.get(key) for key in ("name", "title", "chat_id")):
            raise ConfigError("群配置每项必须包含 name、title、chat_id")
        specs.append({
            "name": str(row["name"]), "title": str(row["title"]),
            "chat_id": str(row["chat_id"]),
            "official_senders": [str(v) for v in row.get("official_senders", [])],
        })
    if not specs:
        raise ConfigError("群配置文件中没有群")
    return specs


def lark_cli_path() -> str:
    override = get("LARK_CLI")
    if override:
        return override
    found = shutil.which("lark-cli")
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / "lark-cli"
    if candidate.exists():
        return str(candidate)
    raise RuntimeError("找不到 lark-cli：请先安装，或在 .env 中设置 LARK_CLI 为可执行文件路径。")


def _lark_env() -> Dict[str, str]:
    env = os.environ.copy()
    parts = [p for p in (env.get("PATH") or "").split(":") if p]
    prefix = [
        d for d in (str(Path.home() / ".local" / "bin"), "/opt/homebrew/bin", "/usr/local/bin")
        if d not in parts and Path(d).is_dir()
    ]
    env["PATH"] = ":".join(prefix + parts)
    return env


def _parse_json_output(text: str) -> Dict[str, Any]:
    start = text.find("{")
    if start < 0:
        raise RuntimeError("lark-cli 没有返回 JSON：%s" % text.strip()[:200])
    try:
        return json.loads(text[start:])
    except ValueError as e:
        raise RuntimeError("lark-cli 返回的 JSON 无法解析：%s" % e) from None


def fetch_messages(chat_id: str, start: datetime, end: datetime) -> List[Dict[str, Any]]:
    cmd = [
        lark_cli_path(), "im", "+chat-messages-list", "--as", "user",
        "--chat-id", chat_id,
        "--start", start.isoformat(timespec="seconds"),
        "--end", end.isoformat(timespec="seconds"),
        "--order", "asc", "--page-size", "50", "--page-all", "--page-limit", "40",
        "--no-reactions", "--format", "json",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=LARK_TIMEOUT, env=_lark_env())
    except subprocess.TimeoutExpired:
        raise RuntimeError("调用 lark-cli 超时（%d 秒）" % LARK_TIMEOUT) from None
    except OSError as e:
        raise RuntimeError("无法执行 lark-cli：%s" % e) from None
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:300]
        raise RuntimeError("lark-cli 退出码 %s：%s" % (proc.returncode, detail))
    payload = _parse_json_output(proc.stdout)
    if not payload.get("ok"):
        error = payload.get("error")
        detail = error.get("message") if isinstance(error, dict) else str(error or "未知错误")
        raise RuntimeError("读取群消息失败：%s" % str(detail)[:300])
    return ((payload.get("data") or {}).get("messages")) or []


def send_alert(message: str) -> None:
    """优先给本人发飞书私聊；失败时退回通知群，且不掩盖原错误。"""
    text = "【coding plan 日报告警】" + cut(message, 500)
    open_id = get("DIGEST_ALERT_OPEN_ID", DEFAULT_ALERT_OPEN_ID)
    try:
        cmd = [lark_cli_path(), "im", "+messages-send", "--as", "bot", "--user-id", open_id, "--text", text]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, env=_lark_env())
        payload = _parse_json_output(proc.stdout) if proc.returncode == 0 else {}
        if proc.returncode == 0 and payload.get("ok"):
            return
        detail = (proc.stderr or proc.stdout or "发送失败").strip()[:200]
        raise RuntimeError(detail)
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
        print("本人告警私聊发送失败，改用通知群：%s" % e, file=sys.stderr)
    try:
        feishu.send_text(text)
    except Exception as e:
        print("日报告警发送失败：%s" % e, file=sys.stderr)


def redact_text(text: str) -> str:
    text = _SECRET_QUERY_RE.sub(r"\1[已脱敏]", text)
    text = _SECRET_ASSIGN_RE.sub(lambda m: m.group(1) + "=[已脱敏]", text)
    return _SECRET_VALUE_RE.sub("[已脱敏]", text)


def _sender_name(message: Dict[str, Any]) -> str:
    sender = message.get("sender") or {}
    if sender.get("name"):
        return str(sender["name"])
    i18n = sender.get("sender_i18n_names") or {}
    return str(i18n.get("zh_cn") or sender.get("id") or "未知用户")


def is_official(message: Dict[str, Any], official_senders: Tuple[str, ...] = ()) -> bool:
    """本群官方账号、@所有人 或 <at user_id="all"> 的消息才算官方公告；转发消息不算。"""
    if message.get("deleted") or message.get("msg_type") in ("system", "merge_forward"):
        return False
    sender_id = str((message.get("sender") or {}).get("id") or "")
    if sender_id and sender_id in official_senders:
        return True
    content = str(message.get("content") or "")
    if re.search(r'<at\s+user_id="all"', content) or re.search(r"@(所有人|全体成员|All|all)", content):
        return True
    for mention in message.get("mentions") or []:
        name = str(mention.get("name") or "").lower()
        if name in ("所有人", "全体成员", "all", "everyone"):
            return True
    return False


def _stamp(create_time: Any) -> str:
    # 飞书消息时间形如 "2026-12-23 14:00"；保留月日避免跨天歧义
    text = str(create_time or "")
    if len(text) >= 16:
        return text[5:16]
    return text or "??-?? ??:??"


def clean_content(msg_type: str, content: Any) -> str:
    text = str(content or "").strip()
    if not text:
        return ""
    if msg_type == "image":
        return "[图片]"
    if msg_type == "sticker":
        return "[表情]"
    if msg_type == "audio":
        return "[语音]"
    if msg_type == "media":
        return "[视频]"
    if msg_type == "vote":
        return "[投票]"
    text = re.sub(r'<at\s+user_id="all"[^>]*>(?:[^<]*</at>)?', "@所有人", text)
    text = re.sub(
        r'<at\s+user_id="[^"]+"[^>]*>([^<]*)</at>',
        lambda m: "@" + (m.group(1).strip() or "成员"), text,
    )
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "[图片]", text)
    text = re.sub(
        r"<(file|video|audio|media)\b[^>]*\bname=\"([^\"]*)\"[^>]*/>",
        lambda m: "[%s: %s]" % (_TAG_LABELS.get(m.group(1), "文件"), m.group(2)), text,
    )
    text = re.sub(
        r"<(file|video|audio|media)\b[^>]*/>",
        lambda m: "[%s]" % _TAG_LABELS.get(m.group(1), "文件"), text,
    )
    return redact_text(re.sub(r"\s+", " ", text).strip())


def format_message(message: Dict[str, Any], official_senders: Tuple[str, ...] = ()) -> List[str]:
    if message.get("deleted") or message.get("msg_type") == "system":
        return []
    text = clean_content(str(message.get("msg_type") or ""), message.get("content"))
    if not text:
        return []
    marker = "【官方公告】" if is_official(message, official_senders) else ""
    lines = ["[%s] %s%s: %s" % (_stamp(message.get("create_time")), marker, _sender_name(message), cut(text, MESSAGE_LEN))]
    for reply in message.get("thread_replies") or []:
        if reply.get("deleted") or reply.get("msg_type") == "system":
            continue
        reply_text = clean_content(str(reply.get("msg_type") or ""), reply.get("content"))
        if reply_text:
            lines.append("    ↳ [%s] %s: %s" % (
                _stamp(reply.get("create_time")), _sender_name(reply), cut(reply_text, REPLY_LEN),
            ))
    return lines


def line_priority(line: str) -> int:
    """3=官方公告，2=含链接，1=长内容，0=普通消息。"""
    if "【官方公告】" in line:
        return 3
    if _LINK_RE.search(line):
        return 2
    body = line.split(": ", 1)[-1] if ": " in line else line
    if len(body) >= 60:
        return 1
    return 0


def group_lines(messages: List[Dict[str, Any]], official_senders: Tuple[str, ...] = ()) -> List[Tuple[str, int]]:
    """把所有消息（含话题回复）转成 (行文本, 优先级)，并把连续重复的短消息折叠为（×N）。"""
    out: List[Tuple[str, int]] = []
    last_fold: Optional[Dict[str, Any]] = None
    for message in messages:
        if message.get("deleted") or message.get("msg_type") == "system":
            continue
        text = clean_content(str(message.get("msg_type") or ""), message.get("content"))
        if not text:
            continue
        replies = [
            r for r in (message.get("thread_replies") or [])
            if not r.get("deleted") and r.get("msg_type") != "system"
        ]
        if not replies and len(text) <= 16 and not is_official(message, official_senders):
            if last_fold and last_fold["key"] == text:
                last_fold["count"] += 1
                line = "%s（×%d）" % (last_fold["base"], last_fold["count"])
                out[last_fold["idx"]] = (line, line_priority(line))
                continue
            line = format_message(message, official_senders)[0]
            last_fold = {"key": text, "idx": len(out), "base": line, "count": 1}
            out.append((line, line_priority(line)))
            continue
        last_fold = None
        for line in format_message(message, official_senders):
            out.append((line, line_priority(line)))
    return out


def render_lines(lines: List[Tuple[str, int]], budget: int) -> Tuple[str, int, int]:
    """按优先级从高到低（同优先级取较新）挑选行直到预算用满，再按原时间顺序输出。"""
    if not lines:
        return "", 0, 0
    ranked = sorted(range(len(lines)), key=lambda i: (-lines[i][1], -i))
    chosen = set()
    used = 0
    for i in ranked:
        cost = len(lines[i][0]) + 1
        if used + cost > budget and chosen:
            continue
        chosen.add(i)
        used += cost
    ordered = [lines[i][0] for i in sorted(chosen)]
    omitted = len(lines) - len(chosen)
    text = "\n".join(ordered)
    if omitted:
        text = "（已省略较早或较低优先级的 %d 行记录）\n%s" % (omitted, text)
    return text, len(chosen), omitted


def group_transcript(messages: List[Dict[str, Any]], official_senders: Tuple[str, ...] = (), budget: Optional[int] = None) -> str:
    lines = group_lines(messages, official_senders)
    text, _, _ = render_lines(lines, budget or GROUP_CHARS_BUDGET)
    return text


def extract_official(messages: List[Dict[str, Any]], official_senders: Tuple[str, ...] = ()) -> List[Dict[str, str]]:
    """官方公告直接按原文抽取，不依赖模型改写。"""
    items: List[Dict[str, str]] = []
    seen = set()
    for message in messages:
        if not is_official(message, official_senders):
            continue
        text = clean_content(str(message.get("msg_type") or ""), message.get("content"))
        text = re.sub(r"^@所有人\s*", "", text)
        text = re.sub(r"^(?::[A-Za-z0-9_+-]+:\s*)+", "", text)
        text = text.replace("**", "").strip()
        if not text:
            continue
        key = text[:80]
        if key in seen:
            continue
        seen.add(key)
        items.append({"time": _stamp(message.get("create_time")), "sender": _sender_name(message), "text": cut(text, OFFICIAL_MAX_CHARS)})
    return items[-OFFICIAL_MAX_ITEMS:]


def group_stats(messages: List[Dict[str, Any]]) -> str:
    """群内活跃发言、热词、话题回复与链接数量，帮助模型抓住重点。"""
    senders: Counter = Counter()
    words: Counter = Counter()
    reply_total = 0
    link_count = 0
    for message in messages:
        if message.get("deleted") or message.get("msg_type") == "system":
            continue
        texts = []
        main = clean_content(str(message.get("msg_type") or ""), message.get("content"))
        if main:
            texts.append(main)
            senders[_sender_name(message)] += 1
        for reply in message.get("thread_replies") or []:
            if reply.get("deleted") or reply.get("msg_type") == "system":
                continue
            rtext = clean_content(str(reply.get("msg_type") or ""), reply.get("content"))
            if rtext:
                texts.append(rtext)
                senders[_sender_name(reply)] += 1
                reply_total += 1
        joined = " ".join(texts)
        if not joined:
            continue
        link_count += len(_LINK_RE.findall(joined))
        for word in _STAT_WORDS:
            count = joined.count(word)
            if count:
                words[word] += count
        for token in re.findall(r"[A-Za-z][A-Za-z0-9]*(?:[.\-][A-Za-z0-9]+)*", joined):
            low = token.lower()
            if len(low) < 2 or low in _STOP_WORDS or low.startswith("img") or low.startswith("file"):
                continue
            words[low] += 1
    parts = []
    if senders:
        parts.append("活跃发言 " + "、".join("%s(%d)" % (n, c) for n, c in senders.most_common(3)))
    if words:
        parts.append("热词 " + "、".join(w for w, _ in words.most_common(6)))
    parts.append("话题回复 %d 条" % reply_total)
    parts.append("含链接 %d 条" % link_count)
    return "；".join(parts)


def build_llm_messages(items: List[Dict[str, Any]], start: datetime, end: datetime) -> List[Dict[str, str]]:
    lines = ["时间范围：%s 至 %s（北京时间）" % (start.strftime("%m-%d %H:%M"), end.strftime("%m-%d %H:%M")), ""]
    for item in items:
        lines.append("### 群 %d：%s（共 %d 条消息）" % (item["index"], item["title"], item["count"]))
        if item.get("stats"):
            lines.append("统计：%s" % item["stats"])
        if item.get("official"):
            lines.append("系统已单列 %d 条官方公告，请勿在摘要里复述或改写公告内容。" % len(item["official"]))
        lines.append(item.get("prompt_text") or item.get("transcript") or "（暂无消息）")
        lines.append("")
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": redact_text("\n".join(lines).strip())},
    ]


def _llm_settings() -> Tuple[str, str, str]:
    base = (get("DIGEST_LLM_BASE_URL") or "").rstrip("/")
    key = get("DIGEST_LLM_API_KEY") or ""
    model = get("DIGEST_LLM_MODEL") or DEFAULT_LLM_MODEL
    if not base or not key:
        raise ConfigError("请在 .env 中设置 DIGEST_LLM_BASE_URL 和 DIGEST_LLM_API_KEY")
    return base, key, model


def call_llm(messages: List[Dict[str, str]], timeout: int = LLM_TIMEOUT, retries: int = 3,
             metrics: Optional[Dict[str, Any]] = None,
             json_mode: bool = True, max_tokens: Optional[int] = None) -> str:
    base, key, default_model = _llm_settings()
    model_name = default_model
    headers = {
        "Authorization": "Bearer " + key, "Content-Type": "application/json",
        "Accept": "application/json", "User-Agent": USER_AGENT,
    }
    if "opencode.ai" in base:
        headers["x-opencode-session"] = str(uuid.uuid4())
    payload_body: Dict[str, Any] = {
        "model": model_name, "messages": messages, "temperature": 0.2, "stream": False,
        "reasoning_effort": REASONING_EFFORT,
    }
    if json_mode:
        payload_body["response_format"] = {"type": "json_object"}
    last: Optional[Exception] = None
    current_max = max_tokens or LLM_MAX_TOKENS
    for attempt in range(1, retries + 1):
        request_body = dict(payload_body)
        request_body["max_tokens"] = current_max
        body = json.dumps(request_body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(base + "/chat/completions", data=body, headers=headers)
        started = time.time()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8", "replace"))
            choices = payload.get("choices") or []
            if not choices:
                raise RuntimeError("摘要模型没有返回 choices")
            choice = choices[0]
            message = choice.get("message") or {}
            usage = payload.get("usage") or {}
            content = str(message.get("content") or "")
            finish = choice.get("finish_reason")
            ok = bool(content.strip()) and finish != "length"
            if metrics is not None:
                metrics.setdefault("llm_calls", []).append({
                    "model": model_name,
                    "prompt_tokens": usage.get("prompt_tokens"),
                    "completion_tokens": usage.get("completion_tokens"),
                    "duration_ms": int((time.time() - started) * 1000),
                    "finish_reason": finish,
                    "max_tokens": current_max,
                    "ok": ok,
                })
            if ok:
                return content
            if attempt < retries:
                # 推理模型可能把 max_tokens 全耗在 reasoning 上导致正文为空：加倍后重试
                current_max = min(LLM_MAX_TOKENS_CAP, current_max * 2)
                last = RuntimeError("模型输出为空或被截断（finish=%s, completion_tokens=%s）" % (finish, usage.get("completion_tokens")))
                print("摘要模型输出为空或被截断，max_tokens 提高到 %d 后重试 (%d/%d)" % (current_max, attempt, retries), file=sys.stderr)
                time.sleep(1)
                continue
            raise RuntimeError("摘要模型输出为空或被截断（finish=%s, completion_tokens=%s）" % (finish, usage.get("completion_tokens")))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                last = e
                time.sleep(3 * attempt)
                continue
            raise RuntimeError("摘要模型返回 HTTP %s：%s" % (e.code, detail)) from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = e
            if attempt < retries:
                time.sleep(3 * attempt)
    raise RuntimeError("调用摘要模型失败，已重试 %s 次：%s" % (retries, last))


_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)
_NORM_RE = re.compile(r"[\s，。,.!?！？；;：:、\-—（）()\[\]【】]")


def normalize_entities(text: str) -> str:
    for pattern, replacement in _ENTITY_RULES:
        text = pattern.sub(replacement, text)
    return text


def _similar(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    if a in b or b in a:
        shorter, longer = min(len(a), len(b)), max(len(a), len(b))
        if longer and shorter / longer >= 0.75:
            return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.82


_CITE_POINT_RE = re.compile(r"[（(][^（）()]*[)）]\s*$")


def _fit_point(text: str) -> str:
    """保留末尾的来源标注，只截断正文。"""
    if len(text) <= POINT_CUT_CHARS:
        return text
    match = _CITE_POINT_RE.search(text)
    if match:
        cite = match.group(0).strip()
        body = text[:match.start()].rstrip()
        return cut(body, max(20, POINT_CUT_CHARS - len(cite))) + cite
    return cut(text, POINT_CUT_CHARS)


def _points(values: Any, limit: int, max_chars: int = POINT_CUT_CHARS) -> List[str]:
    points: List[str] = []
    seen: List[str] = []
    for raw in values or []:
        if isinstance(raw, dict):
            raw = raw.get("text") or raw.get("content") or raw.get("summary") or raw.get("point") or ""
        text = re.sub(r"\s+", " ", str(raw or "")).strip()
        text = re.sub(r"^[-*•·\d一二三四五六七八九十]+[.、)）\s]+", "", text).strip()
        text = text.replace("**", "")
        if not text:
            continue
        text = normalize_entities(text)
        text = _fit_point(text) if max_chars >= POINT_CUT_CHARS else cut(text, max_chars)
        norm = _NORM_RE.sub("", text).lower()
        if any(_similar(norm, other) for other in seen):
            continue
        seen.append(norm)
        points.append(text)
        if len(points) >= limit:
            break
    return points


def parse_summary(raw: str) -> Dict[int, Dict[str, List[str]]]:
    """解析模型输出：{群序号: {维度key: [要点]}}，兼容旧的 summary 字段。"""
    text = _FENCE_RE.sub("", (raw or "").strip()).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise RuntimeError("AI 摘要没有返回 JSON：%s" % text[:200])
    try:
        payload = json.loads(text[start:end + 1])
    except ValueError as e:
        raise RuntimeError("AI 摘要 JSON 无法解析：%s" % e) from None
    result: Dict[int, Dict[str, List[str]]] = {}
    for group in payload.get("groups") or []:
        if not isinstance(group, dict):
            continue
        try:
            index = int(group.get("index"))
        except (TypeError, ValueError):
            continue
        sections: Dict[str, List[str]] = {}
        for key, _label in SECTIONS:
            points = _points(group.get(key), SECTION_MAX_POINTS)
            if points:
                sections[key] = points
        legacy = _points(group.get("summary"), SECTION_MAX_POINTS)
        if legacy:
            merged = sections.get("general", []) + legacy
            sections["general"] = _points(merged, SECTION_MAX_POINTS)
        if any(sections.values()):
            result[index] = sections
    if not result:
        raise RuntimeError("AI 摘要里没有任何群的要点")
    return result


def _source_tokens(text: str) -> List[str]:
    stop = set("的了是在和与也都就还很有被把让为对及等或而但并其这那吗呢啊吧么个些我你他她它们中上下里后前再又更最不没说做去到会用能要可")
    tokens = re.findall(r"[A-Za-z][A-Za-z0-9_.+-]{1,}|[\u4e00-\u9fff]", text or "")
    return [t.lower() for t in tokens if t.lower() not in stop]


def support_ratio(point: str, source: str) -> float:
    body = re.sub(r"[（(][^（）()]*[)）]\s*$", "", point).strip()
    tokens = _source_tokens(body)
    if len(tokens) < 3:
        return 1.0
    src = (source or "").lower()
    numbers = re.findall(r"\d+(?:\.\d+)?", body)
    if any(num not in src for num in numbers):
        return 0.0
    return sum(1 for t in tokens if t in src) / len(tokens)


def verify_sections(sections: Dict[str, List[str]], source: str) -> Dict[str, List[str]]:
    """输出去重与幻觉标注：原文找不到足够支撑的要点追加（待核实）。"""
    cleaned: Dict[str, List[str]] = {}
    seen: List[str] = []
    for key, _label in SECTIONS:
        points = sections.get(key) or []
        kept: List[str] = []
        for point in points:
            body = re.sub(r"[（(][^（）()]*[)）]\s*$", "", point).strip()
            norm = _NORM_RE.sub("", normalize_entities(body)).lower()
            if any(_similar(norm, other) for other in seen):
                continue
            seen.append(norm)
            if support_ratio(point, source) < HALLUCINATION_MIN_SUPPORT:
                point = point + "（待核实）"
            kept.append(point)
        if kept:
            cleaned[key] = kept
    return cleaned


def _cache_key(group: Dict[str, Any], model: str) -> str:
    raw = "\n".join([PROMPT_VERSION, model, group["title"], group.get("prompt_text") or ""])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_cache() -> Dict[str, Any]:
    try:
        data = state.load().get(CACHE_STATE_KEY) or {}
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def save_cache(cache: Dict[str, Any]) -> None:
    try:
        with state.locked():
            data = state.load()
            data[CACHE_STATE_KEY] = cache
            state.save(data)
    except OSError as e:
        print("摘要缓存写入失败：%s" % e, file=sys.stderr)


def _compress_chunk(group: Dict[str, Any], chunk: str, start: datetime, end: datetime,
                    metrics: Optional[Dict[str, Any]]) -> str:
    messages = [
        {"role": "system", "content": COMPRESS_PROMPT},
        {"role": "user", "content": redact_text(
            "群：%s\n时间段：%s 至 %s（北京时间）\n\n%s" % (
                group["title"], start.strftime("%m-%d %H:%M"), end.strftime("%m-%d %H:%M"), chunk,
            )
        )},
    ]
    try:
        raw = call_llm(messages, timeout=LLM_TIMEOUT, retries=2, json_mode=False,
                       max_tokens=COMPRESS_MAX_TOKENS, metrics=metrics)
        raw = re.sub(r"^\s*```[a-zA-Z]*\s*|\s*```\s*$", "", (raw or "").strip()).strip()
        return cut(raw, 3500) if raw else ""
    except Exception as e:
        print("群「%s」分块压缩失败，回退为原始节选：%s" % (group["title"], e), file=sys.stderr)
        return ""


def compress_group(group: Dict[str, Any], start: datetime, end: datetime,
                   metrics: Optional[Dict[str, Any]] = None) -> None:
    """Map-Reduce：把超过触发长度的群聊记录分块压缩成中间要点，再供最终摘要使用。"""
    chunks: List[str] = []
    cur: List[str] = []
    cur_len = 0
    for text, _prio in group.get("all_lines") or []:
        if cur and cur_len + len(text) + 1 > CHUNK_CHARS:
            chunks.append("\n".join(cur))
            cur = []
            cur_len = 0
        cur.append(text)
        cur_len += len(text) + 1
    if cur:
        chunks.append("\n".join(cur))
    if len(chunks) <= 1:
        return
    with ThreadPoolExecutor(max_workers=min(4, len(chunks))) as pool:
        outputs = list(pool.map(lambda ch: _compress_chunk(group, ch, start, end, metrics), chunks))
    parts = [o.strip() for o in outputs if o and o.strip()]
    if not parts:
        return
    digest = "\n".join("【第 %d 段压缩】\n%s" % (i, part) for i, part in enumerate(parts, 1))
    if len(digest) > GROUP_CHARS_BUDGET:
        digest = digest[: GROUP_CHARS_BUDGET - 1] + "…"
    group["prompt_text"] = digest
    group["compressed"] = True


def summarize(results: List[Dict[str, Any]], start: datetime, end: datetime,
              write_cache: bool = True, metrics: Optional[Dict[str, Any]] = None) -> None:
    pending = [r for r in results if (r.get("prompt_text") or r.get("transcript") or "").strip()]
    if not pending:
        return
    effective_model = get("DIGEST_LLM_MODEL") or DEFAULT_LLM_MODEL
    cache = load_cache()
    new_entries: Dict[str, Any] = {}
    uncached: List[Dict[str, Any]] = []
    for group in pending:
        hit = cache.get(_cache_key(group, effective_model))
        if isinstance(hit, dict) and isinstance(hit.get("sections"), dict) and any(hit["sections"].values()):
            group["sections"] = hit["sections"]
            group["cached"] = True
        else:
            group["cached"] = False
            uncached.append(group)
    if not uncached:
        return
    compressed = [g for g in uncached if int(g.get("raw_chars") or 0) > COMPRESS_TRIGGER_CHARS]
    if compressed:
        with ThreadPoolExecutor(max_workers=len(compressed)) as pool:
            list(pool.map(lambda g: compress_group(g, start, end, metrics), compressed))
    messages = build_llm_messages(uncached, start, end)
    raw = call_llm(messages, metrics=metrics)
    parsed: Dict[int, Dict[str, List[str]]] = {}
    last_error = ""
    try:
        parsed = parse_summary(raw)
    except RuntimeError as e:
        last_error = str(e)
        print("AI 摘要解析失败，重试一次：%s；原文片段：%s" % (e, raw[:400].replace(chr(10), " ")), file=sys.stderr)
    missing = [g["index"] for g in uncached if g["index"] not in parsed]
    if missing:
        correction = (
            "上一次输出无效或缺少群 %s。请严格按要求的 JSON 结构重新输出，必须覆盖这些群：%s。"
            % ("、".join(str(i) for i in missing), "、".join(str(i) for i in missing))
        )
        retry_messages = list(messages) + [
            {"role": "assistant", "content": cut(raw or "", 2000)},
            {"role": "user", "content": correction},
        ]
        raw2 = call_llm(retry_messages, metrics=metrics)
        try:
            parsed2 = parse_summary(raw2)
            if parsed2:
                parsed.update(parsed2)
        except RuntimeError as e:
            last_error = str(e)
            print("AI 摘要重试仍不合格：%s；原文片段：%s" % (e, raw2[:400].replace(chr(10), " ")), file=sys.stderr)
        if not parsed:
            raise RuntimeError("AI 摘要连续两次无法解析：%s" % last_error)
    for group in uncached:
        sections = parsed.get(group["index"]) or {}
        source = group.get("source_text") or group.get("transcript") or ""
        sections = verify_sections(sections, source)
        if not any(sections.values()):
            group["sections"] = {}
            group["note"] = "（AI 未返回该群摘要）"
        else:
            group["sections"] = sections
            new_entries[_cache_key(group, effective_model)] = {
                "created_at": int(time.time()), "sections": sections,
            }
    if new_entries and write_cache:
        cache.update(new_entries)
        if len(cache) > CACHE_MAX_ENTRIES:
            oldest = sorted(cache.items(), key=lambda kv: int((kv[1] or {}).get("created_at") or 0))
            for old_key, _ in oldest[: len(cache) - CACHE_MAX_ENTRIES]:
                cache.pop(old_key, None)
        save_cache(cache)


def header_title(now: datetime) -> str:
    return "coding plan 日报 · %s 周%s" % (now.strftime("%m-%d"), WEEKDAYS[now.weekday()])


def _group_label(group: Dict[str, Any]) -> str:
    return "%s %s" % (group["name"], "获取失败" if group.get("error") else group["count"])


def _md_point(point: str) -> str:
    """卡片里的要点：正文正常、来源标注灰色、待核实标红。"""
    suffix = ""
    if point.endswith("（待核实）"):
        point = point[: -len("（待核实）")]
        suffix = " <font color='red'>待核实</font>"
    match = _CITE_POINT_RE.search(point)
    if match:
        body = md_escape(point[: match.start()].rstrip())
        cite = md_escape(match.group(0).strip())
        return "%s <font color='grey'>%s</font>%s" % (body, cite, suffix)
    return md_escape(point) + suffix


def _group_block(group: Dict[str, Any]) -> Dict[str, Any]:
    count = "<font color='red'>获取失败</font>" if group.get("error") else "<font color='grey'>%d</font>" % group["count"]
    header = {
        "tag": "column_set", "flex_mode": "none", "horizontal_spacing": "8px",
        "columns": [
            {"tag": "column", "width": "weighted", "weight": 1, "elements": [
                {"tag": "markdown", "content": "**%s**" % md_escape(group["name"])},
            ]},
            {"tag": "column", "width": "56px", "elements": [
                {"tag": "markdown", "content": count, "text_align": "right"},
            ]},
        ],
    }
    elements: List[Dict[str, Any]] = [header]
    official = group.get("official") or []
    if official:
        rows = [
            "• %s <font color='grey'>（%s %s）</font>" % (
                md_escape(item["text"]), md_escape(item["time"]), md_escape(item["sender"]))
            for item in official
        ]
        elements.append(feishu.md("**<font color='orange'>官方公告</font>**\n" + "\n".join(rows)))
    sections = group.get("sections") or {}
    for key, label in SECTIONS:
        points = sections.get(key) or []
        if not points:
            continue
        bullets = "\n".join("• " + _md_point(point) for point in points)
        elements.append(feishu.md("**%s**\n%s" % (label, bullets)))
    if group.get("note"):
        elements.append(feishu.note(md_escape(group["note"])))
    return {
        "tag": "interactive_container", "width": "fill", "has_border": True,
        "border_color": "grey-300", "corner_radius": "8px",
        "padding": "8px 10px 10px 10px", "vertical_spacing": "6px", "elements": elements,
    }


def build_card(results: List[Dict[str, Any]], now: datetime, start: datetime) -> Dict[str, Any]:
    total = sum(int(r.get("count") or 0) for r in results)
    subtitle = "过去 %d 小时 · 共 %d 条消息" % (window_hours(), total)
    return feishu.make_card(header_title(now), subtitle, "turquoise", [_group_block(g) for g in results])


def _plain_group_lines(group: Dict[str, Any]) -> List[str]:
    out = [_group_label(group)]
    for item in group.get("official") or []:
        out.append("【官方公告】%s（%s %s）" % (item["text"], item["time"], item["sender"]))
    sections = group.get("sections") or {}
    for key, label in SECTIONS:
        for point in sections.get(key) or []:
            out.append("【%s】%s" % (label, point))
    if group.get("note"):
        out.append("（%s）" % group["note"])
    return out


def build_fallback_text(results: List[Dict[str, Any]], now: datetime, start: datetime) -> str:
    total = sum(int(r.get("count") or 0) for r in results)
    lines = [header_title(now), "过去 %d 小时 · 共 %d 条消息" % (window_hours(), total), ""]
    for group in results:
        lines.extend(_plain_group_lines(group))
        lines.append("")
    return "\n".join(lines).rstrip()


def preview(results: List[Dict[str, Any]], now: datetime, start: datetime) -> str:
    total = sum(int(r.get("count") or 0) for r in results)
    out = ["", header_title(now), "过去 %d 小时 · 共 %d 条消息" % (window_hours(), total), ""]
    for group in results:
        rows = _plain_group_lines(group)
        out.append(rows[0])
        out.extend("  " + row for row in rows[1:])
        out.append("")
    return "\n".join(out)


def _fetch_group(chat_id: str, start: datetime, end: datetime) -> Tuple[List[Dict[str, Any]], str]:
    try:
        return fetch_messages(chat_id, start, end), ""
    except RuntimeError as e:
        return [], str(e)


def _allocate_budgets(results: List[Dict[str, Any]]) -> None:
    active = [g for g in results if not g.get("error")]
    total_chars = sum(int(g.get("raw_chars") or 0) for g in active)
    total_budget = TOTAL_CHARS_BUDGET
    for group in active:
        raw_chars = int(group.get("raw_chars") or 0)
        if total_chars <= total_budget or total_chars == 0:
            budget = raw_chars + 100
        else:
            share = int(total_budget * raw_chars / total_chars)
            budget = min(MAX_GROUP_CHARS_BUDGET, max(MIN_GROUP_CHARS_BUDGET, share))
        group["budget"] = budget
        text, kept, omitted = render_lines(group.get("all_lines") or [], budget)
        group["transcript"] = text
        group["prompt_text"] = text
        group["lines_total"] = len(group.get("all_lines") or [])
        group["lines_kept"] = kept
        group["lines_omitted"] = omitted
        if not text.strip():
            group["note"] = "过去 %d 小时暂无新消息" % window_hours()


def collect(now: datetime, start: datetime) -> List[Dict[str, Any]]:
    specs = group_specs()
    with ThreadPoolExecutor(max_workers=len(specs)) as pool:
        fetched = list(pool.map(lambda spec: _fetch_group(spec["chat_id"], start, now), specs))
    results: List[Dict[str, Any]] = []
    for index, (spec, (messages, error)) in enumerate(zip(specs, fetched)):
        group: Dict[str, Any] = {
            "index": index, "name": spec["name"], "title": spec["title"], "count": 0,
            "sections": {}, "note": "", "official": [], "stats": "",
            "transcript": "", "prompt_text": "", "source_text": "", "all_lines": [],
            "raw_chars": 0, "lines_total": 0, "lines_kept": 0, "lines_omitted": 0,
            "budget": 0, "compressed": False, "cached": False, "error": error,
        }
        if error:
            group["note"] = "消息获取失败：%s" % cut(error, 60)
            print("群「%s」读取失败：%s" % (spec["title"], error), file=sys.stderr)
            results.append(group)
            continue
        official_senders = tuple(spec.get("official_senders", []))
        live = [m for m in messages if not m.get("deleted")]
        group["count"] = len(live)
        lines = group_lines(live, official_senders)
        group["all_lines"] = lines
        group["raw_chars"] = sum(len(text) + 1 for text, _prio in lines)
        group["source_text"] = "\n".join(text for text, _prio in lines)
        group["stats"] = group_stats(live)
        group["official"] = extract_official(live, official_senders)
        results.append(group)
    _allocate_budgets(results)
    return results


def _build_metrics(results: List[Dict[str, Any]], metrics: Dict[str, Any], started: float) -> None:
    groups = {}
    for group in results:
        groups[group["name"]] = {
            "count": group.get("count", 0),
            "lines": group.get("lines_total", 0),
            "kept": group.get("lines_kept", 0),
            "omitted": group.get("lines_omitted", 0),
            "raw_chars": group.get("raw_chars", 0),
            "budget": group.get("budget", 0),
            "compressed": bool(group.get("compressed")),
            "cached": bool(group.get("cached")),
            "official": len(group.get("official") or []),
            "error": bool(group.get("error")),
        }
    metrics["groups"] = groups
    metrics["duration_ms"] = int((time.time() - started) * 1000)


def _run(dry_run: bool) -> int:
    started = time.time()
    now = now_beijing()
    start = now - timedelta(hours=window_hours())
    metrics: Dict[str, Any] = {
        "started_at": now.isoformat(timespec="seconds"),
        "window_hours": window_hours(),
        "llm_calls": [],
    }
    results = collect(now, start)
    failed = [r for r in results if r.get("error")]
    if len(failed) == len(results):
        raise RuntimeError("四个群的消息都读取失败，无法生成摘要")
    summarize(results, start, now, write_cache=not dry_run, metrics=metrics)
    _build_metrics(results, metrics, started)
    if dry_run:
        print("[dry-run] 只打印预览, 不发送")
        print(preview(results, now, start))
        print("metrics: " + json.dumps(metrics, ensure_ascii=False))
        return 1 if failed else 0
    card = build_card(results, now, start)
    if len(json.dumps(card, ensure_ascii=False).encode("utf-8")) > CARD_BYTES_LIMIT:
        raise RuntimeError("卡片超过飞书大小限制")
    feishu.send_card(card, build_fallback_text(results, now, start))
    if failed:
        send_alert("日报已推送，但以下群读取失败：" + "、".join(r["name"] for r in failed))
    total = sum(int(r.get("count") or 0) for r in results)
    print("已推送 coding plan 日报：%d 个群，共 %d 条消息%s" % (
        len(results), total, ("，%d 个群读取失败" % len(failed)) if failed else "",
    ))
    print("metrics: " + json.dumps(metrics, ensure_ascii=False))
    return 1 if failed else 0


def run(dry_run: bool = False) -> int:
    try:
        return _run(dry_run)
    except (ConfigError, feishu.FeishuError, RuntimeError) as e:
        if not dry_run:
            send_alert("本次日报未推送：%s" % cut(str(e), 300))
        raise
