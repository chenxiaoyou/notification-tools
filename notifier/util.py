"""跨模块共用的小工具。"""
from __future__ import annotations


def cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"
