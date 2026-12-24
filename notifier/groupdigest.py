"""「coding plan」标签下飞书群（配置见 groupdigest.json）的消息摘要（AI 总结），汇总成一张飞书卡片。"""
from __future__ import annotations

import difflib
import hashlib
import html as html_lib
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
from .config import BEIJING, ConfigError, PROJECT_ROOT, WEEKDAYS, get, md_escape, now_beijing
from .httpclient import USER_AGENT, detect_proxy
from .textnorm import normalize_payload, normalize_text
from .util import cut
from .digest_card import (
    SECTIONS, WINDOW_HOURS, _CITE_POINT_RE, _group_block, _group_label, _md_point,
    _plain_group_lines, build_card, build_error_card, build_fallback_text,
    build_placeholder_card, header_title, preview, window_hours,
)

GROUPS: Tuple[Tuple[str, str, str], ...] = (
    ("Kimi Code", "Kimi Code用户群 3️⃣", "oc_069e03a8a67c0386cd7ca54f2c0b6904"),
    ("GLM Coding", "GLM Coding 用户交流群 4️⃣｜官方", "oc_28174dc0169dacc06e3e4ccde302c2a2"),
    ("MiniMax", "MiniMax开放平台用户交流群4⃣️", "oc_903578a714ddd8285d9619c0391fd193"),
    ("OpenCode", "OpenCode 交流群（3群）", "oc_2be33de2e0560d10ff97e25851318c6b"),
)
MESSAGE_LEN = 300
REPLY_LEN = 150
MERGE_FORWARD_LEN = 1200
GROUP_CHARS_BUDGET = 36000
TOTAL_CHARS_BUDGET = 160000
MIN_GROUP_CHARS_BUDGET = 8000
MAX_GROUP_CHARS_BUDGET = 52000
CHUNK_CHARS = 24000
COMPRESS_TRIGGER_CHARS = 38000
SMALL_CHUNK_SKIP_COMPRESS = 2000
SECTION_MAX_POINTS = 3
POINT_MAX_CHARS = 60
POINT_CUT_CHARS = 110
ANNOUNCEMENT_SUMMARY_MAX = 140
OFFICIAL_MAX_ITEMS = 4
OFFICIAL_MAX_CHARS = 1200
LARK_TIMEOUT = 180
LLM_TIMEOUT = 180
LLM_MAX_TOKENS = 8000
LLM_MAX_TOKENS_CAP = 32000
REASONING_EFFORT = "none"
COMPRESS_MAX_TOKENS = 5000
DEFAULT_LLM_MODEL = "deepseek-v4.1-flash"
DEFAULT_ALERT_OPEN_ID = "ou_5667a99b6a0648437b1b270623935555"
CARD_BYTES_LIMIT = 28000
PROMPT_VERSION = "digest-v9"
CACHE_STATE_KEY = "groupdigest_cache"
CACHE_MAX_ENTRIES = 40
CACHE_TTL_DAYS = 7
LINK_TITLE_MAX = 100
LINK_MAX_PER_GROUP = 5
LINK_TOTAL_MAX = 12
LINK_TIMEOUT = 4
LAST_SUCCESS_KEY = "groupdigest_last_success"
RAW_MESSAGES_PATH = "/open-apis/im/v1/messages"
RAW_PAGE_LIMIT = 100
THREAD_REPLIES_PER_THREAD = 50
THREAD_REPLIES_TOTAL = 500
MEMBER_CACHE_STATE_KEY = "groupdigest_members"
MEMBER_CACHE_TTL_DAYS = 7

SYSTEM_PROMPT = (
    "你是飞书群聊日报助手。用户关注 AI 编程工具群聊，需要每天快速了解各群的讨论重点。\n"
    "请根据给出的群聊记录，挑选最重要的信息输出中文日报（宁少勿多，次要消息直接省略）。只输出严格 JSON，不要 Markdown 代码块或额外文字：\n"
    '{"highlights":["跨群今日必看"],"groups":[{"index":0,"points":["要点1","要点2"],"announcements":["官方公告摘要"]}]}\n'
    "规则：\n"
    "1. highlights 写 3 条跨群今日必看（选当天最重要、最影响决策的信息，来自任意群），每条正文不超过 40 字；不要标注来源时间、说话人。\n"
    "2. 每组群的 points 写最重要的讨论要点，按重要性从高到低排序，篇幅上限见输入；不要按维度分类，直接列要点；没有重要内容返回空数组，宁可少写不要凑数。\n"
    "3. 每条正文不超过 %d 字，直接陈述要点；不要标注来源时间、说话人；必须来自记录中真实存在的内容，不要编造。\n"
    "4. 若输入含「官方公告参考」，请为每条官方公告在 announcements 中写 1 条不超过 %d 字的详细摘要（用 2–3 句写清具体时间/日期、价格/额度、适用产品或条件、截止时间等原文关键细节；忠实原文、不要照抄全文；最多 2 条）；没有官方公告返回空数组。官方公告内容不要重复写进 points；转发自其他群或其他产品的公告不算本群官方公告，可归入 points 并写明“群内转发 XX 公告”。\n"
    "5. 区分事实与传闻：已确认的用陈述句；未证实的写“传闻/未证实/有用户称”；少数意见写“部分用户/个别用户”，不要写成群体共识。\n"
    "6. 合并同一话题，只保留最重要的一条；忽略纯表情、刷屏、无信息量寒暄和次要细节；禁止“大家讨论了…”“群内氛围…”等空话，每条要有具体主体和结论或数据。\n"
    "7. 忽略广告、拉群、推广链接和明显的推广信息；求助帖不要当成已确认结论，只在确实有代表性时作为踩坑案例并写明有人在求助。\n"
    "8. 产品与模型名称保持与原文一致，不要混用或改写：Kimi Code、Kimi K3.2 Flash、K2.8、K3.1 Pro、"
    "GLM Coding、GLM-5.3 Flash、GLM-5.4、GLM-5.5、MiniMax、M4、M4.1、M5、OpenCode、OpenCode Go、DeepSeek V4.1 Flash。\n"
    "9. index 必须与输入中的群序号一致，并覆盖每个有消息的群。"
) % (POINT_MAX_CHARS, ANNOUNCEMENT_SUMMARY_MAX)

COMPRESS_PROMPT = (
    "你是群聊记录压缩助手。把下面这一时间段的群聊记录压缩成 12-20 行最重要的事实要点，供后续写日报使用（宁少勿多，次要闲聊直接省略）。\n"
    "保留：官方公告原文关键信息、合并转发中的公告/活动延期/价格与额度信息（注明转发）、新模型或发布、实测数据与踩坑、争议与吐槽、价格与额度、实用资源链接（含链接原文及参考标题）、说话人与时间；"
    "忽略广告推广、寒暄和刷屏，不要编造。\n"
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
_PROMO_RE = re.compile(
    r"(加微信|加\s*V|vx[:：]|邀请码|返利|代充|低价代|拼团|拼车|拉群|进群领|免费领取|扫码领|私信我领|推广|广告|自荐|接单|薅羊毛|返现)",
    re.I,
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
_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)
_NORM_RE = re.compile(r"[\s，。,.!?！？；;：:、\-—（）()\[\]【】]")
_CITE_STRIP_RE = re.compile(r"\s*[（(]\d{1,2}-\d{1,2}\s+\d{1,2}:\d{2}[^（）()]*[)）]\s*$")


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


KEYCHAIN_FIX_HINT = (
    "lark-cli 无法读取本机凭证（keychain not initialized）：cron/后台会话通常访问不到 macOS 钥匙串。\n"
    "  修复方式（任选其一）：\n"
    "  1) 在交互式终端执行 \`lark-cli config keychain-downgrade\`（官方支持，钥匙串条目保留为冷备份）；\n"
    "  2) 改用 LaunchAgent 运行定时任务：\`./run.sh schedule --install-launchd\`。"
)


def _lark_error_hint(detail: str) -> str:
    text = (detail or "").strip()
    if "keychain" in text.lower():
        return KEYCHAIN_FIX_HINT + "\n原始错误：" + cut(text, 200)
    return cut(text, 300)


def lark_cli_preflight(require_user: bool = True) -> None:
    """检查 lark-cli 可执行且凭证可读；失败时抛出带修复提示的 RuntimeError。"""
    try:
        proc = subprocess.run([lark_cli_path(), "auth", "status"], capture_output=True, text=True,
                              timeout=20, env=_lark_env())
    except subprocess.TimeoutExpired:
        raise RuntimeError("lark-cli auth status 超时（20 秒）") from None
    except OSError as e:
        raise RuntimeError("无法执行 lark-cli：%s" % e) from None
    if proc.returncode != 0:
        raise RuntimeError(_lark_error_hint(proc.stderr or proc.stdout or "auth status 失败"))
    try:
        payload = _parse_json_output(proc.stdout)
    except RuntimeError as e:
        raise RuntimeError("lark-cli auth status 返回异常：%s" % cut(str(e), 200)) from None
    identities = payload.get("identities") if isinstance(payload, dict) else None
    if not isinstance(identities, dict):
        raise RuntimeError("lark-cli auth status 没有返回 identities：%s" % cut(proc.stdout, 200))
    if require_user:
        user = identities.get("user") or {}
        if not (user.get("available") or user.get("status") == "ready"):
            raise RuntimeError(
                "lark-cli 用户身份未就绪（%s），请执行 \`lark-cli auth login --recommend\` 重新授权。"
                % cut(str(user.get("message") or user.get("status") or "未知状态"), 120)
            )


def _run_lark_cli(cmd: List[str], timeout: int, timeout_message: str) -> Dict[str, Any]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=_lark_env())
    except subprocess.TimeoutExpired:
        raise RuntimeError(timeout_message) from None
    except OSError as e:
        raise RuntimeError("无法执行 lark-cli：%s" % e) from None
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:300]
        raise RuntimeError("lark-cli 退出码 %s：%s" % (proc.returncode, detail))
    return _parse_json_output(proc.stdout)


def _lark_payload_error(payload: Dict[str, Any], prefix: str, limit: int = 300) -> str:
    error = payload.get("error")
    detail = error.get("message") if isinstance(error, dict) else str(error or "未知错误")
    return "%s：%s" % (prefix, str(detail)[:limit])


def _format_time(value: Any) -> str:
    try:
        seconds = int(value) / 1000
    except (TypeError, ValueError):
        return str(value or "")
    return datetime.fromtimestamp(seconds, BEIJING).strftime("%Y-%m-%d %H:%M")


def _render_mentions(text: str, mentions: Any) -> str:
    rows = []
    for mention in mentions or []:
        if not isinstance(mention, dict):
            continue
        key = str(mention.get("key") or "")
        name = str(mention.get("name") or "")
        if key and name:
            rows.append((key, name))
    for key, name in sorted(rows, key=lambda row: len(row[0]), reverse=True):
        text = text.replace(key, "@" + name)
    return text


def _render_post(body: Dict[str, Any], mentions: Any) -> str:
    lines: List[str] = []
    paragraphs = body.get("content")
    if not isinstance(paragraphs, list) or not paragraphs:
        paragraphs = body.get("content_v2")
    for paragraph in paragraphs or []:
        if not isinstance(paragraph, list):
            continue
        pieces: List[str] = []
        for element in paragraph:
            if not isinstance(element, dict):
                continue
            tag = str(element.get("tag") or "")
            if tag == "text":
                pieces.append(_render_mentions(str(element.get("text") or ""), mentions))
            elif tag == "emotion":
                pieces.append(":%s:" % (element.get("emoji_type") or ""))
            elif tag == "img":
                pieces.append("![Image](%s)" % (element.get("image_key") or ""))
            elif tag == "media":
                pieces.append("[Media: %s]" % (element.get("file_key") or ""))
            elif tag == "a":
                href = str(element.get("href") or "")
                label = str(element.get("text") or href)
                pieces.append("[%s](%s)" % (label, href) if href else label)
            elif tag == "at":
                pieces.append("@" + str(element.get("user_name") or element.get("user_id") or "成员"))
            elif tag in ("code", "code_block"):
                pieces.append(str(element.get("text") or ""))
            elif tag == "hr":
                pieces.append("---")
            else:
                pieces.append(str(element.get("text") or ""))
        lines.append("".join(pieces))
    title = str(body.get("title") or "").strip()
    if title:
        title = "**%s**" % title
    if title and lines:
        return title + "\n" + "\n".join(lines)
    return "\n".join(lines) if lines else title


def _render_content(msg_type: str, raw_content: Any, mentions: Any) -> str:
    if msg_type in ("image", "sticker", "audio", "media", "vote", "system"):
        return ""
    raw = str(raw_content or "")
    if not raw:
        return ""
    try:
        body = json.loads(raw)
    except ValueError:
        return raw
    if not isinstance(body, dict):
        return raw
    if msg_type == "text":
        return _render_mentions(str(body.get("text") or ""), mentions)
    if msg_type == "post":
        return _render_post(body, mentions)
    if msg_type == "file":
        name = str(body.get("file_name") or "文件").replace('"', "")
        return '<file name="%s"/>' % name
    if msg_type == "interactive":
        title = str(body.get("title") or "").strip()
        return ("[卡片] " + title) if title else "[卡片]"
    return str(body.get("text") or body.get("title") or raw)


def _convert_message(item: Dict[str, Any], names: Dict[str, str]) -> Dict[str, Any]:
    sender = item.get("sender") if isinstance(item.get("sender"), dict) else {}
    sender_id = str(sender.get("id") or "")
    msg_type = str(item.get("msg_type") or "")
    body = item.get("body") if isinstance(item.get("body"), dict) else {}
    content = _render_content(msg_type, body.get("content"), item.get("mentions"))
    name = names.get(sender_id) or ("群友" + sender_id[-4:] if sender_id else "未知用户")
    return {
        "message_id": str(item.get("message_id") or ""),
        "msg_type": msg_type,
        "content": content,
        "create_time": _format_time(item.get("create_time")),
        "deleted": bool(item.get("deleted")),
        "sender": {"id": sender_id, "name": name},
    }


def _assemble_messages(items: List[Dict[str, Any]], names: Dict[str, str]) -> List[Dict[str, Any]]:
    """把原始消息列表还原成「顶层消息 + thread_replies」结构。

    回复按每话题 50 条、合计 500 条截断；额度优先留给最近的话题，
    同一话题内也只保留最近的回复（原始顺序按时间升序）。
    """
    roots: List[Dict[str, Any]] = []
    replies: Dict[str, List[Dict[str, Any]]] = {}
    latest_pos: Dict[str, int] = {}
    root_pos: Dict[str, int] = {}
    for pos, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        converted = _convert_message(item, names)
        parent = str(item.get("parent_id") or "")
        if parent:
            replies.setdefault(parent, []).append(converted)
            latest_pos[parent] = pos
        else:
            converted["thread_replies"] = []
            roots.append(converted)
            root_pos[converted["message_id"]] = pos
    kept = {
        mid: rows[-THREAD_REPLIES_PER_THREAD:] for mid, rows in replies.items()
    }
    remaining = THREAD_REPLIES_TOTAL
    order = sorted(
        roots,
        key=lambda root: latest_pos.get(root["message_id"], root_pos.get(root["message_id"], 0)),
        reverse=True,
    )
    for root in order:
        if remaining <= 0:
            break
        rows = kept.get(root["message_id"]) or []
        take = rows[-remaining:] if len(rows) > remaining else rows
        root["thread_replies"] = take
        remaining -= len(take)
    return roots


def _member_cache_fresh(entry: Any, now_ts: float) -> bool:
    if not isinstance(entry, dict):
        return False
    names = entry.get("names")
    if not isinstance(names, dict) or not names:
        return False
    try:
        return now_ts - float(entry.get("fetched_at") or 0) <= MEMBER_CACHE_TTL_DAYS * 86400
    except (TypeError, ValueError):
        return False


def _load_member_cache() -> Dict[str, Any]:
    try:
        data = state.load().get(MEMBER_CACHE_STATE_KEY) or {}
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _save_member_cache(chat_id: str, names: Dict[str, str], senders: Any) -> None:
    kept = {key: names[key] for key in senders if names.get(key)}
    try:
        with state.locked():
            data = state.load()
            cache = data.get(MEMBER_CACHE_STATE_KEY)
            if not isinstance(cache, dict):
                cache = {}
            cache[chat_id] = {"fetched_at": int(time.time()), "names": kept}
            data[MEMBER_CACHE_STATE_KEY] = cache
            state.save(data)
    except OSError as e:
        print("群成员姓名缓存写入失败：%s" % e, file=sys.stderr)


def _fetch_raw_items(chat_id: str, start: datetime, end: datetime) -> List[Dict[str, Any]]:
    """直接调用消息列表接口：不展开话题回复，比 +chat-messages-list 少大量往返。"""
    params = {
        "container_id_type": "chat", "container_id": chat_id,
        "start_time": int(start.timestamp()), "end_time": int(end.timestamp()),
        "page_size": 50, "sort_type": "ByCreateTimeAsc",
    }
    cmd = [lark_cli_path(), "api", "GET", RAW_MESSAGES_PATH, "--as", "user",
           "--params", json.dumps(params, separators=(",", ":")),
           "--page-all", "--page-delay", "0", "--page-limit", str(RAW_PAGE_LIMIT), "--format", "json"]
    payload = _run_lark_cli(cmd, LARK_TIMEOUT, "调用 lark-cli 超时（%d 秒）" % LARK_TIMEOUT)
    if not payload.get("ok"):
        raise RuntimeError(_lark_payload_error(payload, "读取群消息失败"))
    data = payload.get("data") or {}
    if data.get("has_more"):
        print("群 %s 的历史消息超过单次抓取上限，可能不完整" % chat_id, file=sys.stderr)
    return data.get("items") or []


def _fetch_member_names(chat_id: str) -> Dict[str, str]:
    cmd = [lark_cli_path(), "im", "+chat-members-list", "--as", "user", "--chat-id", chat_id,
           "--member-types", "user", "--page-all", "--page-delay", "0", "--page-limit", "100",
           "--format", "json"]
    payload = _run_lark_cli(cmd, LARK_TIMEOUT, "读取群成员超时（%d 秒）" % LARK_TIMEOUT)
    if not payload.get("ok"):
        raise RuntimeError(_lark_payload_error(payload, "读取群成员失败", 200))
    names: Dict[str, str] = {}
    for user in (payload.get("data") or {}).get("users") or []:
        if isinstance(user, dict) and user.get("member_id") and user.get("name"):
            names[str(user["member_id"])] = str(user["name"])
    return names


def fetch_messages(chat_id: str, start: datetime, end: datetime,
                   write_cache: bool = True) -> List[Dict[str, Any]]:
    cached = _load_member_cache().get(chat_id)
    need_members = not _member_cache_fresh(cached, time.time())
    if need_members:
        with ThreadPoolExecutor(max_workers=2) as pool:
            items_future = pool.submit(_fetch_raw_items, chat_id, start, end)
            names_future = pool.submit(_fetch_member_names, chat_id)
            items = items_future.result()
            try:
                names = names_future.result()
            except RuntimeError as e:
                print("群「%s」成员姓名读取失败，发送者暂用占位名：%s" % (chat_id, e), file=sys.stderr)
                names = {}
    else:
        items = _fetch_raw_items(chat_id, start, end)
        names = dict(cached.get("names") or {})
    messages = _assemble_messages(items, names)
    if need_members and write_cache and names:
        senders = set()
        for message in messages:
            senders.add(str((message.get("sender") or {}).get("id") or ""))
            for reply in message.get("thread_replies") or []:
                senders.add(str((reply.get("sender") or {}).get("id") or ""))
        senders.discard("")
        _save_member_cache(chat_id, names, senders)
    return messages


def send_alert(message: str) -> None:
    text = normalize_text("【coding plan 日报告警】" + cut(message, 500))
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
    text = str(create_time or "")
    return text[5:16] if len(text) >= 16 else (text or "??-?? ??:??")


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
    text = re.sub(r'<at\s+user_id="[^"]+"[^>]*>([^<]*)</at>', lambda m: "@" + (m.group(1).strip() or "成员"), text)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "[图片]", text)
    text = re.sub(
        r"<(file|video|audio|media)\b[^>]*\bname=\"([^\"]*)\"[^>]*/>",
        lambda m: "[%s: %s]" % (_TAG_LABELS.get(m.group(1), "文件"), m.group(2)), text)
    text = re.sub(r"<(file|video|audio|media)\b[^>]*/>", lambda m: "[%s]" % _TAG_LABELS.get(m.group(1), "文件"), text)
    return redact_text(re.sub(r"\s+", " ", text).strip())


def format_message(message: Dict[str, Any], official_senders: Tuple[str, ...] = ()) -> List[str]:
    if message.get("deleted") or message.get("msg_type") == "system":
        return []
    text = clean_content(str(message.get("msg_type") or ""), message.get("content"))
    if not text:
        return []
    marker = "【官方公告】" if is_official(message, official_senders) else ""
    limit = MERGE_FORWARD_LEN if message.get("msg_type") == "merge_forward" else MESSAGE_LEN
    lines = ["[%s] %s%s: %s" % (_stamp(message.get("create_time")), marker, _sender_name(message), cut(text, limit))]
    for reply in message.get("thread_replies") or []:
        if reply.get("deleted") or reply.get("msg_type") == "system":
            continue
        reply_text = clean_content(str(reply.get("msg_type") or ""), reply.get("content"))
        if reply_text:
            lines.append("    ↳ [%s] %s: %s" % (
                _stamp(reply.get("create_time")), _sender_name(reply), cut(reply_text, REPLY_LEN)))
    return lines


def _is_promo(message: Dict[str, Any], text: str, official_senders: Tuple[str, ...] = ()) -> bool:
    if is_official(message, official_senders):
        return False
    replies = [r for r in (message.get("thread_replies") or []) if not r.get("deleted")]
    if replies:
        return False
    return len(text) <= 160 and bool(_PROMO_RE.search(text))


def _count_promo(messages: List[Dict[str, Any]], official_senders: Tuple[str, ...] = ()) -> int:
    count = 0
    for message in messages:
        if message.get("deleted") or message.get("msg_type") == "system":
            continue
        text = clean_content(str(message.get("msg_type") or ""), message.get("content"))
        if text and _is_promo(message, text, official_senders):
            count += 1
    return count


def line_priority(line: str) -> int:
    if "【官方公告】" in line:
        return 3
    if _LINK_RE.search(line):
        return 2
    body = line.split(": ", 1)[-1] if ": " in line else line
    return 1 if len(body) >= 60 else 0


def group_lines(messages: List[Dict[str, Any]], official_senders: Tuple[str, ...] = ()) -> List[Tuple[str, int]]:
    out: List[Tuple[str, int]] = []
    last_fold: Optional[Dict[str, Any]] = None
    for message in messages:
        if message.get("deleted") or message.get("msg_type") == "system":
            continue
        text = clean_content(str(message.get("msg_type") or ""), message.get("content"))
        if not text:
            continue
        if _is_promo(message, text, official_senders):
            last_fold = None
            continue
        replies = [r for r in (message.get("thread_replies") or []) if not r.get("deleted") and r.get("msg_type") != "system"]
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
        items.append({"text": cut(text, OFFICIAL_MAX_CHARS)})
    return items[-OFFICIAL_MAX_ITEMS:]


def group_stats(messages: List[Dict[str, Any]]) -> str:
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


def total_points_limit(count: int) -> int:
    if count >= 100:
        return 4
    if count >= 30:
        return 3
    return 2


def _mark_phase(metrics: Optional[Dict[str, Any]], name: str, started: float) -> None:
    """记录一个阶段的墙钟耗时（毫秒）；各阶段互不重叠，可与 duration_ms 对账。"""
    if metrics is None:
        return
    phases = metrics.setdefault("phases", {})
    phases[name] = int(phases.get(name, 0)) + int((time.monotonic() - started) * 1000)


def build_llm_messages(items: List[Dict[str, Any]], start: datetime, end: datetime) -> List[Dict[str, str]]:
    lines = ["时间范围：%s 至 %s（北京时间）" % (start.strftime("%m-%d %H:%M"), end.strftime("%m-%d %H:%M")), ""]
    for item in items:
        lines.append("### 群 %d：%s（共 %d 条消息）" % (item["index"], item["title"], item["count"]))
        limit = total_points_limit(int(item.get("count") or 0))
        lines.append("篇幅上限：本群最多 %d 条要点，只挑最重要的写" % limit)
        if item.get("stats"):
            lines.append("统计：%s" % item["stats"])
        if item.get("official"):
            lines.append("官方公告参考（请为每条在 announcements 写不超过 %d 字的详细摘要，保留关键细节但不要照抄全文）：" % ANNOUNCEMENT_SUMMARY_MAX)
            lines.extend("- " + re.sub(r"\s+", " ", str(entry.get("text") or "")) for entry in item["official"])
        if item.get("link_info"):
            lines.append("链接标题参考（网页抓取，可能不完整）：")
            lines.extend("- " + row for row in item["link_info"])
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
             metrics: Optional[Dict[str, Any]] = None, json_mode: bool = True,
             max_tokens: Optional[int] = None, label: str = "summary") -> str:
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
                opencode = usage.get("opencode") if isinstance(usage.get("opencode"), dict) else {}
                metrics.setdefault("llm_calls", []).append({
                    "label": label,
                    "model": model_name,
                    "prompt_tokens": usage.get("prompt_tokens"),
                    "completion_tokens": usage.get("completion_tokens"),
                    "duration_ms": int((time.time() - started) * 1000),
                    "reasoning_tokens": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
                    "list_cost_usd": opencode.get("list_cost"),
                    "finish_reason": finish,
                    "max_tokens": current_max,
                    "ok": ok,
                })
            if ok:
                return content
            if attempt < retries:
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


def _strip_citations(text: str) -> str:
    while True:
        stripped = _CITE_STRIP_RE.sub("", text).rstrip()
        if stripped == text:
            return text
        text = stripped


def _fit_point(text: str, limit: int = POINT_CUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return cut(_strip_citations(text), limit)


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
        text = _strip_citations(normalize_entities(text))
        text = _fit_point(text, max_chars) if max_chars >= POINT_CUT_CHARS else cut(text, max_chars)
        norm = _NORM_RE.sub("", text).lower()
        if any(_similar(norm, other) for other in seen):
            continue
        seen.append(norm)
        points.append(text)
        if len(points) >= limit:
            break
    return points


def _parse_json_report(raw: str) -> Dict[str, Any]:
    text = _FENCE_RE.sub("", (raw or "").strip()).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise RuntimeError("AI 摘要没有返回 JSON：%s" % text[:200])
    try:
        return json.loads(text[start:end + 1])
    except ValueError as e:
        raise RuntimeError("AI 摘要 JSON 无法解析：%s" % e) from None


def parse_report(raw: str) -> Tuple[List[str], Dict[int, Dict[str, Any]]]:
    payload = _parse_json_report(raw)
    highlights = _points(payload.get("highlights"), 3)
    groups: Dict[int, Dict[str, Any]] = {}
    for group in payload.get("groups") or []:
        if not isinstance(group, dict):
            continue
        try:
            index = int(group.get("index"))
        except (TypeError, ValueError):
            continue
        raw_points = group.get("points")
        if not isinstance(raw_points, list):
            raw_points = []
            for key, _label in SECTIONS:
                value = group.get(key)
                if isinstance(value, list):
                    raw_points.extend(value)
            if isinstance(group.get("summary"), list):
                raw_points.extend(group.get("summary"))
            if group.get("highlight"):
                raw_points.append(group.get("highlight"))
        points = _points(raw_points, 8)
        announcements = _points(group.get("announcements"), 2, ANNOUNCEMENT_SUMMARY_MAX)
        if points or announcements:
            groups[index] = {"points": points, "announcements": announcements}
    if not groups:
        raise RuntimeError("AI 摘要里没有任何群的要点")
    return highlights, groups

def parse_summary(raw: str) -> Dict[int, Dict[str, List[str]]]:
    """兼容旧接口：返回 {群序号: {"points": [...]}}。"""
    _highlights, groups = parse_report(raw)
    return {index: {"points": data["points"]} for index, data in groups.items() if data.get("points")}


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


def _prune_cache(cache: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
    cutoff = int(time.time()) - CACHE_TTL_DAYS * 86400
    kept = {key: value for key, value in cache.items() if isinstance(value, dict) and int(value.get("created_at") or 0) >= cutoff}
    return kept, len(cache) - len(kept)


def _compress_chunk(group: Dict[str, Any], chunk: str, start: datetime, end: datetime,
                    metrics: Optional[Dict[str, Any]]) -> str:
    messages = [
        {"role": "system", "content": COMPRESS_PROMPT},
        {"role": "user", "content": redact_text("群：%s\n时间段：%s 至 %s（北京时间）\n\n%s" % (
            group["title"], start.strftime("%m-%d %H:%M"), end.strftime("%m-%d %H:%M"), chunk))},
    ]
    try:
        raw = call_llm(messages, timeout=LLM_TIMEOUT, retries=3, json_mode=False,
                       max_tokens=COMPRESS_MAX_TOKENS, metrics=metrics, label="compress")
        raw = re.sub(r"^\s*```[a-zA-Z]*\s*|\s*```\s*$", "", (raw or "").strip()).strip()
        return cut(raw, 3500) if raw else ""
    except Exception as e:
        print("群「%s」分块压缩失败，回退为原始节选：%s" % (group["title"], e), file=sys.stderr)
        return cut(chunk, 3500)


def compress_group(group: Dict[str, Any], start: datetime, end: datetime,
                   metrics: Optional[Dict[str, Any]] = None) -> None:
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
        outputs = list(pool.map(
            lambda ch: cut(ch, 3500) if len(ch) <= SMALL_CHUNK_SKIP_COMPRESS
            else _compress_chunk(group, ch, start, end, metrics),
            chunks))
    parts = [o.strip() for o in outputs if o and o.strip()]
    if not parts:
        return
    digest = "\n".join("【第 %d 段压缩】\n%s" % (i, part) for i, part in enumerate(parts, 1))
    if len(digest) > GROUP_CHARS_BUDGET:
        digest = digest[: GROUP_CHARS_BUDGET - 1] + "…"
    group["prompt_text"] = digest
    group["compressed"] = True


def _fallback_announcement(text: str) -> str:
    """模型没给公告摘要时的兜底：保留原文前两句（更详细）并截短。"""
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    parts = [part for part in re.split(r"(?<=[。!！?？])", clean, maxsplit=2)[:2] if part.strip()]
    return cut("".join(parts).strip() or clean, ANNOUNCEMENT_SUMMARY_MAX)


def _highlights_cache_key(pending: List[Dict[str, Any]], model: str) -> str:
    raw = "\n".join(["hl", PROMPT_VERSION, model] + [g["title"] + "|" + (g.get("prompt_text") or "") for g in pending])
    return "highlights:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def summarize(results: List[Dict[str, Any]], start: datetime, end: datetime,
              write_cache: bool = True, metrics: Optional[Dict[str, Any]] = None) -> List[str]:
    pending = [r for r in results if (r.get("prompt_text") or r.get("transcript") or "").strip()]
    if not pending:
        return []
    effective_model = get("DIGEST_LLM_MODEL") or DEFAULT_LLM_MODEL
    hl_key = _highlights_cache_key(pending, effective_model)
    cache = load_cache()
    cache, pruned = _prune_cache(cache)
    if pruned and metrics is not None:
        metrics["cache_pruned"] = pruned
    new_entries: Dict[str, Any] = {}
    uncached: List[Dict[str, Any]] = []
    for group in pending:
        hit = cache.get(_cache_key(group, effective_model))
        if isinstance(hit, dict) and isinstance(hit.get("points"), list) and hit["points"]:
            group["points"] = list(hit["points"])[: total_points_limit(int(group.get("count") or 0))]
            cached_ann = hit.get("announcements")
            group["announcements"] = list(cached_ann) if isinstance(cached_ann, list) else (
                [_fallback_announcement(entry["text"]) for entry in (group.get("official") or [])[-2:]])
            group["cached"] = True
        else:
            group["cached"] = False
            uncached.append(group)
    top_highlights: List[str] = []
    if not uncached:
        hit = cache.get(hl_key)
        if isinstance(hit, dict) and isinstance(hit.get("highlights"), list):
            top_highlights = list(hit["highlights"])[:3]
    if uncached:
        compressed = [g for g in uncached if int(g.get("raw_chars") or 0) > COMPRESS_TRIGGER_CHARS]
        if compressed:
            phase = time.monotonic()
            with ThreadPoolExecutor(max_workers=len(compressed)) as pool:
                list(pool.map(lambda g: compress_group(g, start, end, metrics), compressed))
            _mark_phase(metrics, "llm_compress", phase)
        messages = build_llm_messages(uncached, start, end)
        phase = time.monotonic()
        raw = call_llm(messages, metrics=metrics)
        _mark_phase(metrics, "llm_summary", phase)
        parsed_highlights: List[str] = []
        parsed: Dict[int, Dict[str, Any]] = {}
        last_error = ""
        try:
            parsed_highlights, parsed = parse_report(raw)
        except RuntimeError as e:
            last_error = str(e)
            print("AI 摘要解析失败，重试一次：%s；原文片段：%s" % (e, raw[:400].replace(chr(10), " ")), file=sys.stderr)
        missing = [g["index"] for g in uncached if g["index"] not in parsed]
        if missing:
            correction = (
                "上一次输出无效或缺少群 %s。请严格按要求的 JSON 结构重新输出，必须覆盖这些群：%s，并包含 highlights 与每个群的 points。"
                % ("、".join(str(i) for i in missing), "、".join(str(i) for i in missing)))
            retry_messages = list(messages) + [
                {"role": "assistant", "content": cut(raw or "", 2000)},
                {"role": "user", "content": correction},
            ]
            phase = time.monotonic()
            raw2 = call_llm(retry_messages, metrics=metrics, label="retry")
            _mark_phase(metrics, "llm_retry", phase)
            try:
                highlights2, parsed2 = parse_report(raw2)
                if parsed2:
                    parsed.update(parsed2)
                if highlights2:
                    parsed_highlights = highlights2
            except RuntimeError as e:
                last_error = str(e)
                print("AI 摘要重试仍不合格：%s；原文片段：%s" % (e, raw2[:400].replace(chr(10), " ")), file=sys.stderr)
            if not parsed:
                raise RuntimeError("AI 摘要连续两次无法解析：%s" % last_error)
        for group in uncached:
            data = parsed.get(group["index"]) or {}
            limit = total_points_limit(int(group.get("count") or 0))
            points = list(data.get("points") or [])[:limit]
            announcements = [str(x) for x in (data.get("announcements") or []) if str(x).strip()]
            if group.get("official"):
                announcements = announcements[:2] or [_fallback_announcement(e["text"]) for e in group["official"][-2:]]
            else:
                announcements = []
            group["announcements"] = announcements
            if not points:
                group["points"] = []
                group["note"] = "（AI 未返回该群摘要）"
            else:
                group["points"] = points
                new_entries[_cache_key(group, effective_model)] = {
                    "created_at": int(time.time()), "points": points, "announcements": announcements}
        top_highlights = parsed_highlights[:3]
        if top_highlights:
            new_entries[hl_key] = {"created_at": int(time.time()), "highlights": top_highlights}
    if new_entries and write_cache:
        cache.update(new_entries)
        if len(cache) > CACHE_MAX_ENTRIES:
            oldest = sorted(cache.items(), key=lambda kv: int((kv[1] or {}).get("created_at") or 0))
            for old_key, _ in oldest[: len(cache) - CACHE_MAX_ENTRIES]:
                cache.pop(old_key, None)
        save_cache(cache)
    elif pruned and write_cache:
        save_cache(cache)
    return top_highlights

def _extract_links(messages: List[Dict[str, Any]]) -> List[str]:
    urls: List[str] = []
    seen = set()
    for message in messages:
        if message.get("deleted") or message.get("msg_type") == "system":
            continue
        texts = [clean_content(str(message.get("msg_type") or ""), message.get("content"))]
        for reply in message.get("thread_replies") or []:
            if not reply.get("deleted") and reply.get("msg_type") != "system":
                texts.append(clean_content(str(reply.get("msg_type") or ""), reply.get("content")))
        for url in _LINK_RE.findall(" ".join(texts)):
            url = url.rstrip(").,，。；;]}>\"'")
            low = url.lower()
            if any(ext in low for ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp4", ".mp3", ".pdf")) or "img_v" in low or "file_v" in low:
                continue
            if url in seen:
                continue
            seen.add(url)
            urls.append(url)
    return urls


def _fetch_link_title(url: str, proxy: Optional[str] = None) -> str:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,*/*"})
        handlers = []
        if proxy:
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        opener = urllib.request.build_opener(*handlers)
        with opener.open(req, timeout=LINK_TIMEOUT) as resp:
            raw = resp.read(120000)
            ctype = str(resp.headers.get("Content-Type") or "").lower()
        if "html" not in ctype and b"<html" not in raw[:300].lower():
            return ""
        html = raw.decode("utf-8", "replace")
        match = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
        title = html_lib.unescape(re.sub(r"\s+", " ", match.group(1))).strip() if match else ""
        desc_match = re.search(r'<meta[^>]+(?:name|property)=["\'](?:og:)?description["\'][^>]+content=["\']([^"\']*)', html, re.I)
        if not desc_match:
            desc_match = re.search(r'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:name|property)=["\'](?:og:)?description["\']', html, re.I)
        desc = html_lib.unescape(re.sub(r"\s+", " ", desc_match.group(1))).strip() if desc_match else ""
        if title and desc:
            return cut(title, 50) + " — " + cut(desc, 60)
        return cut(title or desc, LINK_TITLE_MAX)
    except Exception:
        return ""


def enrich_link_titles(results: List[Dict[str, Any]]) -> None:
    jobs: List[Tuple[Dict[str, Any], str]] = []
    seen = set()
    for group in results:
        if group.get("error"):
            continue
        for url in (group.get("msg_urls") or [])[:LINK_MAX_PER_GROUP]:
            if url in seen:
                continue
            seen.add(url)
            jobs.append((group, url))
            if len(jobs) >= LINK_TOTAL_MAX:
                break
        if len(jobs) >= LINK_TOTAL_MAX:
            break
    if not jobs:
        return
    proxy = detect_proxy()
    with ThreadPoolExecutor(max_workers=6) as pool:
        infos = list(pool.map(lambda job: _fetch_link_title(job[1], proxy), jobs))
    rows_by_group: Dict[int, List[Any]] = {}
    for (group, url), info in zip(jobs, infos):
        if info:
            rows_by_group.setdefault(id(group), [group, []])[1].append("%s → %s" % (url, info))
    for group, rows in rows_by_group.values():
        group["link_info"] = rows


def _short_group_name(title: str) -> str:
    for sep in ("用户群", "用户交流群", "开发者交流群", "交流群", "开放平台"):
        if sep in title:
            head = title.split(sep, 1)[0].strip(" ｜|")
            if head:
                return head
    return cut(title.strip(), 12)


def _tag_config_path() -> Optional[Path]:
    configured = get("DIGEST_GROUPS_FILE")
    if not configured:
        return None
    path = Path(configured)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path


def fetch_tag_groups(feed_group_id: str) -> List[Dict[str, str]]:
    cmd = [
        lark_cli_path(), "im", "+feed-group-list-item", "--as", "user",
        "--feed-group-id", feed_group_id, "--page-all", "--format", "json",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=LARK_TIMEOUT, env=_lark_env())
    except subprocess.TimeoutExpired:
        raise RuntimeError("核对标签群超时") from None
    except OSError as e:
        raise RuntimeError("无法执行 lark-cli：%s" % e) from None
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "").strip()[:200])
    payload = _parse_json_output(proc.stdout)
    if not payload.get("ok"):
        error = payload.get("error")
        detail = error.get("message") if isinstance(error, dict) else str(error or "未知错误")
        raise RuntimeError("读取标签群失败：%s" % str(detail)[:200])
    rows = []
    for item in (payload.get("data") or {}).get("items") or []:
        if item.get("feed_type") not in (None, "chat"):
            continue
        chat_id = str(item.get("feed_id") or item.get("chat_id") or "")
        title = str(item.get("chat_name") or item.get("name") or chat_id)
        if chat_id:
            rows.append({"chat_id": chat_id, "title": title})
    return rows


def sync_tag_groups(write: bool = True) -> Tuple[List[Dict[str, Any]], List[str]]:
    specs = group_specs()
    path = _tag_config_path()
    if path is None:
        return specs, []
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return specs, []
    feed_group_id = str(config.get("feed_group_id") or "")
    if not feed_group_id:
        return specs, []
    tag_rows = fetch_tag_groups(feed_group_id)
    tag_ids = [row["chat_id"] for row in tag_rows]
    if not tag_ids:
        return specs, []
    tag_id_set = set(tag_ids)
    existing = {spec["chat_id"]: spec for spec in specs}
    added = [row for row in tag_rows if row["chat_id"] not in existing]
    removed = [spec for spec in specs if spec["chat_id"] not in tag_id_set]
    changes: List[str] = []
    if added:
        changes.append("新增群：" + "、".join(row["title"] for row in added))
    if removed:
        changes.append("移除群：" + "、".join(spec["name"] for spec in removed))
    if not changes:
        return specs, []
    new_groups = []
    for row in tag_rows:
        cid = row["chat_id"]
        if cid in existing:
            spec = existing[cid]
            new_groups.append({"name": spec["name"], "title": spec["title"], "chat_id": cid,
                               "official_senders": spec.get("official_senders", [])})
        else:
            new_groups.append({"name": _short_group_name(row["title"]), "title": row["title"],
                               "chat_id": cid, "official_senders": []})
    if write:
        config["groups"] = new_groups
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
        return group_specs(), changes
    return new_groups, changes


def send_placeholder_card(now: datetime) -> str:
    chat_id = (get("DIGEST_PUSH_CHAT_ID") or "").strip()
    if not chat_id:
        return ""
    identity = get("DIGEST_PUSH_AS", "user") or "user"
    card = normalize_payload(build_placeholder_card(now))
    cmd = [lark_cli_path(), "im", "+messages-send", "--as", identity, "--chat-id", chat_id,
           "--msg-type", "interactive", "--content", "-"]
    proc = subprocess.run(cmd, input=json.dumps(card, ensure_ascii=False), capture_output=True,
                          text=True, timeout=30, env=_lark_env())
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "发送失败").strip()[:200])
    payload = _parse_json_output(proc.stdout)
    if not payload.get("ok"):
        raise RuntimeError("占位卡发送失败：%s" % json.dumps(payload.get("error"), ensure_ascii=False)[:200])
    return str((payload.get("data") or {}).get("message_id") or "")


def update_placeholder_card(message_id: str, card: Dict[str, Any]) -> None:
    identity = get("DIGEST_PUSH_AS", "user") or "user"
    body = json.dumps({"content": json.dumps(normalize_payload(card), ensure_ascii=False)}, ensure_ascii=False)
    cmd = [lark_cli_path(), "api", "PATCH", "/open-apis/im/v1/messages/" + message_id,
           "--as", identity, "--data", "-"]
    proc = subprocess.run(cmd, input=body, capture_output=True, text=True, timeout=30, env=_lark_env())
    payload = _parse_json_output(proc.stdout) if proc.returncode == 0 else {}
    if proc.returncode != 0 or not payload.get("ok"):
        raise RuntimeError((proc.stderr or proc.stdout or "更新失败").strip()[:200])


def record_success(now: datetime) -> None:
    try:
        with state.locked():
            data = state.load()
            data[LAST_SUCCESS_KEY] = {"at": int(time.time()), "iso": now.isoformat(timespec="seconds"),
                                      "date": now.strftime("%Y-%m-%d")}
            state.save(data)
    except OSError as e:
        print("记录日报成功状态失败：%s" % e, file=sys.stderr)


def sync_groups() -> int:
    """手动按标签核对并更新 groupdigest.json（自动同步默认已关闭）。"""
    lark_cli_preflight(require_user=True)
    specs, changes = sync_tag_groups(write=True)
    if changes:
        text = "；".join(changes)
        print("标签群配置已更新：" + text)
        send_alert("日报群配置已按标签更新：" + text)
    else:
        print("标签群配置与当前一致，无需更新（%d 个群）" % len(specs))
    return 0


def check_config() -> int:
    problems: List[str] = []
    print("coding plan 日报配置检查：")
    try:
        specs = group_specs()
        print("  ✓ 群配置：%d 个群（%s）" % (len(specs), "、".join(s["name"] for s in specs)))
    except Exception as e:
        problems.append(str(e))
    try:
        print("  ✓ 时间窗口：%d 小时" % window_hours())
    except Exception as e:
        problems.append(str(e))
    try:
        base, _key, model = _llm_settings()
        print("  ✓ 摘要模型：%s @ %s（API Key 已配置）" % (model, base))
    except Exception as e:
        problems.append(str(e))
    try:
        print("  ✓ lark-cli：%s" % lark_cli_path())
    except Exception as e:
        problems.append(str(e))
    else:
        try:
            lark_cli_preflight(require_user=True)
            print("  ✓ lark-cli 凭证：用户身份可用")
        except Exception as e:
            problems.append(str(e))
    if get("FEISHU_WEBHOOK") or get("DIGEST_PUSH_CHAT_ID"):
        print("  ✓ 推送目标：%s" % ("占位卡+更新（chat_id）" if get("DIGEST_PUSH_CHAT_ID") else "Webhook"))
    else:
        problems.append("没有配置 FEISHU_WEBHOOK 或 DIGEST_PUSH_CHAT_ID，无法推送")
    print("  ✓ 告警接收人：%s" % ("已配置" if get("DIGEST_ALERT_OPEN_ID", DEFAULT_ALERT_OPEN_ID) else "未配置"))
    for problem in problems:
        print("  ✗ " + problem, file=sys.stderr)
    if problems:
        print("配置检查未通过：%d 项问题" % len(problems))
        return 2
    print("配置检查通过")
    return 0


def _fetch_group(chat_id: str, start: datetime, end: datetime,
                 write_cache: bool = True) -> Tuple[List[Dict[str, Any]], str]:
    try:
        return fetch_messages(chat_id, start, end, write_cache=write_cache), ""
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


def collect(now: datetime, start: datetime,
            metrics: Optional[Dict[str, Any]] = None,
            write_cache: bool = True) -> List[Dict[str, Any]]:
    specs = group_specs()
    phase = time.monotonic()
    with ThreadPoolExecutor(max_workers=len(specs)) as pool:
        fetched = list(pool.map(
            lambda spec: _fetch_group(spec["chat_id"], start, now, write_cache), specs))
    _mark_phase(metrics, "fetch", phase)
    phase = time.monotonic()
    results: List[Dict[str, Any]] = []
    for index, (spec, (messages, error)) in enumerate(zip(specs, fetched)):
        group: Dict[str, Any] = {
            "index": index, "name": spec["name"], "title": spec["title"], "count": 0,
            "points": [], "announcements": [], "note": "", "official": [], "stats": "",
            "transcript": "", "prompt_text": "", "source_text": "", "all_lines": [],
            "link_info": [], "msg_urls": [], "promo_filtered": 0,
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
        group["promo_filtered"] = _count_promo(live, official_senders)
        group["msg_urls"] = _extract_links(live)
        lines = group_lines(live, official_senders)
        group["all_lines"] = lines
        group["raw_chars"] = sum(len(text) + 1 for text, _prio in lines)
        group["source_text"] = "\n".join(text for text, _prio in lines)
        group["stats"] = group_stats(live)
        group["official"] = extract_official(live, official_senders)
        results.append(group)
    _allocate_budgets(results)
    _mark_phase(metrics, "process", phase)
    return results


def sort_results(results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按消息数从多到少排序，数量相同保持原顺序。"""
    return sorted(results, key=lambda r: (-int(r.get("count") or 0), int(r.get("index") or 0)))


def _build_metrics(results: List[Dict[str, Any]], metrics: Dict[str, Any], started: float) -> None:
    groups = {}
    for group in results:
        groups[group["name"]] = {
            "count": group.get("count", 0), "lines": group.get("lines_total", 0),
            "kept": group.get("lines_kept", 0), "omitted": group.get("lines_omitted", 0),
            "raw_chars": group.get("raw_chars", 0), "budget": group.get("budget", 0),
            "promo_filtered": group.get("promo_filtered", 0),
            "compressed": bool(group.get("compressed")), "cached": bool(group.get("cached")),
            "official": len(group.get("official") or []), "links": len(group.get("link_info") or []),
            "points": len(group.get("points") or []), "error": bool(group.get("error")),
        }
    metrics["groups"] = groups
    metrics["duration_ms"] = int((time.time() - started) * 1000)
    phases = metrics.get("phases") if isinstance(metrics.get("phases"), dict) else {}
    metrics["unaccounted_ms"] = max(0, metrics["duration_ms"] - sum(int(v) for v in phases.values()))


def _autosync_enabled() -> bool:
    # 默认关闭：自动改写受版本控制的 groupdigest.json 会让工作区变脏；
    # 需要自动同步时显式设 DIGEST_GROUP_AUTOSYNC=1，或手动运行 groupdigest --sync-groups
    value = (get("DIGEST_GROUP_AUTOSYNC", "0") or "0").strip().lower()
    return value not in ("0", "false", "no", "off")


def _run(dry_run: bool) -> int:
    started = time.time()
    now = now_beijing()
    start = now - timedelta(hours=window_hours())
    metrics: Dict[str, Any] = {
        "started_at": now.isoformat(timespec="seconds"),
        "window_hours": window_hours(), "llm_calls": [],
    }
    if not dry_run:
        phase = time.monotonic()
        lark_cli_preflight(require_user=True)
        _mark_phase(metrics, "preflight", phase)
    tag_changes: List[str] = []
    if _autosync_enabled():
        phase = time.monotonic()
        try:
            _specs, tag_changes = sync_tag_groups(write=not dry_run)
        except Exception as e:
            print("标签群核对失败（继续使用现有配置）：%s" % e, file=sys.stderr)
            tag_changes = []
        _mark_phase(metrics, "autosync", phase)
    if tag_changes:
        metrics["tag_changes"] = tag_changes
        print("标签群配置变化：%s" % "；".join(tag_changes), file=sys.stderr)
        if not dry_run:
            send_alert("日报群配置已按标签更新：" + "；".join(tag_changes))
    placeholder_id = ""
    if not dry_run and (get("DIGEST_PUSH_CHAT_ID") or "").strip():
        phase = time.monotonic()
        try:
            placeholder_id = send_placeholder_card(now)
        except Exception as e:
            print("占位卡发送失败，改为直接推送最终卡片：%s" % e, file=sys.stderr)
        _mark_phase(metrics, "placeholder", phase)
    try:
        return _deliver(now, start, dry_run, metrics, placeholder_id, started)
    except Exception as e:
        if placeholder_id and not dry_run:
            try:
                update_placeholder_card(placeholder_id, build_error_card(now, cut(str(e), 200)))
                print("已把占位卡更新为失败提示", file=sys.stderr)
            except Exception as update_error:
                print("占位卡更新为失败卡片也失败：%s" % update_error, file=sys.stderr)
        raise


def _deliver(now: datetime, start: datetime, dry_run: bool, metrics: Dict[str, Any],
             placeholder_id: str, started: float) -> int:
    results = collect(now, start, metrics=metrics, write_cache=not dry_run)
    failed = [r for r in results if r.get("error")]
    if len(failed) == len(results):
        raise RuntimeError("%d 个群的消息都读取失败，无法生成摘要" % len(results))
    phase = time.monotonic()
    enrich_link_titles(results)
    _mark_phase(metrics, "enrich_links", phase)
    top_highlights = summarize(results, start, now, write_cache=not dry_run, metrics=metrics) or []
    results = sort_results(results)
    metrics["estimated_list_cost_usd"] = round(
        sum(float(call.get("list_cost_usd") or 0) for call in metrics.get("llm_calls") or []), 6)
    if dry_run:
        _build_metrics(results, metrics, started)
        print("[dry-run] 只打印预览, 不发送")
        print(preview(results, now, start, top_highlights))
        print("metrics: " + json.dumps(metrics, ensure_ascii=False))
        return 1 if failed else 0
    card = build_card(results, now, start, top_highlights)
    if len(json.dumps(card, ensure_ascii=False).encode("utf-8")) > CARD_BYTES_LIMIT:
        raise RuntimeError("卡片超过飞书大小限制")
    phase = time.monotonic()
    sent = False
    if placeholder_id:
        try:
            update_placeholder_card(placeholder_id, card)
            sent = True
        except Exception as e:
            print("占位卡更新失败，改为 Webhook 推送最终卡片：%s" % e, file=sys.stderr)
    if not sent:
        feishu.send_card(card, build_fallback_text(results, now, start, top_highlights))
    _mark_phase(metrics, "push", phase)
    if failed:
        phase = time.monotonic()
        send_alert("日报已推送，但以下群读取失败：" + "、".join(r["name"] for r in failed))
        _mark_phase(metrics, "alert", phase)
    phase = time.monotonic()
    record_success(now)
    _mark_phase(metrics, "record", phase)
    _build_metrics(results, metrics, started)
    total = sum(int(r.get("count") or 0) for r in results)
    print("已推送 coding plan 日报：%d 个群，共 %d 条消息%s" % (
        len(results), total, ("，%d 个群读取失败" % len(failed)) if failed else ""))
    print("metrics: " + json.dumps(metrics, ensure_ascii=False))
    return 1 if failed else 0


def run(dry_run: bool = False) -> int:
    try:
        return _run(dry_run)
    except Exception as e:
        if not dry_run:
            send_alert("本次日报未推送：%s" % cut(str(e), 300))
        raise
