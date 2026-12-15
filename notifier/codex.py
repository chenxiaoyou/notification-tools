"""检查 Codex 是否重置：直接读 Tibo（@thsottiaux）和 OpenAI（@OpenAI）的 X 推文。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List

from . import feishu, state
from .config import BEIJING, md_escape, now_beijing
from .xprofile import fetch_profile_tweets

ACCOUNTS = (
    ("thsottiaux", "Tibo · Codex 负责人"),
    ("OpenAI", "OpenAI 官方"),
)
RESET_RE = re.compile(r"\breset(s|ting)?\b|banked reset|usage reset|quota reset|limit reset|重置", re.I)
NEGATIVE_RE = re.compile(
    r"\bno reset\b|\bnot reset\b|\bwon'?t reset\b|\bwill not reset\b|"
    r"\bno plans? to reset\b|\bnot resetting\b|没有重置|不会重置|不重置|"
    r"password|e-?mail|2fa|two-factor|account recovery|api key",
    re.I,
)
OPENAI_CONTEXT_RE = re.compile(
    r"codex|chatgpt|usage|\blimits?\b|rate limit|quota|subscription|\bplus\b|\bpro\b",
    re.I,
)
KIND_LABELS = {
    "completed": "已完成重置",
    "scheduled": "重置排期/预告",
    "general": "重置相关",
}
KIND_TITLES = {
    "completed": "Codex 重置了",
    "scheduled": "Codex 重置排期",
    "general": "Codex 重置动态",
}
KIND_TEMPLATES = {
    "completed": "green",
    "scheduled": "orange",
    "general": "blue",
}


@dataclass
class Signal:
    handle: str
    account: str
    tweet_id: str
    created: datetime
    text: str
    url: str
    kind: str

    @property
    def key(self) -> str:
        return "%s:%s" % (self.handle, self.tweet_id)


def is_relevant(handle: str, text: str) -> bool:
    if not RESET_RE.search(text):
        return False
    if NEGATIVE_RE.search(text):
        return False
    if handle.lower() == "openai" and not OPENAI_CONTEXT_RE.search(text):
        return False
    return True


def classify(text: str) -> str:
    lower = text.lower()
    future = re.search(
        r"\b(tomorrow|tonight|soon|scheduled|coming|pending|will|next|later)\b|by eod",
        lower,
    )
    done = re.search(
        r"\b(landed|done|completed|complete|confirmed|finished|activated|live)\b",
        lower,
    )
    if future and not done:
        return "scheduled"
    if re.search(
        r"reset(s)?\s+(is\s+|has\s+)?(done|landed|live|completed|complete|"
        r"confirmed|finished|activated)|"
        r"reset\s+has\s+been\s+(activated|done|completed)|"
        r"reset\s+(landed|done|completed|confirmed)|"
        r"we\s+(just\s+)?reset(?!\s+(again|tomorrow|tonight|soon|later))|"
        r"resets?\s+(are|is)\s+(live|done|landed)|"
        r"banked reset\s+(is\s+)?(now\s+)?(online|available|live|active)|"
        r"已重置|重置已(完成|生效|落地)",
        lower,
    ):
        return "completed"
    if re.search(
        r"reset(s)?\s+(tomorrow|tonight|soon|scheduled|coming|pending|will)|"
        r"reset\s+(lands|hits|arrives)|"
        r"(will|going to|plan(s)? to|about to)\s+reset|"
        r"(global|another|banked)\s+reset\s+(tomorrow|tonight|soon)|"
        r"reset[^.\n]{0,80}\b(by|around|at)\b[^.\n]{0,30}\b"
        r"(pst|pdt|pt|utc|gmt|et|est|edt|am|pm)\b|"
        r"tomorrow[^.\n]{0,80}\breset\b|"
        r"明天[^。\n]{0,40}重置|今晚[^。\n]{0,40}重置|重置[^。\n]{0,40}(即将|计划|排期)",
        lower,
    ):
        return "scheduled"
    return "general"


def fetch_signals() -> List[Signal]:
    signals = []
    for handle, account in ACCOUNTS:
        try:
            tweets = fetch_profile_tweets(handle)
        except RuntimeError as e:
            raise RuntimeError(
                "读取 @%s 失败：%s\n如果 X 打不开，请在 .env 里设置 X_PROXY"
                "（例如 http://127.0.0.1:7890），或确认本机代理已开启。"
                % (handle, e)
            ) from None
        for tweet in tweets:
            text = tweet["text"]
            if not is_relevant(handle, text):
                continue
            created = datetime.fromtimestamp(
                tweet["created_ms"] / 1000, timezone.utc
            ).astimezone(BEIJING)
            signals.append(
                Signal(
                    handle=handle,
                    account=account,
                    tweet_id=tweet["id"],
                    created=created,
                    text=text,
                    url=tweet["url"],
                    kind=classify(text),
                )
            )
    signals.sort(key=lambda signal: signal.created, reverse=True)
    return signals


def _excerpt(text: str, limit: int = 700) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _link_label(signal: Signal) -> str:
    if signal.tweet_id.startswith("ts-"):
        return "查看账号主页"
    return "查看原推文"


def _signal_card(signal: Signal, now: datetime) -> Dict:
    elements = [
        feishu.md(
            "**判断**\n%s（自动识别，仅供参考）" % KIND_LABELS[signal.kind]
        ),
        feishu.md(
            "**账号**\n@%s（%s）" % (signal.handle, signal.account)
        ),
        feishu.md(
            "**发布时间**\n%s（北京时间）"
            % signal.created.strftime("%Y-%m-%d %H:%M")
        ),
        feishu.md("**推文内容**\n" + md_escape(_excerpt(signal.text))),
        feishu.md(feishu.link(_link_label(signal), signal.url)),
        feishu.note(
            "来源：Tibo（Codex 负责人）与 OpenAI 官方 X 账号 · "
            "请以 Codex 设置页的实际用量为准。"
        ),
    ]
    return feishu.make_card(
        KIND_TITLES[signal.kind],
        "@%s · %s" % (signal.handle, signal.created.strftime("%m-%d %H:%M")),
        KIND_TEMPLATES[signal.kind],
        elements,
    )


def _signal_fallback(signal: Signal) -> str:
    return "\n".join(
        [
            KIND_TITLES[signal.kind],
            "账号：@%s（%s）" % (signal.handle, signal.account),
            "时间：%s（北京时间）" % signal.created.strftime("%Y-%m-%d %H:%M"),
            "内容：" + _excerpt(signal.text),
            "原文：" + signal.url,
        ]
    )


def _print_preview(signals: List[Signal], now: datetime) -> None:
    print("Codex 重置信号（@thsottiaux + @OpenAI）：")
    if not signals:
        print("  没有识别到重置相关推文。")
        return
    for signal in signals:
        print(
            "  @%s %s [%s] %s"
            % (
                signal.handle,
                signal.created.strftime("%Y-%m-%d %H:%M"),
                KIND_LABELS[signal.kind],
                _excerpt(signal.text, 180).replace("\n", " "),
            )
        )
        print("    " + signal.url)


def run(dry_run: bool = False, force: bool = False) -> int:
    with state.locked():
        return _run(dry_run=dry_run, force=force)


def _run(dry_run: bool = False, force: bool = False) -> int:
    now = now_beijing()
    signals = fetch_signals()
    _print_preview(signals, now)

    st = state.load()
    cx = st.setdefault("codex", {})
    seen = set(cx.get("seen_ids") or [])
    baseline_done = bool(cx.get("baseline_done"))

    if dry_run:
        if not baseline_done and not force:
            print(
                "[dry-run] 首次运行只记录当前 %d 条动态作为基线，不发送消息。"
                % len(signals)
            )
            return 0
        new_signals = [signal for signal in signals if signal.key not in seen]
        if force:
            new_signals = signals
        if not new_signals:
            print("[dry-run] 没有新的重置动态，不会发送。")
        else:
            print("[dry-run] 将发送 %d 条消息：" % min(len(new_signals), 2))
            for signal in new_signals[:2]:
                print(
                    "  - @%s %s %s"
                    % (
                        signal.handle,
                        signal.created.strftime("%m-%d %H:%M"),
                        KIND_LABELS[signal.kind],
                    )
                )
                print("    " + _excerpt(signal.text, 200).replace("\n", " "))
        return 0

    if not baseline_done and not force:
        # 第一次运行只记录基线：没有重置信息就不发消息。
        cx["baseline_done"] = True
        cx["seen_ids"] = sorted(seen | {signal.key for signal in signals})[-500:]
        cx["last_check"] = now.isoformat()
        state.save(st)
        print("Codex：已记录基线（%d 条现有动态），不发送消息。" % len(signals))
        return 0

    new_signals = [signal for signal in signals if signal.key not in seen]
    if force:
        new_signals = signals[:2]
    if not new_signals:
        cx["baseline_done"] = True
        cx["last_check"] = now.isoformat()
        state.save(st)
        print("Codex：没有新的重置动态，不发送消息。")
        return 0

    for signal in new_signals[:2]:
        feishu.send_card(_signal_card(signal, now), _signal_fallback(signal))
        seen.add(signal.key)
        cx["seen_ids"] = sorted(seen)[-500:]
        cx["baseline_done"] = True
        cx["last_check"] = now.isoformat()
        state.save(st)
        print("Codex：已发送 @%s %s" % (signal.handle, signal.tweet_id))
    return 0
