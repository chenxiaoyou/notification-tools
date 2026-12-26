"""每周推送大模型厂商股价趋势与原因分析。

每周六 10:00 汇总 5 家上市大模型厂商的本周涨跌幅、近 4 周周涨跌和趋势标签，
抓取本周相关新闻标题，调用 AI 分析涨跌原因，生成一张飞书卡片。

数据来源（公开接口，无需 Key）：
    美股日 K：新浪 US_MinKService.getDailyK
    港股/A 股日 K：腾讯 fqkline
    本周新闻：Google News RSS（最近 7 天，走系统代理）
    原因分析：复用群日报 LLM 配置（DIGEST_LLM_BASE_URL / DIGEST_LLM_API_KEY / DIGEST_LLM_MODEL）

用法：
    ./run.sh stocks --dry-run   # 打印预览（含走势与原因分析），不发送
    ./run.sh stocks             # 抓取并推送周报
"""

from __future__ import annotations

import json
import re
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Dict, List, NamedTuple, Optional, Tuple
from urllib.parse import quote_plus

from . import feishu
from .config import BEIJING, WEEKDAYS, md_escape, now_beijing
from .groupdigest import call_llm
from .httpclient import detect_proxy, fetch_text
from .util import cut as _cut

SINA_KLINE_URL = (
    "https://stock.finance.sina.com.cn/usstock/api/json_v2.php/"
    "US_MinKService.getDailyK?symbol=%s&___qn=3"
)
TENCENT_KLINE_URL = (
    "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=%s,day,,,50,qfq"
)
NEWS_URL = (
    "https://news.google.com/rss/search?q=%s&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"
)
KLINE_BARS = 60
TREND_WEEKS = 4
NEWS_DAYS = 7
NEWS_MAX = 5
FETCH_WORKERS = 4
FLAT_PCT = 0.05


class Stock(NamedTuple):
    symbol: str
    name: str
    ticker: str
    market: str


# 追踪的上市大模型厂商：美股 / 港股。
STOCKS: Tuple[Stock, ...] = (
    Stock("ANT", "Anthropic", "ANT", "US"),
    Stock("GOOGL", "谷歌", "GOOGL", "US"),
    Stock("SPCX", "SpaceXAI", "SPCX", "US"),
    Stock("hk02513", "智谱", "02513.HK", "HK"),
    Stock("hk00100", "MiniMax", "00100.HK", "HK"),
)

# (市场代码, 卡片分组标题, 货币符号)
MARKETS: Tuple[Tuple[str, str, str], ...] = (
    ("US", "美股", "$"),
    ("HK", "港股", "HK$"),
)
MARKET_LABELS = {code: label for code, label, _symbol in MARKETS}

SYSTEM_PROMPT = (
    "你是严谨的二级市场研究员，根据给定的一周股价走势和相关新闻标题，"
    "分析大模型厂商股价涨跌的原因。只依据输入信息与公开常识，不编造具体事件、数字或公告；"
    "分析仅供参考，不构成投资建议。只输出严格 JSON，不要 Markdown 代码块或额外文字：\n"
    '{"summary":"整体概览","reasons":[{"name":"公司名","text":"原因"}]}'
)


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_sina_bars(text: str) -> List[Dict[str, Any]]:
    """解析新浪美股日 K 响应，返回按日期升序的 [{date, close}]。"""
    try:
        rows = json.loads(text)
    except (TypeError, ValueError) as e:
        raise RuntimeError("美股 K 线解析失败: %s" % e) from None
    if not isinstance(rows, list):
        raise RuntimeError("美股 K 线返回格式异常")
    bars: List[Dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        day = str(row.get("d") or "")
        close = _num(row.get("c"))
        if day and close is not None and close > 0:
            bars.append({"date": day, "close": close})
    if not bars:
        raise RuntimeError("美股 K 线为空")
    bars.sort(key=lambda bar: bar["date"])
    return bars[-KLINE_BARS:]


def parse_tencent_bars(text: str, symbol: str) -> List[Dict[str, Any]]:
    """解析腾讯港股/A 股日 K 响应，返回按日期升序的 [{date, close}]。"""
    try:
        payload = json.loads(text)
        data = payload.get("data") if isinstance(payload, dict) else None
        node = data.get(symbol) if isinstance(data, dict) else None
    except (TypeError, ValueError, AttributeError) as e:
        raise RuntimeError("%s K 线解析失败: %s" % (symbol, e)) from None
    if not isinstance(node, dict):
        raise RuntimeError("%s K 线返回格式异常" % symbol)
    rows = node.get("qfqday") or node.get("day") or []
    bars: List[Dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 3:
            continue
        day = str(row[0])
        close = _num(row[2])
        if day and close is not None and close > 0:
            bars.append({"date": day, "close": close})
    if not bars:
        raise RuntimeError("%s K 线为空" % symbol)
    bars.sort(key=lambda bar: bar["date"])
    return bars[-KLINE_BARS:]


def _fetch_text(url: str, timeout: int = 20) -> str:
    """行情接口先直连，失败时再走探测到的代理，策略与新闻抓取保持接近。"""
    try:
        return fetch_text(url, timeout=timeout)
    except RuntimeError:
        proxy = detect_proxy()
        if proxy:
            return fetch_text(url, proxy=proxy, timeout=timeout, retries=1)
        raise


def fetch_bars(stock: Stock) -> List[Dict[str, Any]]:
    if stock.market == "US":
        text = _fetch_text(SINA_KLINE_URL % stock.symbol)
        return parse_sina_bars(text)
    text = _fetch_text(TENCENT_KLINE_URL % stock.symbol)
    return parse_tencent_bars(text, stock.symbol)


def trend_label(pcts: List[float]) -> str:
    """根据最近若干周涨跌幅判断连续涨跌或转折。"""
    if not pcts:
        return ""
    latest = pcts[-1]
    if abs(latest) < FLAT_PCT:
        return "本周持平"
    sign = 1 if latest > 0 else -1
    streak = 0
    for pct in reversed(pcts):
        if sign * pct > 0:
            streak += 1
        else:
            break
    word = "涨" if sign > 0 else "跌"
    if streak >= 2:
        return "连%s %d 周" % (word, streak)
    if len(pcts) >= 2:
        return "本周转%s" % word
    return "本周上%s" % word if sign > 0 else "本周下%s" % word


def weekly_summary(bars: List[Dict[str, Any]], weeks: int = TREND_WEEKS) -> Dict[str, Any]:
    """把日 K 按自然周聚合，返回本周涨跌幅、近 N 周周涨跌、周内涨跌天数与趋势标签。"""
    empty = {
        "has_data": False,
        "week_start": "",
        "last_date": "",
        "change": None,
        "pct_series": [],
        "up_days": 0,
        "down_days": 0,
        "trend": "",
    }
    if not bars:
        return empty
    groups: List[Dict[str, Any]] = []
    for bar in sorted(bars, key=lambda item: item.get("date") or ""):
        try:
            day = date.fromisoformat(str(bar["date"]))
        except (KeyError, ValueError):
            continue
        monday = day - timedelta(days=day.weekday())
        if not groups or groups[-1]["monday"] != monday:
            groups.append({"monday": monday, "bars": []})
        groups[-1]["bars"].append(bar)
    if not groups:
        return empty
    series: List[Dict[str, Any]] = []
    prev_close: Optional[float] = None
    for group in groups:
        close = group["bars"][-1]["close"]
        pct = None if not prev_close else (close / prev_close - 1) * 100
        series.append({"monday": group["monday"], "bars": group["bars"], "close": close, "pct": pct})
        prev_close = close
    latest = series[-1]
    all_pcts = [round(item["pct"], 4) for item in series if item["pct"] is not None]
    pcts = all_pcts[-weeks:]
    change = None if latest["pct"] is None else round(latest["pct"], 4)
    prev_week_close = series[-2]["close"] if len(series) >= 2 else None
    closes = ([prev_week_close] if prev_week_close else []) + [bar["close"] for bar in latest["bars"]]
    up_days = down_days = 0
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        if diff > 0:
            up_days += 1
        elif diff < 0:
            down_days += 1
    return {
        "has_data": True,
        "week_start": latest["monday"].isoformat(),
        "last_date": str(latest["bars"][-1]["date"]),
        "change": change,
        "pct_series": pcts,
        "up_days": up_days,
        "down_days": down_days,
        "trend": trend_label(all_pcts),
    }


def parse_news(xml_text: str, week_start: date) -> List[Dict[str, str]]:
    """解析 Google News RSS，只保留本周内的标题，去重并截断来源后缀。"""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise RuntimeError("新闻 RSS 解析失败: %s" % e) from None
    items: List[Dict[str, str]] = []
    seen = set()
    for node in root.iter("item"):
        title = " ".join((node.findtext("title") or "").split())
        if not title:
            continue
        pub = node.findtext("pubDate") or ""
        try:
            published = parsedate_to_datetime(pub)
        except (TypeError, ValueError, OverflowError):
            published = None
        if published is not None:
            if published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)
            published = published.astimezone(BEIJING)
            if published.date() < week_start:
                continue
        title = _cut(re.sub(r"\s+-\s+[^-]+$", "", title).strip(), 100)
        if not title or title in seen:
            continue
        seen.add(title)
        items.append({
            "date": published.strftime("%m-%d") if published is not None else "",
            "title": title,
        })
        if len(items) >= NEWS_MAX:
            break
    return items


def fetch_news(stock: Stock, week_start: date, proxy: Optional[str] = None) -> List[Dict[str, str]]:
    query = quote_plus("%s when:%dd" % (stock.name, NEWS_DAYS))
    text = fetch_text(
        NEWS_URL % query,
        proxy=proxy if proxy is not None else detect_proxy(),
        timeout=15,
        retries=2,
    )
    return parse_news(text, week_start)


def fetch_all_news(stocks: Tuple[Stock, ...], week_start: date) -> Dict[str, List[Dict[str, str]]]:
    news: Dict[str, List[Dict[str, str]]] = {}
    proxy = detect_proxy()  # 探测一次即可，避免每只股票都起一个 scutil 子进程
    with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
        futures = {pool.submit(fetch_news, stock, week_start, proxy): stock for stock in stocks}
        for future, stock in futures.items():
            try:
                news[stock.name] = future.result()
            except Exception as e:
                print("新闻获取失败：%s（%s）" % (stock.name, e), file=sys.stderr)
                news[stock.name] = []
    return news


def collect_trends() -> Dict[str, Dict[str, Any]]:
    trends: Dict[str, Dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
        futures = {pool.submit(fetch_bars, stock): stock for stock in STOCKS}
        for future, stock in futures.items():
            try:
                trends[stock.name] = weekly_summary(future.result())
            except Exception as e:
                print("行情获取失败：%s（%s）" % (stock.name, e), file=sys.stderr)
                trends[stock.name] = weekly_summary([])
    return trends


def build_items(trends: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for stock in STOCKS:
        item: Dict[str, Any] = {
            "name": stock.name,
            "ticker": stock.ticker,
            "market": stock.market,
        }
        item.update(trends.get(stock.name) or weekly_summary([]))
        items.append(item)
    return items


def mark_staleness(items: List[Dict[str, Any]], today: date) -> None:
    """标记本周行情缺失/陈旧的标的，避免把旧一周数据当成本周展示。"""
    active = [item for item in items if item.get("has_data") and item.get("week_start")]
    for item in items:
        item["stale"] = False
        item["stale_note"] = ""
    if not active:
        return
    latest_week = max(str(item["week_start"]) for item in active)
    latest_date = max(str(item["last_date"]) for item in active)
    try:
        latest_day = date.fromisoformat(latest_date)
    except ValueError:
        latest_day = None
    if latest_day is not None and (today - latest_day).days > 10:
        for item in active:
            item["stale"] = True
            item["stale_note"] = "行情数据陈旧（最近 %s）" % item["last_date"]
        return
    for item in active:
        note = ""
        if str(item["week_start"]) < latest_week:
            note = "本周数据未更新（最近 %s）" % item["last_date"]
        elif latest_day is not None:
            try:
                lag = (latest_day - date.fromisoformat(str(item["last_date"]))).days
            except ValueError:
                lag = 0
            if lag > 5:
                note = "数据未更新（最近 %s）" % item["last_date"]
        if note:
            item["stale"] = True
            item["stale_note"] = note


def build_analysis_messages(
    items: List[Dict[str, Any]],
    news_by_name: Dict[str, List[Dict[str, str]]],
    start: date,
    end: date,
) -> List[Dict[str, str]]:
    lines = ["统计区间：%s 至 %s（北京时间）" % (start.isoformat(), end.isoformat()), ""]
    for item in items:
        label = MARKET_LABELS[item["market"]]
        lines.append("### %s（%s，%s）" % (item["name"], item["ticker"], label))
        lines.append("本周走势：%s" % describe_trend(item))
        if item["pct_series"]:
            lines.append("近 %d 周周涨跌：%s" % (
                len(item["pct_series"]), format_pct_series(item["pct_series"])))
        news = news_by_name.get(item["name"]) or []
        if news:
            lines.append("本周相关新闻：")
            for entry in news:
                prefix = "[%s] " % entry["date"] if entry.get("date") else ""
                lines.append("- %s%s" % (prefix, entry["title"]))
        else:
            lines.append("本周相关新闻：无")
        lines.append("")
    lines.append('请输出严格 JSON：{"summary": "...", "reasons": [{"name": "...", "text": "..."}]}')
    lines.append(
        "要求：summary 不超过 60 字，概括本周整体趋势与主要原因；reasons 必须覆盖以上 %d 家公司，"
        "name 与标题里的公司名完全一致，每条不超过 50 字，只解释涨跌原因，不要重复走势数字；"
        "没有相关新闻时写“消息面平静，随板块波动”；不要编造输入中没有的事件或数字。" % len(items)
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "\n".join(lines).strip()},
    ]


_NAME_ALIASES = {
    "google": "谷歌",
    "alphabet": "谷歌",
    "googledeepmind": "谷歌",
    "spacex": "SpaceXAI",
    "xai": "SpaceXAI",
    "spacexai": "SpaceXAI",
    "智谱ai": "智谱",
    "zhipu": "智谱",
    "zhipuai": "智谱",
}


def _name_key(name: str) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(name).lower())


def _resolve_name(name: str, valid_names: List[str]) -> Optional[str]:
    key = _name_key(name)
    if not key:
        return None
    for valid in valid_names:
        if _name_key(valid) == key:
            return valid
    alias = _NAME_ALIASES.get(key)
    return alias if alias in valid_names else None


def parse_analysis(raw: str, valid_names: List[str], issues: Optional[List[str]] = None) -> Dict[str, Any]:
    text = (raw or "").strip()
    text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("模型输出不是 JSON")
    try:
        data = json.loads(text[start : end + 1])
    except ValueError as e:
        raise ValueError("模型输出 JSON 解析失败: %s" % e) from None
    if not isinstance(data, dict):
        raise ValueError("模型输出不是 JSON 对象")
    summary = _cut(" ".join(str(data.get("summary") or "").split()), 120)
    valid = set(valid_names)
    reasons: Dict[str, Dict[str, str]] = {}
    raw_reasons = data.get("reasons")
    rows: List[Any] = []
    if isinstance(raw_reasons, dict):
        rows = [{"name": key, "text": value} for key, value in raw_reasons.items()]
    elif isinstance(raw_reasons, list):
        rows = raw_reasons
    for row in rows:
        if not isinstance(row, dict):
            if issues is not None:
                issues.append("条目不是对象：%s" % _cut(str(row), 80))
            continue
        raw_name = str(row.get("name") or "")
        resolved = _resolve_name(raw_name, valid_names)
        value = row.get("text")
        if isinstance(value, dict):
            value = value.get("text") or ""
        body = _cut(" ".join(str(value or "").split()), 90)
        if resolved not in valid:
            if issues is not None:
                issues.append("公司名未匹配：%s" % (raw_name or "<空>"))
            continue
        if not body:
            if issues is not None:
                issues.append("原因文本为空：%s" % resolved)
            continue
        if resolved in reasons:
            if issues is not None:
                issues.append("重复条目：%s" % resolved)
            continue
        reasons[resolved] = {"name": resolved, "text": body}
    ordered = [reasons[name] for name in valid_names if name in reasons]
    if issues is not None:
        missing = [name for name in valid_names if name not in reasons]
        if missing:
            issues.append("未覆盖公司：%s" % "、".join(missing))
    if not summary and not ordered:
        raise ValueError("模型没有返回有效分析")
    return {"summary": summary, "reasons": ordered}


def _log_empty_reasons(stage: str, raw: str, issues: List[str]) -> None:
    print("[stocks] %s模型未返回可用 reasons" % stage, file=sys.stderr)
    print("[stocks] %s模型原始输出：%s" % (stage, _cut(" ".join((raw or "").split()), 2000)), file=sys.stderr)
    if issues:
        print("[stocks] %s匹配失败原因：%s" % (stage, "；".join(issues)), file=sys.stderr)


def analyze(
    items: List[Dict[str, Any]],
    news_by_name: Dict[str, List[Dict[str, str]]],
    start: date,
    end: date,
) -> Dict[str, Any]:
    valid_names = [item["name"] for item in items]
    messages = build_analysis_messages(items, news_by_name, start, end)
    raw = call_llm(messages, timeout=120, retries=2, json_mode=True, max_tokens=4000)
    first_issues: List[str] = []
    result = parse_analysis(raw, valid_names, issues=first_issues)
    if result["reasons"]:
        return result
    _log_empty_reasons("首次", raw, first_issues)
    # 模型偶尔只给 summary 不写 reasons: 追问一次, 仍失败就保留 summary
    follow_up = messages + [
        {"role": "assistant", "content": raw},
        {"role": "user", "content": "reasons 为空或公司名不匹配。请重新输出严格 JSON，reasons 必须覆盖全部 %d 家公司，name 与给定名称完全一致。" % len(valid_names)},
    ]
    follow_raw = ""
    follow_issues: List[str] = []
    try:
        follow_raw = call_llm(follow_up, timeout=120, retries=2, json_mode=True, max_tokens=4000)
        retry = parse_analysis(follow_raw, valid_names, issues=follow_issues)
    except Exception as e:
        if follow_raw:
            print("[stocks] 追问模型原始输出：%s" % _cut(" ".join(follow_raw.split()), 2000), file=sys.stderr)
        print("[stocks] 追问失败：%s" % e, file=sys.stderr)
        return result
    if retry["reasons"]:
        if not retry["summary"]:
            retry["summary"] = result.get("summary") or ""
        return retry
    _log_empty_reasons("追问", follow_raw, follow_issues)
    return result


def change_parts(change: Optional[float]) -> Tuple[str, str]:
    """返回 (飞书颜色, 涨跌幅文本)；按 A 股习惯红涨绿跌。"""
    if change is None:
        return "grey", "数据不足"
    if change > 0:
        return "red", "▲ +%.2f%%" % change
    if change < 0:
        return "green", "▼ %.2f%%" % change
    return "grey", "0.00%"


def format_pct_series(pcts: List[float]) -> str:
    return " → ".join(("+%.1f%%" % pct if pct > 0 else "%.1f%%" % pct) for pct in pcts)


def trend_color(trend: str) -> str:
    if "涨" in trend:
        return "red"
    if "跌" in trend:
        return "green"
    return "grey"


def pct_span(pct: float) -> str:
    text = "+%.1f%%" % pct if pct > 0 else "%.1f%%" % pct
    color = "red" if pct > 0 else ("green" if pct < 0 else "grey")
    return "<font color='%s'>%s</font>" % (color, text)


def stats_line_md(item: Dict[str, Any]) -> str:
    """趋势与周内涨跌：连涨 2 周 · 4 个交易日 2 涨 2 跌。"""
    if item["change"] is None:
        return ""
    sep = "<font color='grey'> · </font>"
    parts: List[str] = []
    if item["trend"]:
        parts.append("<font color='%s'>%s</font>" % (
            trend_color(item["trend"]), md_escape(item["trend"])))
    total_days = item["up_days"] + item["down_days"]
    if total_days:
        bits = ["<font color='grey'>%d 个交易日</font>" % total_days]
        if item["up_days"]:
            bits.append("<font color='red'>%d 涨</font>" % item["up_days"])
        if item["down_days"]:
            bits.append("<font color='green'>%d 跌</font>" % item["down_days"])
        parts.append(" ".join(bits))
    return sep.join(parts)


def weeks_line_md(item: Dict[str, Any]) -> str:
    """近 N 周周涨跌走势：近 4 周 +5.0% → -2.0% → ...。"""
    if item["change"] is None or not item["pct_series"]:
        return ""
    arrow = "<font color='grey'> → </font>"
    spans = [pct_span(pct) for pct in item["pct_series"]]
    return "<font color='grey'>近 %d 周</font> %s" % (len(item["pct_series"]), arrow.join(spans))


def trend_line(item: Dict[str, Any]) -> str:
    if item["change"] is None:
        return ""
    parts: List[str] = []
    if item["trend"]:
        parts.append(item["trend"])
    total_days = item["up_days"] + item["down_days"]
    if total_days:
        parts.append("%d 日 %d 涨 %d 跌" % (total_days, item["up_days"], item["down_days"]))
    if item["pct_series"]:
        parts.append("近 %d 周 %s" % (len(item["pct_series"]), format_pct_series(item["pct_series"])))
    return " · ".join(parts)


def describe_trend(item: Dict[str, Any]) -> str:
    if not item["has_data"]:
        return "暂无行情数据"
    if item.get("stale_note"):
        return str(item["stale_note"])
    if item["change"] is None:
        return "数据不足，无法计算周涨跌"
    parts = ["本周 %+.2f%%" % item["change"]]
    if item["trend"]:
        parts.append(item["trend"])
    total_days = item["up_days"] + item["down_days"]
    if total_days:
        parts.append("%d 日 %d 涨 %d 跌" % (total_days, item["up_days"], item["down_days"]))
    return "，".join(parts)


def _change_text(item: Dict[str, Any]) -> Tuple[str, str]:
    if not item["has_data"]:
        return "grey", "暂无数据"
    return change_parts(item["change"])


def header_title(now) -> str:
    return "股价周报 · %s 周%s" % (now.strftime("%m-%d"), WEEKDAYS[now.weekday()])


def stock_block(item: Dict[str, Any]) -> Dict[str, Any]:
    """单只股票的小卡片：首行左右对齐公司与周涨跌，下面分行展示趋势和近 N 周。"""
    color, text = _change_text(item)
    header = {
        "tag": "column_set", "flex_mode": "none", "horizontal_spacing": "8px",
        "columns": [
            {"tag": "column", "width": "weighted", "weight": 1, "elements": [
                {"tag": "markdown", "content": "**%s** <font color='grey'>%s</font>" % (
                    md_escape(item["name"]), md_escape(item["ticker"]))},
            ]},
            {"tag": "column", "width": "110px", "elements": [
                {"tag": "markdown", "content": "**<font color='%s'>%s</font>**" % (color, text),
                 "text_align": "right"},
            ]},
        ],
    }
    elements: List[Dict[str, Any]] = [header]
    stats = stats_line_md(item)
    if stats:
        elements.append(feishu.md(stats))
    weeks = weeks_line_md(item)
    if weeks:
        elements.append(feishu.md(weeks))
    if item.get("stale_note"):
        elements.append(feishu.md("<font color='orange'>%s</font>" % md_escape(item["stale_note"])))
    return {
        "tag": "interactive_container", "width": "fill", "has_border": True,
        "border_color": "grey-300", "corner_radius": "8px",
        "padding": "8px 10px 8px 10px", "vertical_spacing": "4px",
        "elements": elements,
    }


def overview_block(summary: str) -> Dict[str, Any]:
    return {
        "tag": "interactive_container", "width": "fill",
        "background_style": "grey-50", "corner_radius": "8px",
        "padding": "8px 10px 8px 10px", "vertical_spacing": "4px",
        "elements": [feishu.md("**本周概览**"), feishu.md(md_escape(summary))],
    }


def build_card(
    items: List[Dict[str, Any]],
    analysis: Dict[str, Any],
    now,
    start: date,
    end: date,
) -> Dict[str, Any]:
    elements: List[Dict[str, Any]] = []
    summary = (analysis or {}).get("summary") or ""
    reasons = (analysis or {}).get("reasons") or []
    if summary:
        elements.append(overview_block(summary))
    for code, label, _symbol in MARKETS:
        rows = [item for item in items if item["market"] == code]
        if not rows:
            continue
        elements.append(feishu.md("**%s**" % label))
        elements.extend(stock_block(item) for item in rows)
    if reasons:
        elements.append({"tag": "hr", "margin": "2px 0"})
        elements.append(feishu.md("**原因分析**"))
        elements.extend(
            feishu.md("**%s**：%s" % (md_escape(entry["name"]), md_escape(entry["text"])))
            for entry in reasons
        )
    else:
        elements.append(feishu.note("AI 原因分析暂不可用，先看本周走势"))
    return feishu.make_card(header_title(now), None, "blue", elements)


def plain_text(
    items: List[Dict[str, Any]],
    analysis: Dict[str, Any],
    now,
    start: date,
    end: date,
) -> str:
    lines = [header_title(now)]
    summary = (analysis or {}).get("summary") or ""
    reasons = (analysis or {}).get("reasons") or []
    if summary:
        lines.extend(["", "本周概览", summary])
    for code, label, _symbol in MARKETS:
        rows = [item for item in items if item["market"] == code]
        if not rows:
            continue
        lines.extend(["", label])
        for index, item in enumerate(rows):
            if index:
                lines.append("")
            _color, text = _change_text(item)
            lines.append("%s (%s)  %s" % (item["name"], item["ticker"], text))
            detail = trend_line(item)
            if detail:
                lines.append("  " + detail)
            if item.get("stale_note"):
                lines.append("  " + str(item["stale_note"]))
    if reasons:
        lines.extend(["", "原因分析"])
        for index, entry in enumerate(reasons):
            if index:
                lines.append("")
            lines.append("• %s: %s" % (entry["name"], entry["text"]))
    else:
        lines.append("AI 原因分析暂不可用, 先看本周走势")
    return "\n".join(lines)


def run(dry_run: bool = False) -> int:
    """抓取行情与新闻、生成原因分析并推送周报；dry_run 只打印预览。"""
    now = now_beijing()
    items = build_items(collect_trends())
    active = [item for item in items if item["has_data"] and item["week_start"]]
    if not active:
        raise RuntimeError("没有取到任何股价行情")
    mark_staleness(items, now.date())
    start = max(date.fromisoformat(item["week_start"]) for item in active)
    end = max(date.fromisoformat(item["last_date"]) for item in active)
    news_by_name = fetch_all_news(STOCKS, start)
    try:
        analysis = analyze(items, news_by_name, start, end)
    except Exception as e:
        print("原因分析失败：%s" % e, file=sys.stderr)
        analysis = {"summary": "", "reasons": []}
    if dry_run:
        print("[dry-run] 只打印预览, 不发送")
        print(plain_text(items, analysis, now, start, end))
        return 0
    feishu.send_card(build_card(items, analysis, now, start, end), plain_text(items, analysis, now, start, end))
    print("已推送大模型厂商股价周报：%d 家，原因分析 %d 条" % (len(items), len(analysis["reasons"])))
    return 0
