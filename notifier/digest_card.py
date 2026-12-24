"""coding plan 日报的飞书卡片渲染与纯文本预览。"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from . import feishu
from .config import ConfigError, WEEKDAYS, get, md_escape

WINDOW_HOURS = 24

SECTIONS: Tuple[Tuple[str, str], ...] = (
    ("releases", "新模型与发布"),
    ("tests", "实测与踩坑"),
    ("controversy", "争议与吐槽"),
    ("resources", "实用资源"),
    ("general", "其他讨论"),
)
PRIMARY_SECTIONS = ("releases", "tests", "controversy")
SECONDARY_SECTIONS = ("resources", "general")
_CITE_POINT_RE = re.compile(r"[（(][^（）()]*[)）]\s*$")


def window_hours() -> int:
    try:
        value = int(get("DIGEST_WINDOW_HOURS", str(WINDOW_HOURS)) or WINDOW_HOURS)
    except ValueError:
        raise ConfigError("DIGEST_WINDOW_HOURS 必须是正整数") from None
    if value <= 0:
        raise ConfigError("DIGEST_WINDOW_HOURS 必须是正整数")
    return value


def header_title(now: datetime) -> str:
    return "coding plan 日报 · %s 周%s" % (now.strftime("%m-%d"), WEEKDAYS[now.weekday()])


def _group_label(group: Dict[str, Any]) -> str:
    return "%s %s" % (group["name"], "获取失败" if group.get("error") else group["count"])


def _md_point(point: str) -> str:
    """卡片里的要点：普通正文。"""
    return md_escape(point)


def _group_block(group: Dict[str, Any]) -> Dict[str, Any]:
    count = "<font color='red'>获取失败</font>" if group.get("error") else "<font color='grey'>%d</font>" % group["count"]
    header = {
        "tag": "column_set", "flex_mode": "none", "horizontal_spacing": "8px",
        "columns": [
            {"tag": "column", "width": "weighted", "weight": 1, "elements": [
                {"tag": "markdown", "content": "**%s**" % md_escape(group["name"])},
            ]},
            {"tag": "column", "width": "56px", "elements": [
                {"tag": "markdown", "content": count, "text_align": "right"},
            ]},
        ],
    }
    elements: List[Dict[str, Any]] = [header]
    announcements = group.get("announcements") or []
    points = group.get("points") or []
    if announcements:
        rows = ["• " + md_escape(point) for point in announcements]
        elements.append(feishu.md("**<font color='orange'>官方公告</font>**\n" + "\n".join(rows)))
        if points:
            elements.append({"tag": "hr", "margin": "2px 0"})
    if points:
        bullets = "\n".join("• " + _md_point(point) for point in points)
        elements.append(feishu.md(bullets))
    if group.get("note"):
        elements.append(feishu.note(md_escape(group["note"])))
    return {
        "tag": "interactive_container", "width": "fill", "has_border": True,
        "border_color": "grey-300", "corner_radius": "8px",
        "padding": "8px 10px 10px 10px", "vertical_spacing": "6px", "elements": elements,
    }

def _highlights_block(highlights: Optional[List[str]]) -> Optional[Dict[str, Any]]:
    if not highlights:
        return None
    rows = "\n".join("%d. %s" % (i, _md_point(item)) for i, item in enumerate(highlights, 1))
    return {
        "tag": "interactive_container", "width": "fill", "background_style": "grey-50",
        "corner_radius": "8px", "padding": "8px 10px 8px 10px", "vertical_spacing": "4px",
        "elements": [feishu.md("**今日必看**\n" + rows)],
    }


def build_card(results: List[Dict[str, Any]], now: datetime, start: datetime,
               highlights: Optional[List[str]] = None) -> Dict[str, Any]:
    total = sum(int(r.get("count") or 0) for r in results)
    subtitle = "过去 %d 小时 · 共 %d 条消息" % (window_hours(), total)
    elements: List[Dict[str, Any]] = []
    top = _highlights_block(highlights)
    if top:
        elements.append(top)
    elements.extend(_group_block(g) for g in results)
    return feishu.make_card(header_title(now), subtitle, "turquoise", elements)


def build_placeholder_card(now: datetime) -> Dict[str, Any]:
    return feishu.make_card(
        header_title(now) + " · 生成中",
        "过去 %d 小时" % window_hours(),
        "grey",
        [
            feishu.md("⏳ 正在读取群消息并生成摘要，预计 1–2 分钟完成，稍后会自动更新本卡片。"),
            feishu.note("由定时任务自动生成"),
        ],
    )


def build_error_card(now: datetime, message: str) -> Dict[str, Any]:
    """占位卡发送后任务失败时，把占位卡更新为失败提示，避免一直停在「生成中」。"""
    return feishu.make_card(
        header_title(now) + " · 生成失败",
        "本次未生成摘要，已通知管理员",
        "red",
        [
            feishu.md("本次日报生成失败：%s" % md_escape(message)),
            feishu.note("可稍后手动运行 ./run.sh groupdigest 重试"),
        ],
    )


def _plain_group_lines(group: Dict[str, Any]) -> List[str]:
    out = [_group_label(group)]
    for item in group.get("announcements") or []:
        out.append("【官方公告】%s" % item)
    for point in group.get("points") or []:
        out.append("• %s" % point)
    if group.get("note"):
        out.append("（%s）" % group["note"])
    return out

def _plain_prefix(highlights: Optional[List[str]]) -> List[str]:
    if not highlights:
        return []
    return ["今日必看"] + ["  %d. %s" % (i, item) for i, item in enumerate(highlights, 1)] + [""]


def build_fallback_text(results: List[Dict[str, Any]], now: datetime, start: datetime,
                        highlights: Optional[List[str]] = None) -> str:
    total = sum(int(r.get("count") or 0) for r in results)
    lines = [header_title(now), "过去 %d 小时 · 共 %d 条消息" % (window_hours(), total), ""]
    lines.extend(_plain_prefix(highlights))
    for group in results:
        lines.extend(_plain_group_lines(group))
        lines.append("")
    return "\n".join(lines).rstrip()


def preview(results: List[Dict[str, Any]], now: datetime, start: datetime,
            highlights: Optional[List[str]] = None) -> str:
    total = sum(int(r.get("count") or 0) for r in results)
    out = ["", header_title(now), "过去 %d 小时 · 共 %d 条消息" % (window_hours(), total), ""]
    out.extend(_plain_prefix(highlights))
    for group in results:
        rows = _plain_group_lines(group)
        out.append(rows[0])
        out.extend("  " + row for row in rows[1:])
        out.append("")
    return "\n".join(out)
