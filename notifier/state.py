"""简单的 JSON 状态文件，按任务保存去重信息。"""

from __future__ import annotations

import contextlib
import json
import os
from typing import Any, Dict

try:
    import fcntl
except ImportError:  # pragma: no cover - 非 Unix 平台
    fcntl = None

from .config import PROJECT_ROOT

STATE_FILE = PROJECT_ROOT / ".state.json"


@contextlib.contextmanager
def locked():
    """串行化多个任务对 .state.json 的读改写（10:00 的 zcode/codex 可能同时启动）。"""
    lock_path = STATE_FILE.with_name(STATE_FILE.name + ".lock")
    handle = open(lock_path, "w")
    try:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def load() -> Dict[str, Any]:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (ValueError, OSError) as e:
        print("警告：状态文件读取失败，将重新开始：%s" % e)
        try:
            STATE_FILE.replace(STATE_FILE.with_name(STATE_FILE.name + ".corrupt"))
        except OSError:
            pass
        return {}
    return data if isinstance(data, dict) else {}


def save(data: Dict[str, Any]) -> None:
    tmp = STATE_FILE.with_name(
        "%s.%s.tmp" % (STATE_FILE.name, os.getpid())
    )
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, STATE_FILE)
