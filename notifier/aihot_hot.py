"""把 AIHOT 热点榜（https://aihot.news/hot）前 5 名推送到飞书群机器人。

数据源是 AIHOT 的公开只读接口（匿名、无需 API Key；必须带 Accept-Encoding: gzip，否则返回 406）：
    热点榜 Top 10:  https://aihot.news/api/v1/hot-topics
    事件详情(摘要): https://aihot.news/api/v1/stories/<storyPublicId>
推送走飞书群「自定义机器人」的 Webhook, 消息是一张飞书卡片 (Card 2.0);
卡片被飞书拒绝时自动退回富文本, 保证内容送得到。

用法：
    ./run.sh aihot --dry-run   # 只打印预览不发送, 调样式用
    ./run.sh aihot             # 抓取并推送前 5 名
"""

from __future__ import annotations

import gzip
import json
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, wait

from . import feishu
from .config import WEEKDAYS, md_escape, now_beijing

HOT_URL = "https://aihot.news/api/v1/hot-topics"
STORY_URL = "https://aihot.news/api/v1/stories/{public_id}"
UA = "notification-tools/1.0"
TOP_N = 5  # 只推前 5 名
TITLE_LEN = 60  # 当前榜单标题多在 40 字内, 留出余量不截断
DIGEST_LEN = 64  # 摘要压到一行多一点
HOT_RANKS = 3  # 前几名的排名标橙
FETCH_BUDGET = 30  # 并发取摘要的总时限 (秒), 超时后剩下的话题只显示标题
FETCH_WORKERS = 4


def http_get(url, retries=3, timeout=20):
    last = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"}
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding", "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                return raw
        except urllib.error.HTTPError as e:  # 400/404/406 重试也没用
            last = e
            if e.code in (400, 404, 406) or attempt >= retries:
                break
            time.sleep(2 * attempt)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = e
            if attempt < retries:
                time.sleep(2 * attempt)
    raise RuntimeError(f"请求失败, 已重试 {retries} 次: {url} ({last})")


def cut(text, limit):
    return text if len(text) <= limit else text[:limit - 1] + "…"


def clean_digest(text):
    """取 AI 综述的第一段, 多行并成一行并截短。"""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if not lines:
        return ""
    return cut(" ".join(lines[0].split()), DIGEST_LEN)


def parse_hot(raw):
    """解析热点榜 JSON, 按 rank 取前 TOP_N 条。"""
    try:
        payload = json.loads(raw)
        rows = payload["items"]
    except (ValueError, KeyError, TypeError) as e:
        raise RuntimeError(f"热点榜响应解析失败: {e}") from None
    items = []
    for row in sorted(rows or [], key=lambda r: r.get("rank") or 0)[:TOP_N]:
        title = " ".join((row.get("title") or "").split())
        links = row.get("links") or {}
        link = links.get("story") or links.get("aihot") or ""
        if not title:
            continue
        items.append({
            "title": title,
            "link": link,
            "story": row.get("storyPublicId") or "",
            "digest": "",
        })
    return items


def fetch_digest(item, timeout):
    """取一条事件的 AI 综述摘要; 取不到就只显示标题。"""
    if not item["story"]:
        return ""
    url = STORY_URL.format(public_id=item["story"])
    try:
        data = json.loads(http_get(url, retries=1, timeout=timeout))
        story = data.get("story") or {}
        digest = story.get("digest") or ""
        if not digest:  # 综述还没生成时用最新报道的摘要
            for report in story.get("reports") or []:
                digest = report.get("summary") or ""
                if digest:
                    break
        return clean_digest(digest)
    except (RuntimeError, ValueError, AttributeError, TypeError) as e:
        print(f"摘要没取到, 这条只显示标题: {url} ({e})", file=sys.stderr)
        return ""


def enrich_digests(items):
    """并发补上 AI 综述摘要; 整体限时, 超时后未取到的话题只显示标题。"""
    if not items:
        return
    deadline = time.monotonic() + FETCH_BUDGET

    def fetch_one(item):
        left = deadline - time.monotonic()
        if left < 1:
            return ""
        return fetch_digest(item, timeout=min(8, left))

    pool = ThreadPoolExecutor(max_workers=min(FETCH_WORKERS, len(items)))
    try:
        futures = {pool.submit(fetch_one, item): item for item in items}
        done, pending = wait(futures, timeout=FETCH_BUDGET)
        for future in done:
            item = futures[future]
            try:
                item["digest"] = future.result()
            except Exception as e:  # fetch_digest 自己兜底, 这里只防意外
                print(f"摘要数据异常: {item['title']} ({e})", file=sys.stderr)
        if pending:
            print("并发取摘要超时, 剩下的话题只显示标题", file=sys.stderr)
            for future in pending:
                future.cancel()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def header_title(now):
    weekday = WEEKDAYS[now.weekday()]
    return f"AI 热点榜 · {now:%m-%d} 周{weekday}"


def topic_block(rank, item):
    """一个话题一块: 左列排名, 右列标题(链接)+摘要。"""
    title = md_escape(cut(item["title"], TITLE_LEN))
    if item["link"]:
        title = f"[{title}]({item['link']})"
    content = [{"tag": "markdown", "content": f"**{title}**"}]
    if item["digest"]:
        content.append({
            "tag": "markdown",
            "content": f"<font color='grey'>{md_escape(item['digest'])}</font>",
        })
    color = "orange" if rank <= HOT_RANKS else "grey"
    return {
        "tag": "interactive_container",
        "width": "fill",
        "has_border": True,
        "border_color": "grey-300",
        "corner_radius": "8px",
        "padding": "6px 8px 6px 8px",
        "vertical_spacing": "2px",
        "elements": [{
            "tag": "column_set",
            "flex_mode": "none",
            "horizontal_spacing": "8px",
            "columns": [
                {"tag": "column", "width": "28px", "elements": [{
                    "tag": "markdown",
                    "content": f"**<font color='{color}'>{rank}</font>**",
                    "text_align": "center",
                }]},
                {"tag": "column", "width": "weighted", "weight": 1,
                 "vertical_spacing": "4px", "elements": content},
            ],
        }],
    }


def build_card(items, now):
    """飞书卡片 (Card 2.0, msg_type=interactive): 每个话题一块。"""
    return {
        "msg_type": "interactive",
        "card": {
            "schema": "2.0",
            "config": {"update_multi": True},
            "header": {
                "title": {"tag": "plain_text", "content": header_title(now)},
                "template": "blue",
            },
            "body": {
                "direction": "vertical",
                "padding": "12px 12px 20px 12px",
                "vertical_spacing": "4px",
                "elements": [*[topic_block(i, it) for i, it in enumerate(items, 1)]],
            },
        },
    }


def build_post(items, now):
    """退路: 飞书富文本消息 (msg_type=post), 卡片被拒时用。"""
    content = []
    for i, it in enumerate(items, 1):
        para = [{"tag": "text", "text": f"{i}. "}]
        if it["link"]:
            para.append({"tag": "a", "text": it["title"], "href": it["link"]})
        else:
            para.append({"tag": "text", "text": it["title"]})
        content.append(para)
        if it["digest"]:
            content.append([{"tag": "text", "text": it["digest"]}])
    content.append([{"tag": "text", "text": f"数据来源: aihot.news · {now:%m-%d %H:%M} 推送"}])
    return {
        "msg_type": "post",
        "content": {"post": {"zh_cn": {
            "title": header_title(now),
            "content": content,
        }}},
    }


def preview(items, now):
    out = ["", header_title(now), ""]
    for i, it in enumerate(items, 1):
        out.append(f"{i:>2}. {it['title']} <{it['link']}>")
        if it["digest"]:
            out.append(f"     {it['digest']}")
    return "\n".join(out)


def run(dry_run: bool = False) -> int:
    """抓取并推送热点榜前 5 名; dry_run 时只打印预览。抓取或发送失败直接抛异常, 由调用方处理。"""
    items = parse_hot(http_get(HOT_URL))
    if not items:
        raise RuntimeError("热点榜里没有解析到任何话题")
    enrich_digests(items)
    now = now_beijing()
    if dry_run:
        print("[dry-run] 只打印预览, 不发送")
        print(preview(items, now))
        return 0
    try:
        feishu.send_payload(build_card(items, now))
    except feishu.FeishuError as e:
        print(f"卡片被飞书拒绝, 改用富文本重发: {e}", file=sys.stderr)
        feishu.send_payload(build_post(items, now))
    with_digest = sum(1 for it in items if it["digest"])
    print(f"已推送 AI 热点榜前 {len(items)} 名, 其中 {with_digest} 条带摘要")
    return 0
