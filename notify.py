#!/usr/bin/env python3
"""notification-tools 命令入口。

用法:
    python3 notify.py byr [--dry-run]
    python3 notify.py aihot [--dry-run]
    python3 notify.py stocks [--dry-run]
    python3 notify.py zcode [--dry-run] [--force]
    python3 notify.py codex [--dry-run] [--force]
    python3 notify.py remind [start|end] [--dry-run] [--force]
    python3 notify.py hot [--dry-run] [--force]
    python3 notify.py groupdigest [--dry-run] [--check-config]
    python3 notify.py groupwatch [--dry-run]
    python3 notify.py grouphealth [--dry-run]
    python3 notify.py daily [--dry-run] [--force]
    python3 notify.py test [--dry-run]
"""

from __future__ import annotations

import argparse
import sys

from notifier import aihot_hot as aihot_task
from notifier import byr_hot as byr_task
from notifier import codex as codex_task
from notifier import daily as daily_task
from notifier import digest_health as health_task
from notifier import globalhot as hot_task
from notifier import groupdigest as groupdigest_task
from notifier import groupwatch as watch_task
from notifier import reminder as reminder_task
from notifier import selftest as selftest_task
from notifier import stocks as stocks_task
from notifier import zcode as zcode_task
from notifier.config import ConfigError, load_env, require_webhook
from notifier.feishu import FeishuError

HELP = {
    "byr": "推送北邮人论坛十大热门话题（每天 11:00 定时）",
    "aihot": "推送 AIHOT 热点榜前 5 名（每天 11:00 定时）",
    "stocks": "推送大模型厂商股价周报（每周六 10:00 定时）",
    "zcode": "检查 @zcode_ai 是否有智谱鸡蛋可领",
    "codex": "检查 @thsottiaux 是否有 Codex 重置动态",
    "remind": "发送日程提醒：start 时段开始提醒，end 0:00 今日收尾与睡觉提醒（默认）",
    "hot": "生成并推送全球社媒热点日报",
    "groupdigest": "推送「coding plan」标签下四个飞书群的消息摘要（每天 12:00 定时）",
    "groupwatch": "检查群消息关键词并即时推送提醒（每天 8–23 点每小时）",
    "grouphealth": "日报死手开关与 lark-cli 凭证到期检查（每天 9:30）",
    "daily": "手动依次推送 BYR 十大和全球热点日报",
    "test": "发送一条飞书测试消息",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="个人飞书通知工具：BYR 十大、AIHOT 热点榜、大模型厂商股价周报、智谱鸡蛋、Codex 重置、全球热点日报、coding plan 日报、日程提醒"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in HELP.items():
        child = sub.add_parser(name, help=help_text)
        child.add_argument(
            "--dry-run",
            action="store_true",
            help="只预览，不发送，也不写状态",
        )
        if name in ("zcode", "codex", "remind", "hot", "daily"):
            child.add_argument(
                "--force",
                action="store_true",
                help="忽略去重，强制检查/重发",
            )
        if name == "groupdigest":
            child.add_argument(
                "--check-config",
                action="store_true",
                help="只做配置自检，不抓取、不发送",
            )
        if name == "remind":
            child.add_argument(
                "session",
                nargs="?",
                choices=("start", "end"),
                default="end",
                help="start：时段开始提醒；end：0:00 今日收尾与睡觉提醒（默认）",
            )
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    load_env()
    try:
        if not args.dry_run and not getattr(args, "check_config", False):
            require_webhook()
        if args.command == "byr":
            return byr_task.run(dry_run=args.dry_run)
        if args.command == "aihot":
            return aihot_task.run(dry_run=args.dry_run)
        if args.command == "stocks":
            return stocks_task.run(dry_run=args.dry_run)
        if args.command == "zcode":
            return zcode_task.run(dry_run=args.dry_run, force=args.force)
        if args.command == "codex":
            return codex_task.run(dry_run=args.dry_run, force=args.force)
        if args.command == "remind":
            return reminder_task.run(dry_run=args.dry_run, force=args.force, mode=args.session)
        if args.command == "hot":
            return hot_task.run(dry_run=args.dry_run, force=args.force)
        if args.command == "groupdigest":
            if getattr(args, "check_config", False):
                return groupdigest_task.check_config()
            return groupdigest_task.run(dry_run=args.dry_run)
        if args.command == "groupwatch":
            return watch_task.run(dry_run=args.dry_run)
        if args.command == "grouphealth":
            return health_task.run(dry_run=args.dry_run)
        if args.command == "daily":
            return daily_task.run(dry_run=args.dry_run, force=args.force)
        if args.command == "test":
            return selftest_task.run(dry_run=args.dry_run)
        raise RuntimeError("未知命令：%s" % args.command)
    except ConfigError as e:
        print("配置错误：%s" % e, file=sys.stderr)
        return 2
    except (FeishuError, RuntimeError) as e:
        print("错误：%s" % e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("已中断。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
