"""群聊关键词即时提醒：定时检查 4 个群最近消息，命中关注关键词就推送短提醒卡。"""
from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any, Dict, List

from . import feishu, groupdigest, state
from .config import get, md_escape, now_beijing

WINDOW_MINUTES = 70
STATE_KEY = "groupwatch"
SEEN_MAX = 800
MAX_HITS = 8
DEFAULT_KEYWORDS = (
    "重置", "降价", "涨价", "新模型", "发布", "上线", "赠金", "免费额度", "限时", "恢复", "故障", "宕机",
)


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


def _load_state() -> Dict[str, Any]:
    data = state.load().get(STATE_KEY)
    return data if isinstance(data, dict) else {}


def _save_state(data: Dict[str, Any]) -> None:
    with state.locked():
        all_data = state.load()
        all_data[STATE_KEY] = data
        state.save(all_data)


def _collect_hits(results: List[Dict[str, Any]], keywords: List[str], seen: set) -> List[Dict[str, Any]]:
    hits: List[Dict[str, Any]] = []
    for group in results:
        if group.get("error"):
            continue
        for message in group.get("messages") or []:
            if message.get("deleted") or message.get("msg_type") == "system":
                continue
            mid = str(message.get("message_id") or "")
            if mid and mid in seen:
                continue
            items = [message] + [
                reply for reply in (message.get("thread_replies") or [])
                if not reply.get("deleted") and reply.get("msg_type") != "system"
            ]
            for item in items:
                content = groupdigest.clean_content(str(item.get("msg_type") or ""), item.get("content"))
                if not content:
                    continue
                found = [kw for kw in keywords if kw in content]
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


def build_card(hits: List[Dict[str, Any]], now):
    rows = [
        "• [%s] %s %s: %s <font color='grey'>（%s）</font>" % (
            md_escape(hit["group"]), md_escape(hit["time"]), md_escape(hit["sender"]),
            md_escape(hit["content"]), md_escape("、".join(hit["keywords"])),
        )
        for hit in hits
    ]
    card = feishu.make_card(
        "群关键词提醒 · %s" % now.strftime("%m-%d %H:%M"),
        "命中 %d 条消息" % len(hits), "orange",
        [feishu.md("\n".join(rows)), feishu.note("来自 coding plan 四个群的关键词监控")],
    )
    plain = ["群关键词提醒 · %s" % now.strftime("%m-%d %H:%M")]
    for hit in hits:
        plain.append("• [%s] %s %s: %s（%s）" % (
            hit["group"], hit["time"], hit["sender"], hit["content"], "、".join(hit["keywords"])))
    return card, "\n".join(plain)


def run(dry_run: bool = False) -> int:
    now = now_beijing()
    start = now - timedelta(minutes=WINDOW_MINUTES)
    specs = groupdigest.group_specs()
    with ThreadPoolExecutor(max_workers=len(specs)) as pool:
        fetched = list(pool.map(lambda spec: (spec, groupdigest._fetch_group(spec["chat_id"], start, now)), specs))
    results: List[Dict[str, Any]] = []
    errors = 0
    for spec, (messages, error) in fetched:
        if error:
            errors += 1
            print("群「%s」读取失败：%s" % (spec["title"], error), file=sys.stderr)
        results.append({"name": spec["name"], "title": spec["title"], "messages": messages, "error": error})
    if errors == len(results):
        print("所有群读取失败，跳过本次关键词检查", file=sys.stderr)
        return 1
    keywords = watch_keywords()
    saved = _load_state()
    seen = set(saved.get("seen_ids") or [])
    hits = _collect_hits(results, keywords, seen)[:MAX_HITS]
    if dry_run:
        print("[dry-run] 关键词：%s" % "、".join(keywords))
        if not hits:
            print("最近 %d 分钟没有命中关键词的消息" % WINDOW_MINUTES)
        for hit in hits:
            print("  [%s] %s %s: %s（%s）" % (
                hit["group"], hit["time"], hit["sender"], hit["content"], "、".join(hit["keywords"])))
        return 0
    if hits:
        card, fallback = build_card(hits, now)
        feishu.send_card(card, fallback)
        print("已推送关键词提醒：%d 条命中（%s）" % (
            len(hits), "、".join(sorted({kw for hit in hits for kw in hit["keywords"]}))))
    else:
        print("最近 %d 分钟没有命中关键词的消息" % WINDOW_MINUTES)
    fetched_ids = [
        str(message.get("message_id"))
        for result in results for message in (result["messages"] or [])
        if message.get("message_id")
    ]
    new_seen = list(dict.fromkeys((saved.get("seen_ids") or []) + fetched_ids))[-SEEN_MAX:]
    _save_state({
        "seen_ids": new_seen,
        "last_run": now.isoformat(timespec="seconds"),
    })
    return 0
