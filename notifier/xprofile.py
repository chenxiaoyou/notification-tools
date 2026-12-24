"""读取 X 个人页最近推文。X 页面把推文放在一段转义的 RSC 数据里。"""

from __future__ import annotations

import html as html_lib
import json
import re
from html.parser import HTMLParser
from typing import Dict, List, Optional

from .httpclient import detect_proxy, fetch_text

_FULLTEXT_RE = re.compile(r'"full_text":"((?:[^"\\]|\\.)*)"')
_CREATED_RE = re.compile(r'"created_at_ms":(\d+)')
_ENTRY_RE = re.compile(r'"entry_id":"tweet-(\d+)"')

# X 的用户页现在常常只返回 JS 空壳，没有推文数据；优先用 FxTwitter 的公开
# 时间线接口，失败时再退回解析 x.com 页面。
FX_API = "https://api.fxtwitter.com/2/profile/%s/statuses?count=20"


class _ScriptCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self._in_script = False
        self._buf = []
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self._in_script = True
            self._buf = []

    def handle_endtag(self, tag):
        if tag == "script" and self._in_script:
            self.scripts.append("".join(self._buf))
            self._in_script = False

    def handle_data(self, data):
        if self._in_script:
            self._buf.append(data)


def _decode_script_text(raw: str) -> str:
    try:
        text = json.loads('"' + raw + '"')
    except ValueError:
        text = raw.replace('\\"', '"').replace("\\n", "\n")
    # 推文数据里的换行被转义了两层，json 解码后仍是字面量 \n
    text = text.replace("\\n", "\n")
    return html_lib.unescape(text).strip()


def parse_tweets(html_text: str, handle: str) -> List[Dict]:
    """从 X 个人页的 RSC 数据里取出推文：id、发布时间、正文、链接。"""
    collector = _ScriptCollector()
    collector.feed(html_text)
    tweets = {}
    for script in collector.scripts:
        if "full_text" not in script or "created_at_ms" not in script:
            continue
        data = script.replace('\\"', '"')
        texts = list(_FULLTEXT_RE.finditer(data))
        times = list(_CREATED_RE.finditer(data))
        for match in texts:
            previous = [item for item in times if item.start() < match.start()]
            if not previous:
                continue
            created_ms = int(previous[-1].group(1))
            entry = _ENTRY_RE.search(data, match.end(), match.end() + 5000)
            if entry:
                tweet_id = entry.group(1)
                url = "https://x.com/%s/status/%s" % (handle, tweet_id)
            else:
                tweet_id = "ts-%s" % created_ms
                url = "https://x.com/%s" % handle
            if tweet_id in tweets:
                continue
            tweets[tweet_id] = {
                "id": tweet_id,
                "created_ms": created_ms,
                "text": _decode_script_text(match.group(1)),
                "url": url,
                "handle": handle,
            }
    if not tweets:
        raise RuntimeError(
            "没有从 @%s 的 X 页面解析到推文。可能是登录墙、限流或页面结构变了；"
            "请先打开 https://x.com/%s 确认能正常访问。" % (handle, handle)
        )
    return sorted(tweets.values(), key=lambda item: item["created_ms"], reverse=True)


def parse_fxtwitter(payload: Dict, handle: str) -> List[Dict]:
    """把 FxTwitter 的 /2/profile/<handle>/statuses 结果转成内部推文格式。"""
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(results, list):
        raise RuntimeError("FxTwitter 返回格式异常：缺少 results")
    tweets = []
    for item in results:
        if not isinstance(item, dict):
            continue
        tweet_id = str(item.get("id") or "").strip()
        created = item.get("created_timestamp")
        if not tweet_id or created is None:
            continue
        try:
            created_ms = int(created) * 1000
        except (TypeError, ValueError):
            continue
        tweets.append({
            "id": tweet_id,
            "created_ms": created_ms,
            "text": item.get("text") or "",
            "url": item.get("url") or "https://x.com/%s/status/%s" % (handle, tweet_id),
            "handle": handle,
        })
    if not tweets:
        raise RuntimeError("FxTwitter 没有返回 @%s 的推文" % handle)
    return sorted(tweets, key=lambda item: item["created_ms"], reverse=True)


class AccountNotFoundError(RuntimeError):
    """账号不存在、已改名或接口明确返回查无此人（重试无意义）。"""


def _is_account_missing(error: RuntimeError) -> bool:
    text = str(error).lower()
    if "user not found" in text:
        return True
    if "http 404" in text and re.search(r'"results"\s*:\s*\[\s*\]', text):
        return True
    return False


def fetch_profile_tweets(handle: str, proxy: Optional[str] = None) -> List[Dict]:
    """读取一个 X 账号最近几条推文；proxy 为空时自动探测本机代理。

    FxTwitter 明确返回 User not found（或 404 + 空 results）时抛 AccountNotFoundError，
    不再浪费时间尝试解析 x.com 页面（无登录态通常只能拿到 JS 空壳）。
    """
    proxy = proxy if proxy is not None else detect_proxy()
    try:
        raw = fetch_text(
            FX_API % handle,
            proxy=proxy,
            headers={"Accept": "application/json"},
            timeout=30,
            retries=4,
        )
        try:
            payload = json.loads(raw)
        except ValueError:
            raise RuntimeError("FxTwitter 返回了无法解析的 JSON") from None
        if payload.get("code", 200) != 200:
            raise RuntimeError("FxTwitter 返回错误：code=%s" % payload.get("code"))
        return parse_fxtwitter(payload, handle)
    except (RuntimeError, ValueError) as api_error:
        if isinstance(api_error, RuntimeError) and _is_account_missing(api_error):
            raise AccountNotFoundError(
                "@%s 不存在或已改名（%s）。请在配置里更新账号后重试。" % (handle, api_error)
            ) from None
        try:
            html_text = fetch_text(
                "https://x.com/%s" % handle,
                proxy=proxy,
                headers={"Accept-Language": "en-US,en;q=0.9"},
                timeout=25,
                retries=1,
            )
            return parse_tweets(html_text, handle)
        except (RuntimeError, ValueError) as web_error:
            raise RuntimeError(
                "FxTwitter 接口失败：%s；X 页面解析也失败：%s" % (api_error, web_error)
            ) from None
