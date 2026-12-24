#!/usr/bin/env python3
"""notification-tools 命令入口。

用法:
    python3 notify.py byr [--dry-run]
    python3 notify.py aihot [--dry-run]
    python3 notify.py stocks [--dry-run]
    python3 notify.py zcode [--dry-run] [--force]
    python3 notify.py codex [--dry-run] [--force]
    python3 notify.py remind [start|end] [--dry-run] [--force]
    python3 notify.py laundry [--dry-run]
    python3 notify.py hot [--dry-run] [--force]
    python3 notify.py groupdigest [--dry-run] [--check-config]
    python3 notify.py groupwatch [--dry-run]
    python3 notify.py grouphealth [--dry-run]
    python3 notify.py daily [--dry-run] [--force]
    python3 notify.py doctor
    python3 notify.py schedule [--print crontab|launchd] [--install-cron|--install-launchd]
    python3 notify.py test [--dry-run]
"""

from __future__ import annotations

import argparse
import sys
from typing import Any, Dict

from notifier import aihot_hot as aihot_task
from notifier import byr_hot as byr_task
from notifier import codex as codex_task
from notifier import daily as daily_task
from notifier import digest_health as health_task
from notifier import doctor as doctor_task
from notifier import globalhot as hot_task
from notifier import groupdigest as groupdigest_task
from notifier import groupwatch as watch_task
from notifier import laundry as laundry_task
from notifier import reminder as reminder_task
from notifier import runner
from notifier import schedule as schedule_task
from notifier import selftest as selftest_task
from notifier import stocks as stocks_task
from notifier import zcode as zcode_task
from notifier.config import ConfigError, get, load_env
from notifier.feishu import FeishuError


def _run_groupdigest(args: argparse.Namespace, dry_run: bool) -> int:
    return groupdigest_task.run(dry_run=dry_run)


def _groupwatch_enabled() -> bool:
    value = (get("GROUPWATCH_ENABLED", "0") or "0").strip().lower()
    return value in ("1", "true", "yes", "on")


def _run_groupwatch(args: argparse.Namespace, dry_run: bool) -> int:
    if not dry_run:
        # 先给出可操作的凭证提示（cron 下 keychain 常见），再开始抓群
        groupdigest_task.lark_cli_preflight(require_user=True)
    return watch_task.run(dry_run=dry_run)


# 任务注册表：help / 支持的 flag / 入口，统一由 runner 记录状态与失败告警
TASK_SPECS: Dict[str, Dict[str, Any]] = {
    "byr": {
        "help": "推送北邮人论坛十大热门话题（每天 11:00 定时）",
        "call": lambda args, dry: byr_task.run(dry_run=dry),
    },
    "aihot": {
        "help": "推送 AIHOT 热点榜前 5 名（每天 11:00 定时）",
        "call": lambda args, dry: aihot_task.run(dry_run=dry),
    },
    "stocks": {
        "help": "推送大模型厂商股价周报（每周六 10:00 定时）",
        "call": lambda args, dry: stocks_task.run(dry_run=dry),
    },
    "zcode": {
        "help": "检查 @zcode_ai 是否有智谱鸡蛋可领",
        "force": True,
        "call": lambda args, dry: zcode_task.run(dry_run=dry, force=args.force),
    },
    "codex": {
        "help": "检查 @thsottiaux 是否有 Codex 重置动态",
        "force": True,
        "call": lambda args, dry: codex_task.run(dry_run=dry, force=args.force),
    },
    "remind": {
        "help": "发送日程提醒：start 时段开始提醒，end 0:00 今日收尾与睡觉提醒（默认）",
        "force": True,
        "call": lambda args, dry: reminder_task.run(dry_run=dry, force=args.force, mode=args.session),
    },
    "laundry": {
        "help": "推送洗衣服提醒（每周一、三、五、日 21:00 定时）",
        "call": lambda args, dry: laundry_task.run(dry_run=dry),
    },
    "hot": {
        "help": "生成并推送全球社媒热点日报",
        "force": True,
        "call": lambda args, dry: hot_task.run(dry_run=dry, force=args.force),
    },
    "groupdigest": {
        "help": "推送「coding plan」标签下飞书群的消息摘要（每天 12:00 定时）",
        "own_alert": True,
        "call": _run_groupdigest,
    },
    "groupwatch": {
        "help": "检查群消息关键词并即时推送提醒（每天 8–23 点每小时）",
        "call": _run_groupwatch,
    },
    "grouphealth": {
        "help": "日报死手开关与 lark-cli 凭证到期检查（每天 9:30、21:30）",
        # 常规 problem 自己告警；未预期异常由运行器告警
        "own_alert": True,
        "alert_on_exception": True,
        "call": lambda args, dry: health_task.run(dry_run=dry),
    },
    "daily": {
        "help": "手动依次推送 BYR 十大和全球热点日报",
        "force": True,
        "call": lambda args, dry: daily_task.run(dry_run=dry, force=args.force),
    },
    "test": {
        "help": "发送一条飞书测试消息",
        "record": False,  # 一次性测试不写任务状态
        "call": lambda args, dry: selftest_task.run(dry_run=dry),
    },
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="个人飞书通知工具：BYR 十大、AIHOT 热点榜、大模型厂商股价周报、智谱鸡蛋、Codex 重置、全球热点日报、coding plan 日报、日程提醒"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name, spec in TASK_SPECS.items():
        child = sub.add_parser(name, help=spec["help"])
        child.add_argument(
            "--dry-run",
            action="store_true",
            help="只预览，不发送，也不写状态",
        )
        if spec.get("force"):
            child.add_argument("--force", action="store_true", help="忽略去重，强制检查/重发")
        if name == "groupdigest":
            child.add_argument(
                "--check-config",
                action="store_true",
                help="只做配置自检，不抓取、不发送",
            )
            child.add_argument(
                "--sync-groups",
                action="store_true",
                help="按 coding plan 标签手动核对并更新 groupdigest.json",
            )
        if name == "remind":
            child.add_argument(
                "session",
                nargs="?",
                choices=("start", "end"),
                default="end",
                help="start：时段开始提醒；end：0:00 今日收尾与睡觉提醒（默认）",
            )
    doc = sub.add_parser("doctor", help="自检配置、lark-cli 凭证、定时任务与任务运行状态")
    doc.add_argument("--network", action="store_true",
                     help="额外检查 Webhook / 摘要接口 / 代理域名的 TCP 连通性")
    sched = sub.add_parser("schedule", help="生成或安装定时任务（crontab / launchd）")
    sched.add_argument("--print", dest="print_kind", choices=("crontab", "launchd"),
                       help="打印 crontab 或 launchd plist，不写系统")
    sched.add_argument("--install-cron", action="store_true", help="用任务清单更新 crontab")
    sched.add_argument("--install-launchd", action="store_true",
                       help="写入 ~/Library/LaunchAgents 并加载（可使用钥匙串的会话）")
    sched.add_argument("--remove-cron", action="store_true",
                       help="配合 --install-launchd：移除 crontab 里旧的 run.sh 任务")
    sched.add_argument("--dry-run", action="store_true", help="只打印将要执行的动作")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    load_env()
    try:
        if args.command == "doctor":
            return doctor_task.run(network=bool(args.network))
        if args.command == "schedule":
            return schedule_task.run(
                print_kind=args.print_kind,
                install_cron_flag=args.install_cron,
                install_launchd_flag=args.install_launchd,
                remove_cron=args.remove_cron,
                dry_run=args.dry_run,
            )
        if args.command == "groupwatch" and not _groupwatch_enabled():
            # 旧 crontab 可能仍残留 groupwatch 行：直接退出，不记录任务状态、不告警
            print("群关键词提醒已停用（GROUPWATCH_ENABLED=0），跳过。")
            return 0
        if args.command == "groupdigest" and getattr(args, "sync_groups", False):
            return groupdigest_task.sync_groups()
        if args.command == "groupdigest" and getattr(args, "check_config", False):
            return groupdigest_task.check_config()
        spec = TASK_SPECS[args.command]
        return runner.run(
            args.command,
            spec["call"],
            args=args,
            dry_run=args.dry_run,
            own_alert=bool(spec.get("own_alert")),
            alert_on_exception=spec.get("alert_on_exception"),
            record=bool(spec.get("record", True)),
        )
    except ConfigError as e:
        print("配置错误：%s" % e, file=sys.stderr)
        return 2
    except (FeishuError, RuntimeError) as e:
        print("错误：%s" % e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("已中断。", file=sys.stderr)
        return 130
    except Exception as e:  # 未预期异常也打印类型，方便日志排查
        print("意外错误：%s: %s" % (type(e).__name__, e), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
