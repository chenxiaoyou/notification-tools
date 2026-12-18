"""发送一条测试消息，确认飞书 Webhook 配置正确。"""

from __future__ import annotations

from . import feishu
from .config import WEEKDAYS, now_beijing


def run(dry_run: bool = False) -> int:
    now = now_beijing()
    subtitle = "%s 周%s · %s" % (
        now.strftime("%Y-%m-%d"),
        WEEKDAYS[now.weekday()],
        now.strftime("%H:%M"),
    )
    elements = [
        feishu.md("这是一条测试消息。"),
        feishu.md(
            "**项目** notification-tools\n"
            "**任务** BYR 十大 / 智谱鸡蛋 / Codex 重置 / 全球热点日报 / 23:00 学习任务提醒"
        ),
        feishu.note("看到这条消息说明飞书群机器人的 Webhook 配置成功。"),
    ]
    card = feishu.make_card("飞书通知已连通", subtitle, "green", elements)
    fallback = "飞书通知已连通：notification-tools 测试消息（%s）" % subtitle
    if dry_run:
        print("[dry-run] 将发送测试消息：")
        print(fallback)
        return 0
    feishu.send_card(card, fallback)
    print("测试消息已发送，请到飞书群查看。")
    return 0
