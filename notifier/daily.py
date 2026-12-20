"""每天 11:00 的榜单推送：先 BYR 十大，后全球热点日报；一个失败不影响另一个。"""

from __future__ import annotations

import sys

from . import byr_hot, globalhot
from .config import ConfigError


def run(dry_run: bool = False, force: bool = False) -> int:
    steps = (
        # 十大没有去重，force 对它没有意义
        ("BYR 十大", lambda: byr_hot.run(dry_run=dry_run)),
        ("全球热点日报", lambda: globalhot.run(dry_run=dry_run, force=force)),
    )
    failed = False
    for name, step in steps:
        try:
            rc = step()
        except (ConfigError, RuntimeError) as e:
            print("错误：%s：%s" % (name, e), file=sys.stderr)
            rc = 1
        if rc:
            failed = True
    return 1 if failed else 0
