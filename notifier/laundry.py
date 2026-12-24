"""洗衣服提醒：每周一、三、五、日 21:00 推送。"""

from __future__ import annotations

from datetime import datetime
from typing import Dict, Tuple

from . import feishu
from .config import WEEKDAYS, now_beijing

TITLE = "🧺 该洗衣服了"
TEMPLATE = "blue"
MESSAGE = "⏰ 到点啦，把攒的衣服洗上吧 🧺"
FALLBACK = "⏰ 到点啦：该洗衣服了 🧺"


def build_card(now: datetime) -> Tuple[Dict, str, str]:
    subtitle = "%s 周%s · %s" % (
        now.strftime("%Y-%m-%d"),
        WEEKDAYS[now.weekday()],
        now.strftime("%H:%M"),
    )
    elements = [
        feishu.md(MESSAGE),
        feishu.note("洗衣服提醒 · 每周一、三、五、日 21:00"),
    ]
    card = feishu.make_card(TITLE, subtitle, TEMPLATE, elements)
    return card, FALLBACK, subtitle


def run(dry_run: bool = False) -> int:
    now = now_beijing()
    card, fallback, subtitle = build_card(now)
    if dry_run:
        print("[dry-run] 将发送：")
        print(fallback)
        return 0
    feishu.send_card(card, fallback)
    print("Laundry：已发送 %s 的洗衣服提醒。" % subtitle)
    return 0
