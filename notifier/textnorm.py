"""normalize-doc 个人排版规范：全角转半角、中英与标点间距、技术词行内代码。"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

_FULLWIDTH = {chr(c): chr(c - 0xFEE0) for c in range(0xFF01, 0xFF5F)}
_FULLWIDTH["\u3000"] = " "
_PUNCT_MAP = {
    "，": ",", "、": ",", "。": ".", "：": ":", "；": ";", "！": "!", "？": "?",
    "（": "(", "）": ")", "【": "[", "】": "]", "〔": "[", "〕": "]", "［": "[", "］": "]",
    "《": "<", "》": ">", "〈": "<", "〉": ">", "“": '"', "”": '"',
    "「": '"', "」": '"', "『": '"', "』": '"', "‘": "'", "’": "'", "￥": "¥",
}
_TRANS = {**{ord(k): v for k, v in _FULLWIDTH.items()}, **{ord(k): v for k, v in _PUNCT_MAP.items()}}
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
_PUA_START = 0xE000
_PUA_END = 0xF8FF

_TECH_TERMS = (
    "DeepSeek V4.1 Flash 1214", "DeepSeek V4.1 Flash", "Kimi Code Desktop", "Kimi K3.2 Flash",
    "Kimi K3.1 Pro", "GLM-5.3 Flash", "GLM Coding", "GLM-5.4", "GLM-5.5", "MiniMax M4",
    "OpenCode Go", "OpenCode", "Claude Code", "Codex CLI", "ChatGPT", "GitHub", "GPT6.3",
    "GPT-6.3", "GPT-5", "Kimi Code", "K3.2 Flash", "K3.1 Pro", "K2.8", "M4.1", "M5",
    "MiniMax", "DeepSeek", "Kimi", "GLM", "iPhone16", "iPhone", "Python", "Node.js",
    "lark-cli", "Feishu", "Lark", "AIHOT", "BYR",
)
_CODE_PATTERNS = (
    re.compile(r"(?<![\w-])--[A-Za-z][A-Za-z0-9-]*"),
    re.compile(r"(?:~\/|\.\/)[A-Za-z0-9_./-]+"),
    re.compile(r"\b[A-Za-z0-9_-]+\.(?:py|json|md|example|sh|js|ts|yml|yaml|toml|env|log)\b"),
    re.compile(r"(?<![\w/])\.env\b"),
    re.compile(r"(?<![A-Za-z0-9_])(?:brew\s+install|npm\s+(?:install|update|run)|pip\s+install|git\s+(?:clone|pull|push|commit|status|log)|python3?\s+[\w./-]+)(?:\s+[-\w./=@]+)*"),
    re.compile(r"\b[a-z]+(?:[A-Z][a-zA-Z0-9]*)+\b"),
    re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b"),
    re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b"),
)


def _protect(text: str) -> Tuple[str, Dict[str, Tuple[str, str]]]:
    """用单字符私用区占位保护代码、URL、HTML 标签与 Markdown 标记。"""
    tokens: Dict[str, Tuple[str, str]] = {}
    parts: List[str] = []
    counter = 0

    def add(value: str, kind: str) -> str:
        nonlocal counter
        if counter > _PUA_END - _PUA_START:
            parts.append(value)
            return ""
        ch = chr(_PUA_START + counter)
        counter += 1
        tokens[ch] = (value, kind)
        parts.append(ch)
        return ch

    pattern = re.compile(
        r"```[\s\S]*?```|`[^`\n]+`|https?://[^\s<>\"')，。、；：！？（）【】《》「」『』]+|<[^>]+>|\*\*|~~"
    )
    pos = 0
    for match in pattern.finditer(text):
        if match.start() > pos:
            parts.append(text[pos:match.start()])
        value = match.group(0)
        if value.startswith("```") or value.startswith("`") or value.startswith("http"):
            add(value, "code")
        else:
            add(value, "zero")
        pos = match.end()
    if pos < len(text):
        parts.append(text[pos:])
    return "".join(parts), tokens


def _tokenize(text: str, tokens: Dict[str, Tuple[str, str]]) -> List[Tuple[str, str]]:
    pattern = re.compile(
        r"[\ue000-\uf8ff]|\s+|[A-Za-z0-9¥$](?:[A-Za-z0-9]|[._\-/+%](?=[A-Za-z0-9]))*%?|[\u4e00-\u9fff\u3400-\u4dbf]|[,.:;!?]|[\"()\[\]{}<>']|.",
        re.S,
    )
    result: List[Tuple[str, str]] = []
    for match in pattern.finditer(text):
        piece = match.group(0)
        if len(piece) == 1 and piece in tokens:
            result.append((piece, "ZERO" if tokens[piece][1] == "zero" else "ALNUM"))
        elif piece.isspace():
            result.append((piece, "WS"))
        elif _CJK_RE.match(piece):
            result.append((piece, "CJK"))
        elif piece in ",.:;!?":
            result.append((piece, "PUNCT"))
        elif piece in "\"()[]{}<>'":
            result.append((piece, "ENCLOSE"))
        elif len(piece) > 1 or piece.isalnum() or piece in "¥$":
            result.append((piece, "ALNUM"))
        else:
            result.append((piece, "OTHER"))
    return result


def _needs_space(prev: str, cur: str, cur_text: str) -> bool:
    if prev == "PUNCT":
        if cur == "PUNCT":
            return False
        if cur == "ENCLOSE" and cur_text in ")]}":
            return False
        return True
    if prev == "CJK" and cur == "ALNUM":
        return True
    if prev == "ALNUM" and cur == "CJK":
        return True
    if prev == "ENCLOSE" and cur == "ALNUM":
        return True
    return False


def _spacing(text: str, tokens: Dict[str, Tuple[str, str]]) -> str:
    items = _tokenize(text, tokens)
    out: List[str] = []
    prev_kind: str | None = None
    prev_text = ""
    for i, (piece, kind) in enumerate(items):
        if kind == "WS":
            out.append(piece)
            prev_kind = None
            prev_text = ""
            continue
        if kind == "ZERO":
            out.append(piece)
            continue
        if prev_kind is not None and _needs_space(prev_kind, kind, piece):
            if not out or not out[-1][-1:].isspace():
                out.append(" ")
        out.append(piece)
        prev_kind = kind
        prev_text = piece
    return "".join(out)


class _Rewriter:
    def __init__(self, tokens: Dict[str, Tuple[str, str]]):
        self.tokens = tokens
        self.next_index = max([
            (ord(ch) - _PUA_START + 1) for ch in tokens
        ] or [0])

    def _in_bold(self, text: str, start: int) -> bool:
        count = 0
        for i in range(start):
            token = self.tokens.get(text[i])
            if token and token[0] == "**":
                count += 1
        return count % 2 == 1

    def wrap(self, text: str, pattern: re.Pattern, group: int = 0) -> str:
        def repl(match: re.Match) -> str:
            if self._in_bold(text, match.start(group)):
                return match.group(0)
            value = "`" + match.group(group) + "`"
            ch = chr(_PUA_START + self.next_index)
            self.next_index += 1
            self.tokens[ch] = (value, "code")
            return ch
        return pattern.sub(repl, text)


def _inline_code(text: str, tokens: Dict[str, Tuple[str, str]]) -> str:
    rewriter = _Rewriter(tokens)
    for term in sorted(_TECH_TERMS, key=len, reverse=True):
        pattern = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(term) + r"(?![A-Za-z0-9_])", re.IGNORECASE)
        text = rewriter.wrap(text, pattern)
    for pattern in _CODE_PATTERNS:
        text = rewriter.wrap(text, pattern)
    return text


def normalize_text(text: str) -> str:
    """按 normalize-doc 规则规范化一段通知文本（保留 Markdown 与 HTML 标记）。"""
    if not text or not isinstance(text, str):
        return text
    protected, tokens = _protect(text)
    converted = protected.translate(_TRANS)
    spaced = _spacing(converted, tokens)
    coded = _inline_code(spaced, tokens)
    for ch, (value, _kind) in tokens.items():
        coded = coded.replace(ch, value)
    return coded


def normalize_payload(payload: Any) -> Any:
    """递归规范化飞书消息 payload 里的文本字段（content / text / title）。"""
    if isinstance(payload, dict):
        out: Dict[str, Any] = {}
        for key, value in payload.items():
            if key in ("content", "text", "title") and isinstance(value, str):
                out[key] = normalize_text(value)
            else:
                out[key] = normalize_payload(value)
        return out
    if isinstance(payload, list):
        return [normalize_payload(item) for item in payload]
    return payload