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


def fetch_profile_tweets(handle: str, proxy: Optional[str] = None) -> List[Dict]:
    """读取一个 X 账号最近几条推文；proxy 为空时自动探测本机代理。"""
    proxy = proxy if proxy is not None else detect_proxy()
    html_text = fetch_text(
        "https://x.com/%s" % handle,
        proxy=proxy,
        headers={"Accept-Language": "en-US,en;q=0.9"},
        timeout=40,
    )
    return parse_tweets(html_text, handle)
