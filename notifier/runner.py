"""统一任务运行记录与连续失败告警。"""
from __future__ import annotations

import sys
from typing import Any, Callable, Dict, Optional

from . import feishu, state
from .config import now_beijing

TASKS_KEY = "tasks"
ALERT_AFTER_FAILURES = 2


def _record(name: str, ok: bool, detail: str = "") -> Dict[str, Any]:
    info: Dict[str, Any] = {}
    try:
        with state.locked():
            data = state.load()
            tasks = data.get(TASKS_KEY)
            if not isinstance(tasks, dict):
                tasks = {}
            current = tasks.get(name)
            info = dict(current) if isinstance(current, dict) else {}
            now = now_beijing()
            info["last_run"] = now.isoformat(timespec="seconds")
            info["last_ok"] = bool(ok)
            if ok:
                info["fail_count"] = 0
                info["last_success"] = info["last_run"]
                info["last_error"] = ""
                info.pop("last_alert_date", None)  # 恢复后再次故障可在同一天重新告警
            else:
                info["fail_count"] = int(info.get("fail_count") or 0) + 1
                info["last_error"] = detail[:300]
            tasks[name] = info
            data[TASKS_KEY] = tasks
            state.save(data)
    except Exception as e:  # 状态记录失败不影响任务本身
        print("记录任务状态失败：%s" % e, file=sys.stderr)
    return info


def _maybe_alert(name: str, detail: str, info: Dict[str, Any]) -> None:
    fail_count = int(info.get("fail_count") or 0)
    if fail_count < ALERT_AFTER_FAILURES:
        return
    today = now_beijing().strftime("%Y-%m-%d")
    if info.get("last_alert_date") == today:
        return
    text = feishu.redact(
        "【notification-tools 任务连续失败】%s 已连续失败 %d 次：%s"
        % (name, fail_count, detail[:200])
    )
    try:
        feishu.send_text(text)
    except Exception as e:
        print("任务失败告警发送失败：%s" % e, file=sys.stderr)
        return
    try:
        with state.locked():
            data = state.load()
            tasks = data.get(TASKS_KEY) if isinstance(data.get(TASKS_KEY), dict) else {}
            current = tasks.get(name) if isinstance(tasks.get(name), dict) else {}
            current["last_alert_date"] = today
            tasks[name] = current
            data[TASKS_KEY] = tasks
            state.save(data)
    except Exception as e:
        print("记录告警日期失败：%s" % e, file=sys.stderr)


def run(name: str, func: Callable[[Any, bool], int], *, args: Any = None,
        dry_run: bool = False, own_alert: bool = False,
        alert_on_exception: Optional[bool] = None, record: bool = True) -> int:
    """执行一个任务：记录最近成功/失败与连续失败次数；硬失败时按需告警。

    own_alert=True 表示任务自己已经负责失败告警（如 groupdigest / grouphealth），
    运行器只记录状态，不再重复发消息。
    """
    if dry_run:
        return func(args, True)
    if not record:
        return func(args, False)
    if alert_on_exception is None:
        alert_on_exception = not own_alert
    try:
        rc = func(args, False)
    except Exception as e:
        detail = "%s: %s" % (type(e).__name__, e)
        info = _record(name, False, detail)
        if alert_on_exception:
            _maybe_alert(name, detail, info)
        raise
    if rc:
        detail = "退出码 %s" % rc
        info = _record(name, False, detail)
        if not own_alert:
            _maybe_alert(name, detail, info)
    else:
        _record(name, True)
    return rc
