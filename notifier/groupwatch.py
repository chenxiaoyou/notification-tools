"""群聊关键词即时提醒：定时检查 groupdigest.json 里的群最近消息，命中关注关键词就推送短提醒卡。"""
from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from . import feishu, groupdigest, state
from .config import get, md_escape, now_beijing

WINDOW_MINUTES = 130  # 每小时运行一次；窗口覆盖上一次失败（约 2 个周期 + 余量）
STATE_KEY = "groupwatch"
SEEN_TTL_HOURS = 72  # 已看过的消息/回复按时间保留，避免高流量群挤出后重复提醒
SEEN_MAX = 50000
MAX_HITS = 8
GROUP_LOOKBACK_DAYS = 7  # 某群断档后最多回补 7 天
DEFAULT_KEYWORDS = (
    "重置", "降价", "涨价", "新模型", "发布", "上线", "赠金", "免费额度", "限时", "恢复", "故障", "宕机",
)

# 这几个词太宽泛（"发布节奏"、"上线比国内晚"、管理员提示里的"恢复"），
# 需要同时出现发布/可用/服务语境才算命中；可用 GROUPWATCH_SMART_MATCH=0 关闭。
BROAD_KEYWORD_CONTEXT = {
    "发布": (
        "模型", "版本", "功能", "更新", "推出", "全新", "开放", "公测", "预览", "正式",
        "api", "sdk", "插件", "工具", "价格", "套餐", "活动", "公告",
        "k1", "k2", "k3", "m4", "m5", "glm", "gpt", "claude", "codex", "kimi", "minimax",
        "deepseek", "flash", "pro", "max",
    ),
    "上线": (
        "模型", "版本", "功能", "更新", "推出", "开放", "正式", "公测", "预览", "可用",
        "api", "sdk", "插件", "活动", "公告",
        "k1", "k2", "k3", "m4", "m5", "glm", "gpt", "claude", "codex", "kimi", "minimax",
        "deepseek", "flash", "pro", "max",
    ),
    "恢复": ("服务", "额度", "访问", "正常", "故障", "宕机", "可用", "系统", "api", "已恢复", "恢复时间", "恢复使用"),
}
BROAD_KEYWORD_NOISE = {
    "发布": ("发布节奏", "发布时间", "发布计划"),
    "上线": ("上线时间", "什么时候上线", "何时上线"),
}


def watch_keywords() -> List[str]:
    env = get("GROUPWATCH_KEYWORDS")
    if env:
        values = [item.strip() for item in env.replace("，", ",").split(",") if item.strip()]
        if values:
            return values
    path = groupdigest._tag_config_path()
    if path is not None:
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
            values = [str(item).strip() for item in config.get("watch_keywords") or [] if str(item).strip()]
            if values:
                return values
        except (OSError, ValueError):
            pass
    return list(DEFAULT_KEYWORDS)


def watch_excludes() -> List[str]:
    env = get("GROUPWATCH_EXCLUDE")
    if env:
        return [item.strip() for item in env.replace("，", ",").split(",") if item.strip()]
    path = groupdigest._tag_config_path()
    if path is not None:
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
            values = [str(item).strip() for item in config.get("watch_exclude_keywords") or []
                      if str(item).strip()]
            if values:
                return values
        except (OSError, ValueError):
            pass
    return []


def _smart_match_enabled() -> bool:
    value = (get("GROUPWATCH_SMART_MATCH", "1") or "1").strip().lower()
    return value not in ("0", "false", "no", "off")


def _keyword_hits(content: str, keywords: List[str]) -> List[str]:
    lowered = content.lower()
    smart = _smart_match_enabled()
    found: List[str] = []
    for kw in keywords:
        if kw not in content:
            continue
        if smart:
            contexts = BROAD_KEYWORD_CONTEXT.get(kw)
            if contexts:
                noise = BROAD_KEYWORD_NOISE.get(kw, ())
                if any(phrase in content for phrase in noise):
                    continue
                if not any(word in lowered for word in contexts):
                    continue
        found.append(kw)
    return found


def _reply_key(mid: str, rid: str, index: int) -> str:
    """回复的去重键：父消息有 id 用 父:r:回复，父无 id 时退回 r:回复 id。"""
    if rid:
        return ("%s:r:%s" % (mid, rid)) if mid else ("r:%s" % rid)
    return ("%s:r:%d" % (mid, index)) if mid else ""


def _message_keys(message: Dict[str, Any]) -> List[str]:
    """一条主消息及其回复各自的去重键：主消息用 message_id，回复用 _reply_key。"""
    if message.get("deleted") or message.get("msg_type") == "system":
        return []
    mid = str(message.get("message_id") or "")
    keys = [mid] if mid else []
    for index, reply in enumerate(message.get("thread_replies") or []):
        if reply.get("deleted") or reply.get("msg_type") == "system":
            continue
        key = _reply_key(mid, str(reply.get("message_id") or ""), index)
        if key:
            keys.append(key)
    return keys


def _iter_items(message: Dict[str, Any]):
    """依次产出主消息与回复及其去重键，便于回复独立去重（父消息看过不再漏新回复）。"""
    if message.get("deleted") or message.get("msg_type") == "system":
        return
    mid = str(message.get("message_id") or "")
    yield message, mid
    for index, reply in enumerate(message.get("thread_replies") or []):
        if reply.get("deleted") or reply.get("msg_type") == "system":
            continue
        yield reply, _reply_key(mid, str(reply.get("message_id") or ""), index)


def _load_state() -> Dict[str, Any]:
    data = state.load().get(STATE_KEY)
    return data if isinstance(data, dict) else {}


def _save_state(data: Dict[str, Any]) -> None:
    with state.locked():
        all_data = state.load()
        all_data[STATE_KEY] = data
        state.save(all_data)


def _seen_map(saved: Dict[str, Any], now_ts: float) -> Dict[str, float]:
    """读取 seen（key -> epoch）；兼容旧的 seen_ids 列表（视为当前时间新记录）。"""
    raw = saved.get("seen")
    if isinstance(raw, dict):
        out: Dict[str, float] = {}
        for key, value in raw.items():
            try:
                out[str(key)] = float(value)
            except (TypeError, ValueError):
                out[str(key)] = now_ts
        return out
    ids = saved.get("seen_ids") or []
    return {str(key): now_ts for key in ids if str(key)}


def _prune_seen(seen: Dict[str, float], now_ts: float) -> Dict[str, float]:
    cutoff = now_ts - SEEN_TTL_HOURS * 3600
    pruned = {key: ts for key, ts in seen.items() if ts >= cutoff}
    if len(pruned) > SEEN_MAX:
        kept = sorted(pruned.items(), key=lambda pair: pair[1])[-SEEN_MAX:]
        pruned = dict(kept)
    return pruned


def _collect_hits(results: List[Dict[str, Any]], keywords: List[str], seen: set,
                  excludes: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    hits: List[Dict[str, Any]] = []
    excludes = excludes or []
    for group in results:
        if group.get("error"):
            continue
        for message in group.get("messages") or []:
            for item, key in _iter_items(message):
                if key and key in seen:
                    continue
                content = groupdigest.clean_content(str(item.get("msg_type") or ""), item.get("content"))
                if not content:
                    continue
                if any(word in content for word in excludes):
                    continue
                found = _keyword_hits(content, keywords)
                if not found:
                    continue
                hits.append({
                    "group": group["name"],
                    "time": groupdigest._stamp(item.get("create_time")),
                    "sender": groupdigest._sender_name(item),
                    "content": groupdigest.cut(content, 80),
                    "keywords": found,
                })
    return hits


def build_card(hits: List[Dict[str, Any]], now, extra: int = 0):
    rows = [
        "• [%s] %s %s: %s <font color='grey'>（%s）</font>" % (
            md_escape(hit["group"]), md_escape(hit["time"]), md_escape(hit["sender"]),
            md_escape(hit["content"]), md_escape("、".join(hit["keywords"])),
        )
        for hit in hits
    ]
    note_text = "来自 coding plan 群的关键词监控"
    if extra > 0:
        note_text += "；另有 %d 条命中未展示（已记录，不再重复提醒）" % extra
    card = feishu.make_card(
        "群关键词提醒 · %s" % now.strftime("%m-%d %H:%M"),
        "命中 %d 条消息" % len(hits), "orange",
        [feishu.md("\n".join(rows)), feishu.note(note_text)],
    )
    plain = ["群关键词提醒 · %s" % now.strftime("%m-%d %H:%M")]
    for hit in hits:
        plain.append("• [%s] %s %s: %s（%s）" % (
            hit["group"], hit["time"], hit["sender"], hit["content"], "、".join(hit["keywords"])))
    return card, "\n".join(plain)


def _fetch_start(spec: Dict[str, Any], now, last_success: Dict[str, Any]):
    start = now - timedelta(minutes=WINDOW_MINUTES)
    prev = last_success.get(spec["chat_id"])
    if not prev:
        return start
    try:
        prev_dt = datetime.fromisoformat(str(prev))
    except ValueError:
        return start
    if prev_dt.tzinfo is None:
        prev_dt = prev_dt.replace(tzinfo=now.tzinfo)
    catchup = max(prev_dt - timedelta(minutes=10), now - timedelta(days=GROUP_LOOKBACK_DAYS))
    return min(start, catchup)


def run(dry_run: bool = False) -> int:
    now = now_beijing()
    specs = groupdigest.group_specs()
    saved = _load_state()
    last_success = saved.get("group_last_success")
    if not isinstance(last_success, dict):
        last_success = {}

    def fetch_one(spec):
        start = _fetch_start(spec, now, last_success)
        return groupdigest._fetch_group(spec["chat_id"], start, now)

    with ThreadPoolExecutor(max_workers=len(specs)) as pool:
        fetched = list(pool.map(lambda spec: (spec, fetch_one(spec)), specs))
    results: List[Dict[str, Any]] = []
    errors = 0
    for spec, (messages, error) in fetched:
        if error:
            errors += 1
            print("群「%s」读取失败：%s" % (spec["title"], error), file=sys.stderr)
        results.append({"chat_id": spec["chat_id"], "name": spec["name"], "title": spec["title"],
                        "messages": messages, "error": error})
    if errors == len(results):
        print("所有群读取失败，跳过本次关键词检查", file=sys.stderr)
        return 1
    keywords = watch_keywords()
    excludes = watch_excludes()
    now_ts = now.timestamp()
    seen_map = _seen_map(saved, now_ts)
    seen = set(seen_map)
    all_hits = _collect_hits(results, keywords, seen, excludes)
    hits = all_hits[:MAX_HITS]
    extra = max(0, len(all_hits) - len(hits))
    rc = 1 if errors else 0
    if dry_run:
        print("[dry-run] 关键词：%s" % "、".join(keywords))
        if excludes:
            print("[dry-run] 排除词：%s" % "、".join(excludes))
        if not hits:
            print("最近 %d 分钟没有命中关键词的消息" % WINDOW_MINUTES)
        for hit in hits:
            print("  [%s] %s %s: %s（%s）" % (
                hit["group"], hit["time"], hit["sender"], hit["content"], "、".join(hit["keywords"])))
        if extra:
            print("  另有 %d 条命中未展示" % extra)
        if errors:
            print("  %d 个群读取失败" % errors)
        return rc
    if hits:
        card, fallback = build_card(hits, now, extra=extra)
        feishu.send_card(card, fallback)
        print("已推送关键词提醒：展示 %d 条命中%s（%s）" % (
            len(hits), ("，另有 %d 条未展示" % extra) if extra else "",
            "、".join(sorted({kw for hit in hits for kw in hit["keywords"]}))))
    else:
        print("最近 %d 分钟没有命中关键词的消息" % WINDOW_MINUTES)
    # 只把读取成功的群记入 seen / group_last_success；失败的群不推进，下一轮按上次成功时间回补
    fetched_ids: List[str] = []
    new_last = dict(last_success)
    for result in results:
        if result.get("error"):
            continue
        for message in result.get("messages") or []:
            fetched_ids.extend(_message_keys(message))
        chat_id = str(result.get("chat_id") or "")
        if chat_id:
            new_last[chat_id] = now.isoformat(timespec="seconds")
    for key in fetched_ids:
        seen_map[key] = now_ts
    seen_map = _prune_seen(seen_map, now_ts)
    _save_state({
        "seen": seen_map,
        "seen_ids": list(seen_map),
        "last_run": now.isoformat(timespec="seconds"),
        "group_last_success": new_last,
    })
    if errors:
        print("关键词提醒已处理，但 %d 个群读取失败，下轮会自动回补" % errors, file=sys.stderr)
    return rc
