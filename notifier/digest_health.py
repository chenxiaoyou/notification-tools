"""日报健康检查：死手开关（超过 25 小时无成功记录告警）与 lark-cli 凭证到期前提醒。"""
from __future__ import annotations

import subprocess
import sys
from datetime import datetime
from typing import Any, Dict, List, Tuple

from . import state
from .config import now_beijing

HEALTH_STATE_KEY = "groupdigest_health"
DEAD_MAN_HOURS = 25
EXPIRY_WARN_DAYS = 3


def _load() -> Dict[str, Any]:
    data = state.load().get(HEALTH_STATE_KEY)
    return data if isinstance(data, dict) else {}


def _save(data: Dict[str, Any]) -> None:
    with state.locked():
        all_data = state.load()
        all_data[HEALTH_STATE_KEY] = data
        state.save(all_data)


def _auth_refresh_expiry() -> Tuple[str, Any]:
    from .groupdigest import _lark_env, _parse_json_output, lark_cli_path
    try:
        proc = subprocess.run([lark_cli_path(), "auth", "status"], capture_output=True, text=True,
                              timeout=20, env=_lark_env())
        if proc.returncode != 0:
            return (proc.stderr or proc.stdout or "auth status 失败").strip()[:120], None
        payload = _parse_json_output(proc.stdout)
    except Exception as e:
        return str(e)[:120], None
    user = ((payload.get("identities") or {}).get("user") or {}) if isinstance(payload, dict) else {}
    raw = user.get("refreshExpiresAt") or ""
    try:
        return "", datetime.fromisoformat(str(raw))
    except ValueError:
        return "没有找到 refreshExpiresAt", None


def run(dry_run: bool = False) -> int:
    from .groupdigest import send_alert
    now = now_beijing()
    today = now.strftime("%Y-%m-%d")
    health = _load()
    problems: List[str] = []
    all_state = state.load()
    last = all_state.get("groupdigest_last_success") or {}
    if not last:
        if health.get("baseline_at"):
            age_hours = (now.timestamp() - float(health.get("baseline_at") or now.timestamp())) / 3600
            if age_hours > DEAD_MAN_HOURS:
                problems.append("coding plan 日报从未记录成功运行（基线已超过 %.1f 小时）" % age_hours)
        elif dry_run:
            print("[dry-run] 尚无日报成功记录（首次运行会记录基线）")
        else:
            health["baseline_at"] = now.timestamp()
            health["baseline_iso"] = now.isoformat(timespec="seconds")
            print("首次健康检查：已记录基线，暂不告警")
    else:
        age_hours = (now.timestamp() - float(last.get("at") or 0)) / 3600
        if age_hours > DEAD_MAN_HOURS:
            problems.append("coding plan 日报已 %.1f 小时没有成功记录（最近成功：%s）" % (
                age_hours, last.get("iso") or "未知"))
    if problems and not dry_run and health.get("dead_alert_date") != today:
        send_alert(problems[0])
        health["dead_alert_date"] = today
    err, expiry = _auth_refresh_expiry()
    if err:
        print("检查 lark-cli 凭证失败：%s" % err, file=sys.stderr)
        msg = "无法读取 lark-cli 凭证：%s" % err
        if "keychain" in err.lower():
            msg += ("（修复：在交互式终端执行 lark-cli config keychain-downgrade，"
                    "或改用 ./run.sh schedule --install-launchd）")
        problems.append(msg)
        if not dry_run and health.get("auth_alert_date") != today:
            send_alert(msg)
            health["auth_alert_date"] = today
    elif expiry is not None:
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=now.tzinfo)
        days = (expiry - now).total_seconds() / 86400
        print("lark-cli refresh token 到期：%s（剩余 %.1f 天）" % (expiry.isoformat(timespec="seconds"), days))
        if days <= EXPIRY_WARN_DAYS:
            msg = "lark-cli 用户授权 refresh token 将于 %s 过期（剩余 %.1f 天），请执行 lark-cli auth login --recommend 重新授权" % (
                expiry.strftime("%Y-%m-%d %H:%M"), max(days, 0))
            problems.append(msg)
            if not dry_run and health.get("expiry_alert_date") != today:
                send_alert(msg)
                health["expiry_alert_date"] = today
    if dry_run:
        print("[dry-run] 健康检查问题：%s" % ("；".join(problems) if problems else "无"))
        return 1 if problems else 0
    health["checked_at"] = now.isoformat(timespec="seconds")
    _save(health)
    if not problems:
        print("健康检查通过：日报运行正常，凭证有效")
    return 1 if problems else 0
