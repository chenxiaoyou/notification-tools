"""检查 Codex 是否重置：直接读 Tibo（@thsottiaux）的 X 推文。"""

from __future__ import annotations

import hashlib
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Dict, List
from urllib.parse import quote_plus

from . import feishu, state
from .config import BEIJING, get, md_escape, now_beijing
from .httpclient import detect_proxy, fetch_text
from .xprofile import fetch_profile_tweets

DEFAULT_ACCOUNTS = (
    ("thsottiaux", "Tibo · Codex 负责人"),
)
# 兼容旧引用；实际监控账号由 accounts() 读取 CODEX_X_HANDLES
ACCOUNTS = DEFAULT_ACCOUNTS
NEWS_URL = (
    "https://news.google.com/rss/search?q=%s&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"
)
NEWS_QUERY = "(Codex reset OR Codex 重置) when:2d"
RESET_RE = re.compile(r"\breset(s|ting)?\b|banked reset|usage reset|quota reset|limit reset|重置", re.I)
# 只看最近 24h 的推文，抓取中断恢复后也不把过期动态当成新消息推送。
RECENT_WINDOW = timedelta(hours=24)
# 已知的误报推文（如产品音效里的 "reset button"），按 ID 忽略
IGNORED_TWEET_IDS = frozenset({"2135894450614550969"})
NEGATIVE_RE = re.compile(
    r"\bno reset\b|\bnot reset\b|\bwon'?t reset\b|\bwill not reset\b|"
    r"\bno plans? to reset\b|\bnot resetting\b|没有重置|不会重置|不重置|"
    r"password|e-?mail|2fa|two-factor|account recovery|api key",
    re.I,
)
# 与用量/额度无关的 reset 用法（UI 按钮、主题/音效/密码重置等）
NOISE_RE = re.compile(
    r"\breset\s+(?:button|style|theme|layout|animation|sound|settings|preferences|zoom|scroll|shortcut)s?\b|"
    r"\b(?:style|theme|layout|animation|sound|settings|preferences)\s+reset\b|"
    r"\breset\s+(?:your\s+)?password\b|\bpassword\s+reset\b|\breset\s+(?:link|code|email)\b|"
    r"\bresetting\s+(?:theme|style|sound|settings|password|layout|animation)\b",
    re.I,
)
# 明确的「用量/额度重置」表述
STRONG_RESET_RE = re.compile(
    r"\b(?:usage|quota|limit|banked|weekly|window|rate[- ]limit)\s+resets?\b|"
    r"\bresets?\s+(?:is|are|has|have|will|can|landing|lands|hits|arrives|tomorrow|tonight|soon|"
    r"scheduled|coming|pending|done|live|completed|complete|confirmed|finished|activated|by)\b|"
    r"\b(?:we|they)\s+(?:just\s+)?reset\b|\b(?:just|already)\s+reset\b|"
    r"\b(?:global|another|banked|full)\s+resets?\b|"
    r"\bresetting\s+(?:now|soon|today|tomorrow|tonight|in\s+\d+|usage|limits?|quotas?|credits?|plans?)\b|"
    r"已重置|重置已|重置额度|额度重置|重置卡|重置次数|重置了|"
    r"重置(?:完成|生效|落地|开始|恢复|提前|明天|今晚|即将|计划|排期)|"
    r"重置[^。\n]{0,30}(?:额度|次数|完成|生效|落地|开始|恢复|提前|明天|今晚)",
    re.I,
)
# 出现在用量/额度语境里才把普通 reset 当成重置动态
RESET_CONTEXT_RE = re.compile(
    r"\b(?:usage|quota|limit|limits|credit|credits|rate|capacity|window|5h|weekly|week|plan|"
    r"banked|allowance|tokens?|messages?|codex|subscription)\b|"
    r"用量|额度|配额|限流|次数|订阅|套餐|会员|重置卡|周限|月限",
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
    if NEGATIVE_RE.search(text) or NOISE_RE.search(text):
        return False
    # 必须出现明确的动作/时间表述，或处于用量/额度语境，避免 reset button 这类误报
    return bool(STRONG_RESET_RE.search(text) or RESET_CONTEXT_RE.search(text))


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


def accounts() -> List[tuple]:
    """监控的 X 账号列表；可用 CODEX_X_HANDLES=thsottiaux,other 覆盖。"""
    raw = (get("CODEX_X_HANDLES") or "").replace("，", ",")
    handles = [part.strip().lstrip("@") for part in raw.split(",") if part.strip()]
    if not handles:
        return list(DEFAULT_ACCOUNTS)
    return [(handle, "X 账号") for handle in dict.fromkeys(handles)]


def _news_fallback_enabled() -> bool:
    value = (get("CODEX_NEWS_FALLBACK", "1") or "1").strip().lower()
    return value not in ("0", "false", "no", "off")


def parse_news_signals(xml_text: str) -> List[Signal]:
    """解析 Google News RSS：X 源不可用时的备用来源，用标题做关键词判断。"""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise RuntimeError("Google News RSS 解析失败：%s" % e) from None
    signals: List[Signal] = []
    for node in root.iter("item"):
        title = " ".join((node.findtext("title") or "").split())
        link = (node.findtext("link") or "").strip()
        if not title or not link or not is_relevant("google-news", title):
            continue
        try:
            created = parsedate_to_datetime(node.findtext("pubDate") or "")
        except (TypeError, ValueError, OverflowError):
            continue
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        created = created.astimezone(BEIJING)
        tweet_id = "news-" + hashlib.sha1(link.encode("utf-8")).hexdigest()[:16]
        signals.append(
            Signal(
                handle="google-news",
                account="Google News 备用源",
                tweet_id=tweet_id,
                created=created,
                text=title,
                url=link,
                kind=classify(title),
            )
        )
    signals.sort(key=lambda signal: signal.created, reverse=True)
    return signals


def fetch_news_signals() -> List[Signal]:
    url = NEWS_URL % quote_plus(NEWS_QUERY)
    try:
        xml_text = fetch_text(url, proxy=detect_proxy(), timeout=15, retries=2)
    except RuntimeError as e:
        raise RuntimeError("Google News 备用源读取失败：%s" % e) from None
    return parse_news_signals(xml_text)


def fetch_signals() -> List[Signal]:
    signals = []
    errors = []
    for handle, account in accounts():
        try:
            tweets = fetch_profile_tweets(handle)
        except RuntimeError as e:
            errors.append("读取 @%s 失败：%s" % (handle, e))
            continue
        for tweet in tweets:
            if tweet["id"] in IGNORED_TWEET_IDS:
                continue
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
    if errors and signals:
        for err in errors:
            print("Codex 部分账号读取失败：%s" % err, file=sys.stderr)
    if errors and not signals:
        if not _news_fallback_enabled():
            raise RuntimeError(
                "；".join(errors)
                + "\n如果 X 打不开，请在 .env 里设置 X_PROXY"
                "（例如 http://127.0.0.1:7890），或确认本机代理已开启。"
            )
        for err in errors:
            print("Codex X 源不可用：%s" % err, file=sys.stderr)
        try:
            news = fetch_news_signals()
            print("Codex 已改用 Google News 备用源（%d 条相关新闻）" % len(news), file=sys.stderr)
            return news
        except RuntimeError as news_error:
            errors.append(str(news_error))
        raise RuntimeError(
            "；".join(errors)
            + "\n如果 X 打不开，请在 .env 里设置 X_PROXY"
            "（例如 http://127.0.0.1:7890），或确认本机代理已开启。"
        )
    signals.sort(key=lambda signal: signal.created, reverse=True)
    return signals


def _excerpt(text: str, limit: int = 700) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _link_label(signal: Signal) -> str:
    if signal.tweet_id.startswith("news-"):
        return "查看报道"
    if signal.tweet_id.startswith("ts-"):
        return "查看账号主页"
    return "查看原推文"


def _signal_card(signal: Signal) -> Dict:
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
            "来源：Tibo（Codex 负责人）的 X 账号 · "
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


def _print_preview(signals: List[Signal]) -> None:
    print("Codex 重置信号（%s）：" % "、".join("@" + handle for handle, _ in accounts()))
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
    cutoff = now - RECENT_WINDOW
    signals = [signal for signal in fetch_signals() if signal.created >= cutoff]
    _print_preview(signals)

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

    if not baseline_done:
        # 第一次运行只记录基线：没有重置信息就不发消息。
        cx["baseline_done"] = True
        seen |= {signal.key for signal in signals}
        cx["seen_ids"] = sorted(seen)[-500:]
        if not force:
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
        feishu.send_card(_signal_card(signal), _signal_fallback(signal))
        seen.add(signal.key)
        cx["seen_ids"] = sorted(seen)[-500:]
        cx["baseline_done"] = True
        cx["last_check"] = now.isoformat()
        state.save(st)
        print("Codex：已发送 @%s %s" % (signal.handle, signal.tweet_id))
    return 0
