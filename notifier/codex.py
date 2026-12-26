"""检查 Codex 是否重置：读取 AIHOT 的 Codex 额度重置监控接口。

数据源是 AIHOT 的公开只读接口（匿名、无需 API Key；必须带 Accept-Encoding: gzip）：
    https://aihot.news/api/v1/codex-resets/recent
监控页面：https://aihot.news/codex-reset（页面不面向程序，程序只看上面的 JSON 接口）
"""

from __future__ import annotations

import gzip
import json
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from . import feishu, state
from .config import BEIJING, md_escape, now_beijing
from .util import cut

AIHOT_CODEX_RESET_URL = "https://aihot.news/api/v1/codex-resets/recent"
AIHOT_MONITOR_URL = "https://aihot.news/codex-reset"
AIHOT_UA = "aihot-api/2.0.0"
AIHOT_TIMEOUT = 20
# 只看最近 24h 的事件更新，抓取中断恢复后也不把过期动态当成新消息推送。
RECENT_WINDOW = timedelta(hours=24)
KIND_LABELS = {
    "completed": "已完成重置",
    "scheduled": "重置排期/预告",
    "general": "重置相关",
}
KIND_TITLES = {
    "completed": "Codex 重置了",
    "scheduled": "Codex 重置",
    "general": "Codex 重置动态",
}
KIND_TEMPLATES = {
    "completed": "green",
    "scheduled": "orange",
    "general": "blue",
}


@dataclass
class Signal:
    event_id: str
    post_id: str
    created: datetime
    title: str
    text: str
    url: str
    kind: str
    label: str = ""
    schedule: str = ""
    scope: str = ""

    @property
    def key(self) -> str:
        return "aihot:%s:%s" % (self.event_id, self.post_id)


def _parse_dt(value: Any) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=BEIJING)
    return parsed.astimezone(BEIJING)


def _retry_delay(value: Optional[str], attempt: int) -> float:
    try:
        delay = float(value) if value else 0.0
    except (TypeError, ValueError):
        delay = 0.0
    return min(30.0, max(delay, float(2 * attempt)))


def _fetch_json(url: str = AIHOT_CODEX_RESET_URL, timeout: int = AIHOT_TIMEOUT,
                retries: int = 3) -> Dict[str, Any]:
    last = ""
    for attempt in range(1, retries + 1):
        req = urllib.request.Request(url, headers={
            "User-Agent": AIHOT_UA,
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
        })
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                payload = json.loads(raw.decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                last = "HTTP %s" % e.code
                time.sleep(_retry_delay(e.headers.get("Retry-After") if e.headers else None, attempt))
                continue
            raise RuntimeError("AIHOT codex-reset 接口返回 HTTP %s" % e.code) from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            last = str(e)
            if attempt < retries:
                time.sleep(2 * attempt)
                continue
            raise RuntimeError("读取 AIHOT codex-reset 接口失败：%s" % last) from None
        if not isinstance(payload, dict):
            raise RuntimeError("AIHOT codex-reset 接口返回格式异常")
        return payload
    raise RuntimeError("读取 AIHOT codex-reset 接口失败：%s" % last)


def _kind_for(event: Dict[str, Any]) -> str:
    status = str(event.get("status") or "")
    presentation = event.get("presentation") if isinstance(event.get("presentation"), dict) else {}
    pstatus = str(presentation.get("status") or "")
    if status == "confirmed" or pstatus in ("confirmed", "likely_completed"):
        return "completed"
    if status == "announced" or pstatus in ("announced", "in_progress"):
        return "scheduled"
    return "general"


def _latest_post(event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    best: Optional[Dict[str, Any]] = None
    best_at: Optional[datetime] = None
    for post in event.get("posts") or []:
        if not isinstance(post, dict) or not post.get("id"):
            continue
        created = _parse_dt(post.get("publishedAt"))
        if created is None:
            continue
        if best_at is None or created > best_at:
            best, best_at = post, created
    return best


def parse_events(payload: Dict[str, Any]) -> List[Signal]:
    """把 AIHOT 的 events 快照转成重置信号；每个事件以最新一条来源帖作为去重键。"""
    events = payload.get("events") if isinstance(payload, dict) else None
    if not isinstance(events, list):
        raise RuntimeError("AIHOT 接口返回格式异常：缺少 events")
    signals: List[Signal] = []
    for event in events:
        if not isinstance(event, dict):
            continue
        event_id = str(event.get("id") or "").strip()
        if not event_id:
            continue
        latest = _latest_post(event)
        if latest is not None:
            post_id = str(latest.get("id"))
            created = _parse_dt(latest.get("publishedAt"))
            text = str(latest.get("text") or latest.get("originalText") or "")
            url = str(latest.get("url") or event.get("url") or AIHOT_MONITOR_URL)
        else:
            created = _parse_dt(event.get("updatedAt")) or _parse_dt(event.get("createdAt"))
            post_id = str(event.get("updatedAt") or event.get("createdAt") or "event")
            text = str(event.get("title") or "")
            url = str(event.get("url") or AIHOT_MONITOR_URL)
        if created is None:
            continue
        presentation = event.get("presentation") if isinstance(event.get("presentation"), dict) else {}
        schedule = event.get("schedule") if isinstance(event.get("schedule"), dict) else {}
        scope = (presentation.get("audienceZh") or presentation.get("scopeLabel")
                 or event.get("scope") or "")
        signals.append(Signal(
            event_id=event_id,
            post_id=post_id,
            created=created,
            title=str(event.get("title") or ""),
            text=text,
            url=url,
            kind=_kind_for(event),
            label=str(event.get("displayLabel") or event.get("label") or ""),
            schedule=str(schedule.get("label") or ""),
            scope=str(scope),
        ))
    signals.sort(key=lambda signal: signal.created, reverse=True)
    # 同一来源帖可能被 AIHOT 拆成多条 event_id 不同的事件，按帖子去重，避免重复推送。
    unique: List[Signal] = []
    seen_posts = set()
    for signal in signals:
        if signal.post_id in seen_posts:
            continue
        seen_posts.add(signal.post_id)
        unique.append(signal)
    return unique


def _seen_signal(signal: Signal, seen: set) -> bool:
    """同一来源帖换了一个 event_id 再次出现时，仍按帖子 ID 视为已发送。"""
    if signal.key in seen:
        return True
    suffix = ":" + signal.post_id
    return any(key.startswith("aihot:") and key.endswith(suffix) for key in seen)


def fetch_signals() -> List[Signal]:
    payload = _fetch_json()
    monitor = payload.get("monitor") if isinstance(payload.get("monitor"), dict) else {}
    status = str(monitor.get("status") or "")
    if status and status not in ("healthy", "unknown"):
        print("Codex：AIHOT 监控状态为 %s，数据可能延迟" % status, file=sys.stderr)
    return parse_events(payload)


def _excerpt(text: str, limit: int = 700) -> str:
    return cut(text.strip(), limit)


def _signal_card(signal: Signal) -> Dict:
    elements = [feishu.md(
        "**判断**\n%s（来自 AIHOT 额度重置监控）" % KIND_LABELS[signal.kind]
    )]
    if signal.title:
        elements.append(feishu.md("**事件**\n%s" % md_escape(signal.title)))
    if signal.schedule:
        elements.append(feishu.md("**时间**\n%s" % md_escape(signal.schedule)))
    if signal.scope:
        elements.append(feishu.md("**范围**\n%s" % md_escape(signal.scope)))
    if signal.text:
        elements.append(feishu.md("**内容**\n" + md_escape(_excerpt(signal.text))))
    elements.append(feishu.md(
        feishu.link("查看原帖", signal.url) + " · " + feishu.link("AIHOT 监控页", AIHOT_MONITOR_URL)
    ))
    subtitle = "%s · %s" % (
        cut(signal.title or signal.label or "Codex 重置", 24),
        signal.created.strftime("%m-%d %H:%M"),
    )
    return feishu.make_card(KIND_TITLES[signal.kind], subtitle, KIND_TEMPLATES[signal.kind], elements)


def _signal_fallback(signal: Signal) -> str:
    lines = [KIND_TITLES[signal.kind]]
    if signal.title:
        lines.append("事件：" + signal.title)
    if signal.schedule:
        lines.append("时间：" + signal.schedule)
    if signal.scope:
        lines.append("范围：" + signal.scope)
    lines.append("发布时间：%s（北京时间）" % signal.created.strftime("%Y-%m-%d %H:%M"))
    lines.append("内容：" + _excerpt(signal.text))
    lines.append("原文：" + signal.url)
    lines.append("监控页：" + AIHOT_MONITOR_URL)
    return "\n".join(lines)


def _print_preview(signals: List[Signal]) -> None:
    print("Codex 重置信号（AIHOT 额度重置监控）：")
    if not signals:
        print("  没有识别到最近 24 小时的重置动态。")
        return
    for signal in signals:
        print(
            "  %s [%s] %s"
            % (
                signal.created.strftime("%Y-%m-%d %H:%M"),
                KIND_LABELS[signal.kind],
                _excerpt(signal.title or signal.text, 180).replace("\n", " "),
            )
        )
        print("    " + signal.url)


def run(dry_run: bool = False, force: bool = False) -> int:
    with state.locked():
        return _run(dry_run=dry_run, force=force)


def _run(dry_run: bool = False, force: bool = False) -> int:
    now = now_beijing()
    cutoff = now - RECENT_WINDOW
    signals = [signal for signal in fetch_signals() if signal.created >= cutoff]
    _print_preview(signals)

    st = state.load()
    cx = st.setdefault("codex", {})
    seen = set(cx.get("seen_ids") or [])
    baseline_done = bool(cx.get("baseline_done"))

    if dry_run:
        if not baseline_done and not force:
            print(
                "[dry-run] 首次运行只记录当前 %d 条动态作为基线，不发送消息。"
                % len(signals)
            )
            return 0
        new_signals = [signal for signal in signals if not _seen_signal(signal, seen)]
        if force:
            new_signals = signals
        if not new_signals:
            print("[dry-run] 没有新的重置动态，不会发送。")
        else:
            print("[dry-run] 将发送 %d 条消息：" % min(len(new_signals), 2))
            for signal in new_signals[:2]:
                print(
                    "  - %s %s %s"
                    % (
                        signal.created.strftime("%m-%d %H:%M"),
                        signal.title or signal.label,
                        KIND_LABELS[signal.kind],
                    )
                )
                print("    " + _excerpt(signal.text, 200).replace("\n", " "))
        return 0

    if not baseline_done:
        # 第一次运行只记录基线：没有重置信息就不发消息。
        cx["baseline_done"] = True
        seen |= {signal.key for signal in signals}
        cx["seen_ids"] = sorted(seen)[-500:]
        if not force:
            cx["last_check"] = now.isoformat()
            state.save(st)
            print("Codex：已记录基线（%d 条现有动态），不发送消息。" % len(signals))
            return 0

    new_signals = [signal for signal in signals if not _seen_signal(signal, seen)]
    if force:
        new_signals = signals[:2]
    if not new_signals:
        cx["baseline_done"] = True
        cx["last_check"] = now.isoformat()
        state.save(st)
        print("Codex：没有新的重置动态，不发送消息。")
        return 0

    for signal in new_signals[:2]:
        feishu.send_card(_signal_card(signal), _signal_fallback(signal))
        seen.add(signal.key)
        cx["seen_ids"] = sorted(seen)[-500:]
        cx["baseline_done"] = True
        cx["last_check"] = now.isoformat()
        state.save(st)
        print("Codex：已发送 %s（%s）" % (signal.title or signal.label, signal.key))
    return 0
