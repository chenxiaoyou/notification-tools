# 本文件改写自 https://github.com/chenxiaoyou/byr-hot-feishu （byr_hot_feishu.py）：
# 抓取和卡片构建沿用原脚本；配置读取、签名、发送和转义复用本项目的 config / feishu 模块。
"""把北邮人论坛「十大热门话题」推送到飞书群机器人。

数据源是论坛前端自己用的两个接口 (游客可访问, 不用登录):
    十大话题列表:   https://bbs.byr.cn/rss/topten   (RSS, GB2312 编码)
    文章及热门回复: https://bbs.byr.cn/n/b/article/<版面>/<id>.json
推送走飞书群「自定义机器人」的 Webhook, 消息是一张飞书卡片 (Card 2.0);
卡片被飞书拒绝时自动退回普通富文本, 保证内容送得到。

用法 (webhook 写在项目根目录的 .env, 说明见 README):
    ./run.sh byr --dry-run   # 只打印预览不发送, 调样式用
    ./run.sh byr             # 抓取并推送
    ./run.sh daily           # 每天 11:00 的定时任务: 先推十大, 再推全球热点日报
"""

import html
import json
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, wait

from . import feishu
from .config import WEEKDAYS, md_escape, now_beijing

FEED_URL = "https://bbs.byr.cn/rss/topten"
ARTICLE_API = "https://bbs.byr.cn/n/b/article/{board}/{aid}.json"
UA = "byr-hot-feishu/1.0"
EXCERPT_LEN = 20  # 摘要压到一行
REPLY_LEN = 20
MAX_REPLIES = 1  # 每条话题最多展示几条热评
MIN_REPLY_LIKES = 5  # 点赞低于该值的热评不展示
TITLE_LEN = 24  # 标题超过这个长度加省略号, 链接仍指向原帖
HOT_RANKS = 3  # 前几名的排名标橙
TOP_FULL = 5  # 前几名展示摘要和热评, 其余只展示标题和回复数
FETCH_BUDGET = 45  # 并发取热评和回复数的总时限 (秒), 超时后剩下的话题不再取, 不拖累推送
FETCH_WORKERS = 4  # 并发请求数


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


def clean_excerpt_line(line):
    """清洗摘要候选行: 图片占位丢掉, markdown 链接只留可读文字, 纯 URL 去掉; 剩下的太短就当没有。"""
    line = line.strip()
    if not line or line.startswith("单击此查看原图"):
        return ""
    if re.fullmatch(r"(?:!\[[^\]]*\]\([^)]*\)\s*)+", line):
        return ""
    line = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", line)
    def link_label(match):
        label = match.group(1).strip()
        if not label or "链接" in label or re.fullmatch(r"https?://\S+", label):
            return ""
        return label
    line = re.sub(r"\[([^\]]*)\]\([^)]*\)", link_label, line)
    line = re.sub(r"https?://\S+", "", line)
    line = re.sub(r"\s+", " ", line).strip(" ：:，,。;；-—")
    return line if len(line) >= 4 else ""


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
        # 正文第一行当摘要; 清洗后太短或只是链接/图片占位的行跳过
        excerpt = ""
        for line in body_lines(plain_lines(it.findtext("description") or "")):
            cleaned = clean_excerpt_line(line)
            if cleaned:
                excerpt = cut(cleaned, EXCERPT_LEN)
                break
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
    """回复总数 = 主题里的文章数去掉主楼。只有一页时首页就是全部; 多页时再取一次末页补上零头, 末页失败就按首页条数估算。"""
    try:
        first = data["articles"]
        pages = data["pagination"]["total"]
    except (KeyError, TypeError):
        return None
    if pages <= 1:
        return max(len(first) - 1, 0)
    estimate = max((pages - 1) * len(first) - 1, 0)
    try:
        time.sleep(0.2)
        last = json.loads(http_get(url + f"?page={pages}", retries=1, timeout=timeout))["data"]["articles"]
        return max((pages - 1) * len(first) + len(last) - 1, 0)
    except (RuntimeError, ValueError, KeyError, TypeError) as e:
        print(f"回复总数取末页失败, 用估算值 {estimate}: {url} ({e})", file=sys.stderr)
        return estimate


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
            likes = int(r.get("voteup_count") or 0)
            if likes < MIN_REPLY_LIKES:
                continue
            text = reply_text(r.get("content") or "")
            if text:
                replies.append((likes, text))
    except (RuntimeError, ValueError, KeyError, TypeError) as e:
        print(f"热评和回复数没取到, 这条话题只显示标题和摘要: {link} ({e})", file=sys.stderr)
        return {}
    replies.sort(reverse=True)
    return {"replies": replies[:MAX_REPLIES], "reply_count": reply_count(data, url, timeout)}


def enrich_topics(items):
    """并发补上热评和回复总数; 整体限时, 超时后未取到的话题只显示标题和摘要。"""
    if not items:
        return
    deadline = time.monotonic() + FETCH_BUDGET

    def fetch_one(item):
        left = deadline - time.monotonic()
        if left < 1:
            return {}
        return fetch_topic(item["link"], timeout=min(8, left))

    pool = ThreadPoolExecutor(max_workers=min(FETCH_WORKERS, len(items)))
    try:
        futures = {pool.submit(fetch_one, item): item for item in items}
        done, pending = wait(futures, timeout=FETCH_BUDGET)
        for future in done:
            item = futures[future]
            try:
                item.update(future.result())
            except Exception as e:  # fetch_topic 自己兜底, 这里只防意外
                print(f"热评数据异常: {item['link']} ({e})", file=sys.stderr)
        if pending:
            print("并发取数据超时, 剩下的话题只显示标题和摘要", file=sys.stderr)
            for future in pending:
                future.cancel()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def header_title(now):
    weekday = WEEKDAYS[now.weekday()]
    return f"BYR 十大 · {now:%m-%d} 周{weekday}"


def _excerpt_repeats_title(title, excerpt):
    """摘要只是重复标题 (忽略空白) 时不再占一行。"""
    compact = lambda text: re.sub(r"\s+", "", text)
    return bool(excerpt) and compact(excerpt) in compact(title)


def topic_block(rank, item):
    """一个话题一块: 左列排名, 右列标题+回复数标签; 前 TOP_FULL 名再附摘要与热评。"""
    title = md_escape(cut(item["title"].strip(), TITLE_LEN))
    if item["link"]:
        title = f"[{title}]({item['link']})"
    title_line = f"**{title}**"
    if item["reply_count"]:
        title_line += f' <text_tag color="neutral">{item["reply_count"]} 回复</text_tag>'
    content = [{
        "tag": "markdown",
        "content": title_line,
    }]
    full = rank <= TOP_FULL
    excerpt = item["excerpt"]
    if full and excerpt and not _excerpt_repeats_title(item["title"], excerpt):
        content.append({
            "tag": "markdown",
            "content": f"<font color='grey'>{md_escape(excerpt)}</font>",
        })
    color = "orange" if rank <= HOT_RANKS else "grey"
    elements = [{
        "tag": "column_set",
        "flex_mode": "none",
        "horizontal_spacing": "8px",
        "columns": [
            {"tag": "column", "width": "28px", "elements": [{
                "tag": "markdown",
                "content": f"**<font color='{color}'>{rank}</font>**",
                "text_align": "center",
            }]},
            {"tag": "column", "width": "weighted", "weight": 1, "vertical_spacing": "4px",
             "elements": content},
        ],
    }]
    if full and item["replies"]:
        replies = [{
            "tag": "markdown",
            "content": f"<font color='grey'>👍 {likes}</font>  {md_escape(text)}",
        } for likes, text in item["replies"][:MAX_REPLIES]]
        elements.append({
            "tag": "interactive_container",
            "width": "fill",
            "background_style": "grey-50",
            "corner_radius": "6px",
            "padding": "4px 6px 4px 6px",
            "margin": "0px 0px 0px 36px",  # 与标题文字左缘对齐: 28px 排名列 + 8px 列间距
            "vertical_spacing": "4px",
            "elements": replies,
        })
    return {
        "tag": "interactive_container",
        "width": "fill",
        "has_border": True,
        "border_color": "grey-300",
        "corner_radius": "8px",
        "padding": "6px 8px 6px 8px",
        "vertical_spacing": "2px",
        "elements": elements,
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
                "template": "orange",
                "icon": {"tag": "standard_icon", "token": "larkcommunity_colorful"},
            },
            "body": {
                "direction": "vertical",
                "padding": "12px 12px 20px 12px",
                "vertical_spacing": "4px",
                "elements": [
                    *[topic_block(i, it) for i, it in enumerate(items, 1)],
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
            "title": f"BYR 十大 · {now:%m-%d} 周{WEEKDAYS[now.weekday()]}",
            "content": content,
        }}},
    }


def preview(items, now):
    out = ["", header_title(now), ""]
    for i, it in enumerate(items, 1):
        count = f" · {it['reply_count']} 回复" if it["reply_count"] else ""
        out.append(f"{i:>2}. {it['title']}{count} <{it['link']}>")
        if it["excerpt"]:
            out.append(f"     {it['excerpt']}")
        for likes, text in it["replies"]:
            out.append(f"     👍{likes} {text}")
    return "\n".join(out)


def run(dry_run: bool = False) -> int:
    """抓取并推送十大; dry_run 时只打印预览。抓取或发送失败直接抛异常, 由调用方处理。"""
    items = parse_items(http_get(FEED_URL))
    if not items:
        raise RuntimeError("RSS 里没有解析到任何话题")
    enrich_topics(items)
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
    with_replies = sum(1 for it in items if it["replies"])
    print(f"已推送 {len(items)} 条话题, 其中 {with_replies} 条带热评")
    return 0
