"""查询 @zcode_ai 的推文，解析“智谱鸡蛋”活动。"""

from __future__ import annotations

import html as html_lib
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from . import feishu, state
from .config import BEIJING, WEEKDAYS, get, md_escape, now_beijing
from .xprofile import fetch_profile_tweets

# 2026-10-27 的「300M free GLM-5.3-Flash tokens ... Every day」推文仍在账号上，
# 但每日 300M 日常卡已经停发（只是没删帖）。按 ID 忽略这条旧推文，
# 避免它被当成当前可领的鸡蛋，或触发每日提醒。
IGNORED_TWEET_IDS = {"2114762939421139426"}

MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
TZ_OFFSETS = {
    "UTC": 0,
    "GMT": 0,
    "PST": -8,
    "PDT": -7,
    "PT": -8,
    "EST": -5,
    "EDT": -4,
}

_DATED_RE = re.compile(
    r"(?:(?P<mon>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+"
    r"(?P<day>\d{1,2})(?:st|nd|rd|th)?(?:\s*,\s*(?P<year>\d{4}))?"
    r"|(?P<zmonth>\d{1,2})月(?P<zday>\d{1,2})[日号]?)"
    r"\s*,?\s*(?P<hour>\d{1,2}):(?P<minute>\d{2})"
    r"\s*(?P<tz>UTC|GMT|PST|PDT|PT|EST|EDT|CST|北京时间)?",
    re.I,
)
_TIME_RE = re.compile(
    r"(?<![\d:])(?P<hour>\d{1,2}):(?P<minute>\d{2})"
    r"\s*(?P<tz>UTC|GMT|PST|PDT|PT|EST|EDT|CST|北京时间)?",
    re.I,
)


def is_offer(text: str) -> bool:
    lower = text.lower()
    return any(
        key in lower
        for key in ("claim", "free", "token", "giveaway", "领取", "免费", "白送", "鸡蛋", "额度", "亿")
    )


@dataclass
class TimeInfo:
    claims: List[datetime] = field(default_factory=list)
    claim_daily: Optional[Tuple[int, int]] = None
    claim_from: bool = False
    use_start: Optional[datetime] = None
    use_end: Optional[datetime] = None
    use_daily_start: Optional[Tuple[int, int]] = None
    use_daily_end: Optional[Tuple[int, int]] = None
    claim_raw: str = ""
    use_raw: str = ""


@dataclass
class Offer:
    tweet_id: str
    created: datetime
    text: str
    when: TimeInfo
    url: str = ""
    evergreen: bool = False
    expired: bool = False


def _is_chinese(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text))


def _tz_offset(tz_name: Optional[str], default_offset: int, chinese: bool) -> int:
    if not tz_name:
        return default_offset
    if tz_name == "北京时间":
        return 8
    key = tz_name.upper()
    if key == "CST":
        return 8 if chinese else -6
    return TZ_OFFSETS.get(key, default_offset)


def _make_dt(
    year: int,
    month: int,
    day: int,
    hour: int,
    minute: int,
    offset: int,
) -> Optional[datetime]:
    try:
        local = datetime(
            year,
            month,
            day,
            hour,
            minute,
            tzinfo=timezone(timedelta(hours=offset)),
        )
    except ValueError:
        return None
    return local.astimezone(BEIJING)


def _dated_tokens(
    segment: str,
    created_utc: datetime,
    chinese: bool,
    default_offset: int,
) -> List[Tuple[datetime, Tuple[int, int]]]:
    out = []
    for match in _DATED_RE.finditer(segment):
        mon = match.group("mon")
        if mon:
            month = MONTHS[mon[:3].lower()]
            day = int(match.group("day"))
            year_text = match.group("year")
            year = int(year_text) if year_text else created_utc.year
        else:
            month = int(match.group("zmonth"))
            day = int(match.group("zday"))
            year = created_utc.year
            year_text = None
        hour = int(match.group("hour"))
        minute = int(match.group("minute"))
        if hour > 23 or minute > 59:
            continue
        if not year_text:
            try:
                candidate = datetime(year, month, day, tzinfo=timezone.utc)
                if candidate.date() < (created_utc - timedelta(days=180)).date():
                    year += 1
            except ValueError:
                continue
        offset = _tz_offset(match.group("tz"), default_offset, chinese)
        dt = _make_dt(year, month, day, hour, minute, offset)
        if dt:
            out.append((dt, match.span()))
    return out


def _time_tokens(
    segment: str,
    chinese: bool,
    default_offset: int,
    date_hint: Optional[datetime] = None,
) -> List[Tuple[object, Tuple[int, int]]]:
    """没有日期的时间：date_hint 为空时返回北京时间钟点 (h, m)。"""
    out = []
    for match in _TIME_RE.finditer(segment):
        hour = int(match.group("hour"))
        minute = int(match.group("minute"))
        if hour > 23 or minute > 59:
            continue
        offset = _tz_offset(match.group("tz"), default_offset, chinese)
        if date_hint is None:
            bj = _make_dt(2000, 1, 1, hour, minute, offset)
            if bj:
                out.append(((bj.hour, bj.minute), match.span()))
        else:
            dt = _make_dt(
                date_hint.year,
                date_hint.month,
                date_hint.day,
                hour,
                minute,
                offset,
            )
            if dt:
                out.append((dt, match.span()))
    return out


def _segment_lines(text: str) -> Tuple[str, str]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    claim = ""
    use = ""
    for line in lines:
        if not claim and re.match(r"^(claim|领取|开领)", line, re.I):
            claim = line
        elif not use and re.match(r"^(use|使用|可用)", line, re.I):
            use = line
    if claim:
        parts = re.split(r"[.。]\s*(?=(?:use|使用|可用))", claim, maxsplit=1, flags=re.I)
        if len(parts) == 2:
            claim = parts[0]
            use = use or parts[1]
    if not claim:
        found = re.search(r"(?:Claim|领取)[^\n]*?\d{1,2}:\d{2}[^\n]*", text, re.I)
        if found:
            claim = found.group(0)
    if not use:
        found = re.search(r"(?:Use|使用|可用)[^\n]*?\d{1,2}:\d{2}[^\n]*", text, re.I)
        if found:
            use = found.group(0)
    return claim.strip(), use.strip()


def parse_when(text: str, created_utc: datetime) -> TimeInfo:
    claim, use = _segment_lines(text)
    chinese = _is_chinese(text)
    default_offset = 8 if chinese else 0
    info = TimeInfo(claim_raw=claim, use_raw=use)

    if claim:
        dated = _dated_tokens(claim, created_utc, chinese, default_offset)
        if dated:
            info.claims = [item[0] for item in dated]
        else:
            times = _time_tokens(claim, chinese, default_offset)
            if times:
                info.claim_daily = times[0][0]
        info.claim_from = bool(re.search(r"\bfrom\b|起|开始", claim, re.I))

    if use:
        dated = _dated_tokens(use, created_utc, chinese, default_offset)
        if len(dated) >= 2:
            info.use_start = dated[0][0]
            info.use_end = dated[1][0]
        elif len(dated) == 1:
            info.use_start = dated[0][0]
            tail = use[dated[0][1][1]:]
            tail_times = _time_tokens(
                tail, chinese, default_offset, date_hint=info.use_start
            )
            if tail_times:
                info.use_end = tail_times[0][0]
                if info.use_end <= info.use_start:
                    info.use_end += timedelta(days=1)
        else:
            times = _time_tokens(use, chinese, default_offset)
            if len(times) >= 2:
                info.use_daily_start = times[0][0]
                info.use_daily_end = times[1][0]
                if info.claims:
                    base = info.claims[0]
                    start = base.replace(
                        hour=info.use_daily_start[0],
                        minute=info.use_daily_start[1],
                        second=0,
                        microsecond=0,
                    )
                    end = base.replace(
                        hour=info.use_daily_end[0],
                        minute=info.use_daily_end[1],
                        second=0,
                        microsecond=0,
                    )
                    if end <= start:
                        end += timedelta(days=1)
                    info.use_start = start
                    info.use_end = end
            elif len(times) == 1:
                info.use_daily_start = times[0][0]
    return info


def parse_offer(tweet: Dict, now: datetime) -> Offer:
    created = datetime.fromtimestamp(tweet["created_ms"] / 1000, timezone.utc)
    text = tweet["text"]
    when = parse_when(text, created)
    evergreen = bool(
        re.search(r"every\s+day|daily|每天|每日", text, re.I)
    ) and not when.claims and not when.use_start
    expired = False
    if when.use_end:
        expired = now > when.use_end + timedelta(hours=1)
    elif when.claims:
        expired = now > max(when.claims) + timedelta(hours=24)
    elif when.claim_daily or when.use_daily_start:
        expired = False
    else:
        expired = now - created.astimezone(BEIJING) > timedelta(days=3)
    return Offer(
        tweet_id=tweet["id"],
        created=created,
        text=text,
        when=when,
        url=tweet.get("url", ""),
        evergreen=evergreen,
        expired=expired,
    )


def _headline(text: str) -> str:
    first = text.split("\n", 1)[0].strip()
    return first[:160]


def claim_text(offer: Offer, now: datetime) -> str:
    if offer.when.claim_daily:
        hour, minute = offer.when.claim_daily
        suffix = " 起" if offer.when.claim_from else ""
        return "每天 %02d:%02d%s（北京时间）" % (hour, minute, suffix)
    if offer.when.claims:
        lines = []
        for dt in offer.when.claims:
            extra = ""
            if dt < now - timedelta(minutes=1):
                extra = "，已开领"
            line = "%d月%d日 %02d:%02d（周%s%s）" % (
                dt.month,
                dt.day,
                dt.hour,
                dt.minute,
                WEEKDAYS[dt.weekday()],
                extra,
            )
            if offer.when.claim_from and len(offer.when.claims) == 1:
                line += " 起"
            lines.append(line)
        return "\n".join(lines) + "\n（北京时间）"
    if offer.when.claim_raw:
        return "未识别，原文：%s" % md_escape(offer.when.claim_raw)
    return "未识别，请看原文"


def use_text(offer: Offer) -> str:
    if offer.when.use_start and offer.when.use_end:
        start = offer.when.use_start
        end = offer.when.use_end
        if start.date() == end.date():
            return "%d月%d日 %02d:%02d – %02d:%02d（北京时间）" % (
                start.month,
                start.day,
                start.hour,
                start.minute,
                end.hour,
                end.minute,
            )
        return "%d月%d日 %02d:%02d – %d月%d日 %02d:%02d（北京时间）" % (
            start.month,
            start.day,
            start.hour,
            start.minute,
            end.month,
            end.day,
            end.hour,
            end.minute,
        )
    if offer.when.use_daily_start and offer.when.use_daily_end:
        start_h, start_m = offer.when.use_daily_start
        end_h, end_m = offer.when.use_daily_end
        prefix = "次日 " if (end_h, end_m) <= (start_h, start_m) else ""
        return "每天 %02d:%02d – %s%02d:%02d（北京时间）" % (
            start_h,
            start_m,
            prefix,
            end_h,
            end_m,
        )
    if offer.when.use_start:
        start = offer.when.use_start
        return "%d月%d日 %02d:%02d 起（北京时间）" % (
            start.month,
            start.day,
            start.hour,
            start.minute,
        )
    if offer.when.use_raw:
        return "未识别，原文：%s" % md_escape(offer.when.use_raw)
    return ""


def build_offer_card(
    offer: Offer,
    now: datetime,
    daily_footer: bool = False,
    daily_offer: Optional[Offer] = None,
) -> Dict:
    elements = [
        feishu.md("**活动**\n" + md_escape(_headline(offer.text))),
        feishu.md("**领取时间**\n" + claim_text(offer, now)),
    ]
    use = use_text(offer)
    if use:
        elements.append(feishu.md("**使用窗口**\n" + use))
    elements.extend(
        [
            feishu.md(
                "**领取方式**\n更新 ZCode 客户端 → 应用内弹窗领取 → "
                "切换到 Start Plan / Global Building 并选对应模型"
            ),
            feishu.md(feishu.link("查看原推文", offer.url)),
        ]
    )
    if daily_footer and daily_offer:
        elements.append(
            feishu.note(
                "另有每日活动：%s\n领取：%s"
                % (_headline(daily_offer.text), _plain_claim(daily_offer, now))
            )
        )
    elements.append(feishu.note("数量有限，领完即止 · 以 ZCode 客户端活动页为准"))
    subtitle = "@zcode_ai · %s 发布" % offer.created.astimezone(BEIJING).strftime(
        "%m-%d %H:%M"
    )
    return feishu.make_card("智谱鸡蛋可领", subtitle, "orange", elements)


def build_daily_card(offer: Offer, now: datetime) -> Dict:
    elements = [
        feishu.md("**每日额度**\n" + md_escape(_headline(offer.text))),
        feishu.md("**领取时间**\n" + claim_text(offer, now)),
    ]
    use = use_text(offer)
    if use:
        elements.append(feishu.md("**使用窗口**\n" + use))
    elements.extend(
        [
            feishu.md(
                "**领取方式**\n更新 ZCode 客户端 → 应用内弹窗领取 → "
                "切换到活动要求的通道并选对应模型"
            ),
            feishu.md(feishu.link("查看原推文", offer.url)),
            feishu.note(
                "每天自动检查；不想每天收到可把 ZCODE_DAILY_REMINDER 设为 0。"
            ),
        ]
    )
    return feishu.make_card(
        "今日智谱鸡蛋",
        "@zcode_ai · 每日可领 · %s" % now.strftime("%m-%d"),
        "orange",
        elements,
    )


def _plain_claim(offer: Offer, now: datetime) -> str:
    text = html_lib.unescape(claim_text(offer, now))
    return text.replace("\n（北京时间）", "（北京时间）").replace("\n", " / ")


def _fallback(offer: Offer, now: datetime, daily: bool) -> str:
    lines = ["今日智谱鸡蛋" if daily else "智谱鸡蛋可领"]
    lines.append("活动：" + _headline(offer.text))
    lines.append("领取时间：" + _plain_claim(offer, now))
    use = html_lib.unescape(use_text(offer))
    if use:
        lines.append("使用窗口：" + use.replace("\n", " / "))
    lines.append("原文：" + offer.url)
    return "\n".join(lines)


def fetch_tweets() -> List[Dict]:
    try:
        return fetch_profile_tweets("zcode_ai")
    except RuntimeError as e:
        raise RuntimeError(
            "%s\n如果 X 打不开，请在 .env 里设置 X_PROXY"
            "（例如 http://127.0.0.1:7890），或确认本机代理已开启。" % e
        ) from None


def _print_preview(offers: List[Offer], now: datetime) -> None:
    print("ZCode 推文解析：")
    if not offers:
        print("  没有识别到活动推文。")
        return
    for index, offer in enumerate(offers, 1):
        if offer.expired:
            status = "已结束"
        elif offer.evergreen:
            status = "每日可领"
        else:
            status = "可领"
        print(
            "[%s] %s 发布 · %s"
            % (
                index,
                offer.created.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M"),
                status,
            )
        )
        print("    活动：%s" % _headline(offer.text))
        print("    领取：%s" % _plain_claim(offer, now))
        use = use_text(offer)
        if use:
            print("    使用：%s" % use.replace("\n", " / "))
        print("    原文：%s" % (offer.url))


def run(dry_run: bool = False, force: bool = False) -> int:
    with state.locked():
        return _run(dry_run=dry_run, force=force)


def _run(dry_run: bool = False, force: bool = False) -> int:
    now = now_beijing()
    st = state.load()
    zcode_state = st.setdefault("zcode", {})
    # 每日 300M 日常卡自 2026-11-23 起已停发，默认关闭每日提醒；
    # 只有官方重新明确“每天”活动时才用 ZCODE_DAILY_REMINDER=1 打开。
    daily_enabled = (get("ZCODE_DAILY_REMINDER", "0") or "0").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )
    tweets = fetch_tweets()
    offers = [
        parse_offer(tweet, now)
        for tweet in tweets
        if is_offer(tweet["text"]) and tweet["id"] not in IGNORED_TWEET_IDS
    ]
    if (zcode_state.get("evergreen_offer") or {}).get("id") in IGNORED_TWEET_IDS:
        zcode_state.pop("evergreen_offer", None)
    # 每日活动的那条推文会被新推文挤出 X 页面的最近列表；
    # 第一次看到时把它存进状态，之后即使不在列表里也继续提醒。
    stored = zcode_state.get("evergreen_offer")
    if daily_enabled and stored and not any(offer.evergreen for offer in offers):
        if stored.get("id") in IGNORED_TWEET_IDS:
            stored = None
        try:
            stored_offer = parse_offer(stored, now)
        except (KeyError, TypeError, ValueError):
            stored_offer = None
        if stored_offer and stored_offer.evergreen and not stored_offer.expired:
            offers.append(stored_offer)
    offers.sort(key=lambda offer: offer.created, reverse=True)
    _print_preview(offers, now)

    seen = set(zcode_state.get("seen_offer_ids") or [])
    today = now.strftime("%Y-%m-%d")
    daily_offer = next(
        (offer for offer in offers if offer.evergreen and not offer.expired), None
    )
    if daily_offer and daily_enabled:
        zcode_state["evergreen_offer"] = {
            "id": daily_offer.tweet_id,
            "created_ms": int(daily_offer.created.timestamp() * 1000),
            "text": daily_offer.text,
            "url": daily_offer.url,
        }
    daily_due = (
        bool(daily_offer)
        and daily_enabled
        and (force or zcode_state.get("last_daily_notify_date") != today)
    )
    new_offers = [
        offer
        for offer in offers
        if (force or offer.tweet_id not in seen) and not offer.expired
    ][:2]

    messages = []
    dated_new = [offer for offer in new_offers if not offer.evergreen]
    if dated_new:
        for index, offer in enumerate(dated_new[:2]):
            include_daily = bool(daily_due and daily_offer and index == 0)
            messages.append(
                (
                    offer,
                    build_offer_card(
                        offer,
                        now,
                        daily_footer=include_daily,
                        daily_offer=daily_offer,
                    ),
                    include_daily,
                    False,
                )
            )
    elif daily_due and daily_offer:
        messages.append(
            (
                daily_offer,
                build_daily_card(daily_offer, now),
                True,
                True,
            )
        )

    if dry_run:
        if not messages:
            print("[dry-run] 没有新的可领活动，不会发送。")
        else:
            print("[dry-run] 本次会发送 %d 条消息：" % len(messages))
            for offer, _card, includes_daily, is_daily in messages:
                print(
                    "  - %s%s"
                    % (
                        "每日提醒" if is_daily else "新活动 " + offer.tweet_id,
                        "（含每日提醒）" if includes_daily and not is_daily else "",
                    )
                )
                print("    " + _plain_claim(offer, now))
        return 0

    if not messages:
        for offer in offers:
            if offer.expired:
                seen.add(offer.tweet_id)
        zcode_state["seen_offer_ids"] = sorted(seen)[-200:]
        zcode_state["last_check"] = now.isoformat()
        state.save(st)
        print("ZCode：没有新的可领活动。")
        return 0

    for offer in offers:
        if offer.expired:
            seen.add(offer.tweet_id)

    for offer, card, includes_daily, is_daily in messages:
        feishu.send_card(card, _fallback(offer, now, daily=is_daily))
        seen.add(offer.tweet_id)
        if includes_daily:
            zcode_state["last_daily_notify_date"] = today
        zcode_state["seen_offer_ids"] = sorted(seen)[-200:]
        zcode_state["last_check"] = now.isoformat()
        state.save(st)
        print("ZCode：已发送 %s" % ("每日提醒" if is_daily else offer.tweet_id))
    return 0
