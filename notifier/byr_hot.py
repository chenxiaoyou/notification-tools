#!/usr/bin/env python3
# 本文件复用自 https://github.com/chenxiaoyou/byr-hot-feishu （byr_hot_feishu.py）。
"""把北邮人论坛「十大热门话题」推送到飞书群机器人。

数据源是论坛前端自己用的两个接口 (游客可访问, 不用登录):
    十大话题列表:   https://bbs.byr.cn/rss/topten   (RSS, GB2312 编码)
    文章及热门回复: https://bbs.byr.cn/n/b/article/<版面>/<id>.json
推送走飞书群「自定义机器人」的 Webhook, 消息是一张飞书卡片 (Card 2.0);
卡片被飞书拒绝时自动退回普通富文本, 保证内容送得到。

用法:
    把机器人 webhook 写进项目根目录的 .env (也可以用同名环境变量传入):
        FEISHU_WEBHOOK=https://open.feishu.cn/open-apis/bot/v2/hook/xxxx
        FEISHU_SECRET=xxxx            # 机器人开启了「签名校验」才需要
    python3 notifier/byr_hot.py         # 两处都没有 webhook 时只打印预览, 不发送
    python3 notifier/byr_hot.py --dry-run   # 已配置 webhook 时也只预览不发送, 调样式用

定时示例 (crontab -e, 每天 11:00):
    0 11 * * * cd /path/to/notification-tools && ./run.sh byr >> logs/byr.log 2>&1
"""

import argparse
import base64
import hashlib
import hmac
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

FEED_URL = "https://bbs.byr.cn/rss/topten"
ARTICLE_API = "https://bbs.byr.cn/n/b/article/{board}/{aid}.json"
FORUM_URL = "https://bbs.byr.cn/"
UA = "byr-hot-feishu/1.0"
EXCERPT_LEN = 60
REPLY_LEN = 60
MAX_REPLIES = 3  # 每条话题最多展示几条热评
HOT_RANKS = 3  # 前几名的排名标橙
FETCH_BUDGET = 45  # 逐篇取热评和回复数的总时限 (秒), 超时后剩下的话题不再取, 不拖累推送
BEIJING = timezone(timedelta(hours=8))
WEEKDAYS = "一二三四五六日"
# 论坛标题/摘要里的 Markdown 特殊字符, 卡片要求用 HTML 实体转义后才按原样显示
MD_SPECIAL = str.maketrans({
    "<": "&#60;", ">": "&#62;", "*": "&#42;", "~": "&#126;",
    "[": "&#91;", "]": "&#93;", "`": "&#96;", "_": "&#95;",
})


def load_dotenv(path):
    """读取 KEY=VALUE 格式的配置文件, 已设置的环境变量优先。"""
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                key, sep, value = line.strip().partition("=")
                if sep and not key.startswith("#"):
                    os.environ.setdefault(key.strip(), value.strip().strip("\"'"))
    except FileNotFoundError:
        pass


def http_get(url, retries=3, timeout=20):
    last = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except OSError as e:  # 超时、连接重置、HTTP 错误都是 OSError 的子类; 论坛偶尔超时, 重试即可
            last = e
            if attempt < retries:
                time.sleep(5 * attempt)
    raise RuntimeError(f"请求失败, 已重试 {retries} 次: {url} ({last})")


def plain_lines(markup):
    """把论坛给的一段带 <br> 的 HTML 拆成纯文本行。"""
    markup = re.sub(r"<br\s*/?>", "\n", markup, flags=re.I)
    markup = re.sub(r"<[^>]+>", "", markup)
    lines = (re.sub(r"\s+", " ", line).strip() for line in html.unescape(markup).split("\n"))
    return [line for line in lines if line]


def body_lines(lines):
    """只留正文行: 跳过 RSS 的发信人/信区/标题/发信站头, 到「--」签名为止, 引用块也不要。"""
    start = 0
    for i, line in enumerate(lines):
        if re.match(r"发信站[:：]", line):
            start = i + 1
            break
    body = []
    quoted = False
    for line in lines[start:]:
        if line.startswith("--"):
            break
        if line.startswith("【 在 "):  # 回复末尾「【 在 xx 的大作中提到: 】」引的是别人的话
            quoted = True
            continue
        if quoted:
            if line.startswith(":"):
                continue
            quoted = False
        body.append(line)
    return body


def cut(text, limit):
    return text if len(text) <= limit else text[:limit - 1] + "…"


def parse_items(raw):
    m = re.match(rb'\s*<\?xml[^>]*encoding="([^"]+)"', raw)
    encoding = m.group(1).decode() if m else "gb18030"
    if encoding.lower() in ("gb2312", "gbk"):
        encoding = "gb18030"  # 前两者都是它的子集, 用它解码不会遇到生僻字就出错
    text = raw.decode(encoding, errors="replace")
    # expat 不支持 gb2312 这类多字节编码, 转成 str 并去掉 XML 声明后再解析
    text = re.sub(r"^\s*<\?xml[^>]*\?>", "", text, count=1)
    try:
        channel = ET.fromstring(text).find("channel")
    except ET.ParseError as e:
        raise RuntimeError(f"RSS 解析失败, 论坛页面结构可能变了: {e}") from None

    items = []
    for it in channel.findall("item"):
        # 正文第一行当摘要; 太短的行 (比如图片帖的「.」) 没有信息量, 跳过
        excerpt = next((cut(line, EXCERPT_LEN) for line in body_lines(plain_lines(it.findtext("description") or ""))
                        if len(line) >= 4), "")
        items.append({
            "title": (it.findtext("title") or "").strip(),
            "link": (it.findtext("link") or "").strip(),
            "excerpt": excerpt,
            "replies": [],
            "reply_count": None,
        })
    return items


def reply_text(content):
    """一条热评的正文: 去掉签名和引用, 多行并成一行, 图片占位和太短的行不要。"""
    lines = [line for line in body_lines(plain_lines(content))
             if len(line) >= 2 and not line.startswith("单击此查看原图")]
    return cut(" ".join(lines), REPLY_LEN)


def reply_count(data, url, timeout):
    """回复总数 = 主题里的文章数去掉主楼。只有一页时首页就是全部; 多页时再取一次末页补上零头。"""
    try:
        first = data["articles"]
        pages = data["pagination"]["total"]
        if pages <= 1:
            return max(len(first) - 1, 0)
        time.sleep(0.2)
        last = json.loads(http_get(url + f"?page={pages}", retries=1, timeout=timeout))["data"]["articles"]
        return max((pages - 1) * len(first) + len(last) - 1, 0)
    except (RuntimeError, ValueError, KeyError, TypeError) as e:
        print(f"回复总数没取到, 这条话题不显示回复数: {url} ({e})", file=sys.stderr)
        return None


def fetch_topic(link, timeout):
    """取一篇文章的热门回复和回复总数; 取不到的项就不展示, 不影响推送。"""
    m = re.search(r"/article/([^/]+)/(\d+)", link)
    if not m:
        return {}
    url = ARTICLE_API.format(board=m.group(1), aid=m.group(2))
    try:
        data = json.loads(http_get(url, retries=1, timeout=timeout))["data"]
        replies = []
        for r in data.get("popularReplies") or []:
            text = reply_text(r.get("content") or "")
            if text:
                replies.append((int(r.get("voteup_count") or 0), text))
    except (RuntimeError, ValueError, KeyError, TypeError) as e:
        print(f"热评和回复数没取到, 这条话题只显示标题和摘要: {link} ({e})", file=sys.stderr)
        return {}
    return {"replies": replies[:MAX_REPLIES], "reply_count": reply_count(data, url, timeout)}


def enrich_topics(items):
    """逐篇补上热评和回复总数, 篇与篇之间停一下。整体限时, 超时后剩下的话题不再取。"""
    deadline = time.monotonic() + FETCH_BUDGET
    for item in items:
        left = deadline - time.monotonic()
        if left < 1:
            print("逐篇取数据超时, 剩下的话题只显示标题和摘要", file=sys.stderr)
            break
        item.update(fetch_topic(item["link"], timeout=min(8, left)))
        time.sleep(0.2)


def md(text):
    return text.translate(MD_SPECIAL)


def subtitle(now):
    weekday = WEEKDAYS[now.weekday()]
    return f"{now:%m-%d} 周{weekday} · {now:%H:%M} 推送"


def topic_block(rank, item):
    """一个话题一块: 带边框的容器里是「排名 | 加粗标题·回复数 + 灰色摘要 + 热评」。"""
    title = md(item["title"])
    if item["link"]:
        title = f"[{title}]({item['link']})"
    line = f"**{title}**"
    if item["reply_count"]:
        line += f" <font color='grey'>· {item['reply_count']} 回复</font>"
    content = [{"tag": "markdown", "content": line}]
    if item["excerpt"]:
        content.append({
            "tag": "markdown",
            "content": f"<font color='grey'>{md(item['excerpt'])}</font>",
            "text_size": "notation",
        })
    for likes, text in item["replies"]:
        content.append({
            "tag": "markdown",
            "content": f"<font color='grey'>👍 {likes}</font>  {md(text)}",
        })
    color = "orange" if rank <= HOT_RANKS else "grey"
    return {
        "tag": "interactive_container",
        "width": "fill",
        "has_border": True,
        "border_color": "grey-300",
        "corner_radius": "8px",
        "padding": "12px 12px 12px 12px",
        "elements": [{
            "tag": "column_set",
            "flex_mode": "none",
            "columns": [
                {"tag": "column", "width": "28px", "elements": [{
                    "tag": "markdown",
                    "content": f"**<font color='{color}'>{rank}</font>**",
                    "text_align": "center",
                }]},
                {"tag": "column", "width": "weighted", "weight": 1, "vertical_spacing": "4px",
                 "elements": content},
            ],
        }],
    }


def build_card(items, now):
    """飞书卡片 (Card 2.0, msg_type=interactive): 每个话题一块, 底部是入口按钮和来源说明。"""
    return {
        "msg_type": "interactive",
        "card": {
            "schema": "2.0",
            "config": {"update_multi": True},
            "header": {
                "title": {"tag": "plain_text", "content": "北邮人论坛十大热门话题"},
                "subtitle": {"tag": "plain_text", "content": subtitle(now)},
                "template": "orange",
                "icon": {"tag": "standard_icon", "token": "larkcommunity_colorful"},
            },
            "body": {
                "direction": "vertical",
                "padding": "12px 12px 20px 12px",
                "vertical_spacing": "8px",
                "elements": [
                    *[topic_block(i, it) for i, it in enumerate(items, 1)],
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "访问北邮人论坛"},
                        "type": "default",
                        "width": "fill",
                        "margin": "4px 0px 0px 0px",
                        "behaviors": [{
                            "type": "open_url",
                            "default_url": FORUM_URL,
                            "pc_url": "",
                            "ios_url": "",
                            "android_url": "",
                        }],
                    },
                    {
                        "tag": "markdown",
                        "content": "<font color='grey'>数据来源 bbs.byr.cn · 每天 11:00 自动推送</font>",
                        "text_size": "notation",
                    },
                ],
            },
        },
    }


def build_post(items, now):
    """退路: 飞书富文本消息 (msg_type=post), 卡片被拒时用。"""
    content = []
    for i, it in enumerate(items, 1):
        para = [
            {"tag": "text", "text": f"{i}. "},
            {"tag": "a", "text": it["title"], "href": it["link"]},
        ]
        if it["reply_count"]:
            para.append({"tag": "text", "text": f" · {it['reply_count']} 回复"})
        content.append(para)
        if it["excerpt"]:
            content.append([{"tag": "text", "text": it["excerpt"]}])
        for likes, text in it["replies"]:
            content.append([{"tag": "text", "text": f"👍{likes} {text}"}])
    content.append([{"tag": "text", "text": f"数据来源: bbs.byr.cn · {now:%m-%d %H:%M} 推送"}])
    return {
        "msg_type": "post",
        "content": {"post": {"zh_cn": {
            "title": f"北邮人论坛十大热门话题 · {now:%m-%d}",
            "content": content,
        }}},
    }


def preview(items, now):
    out = ["", f"北邮人论坛十大热门话题 | {subtitle(now)}", ""]
    for i, it in enumerate(items, 1):
        count = f" · {it['reply_count']} 回复" if it["reply_count"] else ""
        out.append(f"{i:>2}. {it['title']}{count} <{it['link']}>")
        if it["excerpt"]:
            out.append(f"     {it['excerpt']}")
        for likes, text in it["replies"]:
            out.append(f"     👍{likes} {text}")
    out += ["", "数据来源: bbs.byr.cn · 每天 11:00 自动推送"]
    return "\n".join(out)


def sign(timestamp, secret):
    # 飞书的规则: 以 timestamp + "\n" + 密钥 为 key, 对空串做 HmacSHA256, 再 Base64
    digest = hmac.new(f"{timestamp}\n{secret}".encode(), b"", hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


class FeishuError(RuntimeError):
    """飞书明确拒绝了这次请求 (签名、关键词、卡片格式等), 重试没有意义。"""


def send(webhook, payload, secret, retries=3, timeout=15):
    if secret:
        timestamp = str(int(time.time()))
        payload["timestamp"] = timestamp
        payload["sign"] = sign(timestamp, secret)
    req = urllib.request.Request(
        webhook,
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json"},
    )
    last = None
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                result = json.loads(resp.read())
            if result.get("code", result.get("StatusCode", 0)) != 0:
                raise FeishuError(f"飞书拒绝了这条消息: {result}")
            return
        except urllib.error.HTTPError as e:
            raise FeishuError(f"飞书返回 HTTP {e.code}: {e.read().decode(errors='replace')[:300]}") from None
        except OSError as e:
            # 不要把 Webhook 地址写进 cron 日志
            last = str(e).replace(webhook, "<FEISHU_WEBHOOK>")
            if attempt < retries:
                time.sleep(3 * attempt)
    raise RuntimeError(f"发送失败, 已重试 {retries} 次: {last}")


def main():
    ap = argparse.ArgumentParser(description="把北邮人论坛十大热门话题推送到飞书群机器人")
    ap.add_argument("--dry-run", action="store_true", help="只打印预览, 不发送 (已配置 webhook 时同样生效)")
    ap.add_argument("--json", action="store_true", help="dry-run 时输出飞书消息的 JSON, 而不是预览文本")
    args = ap.parse_args()
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")

    try:
        items = parse_items(http_get(FEED_URL))
        if not items:
            raise RuntimeError("RSS 里没有解析到任何话题")
        enrich_topics(items)
        now = datetime.now(BEIJING)
        webhook = os.environ.get("FEISHU_WEBHOOK")
        if args.dry_run or not webhook:
            why = "指定了 --dry-run" if webhook else "没有配置 webhook (环境变量或 .env 里的 FEISHU_WEBHOOK)"
            print(f"[dry-run] {why}, 只打印预览, 不发送")
            print(json.dumps(build_card(items, now), ensure_ascii=False, indent=2) if args.json
                  else preview(items, now))
            return 0
        secret = os.environ.get("FEISHU_SECRET", "")
        try:
            send(webhook, build_card(items, now), secret)
        except FeishuError as e:
            print(f"卡片被飞书拒绝, 改用富文本重发: {e}", file=sys.stderr)
            send(webhook, build_post(items, now), secret)
    except RuntimeError as e:
        print(f"错误: {e}", file=sys.stderr)
        return 1
    with_replies = sum(1 for it in items if it["replies"])
    print(f"已推送 {len(items)} 条话题, 其中 {with_replies} 条带热评")
    return 0


if __name__ == "__main__":
    sys.exit(main())
