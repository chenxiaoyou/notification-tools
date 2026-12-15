"""每天 23:00 的学习任务提醒。"""

from __future__ import annotations

from datetime import datetime

from . import feishu, state
from .config import BEIJING, WEEKDAYS, now_beijing


def build(now: datetime):
    date_text = "%s 周%s" % (now.strftime("%Y-%m-%d"), WEEKDAYS[now.weekday()])
    elements = [
        feishu.md("**今天的学习任务**"),
        feishu.md("☐ 提交最新代码\n☐ 更新今日进度"),
        feishu.note("把今天的学习代码提交掉，顺手记录今天学了什么、明天从哪继续。"),
    ]
    card = feishu.make_card("23:00 学习任务提醒", date_text, "blue", elements)
    fallback = (
        "23:00 学习任务提醒（%s）\n"
        "1. 提交最新代码\n"
        "2. 更新今日进度\n"
        "把今天的学习代码提交掉，顺手记录今天学了什么、明天从哪继续。" % date_text
    )
    return card, fallback, date_text


def _recently_sent(st, now: datetime) -> bool:
    last = (st.get("reminder") or {}).get("last_sent_at")
    if not last:
        return False
    try:
        sent = datetime.fromisoformat(last)
    except ValueError:
        return False
    if sent.tzinfo is None:
        sent = sent.replace(tzinfo=BEIJING)
    return abs((now - sent).total_seconds()) < 600


def run(dry_run: bool = False, force: bool = False) -> int:
    with state.locked():
        return _run(dry_run=dry_run, force=force)


def _run(dry_run: bool = False, force: bool = False) -> int:
    now = now_beijing()
    st = state.load()
    if not force and _recently_sent(st, now):
        print("Reminder：10 分钟内已经发过，跳过。")
        return 0
    card, fallback, date_text = build(now)
    if dry_run:
        print("[dry-run] 将发送：")
        print(fallback)
        return 0
    feishu.send_card(card, fallback)
    st.setdefault("reminder", {})["last_sent_at"] = now.isoformat()
    state.save(st)
    print("Reminder：已发送 %s 的学习任务提醒。" % date_text)
    return 0
