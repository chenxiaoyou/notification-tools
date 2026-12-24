"""配置与运行状态自检：./run.sh doctor。"""
from __future__ import annotations

import socket
import subprocess
from pathlib import Path
from typing import Callable, List, Tuple
from urllib.parse import urlsplit

from . import groupdigest, schedule, state
from .config import PROJECT_ROOT, get

CheckResult = Tuple[bool, str, str]  # ok, detail, fix suggestion


def _crontab_text() -> str:
    try:
        proc = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout if proc.returncode == 0 else ""


def check_env_file() -> CheckResult:
    path = PROJECT_ROOT / ".env"
    if path.exists():
        return True, "找到 %s" % path, ""
    return True, "未找到 .env（使用进程环境变量）", "可从 .env.example 复制一份 .env"


def check_push_target() -> CheckResult:
    webhook = get("FEISHU_WEBHOOK") or ""
    chat = (get("DIGEST_PUSH_CHAT_ID") or "").strip()
    if webhook.startswith("https://"):
        extra = "；日报走 DIGEST_PUSH_CHAT_ID 占位卡" if chat else ""
        return True, "FEISHU_WEBHOOK 已配置%s" % extra, ""
    if webhook:
        return False, "FEISHU_WEBHOOK 必须以 https:// 开头", "检查 .env 里的 FEISHU_WEBHOOK"
    if chat:
        return False, "只配置了 DIGEST_PUSH_CHAT_ID，其它任务（提醒/BYR/AIHOT/告警）需要 FEISHU_WEBHOOK", "在 .env 里补充 FEISHU_WEBHOOK"
    return False, "没有配置 FEISHU_WEBHOOK 或 DIGEST_PUSH_CHAT_ID", "在 .env 里配置 FEISHU_WEBHOOK"


def check_permissions() -> CheckResult:
    bad: List[str] = []
    for name in (".env", ".state.json"):
        path = PROJECT_ROOT / name
        try:
            mode = path.stat().st_mode & 0o777
        except OSError:
            continue
        if mode & 0o077:
            bad.append("%s（%o，应 600）" % (name, mode))
    if bad:
        return False, "文件权限过宽：" + "、".join(bad), "chmod 600 .env .state.json"
    return True, ".env / .state.json 权限无过宽问题", ""


def check_groups() -> CheckResult:
    specs = groupdigest.group_specs()
    return True, "群配置 %d 个群（%s）" % (len(specs), "、".join(s["name"] for s in specs)), ""


def check_lark() -> CheckResult:
    path = groupdigest.lark_cli_path()
    groupdigest.lark_cli_preflight(require_user=True)
    return True, "lark-cli 正常：%s（用户身份可用）" % path, ""


def check_llm() -> CheckResult:
    base, _key, model = groupdigest._llm_settings()
    return True, "摘要模型：%s @ %s" % (model, base), ""


def check_schedule() -> CheckResult:
    crontab = _crontab_text()
    root = PROJECT_ROOT
    marker = str(root / "run.sh")
    agents = Path.home() / "Library" / "LaunchAgents"
    found = set()
    for line in crontab.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or marker not in stripped:
            continue
        left, right = stripped.split(marker, 1)
        tail = right.split()
        if tail[:1] != ["--cron"]:
            continue
        cron_text = " ".join(left.split())
        args = " ".join(tail[1:])
        for entry in schedule.SCHEDULE:
            # 必须整段 cron 完全一致，避免 "0 11 * * *" 误配 "30 11 * * *"
            if cron_text == entry.cron and args == " ".join(entry.args):
                found.add(entry.name)
    for entry in schedule.SCHEDULE:
        if (agents / (schedule.launchd_label(entry) + ".plist")).exists():
            found.add(entry.name)
    missing = [entry.name for entry in schedule.SCHEDULE if entry.name not in found]
    if not found:
        return False, "没有检测到 crontab 或 LaunchAgent 调度", "./run.sh schedule --install-cron（或 --install-launchd）"
    if missing:
        return False, "已调度 %d/%d 个任务，缺少：%s" % (
            len(found), len(schedule.SCHEDULE), "、".join(missing)), "./run.sh schedule --install-cron"
    return True, "已调度全部 %d 个任务（crontab/LaunchAgent）" % len(found), ""


def check_task_state() -> CheckResult:
    data = state.load()
    tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
    if not tasks:
        return True, "尚无任务运行记录（首次运行后会出现在这里）", ""
    bad: List[str] = []
    lines: List[str] = []
    for name, info in sorted(tasks.items()):
        if not isinstance(info, dict):
            continue
        if info.get("last_ok"):
            lines.append("%s ✓ %s" % (name, info.get("last_success") or info.get("last_run") or ""))
        else:
            count = int(info.get("fail_count") or 0)
            lines.append("%s ✗ 连续失败 %d 次：%s" % (
                name, count, (info.get("last_error") or "").splitlines()[0][:80]))
            if count >= 2:
                bad.append(name)
    detail = "；".join(lines)
    if bad:
        return False, detail + "；需要排查：" + "、".join(bad), "查看 logs/<任务>.log 与 ./run.sh doctor"
    return True, detail, ""


def _split_url(url: str):
    raw = (url or "").strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = "http://" + raw
    try:
        parts = urlsplit(raw)
        host = parts.hostname
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return None
    return (host, port) if host else None


def check_network() -> CheckResult:
    """只做 TCP 连通性探测，不发送消息、不调用接口（doctor --network）。"""
    targets = []
    for name, env_name in (("FEISHU_WEBHOOK", "FEISHU_WEBHOOK"),
                           ("DIGEST_LLM_BASE_URL", "DIGEST_LLM_BASE_URL"),
                           ("X_PROXY", "X_PROXY")):
        value = get(env_name)
        if value:
            targets.append((name, value))
    if not targets:
        return True, "没有可检查的地址", ""
    ok_parts: List[str] = []
    fail_parts: List[str] = []
    for name, value in targets:
        resolved = _split_url(value)
        if not resolved:
            fail_parts.append("%s 地址无法解析" % name)
            continue
        host, port = resolved
        try:
            with socket.create_connection((host, port), timeout=5):
                pass
            ok_parts.append("%s ✓" % name)
        except OSError as e:
            fail_parts.append("%s 无法连接 %s:%s（%s）" % (name, host, port, e))
    if fail_parts:
        return False, "；".join(fail_parts + ok_parts), "检查网络/代理设置（X_PROXY 等）"
    return True, "；".join(ok_parts), ""


CHECKS: List[Tuple[str, Callable[[], CheckResult]]] = [
    (".env", check_env_file),
    ("文件权限", check_permissions),
    ("推送目标", check_push_target),
    ("群配置", check_groups),
    ("lark-cli", check_lark),
    ("摘要模型", check_llm),
    ("定时任务", check_schedule),
    ("任务状态", check_task_state),
]


def run(network: bool = False) -> int:
    print("notification-tools 自检：")
    problems = 0
    checks = list(CHECKS)
    if network:
        checks.append(("网络连通", check_network))
    for name, fn in checks:
        try:
            ok, detail, fix = fn()
        except Exception as e:
            ok, detail, fix = False, "%s: %s" % (type(e).__name__, e), ""
        mark = "✓" if ok else "✗"
        print("  %s %s：%s" % (mark, name, detail))
        if not ok:
            problems += 1
            if fix:
                print("      修复：%s" % fix)
    if problems:
        print("自检发现 %d 项问题" % problems)
        return 1
    print("自检通过")
    return 0
