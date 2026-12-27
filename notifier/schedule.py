"""定时任务清单（单一来源）与 crontab / launchd 生成器。"""
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .config import PROJECT_ROOT

LAUNCHD_PREFIX = "com.notification-tools."


@dataclass(frozen=True)
class Entry:
    name: str
    cron: str
    args: Tuple[str, ...]
    summary: str
    log: str = ""


def _e(name: str, cron: str, args: Tuple[str, ...], summary: str, log: Optional[str] = None) -> Entry:
    return Entry(name, cron, args, summary, log or args[0])


# 与 README 任务表保持一致；./run.sh schedule --print crontab 或 --install-* 都从这里生成
SCHEDULE: Tuple[Entry, ...] = (
    _e("byr", "0 11 * * *", ("byr",), "BYR 十大"),
    _e("aihot", "0 11 * * *", ("aihot",), "AIHOT 热点榜前 5"),
    _e("stocks", "0 11 * * 6", ("stocks",), "大模型厂商股价周报"),
    _e("zcode", "0 19 * * 5", ("zcode",), "智谱鸡蛋（每周五）"),
    _e("codex", "0 10,18 * * *", ("codex",), "Codex 重置监控"),
    _e("remind-morning", "50 7 * * *", ("remind", "start"), "7:50 起床洗漱提醒", "remind"),
    _e("remind-day", "0 8,12,13,19 * * *", ("remind", "start"), "时段开始提醒", "remind"),
    _e("remind-dinner", "30 17 * * *", ("remind", "start"), "17:30 晚餐晚休提醒", "remind"),
    _e("groupdigest", "0 11 * * *", ("groupdigest",), "coding plan 日报"),
    _e("grouphealth", "30 9,21 * * *", ("grouphealth",), "日报健康检查（每天两次）"),
    _e("remind-end", "0 0 * * *", ("remind",), "今日收尾与睡觉提醒", "remind"),
    _e("laundry", "0 21 * * 1,3,5,7", ("laundry",), "洗衣服提醒（每周一、三、五、日 21:00）"),
)


def _expand(expr: str, lo: int, hi: int) -> List[int]:
    values: List[int] = []
    for part in expr.split(","):
        part = part.strip()
        if part == "*":
            values.extend(range(lo, hi + 1))
        elif "-" in part:
            start, end = part.split("-", 1)
            a, b = int(start), int(end)
            if a > b or a < lo or b > hi:
                raise ValueError("cron 范围越界：%s" % expr)
            values.extend(range(a, b + 1))
        else:
            value = int(part)
            if value < lo or value > hi:
                raise ValueError("cron 取值越界：%s" % expr)
            values.append(value)
    if not values:
        raise ValueError("空的 cron 字段：%r" % expr)
    return sorted(set(values))


def cron_to_calendar(expr: str) -> List[Dict[str, int]]:
    """把 5 段 cron 转成 launchd 的 StartCalendarInterval 列表（支持 * , - 数字）。"""
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError("只支持 5 段 cron：%r" % expr)
    minute, hour, dom, mon, dow = fields
    minutes = _expand(minute, 0, 59)
    hours = _expand(hour, 0, 23)
    days: Optional[List[int]] = None if dom == "*" else _expand(dom, 1, 31)
    months: Optional[List[int]] = None if mon == "*" else _expand(mon, 1, 12)
    weekdays: Optional[List[int]] = None
    if dow != "*":
        weekdays = sorted({value % 7 for value in _expand(dow, 0, 7)})
    if days and weekdays:
        raise ValueError("launchd 生成不支持同时指定日期与星期：%r" % expr)
    intervals: List[Dict[str, int]] = []
    for h in hours:
        for m in minutes:
            base: Dict[str, int] = {"Minute": m, "Hour": h}
            if not (days or months or weekdays):
                intervals.append(base)
                continue
            for day in (days or [None]):
                for month in (months or [None]):
                    for weekday in (weekdays if weekdays is not None else [None]):
                        item = dict(base)
                        if day is not None:
                            item["Day"] = day
                        if month is not None:
                            item["Month"] = month
                        if weekday is not None:
                            item["Weekday"] = weekday
                        intervals.append(item)
    return intervals


CRONTAB_HEADER = (
    "# notification-tools 定时任务（由 ./run.sh schedule --print crontab 生成）",
    "# 统一延迟到整点后第 19 秒，避开飞书 11232 限流；输出写入 logs/<任务>.log。",
    "# 如果 lark-cli 在 cron 下报 keychain not initialized：",
    "#   方式 A（推荐）：在交互式终端执行 lark-cli config keychain-downgrade；",
    "#   方式 B：改用 ./run.sh schedule --install-launchd --remove-cron。",
)


def render_crontab(root: Optional[Path] = None) -> str:
    root = Path(root or PROJECT_ROOT)
    lines = list(CRONTAB_HEADER)
    for entry in SCHEDULE:
        lines.append("# %s" % entry.summary)
        lines.append("%s %s/run.sh --cron %s" % (entry.cron, root, " ".join(entry.args)))
    return "\n".join(lines) + "\n"


def _without_generated(lines: List[str], marker: str) -> List[str]:
    """去掉本工具生成的任务块，保留用户自己的内容。

    带 run.sh 路径的任务行一律删除；生成的块里注释行不带路径，只按路径过滤会把它们留下，
    多次安装后旧注释越积越多，所以从固定表头起到第一个非注释行为止的注释也一并删除。
    """
    kept: List[str] = []
    in_block = False
    seen_job = False
    for index, line in enumerate(lines):
        if marker in line:
            if in_block:
                seen_job = True
            continue
        if not in_block and line == CRONTAB_HEADER[0]:
            in_block, seen_job = True, False
        if in_block:
            if line.startswith("#"):
                # 现行块里每条任务注释后面紧跟任务行；见过任务行后不再跟任务行的注释是用户自己写的，保留
                if not seen_job or (index + 1 < len(lines) and marker in lines[index + 1]):
                    continue
                in_block = False
            else:
                in_block = False
                # 块后面紧跟的空行是上次安装时插的分隔行，一起去掉
                if not line.strip():
                    continue
        kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()
    return kept


def launchd_label(entry: Entry) -> str:
    return LAUNCHD_PREFIX + entry.name


def build_plist(entry: Entry, root: Optional[Path] = None) -> bytes:
    root = Path(root or PROJECT_ROOT)
    data = {
        "Label": launchd_label(entry),
        "ProgramArguments": ["/bin/bash", str(root / "run.sh"), "--cron", *entry.args],
        "WorkingDirectory": str(root),
        "StartCalendarInterval": cron_to_calendar(entry.cron),
        "RunAtLoad": False,
        "EnvironmentVariables": {
            "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": str(Path.home()),
            "LANG": "zh_CN.UTF-8",
        },
        "StandardOutPath": str(root / "logs" / (entry.log + ".launchd.log")),
        "StandardErrorPath": str(root / "logs" / (entry.log + ".launchd.log")),
    }
    return plistlib.dumps(data, fmt=plistlib.FMT_XML)


def _crontab_lines() -> List[str]:
    try:
        proc = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    return proc.stdout.splitlines()


def _backup_crontab(lines: List[str], root: Path) -> Path:
    logs = root / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    path = logs / ("crontab.backup.%s" % time.strftime("%Y%m%d-%H%M%S"))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _write_crontab(lines: List[str]) -> None:
    text = "\n".join(lines) + ("\n" if lines else "")
    fd, name = tempfile.mkstemp(prefix="notification-tools-cron-")
    os.close(fd)
    tmp = Path(name)
    try:
        tmp.write_text(text, encoding="utf-8")
        try:
            proc = subprocess.run(["crontab", str(tmp)], capture_output=True, text=True, timeout=10)
        except subprocess.TimeoutExpired:
            raise RuntimeError(
                "写入 crontab 超时（macOS 可能弹出了权限确认或会话无法访问 crontab）。"
                "请在可访问 crontab 的终端里执行：./run.sh schedule --install-cron"
            ) from None
        if proc.returncode != 0:
            raise RuntimeError("写入 crontab 失败：%s" % (proc.stderr or proc.stdout or "").strip()[:200])
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def install_cron(root: Optional[Path] = None, dry_run: bool = False) -> int:
    root = Path(root or PROJECT_ROOT)
    marker = str(root / "run.sh")
    current = _crontab_lines()
    kept = _without_generated(current, marker)
    block = render_crontab(root).splitlines()
    new_lines = kept + ([""] if kept else []) + block
    if dry_run:
        print("[dry-run] crontab 将更新为：")
        print("\n".join(new_lines))
        return 0
    backup = _backup_crontab(current, root)
    _write_crontab(new_lines)
    print("crontab 已更新（%d 个任务，旧表备份在 %s）" % (len(SCHEDULE), backup))
    return 0


def install_launchd(root: Optional[Path] = None, dry_run: bool = False,
                    remove_cron: bool = False) -> int:
    root = Path(root or PROJECT_ROOT)
    previous_cron: Optional[List[str]] = None
    if remove_cron:
        marker = str(root / "run.sh")
        current = _crontab_lines()
        kept = _without_generated(current, marker)
        removed = sum(1 for line in current if marker in line)
        if dry_run:
            print("[dry-run] 将从 crontab 移除 %d 条旧的 run.sh 任务" % removed)
        else:
            # 先确保 crontab 移除成功，再加载 LaunchAgent，避免两套调度同时跑导致重复推送；
            # 若后续 bootstrap 失败则恢复原 crontab。
            backup = _backup_crontab(current, root)
            _write_crontab(kept)
            previous_cron = current
            print("已从 crontab 移除 %d 条旧的 run.sh 任务（备份在 %s）" % (removed, backup))
    agents = Path.home() / "Library" / "LaunchAgents"
    targets = [(launchd_label(entry), agents / (launchd_label(entry) + ".plist"),
                build_plist(entry, root)) for entry in SCHEDULE]
    for label, path, payload in targets:
        if dry_run:
            print("[dry-run] 写入 %s" % path)
            continue
        agents.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
    # 清掉未使用的旧 label（例如旧的单条 remind）
    for entry in SCHEDULE:
        label = launchd_label(entry)
        if dry_run:
            print("[dry-run] launchctl bootstrap gui/%d %s.plist（先 bootout 旧任务）" % (os.getuid(), label))
            continue
        subprocess.run(["launchctl", "bootout", "gui/%d/%s" % (os.getuid(), label)],
                       capture_output=True, text=True, timeout=20)
    failed: List[str] = []
    if not dry_run:
        for label, path, _payload in targets:
            proc = subprocess.run(["launchctl", "bootstrap", "gui/%d" % os.getuid(), str(path)],
                                  capture_output=True, text=True, timeout=20)
            if proc.returncode != 0:
                failed.append(label)
                print("加载 LaunchAgent 失败：%s（%s）" % (
                    label, (proc.stderr or proc.stdout or "").strip()[:160]), file=sys.stderr)
    if failed and previous_cron is not None:
        try:
            _write_crontab(previous_cron)
            print("LaunchAgent 加载失败，已恢复原 crontab，避免定时任务丢失", file=sys.stderr)
        except Exception as restore_error:
            print("恢复原 crontab 失败：%s；请手动运行 ./run.sh schedule --install-cron" % restore_error,
                  file=sys.stderr)
    if failed:
        print("LaunchAgent 安装未完成：%d 个任务加载失败" % len(failed), file=sys.stderr)
        return 1
    print("LaunchAgent 安装完成：%d 个任务。用 ./run.sh doctor 检查。" % len(SCHEDULE))
    return 0


def run(print_kind: Optional[str] = None, install_cron_flag: bool = False,
        install_launchd_flag: bool = False, remove_cron: bool = False,
        dry_run: bool = False) -> int:
    if print_kind == "crontab":
        print(render_crontab(), end="")
        return 0
    if print_kind == "launchd":
        for entry in SCHEDULE:
            print("<!-- %s: %s -->" % (entry.name, entry.summary))
            print(build_plist(entry).decode("utf-8"))
        return 0
    if install_launchd_flag:
        return install_launchd(dry_run=dry_run, remove_cron=remove_cron)
    if install_cron_flag:
        return install_cron(dry_run=dry_run)
    print("定时任务清单（%d 个）：" % len(SCHEDULE))
    for entry in SCHEDULE:
        print("  %-16s %-22s %s" % (entry.name, entry.cron, entry.summary))
    print("用法：./run.sh schedule --print crontab | --install-cron | --install-launchd [--remove-cron] [--dry-run]")
    return 0
