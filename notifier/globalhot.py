"""全球社媒热点日报：采集公开热榜、聚合排序并推送飞书卡片。

只依赖 Python 标准库（3.9+）。不保存本地报告，不在推送中展示热度评分；
排序分数只用于内部选榜。

用法：
    ./run.sh hot --dry-run   # 抓取并打印预览，不发送、不写状态、不保存本地文件
    ./run.sh hot             # 抓取并推送飞书（每天 11:00 由 ./run.sh daily 调用，每天只推一次）
    ./run.sh hot --force     # 忽略当日已播报的去重，强制重发
"""
from __future__ import annotations

import difflib
import html as html_lib
import json
import math
import re
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Sequence, Tuple

from . import feishu, state
from .config import WEEKDAYS, get, md_escape, now_beijing
from .httpclient import detect_proxy, fetch_text

STATE_KEY = "hotdaily"
CARD_BYTES_LIMIT = 28000  # 飞书卡片限制约 30KB，预留余量；超限直接走文本回退
CARD_LINE_WIDTH = 80  # 飞书默认卡片（600px 宽）单行可见宽度上限（ASCII=1，中文/全角=2）

# 平台/来源元数据：(来源名, 类型, 地区, 国家, URL, 备注)
SOURCE_SPECS = [
    ("微博", "weibo", "cn", "中国", "https://60s.viki.moe/v2/weibo", "第三方镜像接口 60s.viki.moe；官方接口直连 403"),
    ("知乎", "zhihu", "cn", "中国", "https://60s.viki.moe/v2/zhihu", "第三方镜像接口 60s.viki.moe；官方接口 401"),
    ("抖音", "douyin", "cn", "中国", "https://www.iesdouyin.com/web/api/v2/hotsearch/billboard/word/", "iesdouyin 公开榜单接口"),
    ("百度", "baidu", "cn", "中国", "https://top.baidu.com/api/board?platform=wise&tab=realtime", "实时榜；无热度值，按榜单位次计"),
    ("今日头条", "toutiao", "cn", "中国", "https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc", "含 HotValue 与“新进展/新事件上榜/辟谣”等标签"),
    ("哔哩哔哩", "bilibili", "cn", "中国", "https://api.bilibili.com/x/web-interface/popular?ps=50&pn=1", "popular 接口；热度用播放量近似"),
    ("快手", "kuaishou", "cn", "中国", "https://www.kuaishou.com/", "首页热榜 HTML；跳过置顶（rank 0）"),
    ("虎扑", "hupu", "cn", "中国", "https://bbs.hupu.com/all-gambia", "步行街 HTML；无热度值，按页面顺序计"),
    ("贴吧", "tieba", "cn", "中国", "https://tieba.baidu.com/hottopic/browse/topicList", "贴吧热议 JSON；热度=讨论数"),
    ("X", "x_trends", "intl", "美国", "https://www.getdaytrends.com/united-states/", "第三方趋势镜像（美国）；部分趋势词无推文量"),
    ("Google Trends", "gtrends", "intl", "美国", "https://trends.google.com/trending/rss?geo=US", "美国每日趋势 RSS；流量为约数"),
    ("Bluesky", "bluesky", "intl", "美国/全球", "https://api.bsky.app/xrpc/app.bsky.unspecced.getTrends?limit=20", "官方公开 AppView 趋势接口；热度=帖子数，部分话题为全球"),
    ("Hacker News", "hackernews", "intl", "美国/全球", "https://hacker-news.firebaseio.com/v0/topstories.json", "官方 Firebase API，取 Top 20 帖子"),
    ("Product Hunt", "producthunt", "intl", "美国/全球", "https://www.producthunt.com/feed", "Atom Feed 推荐顺序，无投票数，仅作新观察不参与高热度排名"),
]

# 分类轻微倾斜：在综合评分基础上放大，用于适度提高特定分类的入选机会。
CATEGORY_SCORE_MULTIPLIER = {
    "AI与科技": 1.05,
}

CATEGORY_IMPACT = {
    "国内时政": 0.90,
    "突发事件": 0.88,
    "国际局势": 0.85,
    "财经商业": 0.80,
    "AI与科技": 0.80,
    "社会民生": 0.78,
    "体育赛事": 0.65,
    "娱乐影视": 0.60,
    "游戏动漫": 0.58,
    "消费与生活方式": 0.55,
    "网络文化与流行梗": 0.56,
    "新兴趋势": 0.58,
}

# 平台内相对热度权重：偏垂直/新接入来源适当降权，避免单平台刷榜
PLATFORM_REL_WEIGHT = {
    "虎扑": 0.55,
    "贴吧": 0.85,
    "Bluesky": 0.90,
    "X": 0.90,
}

# 跨平台传播权重：头部综合平台权重高，垂直/海外小众源权重低
PLATFORM_REACH_WEIGHT = {
    "微博": 1.00,
    "抖音": 1.00,
    "百度": 1.00,
    "今日头条": 1.00,
    "知乎": 0.95,
    "哔哩哔哩": 0.90,
    "快手": 0.90,
    "贴吧": 0.80,
    "X": 0.90,
    "Google Trends": 0.75,
    "Hacker News": 0.70,
    "Bluesky": 0.65,
    "虎扑": 0.50,
    "Product Hunt": 0.40,
}

# 选榜时对高频单一平台做更严格上限，避免 X 趋势刷屏
PLATFORM_SELECT_CAP = {"X": 2}

# 按地区内前三大平台权重归一化，避免海外来源数量少导致跨平台分被系统性压低
_REGION_PLATFORMS = {
    "cn": ("微博", "抖音", "百度", "今日头条", "知乎", "哔哩哔哩", "快手", "贴吧", "虎扑"),
    "intl": ("X", "Google Trends", "Hacker News", "Bluesky", "Product Hunt"),
}
REGION_REACH_NORM = {
    region: sum(sorted((PLATFORM_REACH_WEIGHT.get(p, 0.75) for p in plats), reverse=True)[:3]) or 4.0
    for region, plats in _REGION_PLATFORMS.items()
}

STOPWORDS = set(
    "the a an of to in on for and or vs is are was were be by with at from as "
    "after before over under this that it its his her their new".split()
)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_WS_RE = re.compile(r"\s+")

def _en(words: str) -> str:
    """英文关键词统一加字母边界，避免 author/thor、research/search 这类子串误匹配。"""
    return r"(?<![A-Za-z])(?:%s)(?![A-Za-z])" % words


def _cs(words: str) -> str:
    """英文专名统一大小写敏感 + 字母边界（如 Apple、Trump、Dexter）。"""
    return r"(?-i:(?<![A-Za-z])(?:%s)(?![A-Za-z]))" % words


_CATEGORY_RULES = [
    ("突发事件", re.compile(
        r"暴雪(?:橙色|红色|黄色|蓝色)?(?:预警|橙警)|(?:橙色|红色|黄色|蓝色)预警|大暴雪|"
        r"暴雪(?:天气|降温|积雪|停课|道路|出行)|寒潮|台风|地震|火灾|爆炸|地铁.*故障|故障.*疏散|"
        r"非必要不出行|事故|突发|紧急|伤亡|遇难|失联|坠机|洪水|暴雨|山火|预警|袭击|枪击|踩踏|坍塌|救援|"
        + _en(r"blizzard\s+(?:warning|watch|hits|blankets|conditions|storm)|earthquake|wildfire") + "|"
        + _en(r"(?:plane|car|train|helicopter|bus)\s+crash|crash\s+(?:kills|leaves|injures|in)") + "|"
        + _en(r"emergency|outage") + "|"
        + _en(r"(?:mass|school|police|drive-by)\s+shooting") + "|"
        + _en(r"(?:terror(?:ist)?|knife|gun|missile|drone|bomb)\s+attack|attack(?:s|ed)?\s+(?:on|at|in|near)"), re.I)),
    ("游戏动漫", re.compile(
        _cs(r"PEL|LPL|KPL|LCK|TES|JDG|BLG|EDG|WBG|FPX|iG|IG|CS2|DOTA2?") + "|"
        + _cs(r"Blizzard\s+(?:Entertainment|announces?|games?|studio|BlizzCon)") + "|"
        + r"和平精英|原神|崩坏|鸣潮|王者荣耀|三角洲行动|第五人格|英雄联盟|暴雪(?:国服|娱乐|游戏|嘉年华|回归)|魔兽世界|炉石传说|"
        r"海贼王|火影忍者|名侦探柯南|进击的巨人|咒术回战|电锯人|鬼灭之刃|龙珠|奥特曼|假面骑士|奶龙|俄罗斯方块|"
        r"电竞|电子竞技|游戏|手游|动漫|动画|新番|国创|漫画|剧透|Nintendo\s+Switch|"
        r"Steam(?:Deck|游戏|平台|商店|账号)|" + _cs(r"Steam\s+(?:Deck|store|marketplace|game)") + "|"
        r"PS5|Xbox|" + _en(r"genhin|genshin|anime|esports|gaming"), re.I)),
    ("体育赛事", re.compile(
        r"(?<![\d:])4:0(?!\d)|(?<![\d-])4-0(?![\d-])|"
        + _en(r"NBA|CBA|WNBA|NFL|MLB|NHL|MotoGP|Formula\s*(?:1|One)") + "|"
        + _cs(r"Valkyries|Chargers|Herbert|Purdy|Kittle|Deebo|Gukesh|TNFonPrime|SFvsLAC|BoltUp|FTTB") + "|"
        + _en(r"49ers|Niners|Super Bowl|soccer|sports|chess|touchdown") + "|"
        + r"英超|西甲|意甲|德甲|法甲|欧冠|欧联|女篮|排球|网球|羽毛球|乒乓球|田径|"
        r"F1(?:赛车|大奖赛|车手|车队|赛季|比赛|冠军)|火箭队|湖人|勇士|凯尔特人|独行侠|快船|掘金|雄鹿|76人|"
        r"足球|皇马|曼联|利物浦|斯诺克|苏格兰公开赛|吴宜泽|张安达|詹姆斯|伦纳德|戈登|库里|武大靖|国足|世界杯|奥运|"
        r"夺冠|总冠军|世界冠军|奥运冠军|冠军赛|联赛冠军|世界杯冠军|比赛|赛事|晋级|"
        + _en(r"Keenan Allen|Shanahan|Harbaugh|McDaniel|McConkey|Quentin Johnston|Mike Evans|Al Michaels"), re.I)),
    ("娱乐影视", re.compile(
        r"春晚|复联|漫威|电影|票房|豆瓣|定档|上映|主演|导演|综艺|演唱会|跨年|电视剧|角色|预告|影视|明星|王大陆|谢霆锋|"
        r"预售|撤档|首映|路演|颁奖|电影节|专辑|新歌|晚会|动画电影|"
        r"赵露思|虞书欣|杨幂|肖战|王一博|许飞|沈月|张真源|白鹿|张靓颖|暮光之城|后会友期|白小纯|青稚|"
        + _en(r"box office|trailer|actress|actor|film|movie|Netflix|concert|celebrity|episode|thriller|blockbuster|superhero|cinema") + "|"
        + _en(r"season\s+\d+|series\s+finale|season\s+finale|new\s+season|tv\s+series") + "|"
        + _cs(r"AvengersDoomsday|Avengers|Doomsday|Marvel|Dune|Loki|Thor|Endgame|Secret Wars|Infinity War|Magneto|Gambit|Shang Chi|Steve Rogers|Vanessa Kirby|Kendall(?:\s+Jenner)?|Hiddleston|Dexter"), re.I)),
    ("AI与科技", re.compile(
        r"人工智能|生成式人工智能|千问|通义|文心|豆包|大模型|模型|芯片|算力|数据中心|量子|航天|英伟达|手机|"
        r"苹果(?:手机|公司|集团|股价|市值|财报|供应链|新品|发布|账户|设备|芯片|汽车)|三星|"
        r"华为|小米(?:手机|汽车|集团|科技|芯片|SU7|YU7|发布会|雷军|股价|市值)|算法|机器人|自动驾驶|开源|漏洞|1Password|"
        r"云服务|微软|卫星|火箭(?:发射|回收|发动机|公司)|Own Your Phone|"
        + _en(r"AI|AIGC|GPT|DeepSeek|Claude|Anthropic|Mistral|OpenAI|Kimi|siri|Nvidia|Keycloak|Google|Android|iOS|CVE|cloud|software|autofill|leak|vulnerability|search") + "|"
        + _en(r"Gemini\s+(?:AI|Pro|Flash|Ultra|Nano|model|models|Google)") + "|"
        + _cs(r"Apple|Meta|Windows"), re.I)),
    ("财经商业", re.compile(
        r"A股|股市|市值|暴涨|涨停|跌停|退市|面值|养老金|经济|营收|利润|融资|估值|上市|罚款|罚单|关税|贸易|房价|楼市|销量|豪华车|车企|卖进|"
        r"银行|保险|基金|黄金(?:价格|期货|储备|ETF|首饰|市场|投资|上涨|下跌|暴跌|暴涨)|金价|比特币|娃哈哈|宗馥莉|TikTok|字节|欧盟.*罚|被罚|处罚|财报|亏损|涨价|降价|股价|暴跌|暴涨|"
        r"并购|裁员|降薪|欠薪|讨薪|利率|汇率|油价|加密|"
        + _en(r"business|market|stock|revenue|tariff|economy|layoff|IPO|antitrust|penalty") + "|"
        + _en(r"fined|fine\s+(?:of|against|for|by)|regulatory\s+fine") + "|"
        + _en(r"shares\s+(?:rose|fell|jumped|slumped|shed|gained|of|in|outstanding)|share\s+price"), re.I)),
    ("国际局势", re.compile(
        r"G20|G7|峰会|宣言|特朗普|拜登|美国|俄罗斯(?!方块)|乌克兰|日本|高市|韩国|朝鲜|欧盟|联合国|以色列|伊朗|塞尔维亚|武契奇|"
        r"菲律宾|莎拉|马杜罗|卢拉|卢卡申科|外交|制裁|大选|白宫|国会|法案|议会|边境|弹劾|停火|和谈|军演|导弹|无人机|大使馆|领事馆|"
        + _en(r"UK|Canada|NATO|USCIS|immigration|election|veto") + "|"
        + _cs(r"Epstein|Congress|Senate|White House|Bill C-|Lawful Access|Burnham|Trump|Israel|Ukraine|Russia|Gaza|Massie|Tulsi|Lutnick|Dennis Prager|AmFest") + "|"
        + _cs(r"House\s+(?:of\s+Lords|Oversight|passes|votes|Republicans|Democrats|Speaker|Judiciary)"), re.I)),
    ("国内时政", re.compile(
        r"习近平|国务院|中共中央|中央政府|中央政治局|中央经济工作会议|中央军委|中央纪委|中央网信办|中央气象台|十五五|三农|粮食|总产量|"
        r"自贸港|封关|政治局|两会|外交部|发改委|政策|乡村振兴|海南自贸港|交通部|交通运输部|元首|消防救援局|反腐|纪委", re.I)),
    ("消费与生活方式", re.compile(
        r"穿搭|美甲|口红|美食|面包|餐厅|奶茶|饮料|零食|酒店|旅游|露营|圣诞|跨年|充电宝|卷轴屏|消费|红肠|胖东来|黄金周|假期出行|"
        + _en(r"lifestyle|food|travel|fashion|beauty|recipe"), re.I)),
    ("网络文化与流行梗", re.compile(
        r"本质哥|玩梗|抽象|整活|二创|热梗|创作大赛|挑战|模仿|表情包|魔性|网暴|争议|投票淘汰|每日投票|吧友|网友|评论区|"
        r"xkcd|Internet Friends|"
        + _en(r"meme|memes|go\s+viral|viral\s+(?:meme|trend|video|challenge|clip)"), re.I)),
]


def _clean_inline(text: str) -> str:
    return _WS_RE.sub(" ", html_lib.unescape(text or "")).strip()


def _safe_url(url: str) -> str:
    """编码飞书 Markdown 链接；只允许 http/https 且带主机名，拒绝 javascript/data/相对路径。"""
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return ""
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return ""
    return urllib.parse.quote(raw, safe=":/?&=#%+,;@!$'~*._-")


def _strip_tags(markup: str) -> str:
    return _clean_inline(re.sub(r"<[^>]+>", " ", markup or ""))


def _has_cjk(text: str) -> bool:
    return bool(_CJK_RE.search(text or ""))


def parse_number(value) -> Optional[float]:
    """把 '1280.3万热度'、'37.1K tweets'、'2,000+' 等解析成数值。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace(",", "").strip()
    if not text:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*([万萬亿億KMkm]?)", text)
    if not m:
        return None
    number = float(m.group(1))
    unit = m.group(2)
    mult = {"万": 1e4, "萬": 1e4, "亿": 1e8, "億": 1e8, "K": 1e3, "k": 1e3, "M": 1e6, "m": 1e6}.get(unit, 1)
    return number * mult


def format_cn_count(number: Optional[float]) -> str:
    if number is None:
        return ""
    if number >= 1e8:
        return "%.2f亿" % (number / 1e8)
    if number >= 1e4:
        return "%.1f万" % (number / 1e4)
    return "%d" % int(round(number))


def classify(title: str) -> str:
    for category, pattern in _CATEGORY_RULES:
        if pattern.search(title or ""):
            return category
    return "社会民生" if _has_cjk(title or "") else "新兴趋势"


def _infer_country(title: str, default: str = "美国/全球") -> str:
    low = (title or "").lower()
    if any(k in low for k in ("canada", "bill c-22", "lawful access", "c-22")):
        return "加拿大"
    if any(k in low for k in ("house of lords", "burnham", "britain", "uk ", "uk's", "british")):
        return "英国"
    if any(k in low for k in ("gukesh", "india", "indian")):
        return "印度"
    if any(k in low for k in ("epstein", "trump", "congress", "senate", "white house", "green card",
                              "uscis", "n-400", "fbi", "nvidia", "marvel", "avengers", "nfl", "49ers",
                              "chargers", "google", "1password", "keycloak", "anthropic", "claude",
                              "mistral", "openai", "product hunt", "reddit")):
        return "美国"
    return default


@dataclass
class Item:
    platform: str
    region: str  # "cn" / "intl"
    country: str
    rank: int
    title: str
    url: str
    hot: Optional[float] = None
    hot_text: str = ""
    label: str = ""
    category: str = ""
    answers: Optional[float] = None
    views: Optional[float] = None
    likes: Optional[float] = None
    comments: Optional[float] = None
    unranked: bool = False
    note: str = ""
    context: str = ""
    context_kind: str = ""
    rel: float = 0.0
    engage: Optional[float] = None


@dataclass
class SourceResult:
    name: str
    status: str  # ok / partial / failed
    items: List[Item] = field(default_factory=list)
    note: str = ""
    url: str = ""


@dataclass
class Cluster:
    items: List[Item]
    title: str = ""
    title_zh: str = ""
    category: str = ""
    region: str = "cn"
    country: str = "中国"
    platforms: List[str] = field(default_factory=list)
    score: int = 0
    rel: float = 0.0
    growth: float = 0.0
    cross: float = 0.0
    engage: float = 0.0
    impact: float = 0.0
    trend: str = ""
    growth_estimated: bool = True
    is_new: bool = False
    labels: List[str] = field(default_factory=list)
    member_titles: List[str] = field(default_factory=list)
    context: str = ""
    context_zh: str = ""
    context_kind: str = ""


# ---------------------------------------------------------------------------
# 抓取
# ---------------------------------------------------------------------------

def _http_text(url: str, timeout: int = 12, retries: int = 2, intl: bool = False) -> str:
    try:
        return fetch_text(url, timeout=timeout, retries=retries)
    except RuntimeError:
        if intl:
            proxy = detect_proxy()
            if proxy:
                return fetch_text(url, proxy=proxy, timeout=timeout, retries=1)
        raise


def _result(name: str, items: List[Item], url: str, note: str = "", status: Optional[str] = None) -> SourceResult:
    status = status or ("ok" if items else "failed")
    return SourceResult(name=name, status=status, items=items, note=note, url=url)


def collect_weibo() -> SourceResult:
    url = "https://60s.viki.moe/v2/weibo"
    payload = json.loads(_http_text(url, retries=2))
    rows = payload.get("data") or []
    items = []
    for rank, row in enumerate(rows[:50], 1):
        title = _clean_inline(row.get("title") or "")
        if not title:
            continue
        hot = parse_number(row.get("hot_value"))
        items.append(Item("微博", "cn", "中国", rank, title, row.get("link") or "",
                          hot=hot, hot_text=(format_cn_count(hot) + "热度") if hot else "",
                          category=classify(title), note="第三方镜像"))
    return _result("微博", items, url, "第三方镜像接口 60s.viki.moe；官方接口 403，未使用官方 API")


def collect_zhihu() -> SourceResult:
    url = "https://60s.viki.moe/v2/zhihu"
    payload = json.loads(_http_text(url, retries=2))
    rows = payload.get("data") or []
    items = []
    for rank, row in enumerate(rows[:40], 1):
        title = _clean_inline(row.get("title") or "")
        if not title:
            continue
        hot_text = _clean_inline(row.get("hot_value_desc") or "")
        answers = parse_number(row.get("answer_cnt"))
        items.append(Item("知乎", "cn", "中国", rank, title, row.get("link") or "",
                          hot=parse_number(hot_text), hot_text=hot_text,
                          category=classify(title), answers=answers, note="第三方镜像"))
    return _result("知乎", items, url, "第三方镜像接口 60s.viki.moe；官方接口 401，未使用官方 API")


def collect_douyin() -> SourceResult:
    url = "https://www.iesdouyin.com/web/api/v2/hotsearch/billboard/word/"
    payload = json.loads(_http_text(url, retries=2))
    rows = payload.get("word_list") or []
    items = []
    for rank, row in enumerate(rows[:50], 1):
        title = _clean_inline(row.get("word") or "")
        if not title:
            continue
        hot = parse_number(row.get("hot_value"))
        items.append(Item("抖音", "cn", "中国", rank, title,
                          "https://www.douyin.com/search/" + urllib.parse.quote(title),
                          hot=hot, hot_text=(format_cn_count(hot) + "热度") if hot else "",
                          category=classify(title)))
    return _result("抖音", items, url, "iesdouyin 公开榜单接口")


def _baidu_rows(payload: dict) -> List[dict]:
    cards = (payload.get("data") or {}).get("cards") or []
    for card in cards:
        content = card.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            rows = block.get("content")
            if isinstance(rows, list) and rows and isinstance(rows[0], dict) and "word" in rows[0]:
                return rows
    return []


def collect_baidu() -> SourceResult:
    url = "https://top.baidu.com/api/board?platform=wise&tab=realtime"
    payload = json.loads(_http_text(url, retries=2))
    rows = _baidu_rows(payload)
    items = []
    for rank, row in enumerate(rows[:50], 1):
        title = _clean_inline(row.get("word") or "")
        if not title:
            continue
        hot = parse_number(row.get("hotScore"))
        items.append(Item("百度", "cn", "中国", rank, title, row.get("url") or "",
                          hot=hot, hot_text=(format_cn_count(hot) + "热度") if hot else "",
                          label="置顶" if row.get("isTop") else "", category=classify(title)))
    return _result("百度", items, url, "实时榜；接口未提供热度值，按榜单位次计")


def _clean_toutiao_url(url: str) -> str:
    if "?" in url and ("toutiao.com/trending" in url or "toutiao.com/article" in url):
        return url.split("?", 1)[0]
    return url


def collect_toutiao() -> SourceResult:
    url = "https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc"
    payload = json.loads(_http_text(url, retries=2))
    rows = payload.get("data") or []
    items = []
    for rank, row in enumerate(rows[:50], 1):
        title = _clean_inline(row.get("Title") or "")
        if not title:
            continue
        hot = parse_number(row.get("HotValue"))
        label = _clean_inline(row.get("LabelDesc") or row.get("Label") or "")
        link = _clean_toutiao_url(row.get("Url") or "")
        items.append(Item("今日头条", "cn", "中国", rank, title, link,
                          hot=hot, hot_text=(format_cn_count(hot) + "热度") if hot else "",
                          label=label, category=classify(title)))
    return _result("今日头条", items, url, "含 HotValue 与平台标签（新进展/新事件上榜/辟谣等）")


def collect_bilibili() -> SourceResult:
    url = "https://api.bilibili.com/x/web-interface/popular?ps=50&pn=1"
    payload = json.loads(_http_text(url, retries=2))
    rows = ((payload.get("data") or {}).get("list") or [])
    items = []
    for rank, row in enumerate(rows[:40], 1):
        title = _clean_inline(row.get("title") or "")
        if not title:
            continue
        stat = row.get("stat") or {}
        views = parse_number(stat.get("view"))
        likes = parse_number(stat.get("like"))
        bvid = row.get("bvid") or ""
        link = ("https://www.bilibili.com/video/" + bvid) if bvid else ""
        tname = _clean_inline(row.get("tname") or "")
        items.append(Item("哔哩哔哩", "cn", "中国", rank, title, link,
                          hot=views, hot_text=("播放 " + format_cn_count(views)) if views else "",
                          category=classify(title + " " + tname), views=views, likes=likes,
                          note=("分区：" + tname) if tname else ""))
    return _result("哔哩哔哩", items, url, "popular 接口；热度用播放量近似，互动用点赞/播放参考")


def collect_kuaishou() -> SourceResult:
    url = "https://www.kuaishou.com/?isHome=1"
    page = _http_text(url, retries=1)
    parts = page.split('<div class="rank-item"')[1:]
    items = []
    for part in parts:
        seg = part[:3000]
        num_m = re.search(r'class="rank-num[^"]*"[^>]*>\s*(\d+)\s*<', seg)
        name_m = re.search(r'class="rank-name"[^>]*>\s*(.*?)\s*</a>', seg, re.S)
        if not num_m or not name_m:
            continue
        rank = int(num_m.group(1))
        if rank == 0:
            continue  # 置顶
        title = _strip_tags(name_m.group(1))
        if not title:
            continue
        hot_m = re.search(r'class="hot-value"[^>]*>\s*(.*?)\s*</span>', seg, re.S)
        hot_text = _strip_tags(hot_m.group(1)) if hot_m else ""
        link_m = re.search(r'<a href="([^"]+)" class="rank-name"', seg)
        link = _safe_url(html_lib.unescape(link_m.group(1))) if link_m else ""
        items.append(Item("快手", "cn", "中国", rank, title, link or url,
                          hot=parse_number(hot_text), hot_text=hot_text, category=classify(title)))
    items.sort(key=lambda x: x.rank)
    return _result("快手", items, url, "首页 HTML 热榜；已跳过置顶项（rank 0）")


def _parse_hn_item(item_id: int, rank: int) -> Optional[Item]:
    url = "https://hacker-news.firebaseio.com/v0/item/%d.json" % item_id
    try:
        row = json.loads(_http_text(url, timeout=8, retries=1, intl=True))
    except Exception:
        return None
    if not isinstance(row, dict) or not row.get("title"):
        return None
    title = _clean_inline(row["title"])
    score = parse_number(row.get("score"))
    comments = parse_number(row.get("descendants"))
    link = row.get("url") or ("https://news.ycombinator.com/item?id=%s" % item_id)
    domain = urllib.parse.urlparse(link).netloc.lower()
    if domain.startswith("www."):
        domain = domain[4:]
    return Item("Hacker News", "intl", _infer_country(title, "美国/全球"), rank, title, link,
                hot=score, hot_text=("%d 分" % int(score)) if score else "",
                category=classify(title), comments=comments, context=domain or "news.ycombinator.com", context_kind="source")


def collect_hackernews() -> SourceResult:
    url = "https://hacker-news.firebaseio.com/v0/topstories.json"
    ids = json.loads(_http_text(url, retries=2, intl=True))[:20]
    with ThreadPoolExecutor(max_workers=8) as pool:
        rows = list(pool.map(lambda pair: _parse_hn_item(pair[1], pair[0]), enumerate(ids, 1)))
    items = [row for row in rows if row]
    status = "ok" if len(items) >= 8 else ("partial" if items else "failed")
    return _result("Hacker News", items, url, "Firebase Top 20 帖子；热度=score，参与度=评论数", status=status)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def collect_gtrends() -> SourceResult:
    url = "https://trends.google.com/trending/rss?geo=US"
    xml_text = _http_text(url, retries=2, intl=True)
    root = ET.fromstring(xml_text)
    items = []
    for rank, entry in enumerate([e for e in root.iter() if _local(e.tag) == "item"][:20], 1):
        fields = {}
        news_links = []
        news_titles = []
        for child in list(entry):
            name = _local(child.tag)
            if name == "news_item":
                for sub in child.iter():
                    local = _local(sub.tag)
                    if local == "news_item_url" and sub.text:
                        news_links.append(sub.text.strip())
                    elif local == "news_item_title" and sub.text:
                        news_titles.append(_clean_inline(sub.text))
            elif child.text and name not in fields:
                fields[name] = child.text.strip()
        title = _clean_inline(fields.get("title") or "")
        if not title:
            continue
        traffic = _clean_inline(fields.get("approx_traffic") or "")
        link = news_links[0] if news_links else ("https://trends.google.com/trends/explore?q=" + urllib.parse.quote(title))
        slug = ""
        if news_links:
            slug = urllib.parse.unquote(urllib.parse.urlsplit(news_links[0]).path)
            slug = slug.replace("-", " ").replace("_", " ")[:160]
        hint = (title + " " + (news_titles[0][:80] if news_titles else "") + " " + slug).strip()
        items.append(Item("Google Trends", "intl", "美国", rank, title, link,
                          hot=parse_number(traffic), hot_text=("搜索热度 " + traffic) if traffic else "",
                          category=classify(hint), context=news_titles[0] if news_titles else "", context_kind="news"))
    return _result("Google Trends", items, url, "美国每日趋势 RSS（geo=US）")


def collect_x_trends() -> SourceResult:
    url = "https://www.getdaytrends.com/united-states/"
    page = _http_text(url, retries=1, intl=True)
    chunks = page.split('<th scope="row" class="pos">')[1:]
    rows = []
    for chunk in chunks:
        num_m = re.match(r"\s*(\d+)<", chunk)
        if not num_m:
            continue
        seg = chunk[:4000]
        name_m = re.search(r'<td class="main"><a[^>]*href="([^"]*)"[^>]*>(.*?)</a>', seg, re.S)
        if not name_m:
            continue
        name = _strip_tags(name_m.group(2))
        if not name:
            continue
        count_m = re.search(r'>([0-9.,]+[KM]?)\s*tweets<', seg)
        count_text = count_m.group(1) if count_m else ""
        link = html_lib.unescape(name_m.group(1))
        if link.startswith("/"):
            link = "https://www.getdaytrends.com" + link
        rows.append((int(num_m.group(1)), name, count_text, link))
    dedup = {}
    for rank, name, count_text, link in rows:
        key = name.strip().lower()
        row = dedup.get(key)
        if row is None:
            dedup[key] = {"rank": rank, "name": name, "count": count_text, "link": link}
        else:
            row["rank"] = min(row["rank"], rank)
            if count_text and not row["count"]:
                row["count"] = count_text
            if link:
                row["link"] = link
    unique_rows = sorted(dedup.values(), key=lambda r: (r["rank"], -parse_number(r["count"] or "") if r["count"] else 0))
    items = []
    for idx, row in enumerate(unique_rows[:30], 1):
        count_text = row["count"]
        items.append(Item("X", "intl", "美国", idx, row["name"], row["link"],
                          hot=parse_number(count_text) if count_text else None,
                          hot_text=(count_text + " tweets") if count_text else "趋势榜第%d（无推文量）" % idx,
                          category=classify(row["name"]), note="第三方趋势镜像"))
    return _result("X", items, url, "getdaytrends 美国趋势镜像；已按趋势词去重，部分趋势词无推文量，按榜单位次近似")


def collect_bluesky() -> SourceResult:
    url = "https://api.bsky.app/xrpc/app.bsky.unspecced.getTrends?limit=20"
    rows = []
    try:
        payload = json.loads(_http_text(url, retries=2, intl=True))
        rows = payload.get("trends") or []
    except Exception:
        # 备选公开接口没有帖子数，但能保留话题与描述
        url = "https://public.api.bsky.app/xrpc/app.bsky.unspecced.getTrendingTopics?limit=20"
        payload = json.loads(_http_text(url, retries=1, intl=True))
        rows = payload.get("topics") or []
    category_map = {
        "politics": "国际局势",
        "entertainment": "娱乐影视",
        "science-tech": "AI与科技",
        "business": "财经商业",
        "culture": "网络文化与流行梗",
        "sports": "体育赛事",
    }
    items = []
    seen = set()
    for row in rows[:20]:
        title = _clean_inline(row.get("displayName") or row.get("topic") or "")
        if not title or title in seen:
            continue
        seen.add(title)
        desc = _clean_inline(row.get("description") or "")
        hot = parse_number(row.get("postCount"))
        link = (row.get("link") or "").strip()
        if link.startswith("/"):
            link = "https://bsky.app" + link
        if not link:
            link = "https://bsky.app/search?q=" + urllib.parse.quote(title)
        category = category_map.get((row.get("category") or "").strip().lower()) or classify(title + " " + desc)
        rank = len(items) + 1
        items.append(Item("Bluesky", "intl", _infer_country(title + " " + desc), rank, title, link,
                          hot=hot,
                          hot_text=("%d 帖子" % int(hot)) if hot else "趋势榜第%d（无帖子数）" % rank,
                          category=category, context=desc, context_kind="bluesky"))
    status = "ok" if len(items) >= 8 else ("partial" if items else "failed")
    return _result("Bluesky", items, url, "Bluesky 官方公开 AppView 趋势接口；热度=帖子数，附注=话题描述", status=status)


def collect_producthunt() -> SourceResult:
    url = "https://www.producthunt.com/feed"
    xml_text = _http_text(url, retries=1, intl=True)
    root = ET.fromstring(xml_text)
    entries = root.findall("{http://www.w3.org/2005/Atom}entry")
    items = []
    for rank, entry in enumerate(entries[:10], 1):
        title = _clean_inline(entry.findtext("{http://www.w3.org/2005/Atom}title") or "")
        if not title:
            continue
        link_el = entry.find("{http://www.w3.org/2005/Atom}link")
        link = link_el.attrib.get("href", "") if link_el is not None else ""
        content = entry.findtext("{http://www.w3.org/2005/Atom}content") or ""
        tagline = _strip_tags(content).split("Discussion")[0].strip(" |")
        updated = _clean_inline(entry.findtext("{http://www.w3.org/2005/Atom}updated") or "")
        category = classify(title + " " + tagline)
        if category == "新兴趋势" and not _has_cjk(title + " " + tagline):
            category = "消费与生活方式"
        items.append(Item("Product Hunt", "intl", "美国/全球", rank, title, link,
                          hot=None, hot_text=("Feed 更新 " + updated[:16]) if updated else "Feed 未排序",
                          category=category, unranked=True, note=tagline, context=tagline, context_kind="tagline"))
    return _result("Product Hunt", items, url, "Atom Feed 前 10 条（Feed 推荐顺序，无投票/时间排名数据，不参与高热度排名）")


def collect_tieba() -> SourceResult:
    url = "https://tieba.baidu.com/hottopic/browse/topicList"
    payload = json.loads(_http_text(url, retries=2))
    rows = (((payload.get("data") or {}).get("bang_topic") or {}).get("topic_list") or [])
    rows.sort(key=lambda row: int(parse_number(row.get("idx_num")) or 999999))
    items = []
    seen = set()
    for row in rows[:30]:
        title = _clean_inline(row.get("topic_name") or "")
        if len(title) < 2 or title in seen:
            continue
        seen.add(title)
        rank = int(parse_number(row.get("idx_num")) or (len(items) + 1))
        hot = parse_number(row.get("discuss_num"))
        link = html_lib.unescape(row.get("topic_url") or "").strip()
        if not link and row.get("topic_id"):
            link = ("https://tieba.baidu.com/hottopic/browse/hottopic?topic_id="
                    + urllib.parse.quote(str(row.get("topic_id"))))
        desc = _clean_inline(row.get("topic_desc") or row.get("abstract") or "")
        items.append(Item("贴吧", "cn", "中国", rank, title, link,
                          hot=hot, hot_text=(format_cn_count(hot) + "讨论") if hot else "",
                          category=classify(title), note=desc))
    return _result("贴吧", items, url, "贴吧热议 JSON（topicList）；热度=讨论数")


def collect_hupu() -> SourceResult:
    url = "https://bbs.hupu.com/all-gambia"
    page = _http_text(url, retries=1)
    blocks = re.findall(r'<div class="t-info">(.*?)</div>', page, re.S)
    items = []
    seen = set()
    for block in blocks:
        title_m = re.search(r'<a href="(/\d+\.html)"[^>]*>\s*<span class="t-title">(.*?)</span>', block, re.S)
        if not title_m:
            continue
        href = "https://bbs.hupu.com" + title_m.group(1)
        title = _strip_tags(title_m.group(2))
        if len(title) < 6 or href in seen:
            continue
        seen.add(href)
        lights_m = re.search(r'class="t-lights"[^>]*>\s*(\d+)\s*亮', block)
        replies_m = re.search(r'class="t-replies"[^>]*>\s*(\d+)\s*回复', block)
        lights = parse_number(lights_m.group(1)) if lights_m else None
        replies = parse_number(replies_m.group(1)) if replies_m else None
        bits = []
        if lights is not None:
            bits.append("%d亮" % int(lights))
        if replies is not None:
            bits.append("%d回复" % int(replies))
        rank = len(items) + 1
        items.append(Item("虎扑", "cn", "中国", rank, title, href,
                          hot=lights, hot_text=" · ".join(bits), category=classify(title),
                          likes=lights, comments=replies))
        if len(items) >= 25:
            break
    if not items:
        # 兜底：页面结构变化时退回链接匹配，至少保留标题与顺序
        links = re.findall(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', page, re.S)
        for href, inner in links:
            if not re.search(r"/\d+\.html", href):
                continue
            title = _strip_tags(inner)
            if len(title) < 8 or len(title) > 90 or href in seen:
                continue
            seen.add(href)
            if not href.startswith("http"):
                href = "https://bbs.hupu.com" + (href if href.startswith("/") else "/" + href)
            items.append(Item("虎扑", "cn", "中国", len(items) + 1, title, href, category=classify(title)))
            if len(items) >= 25:
                break
    return _result("虎扑", items, url, "步行街 div.t-info 列表（保序，含亮数/回复数）；无统一热度值，按页面顺序计")


COLLECTORS = {
    "weibo": collect_weibo,
    "zhihu": collect_zhihu,
    "douyin": collect_douyin,
    "baidu": collect_baidu,
    "toutiao": collect_toutiao,
    "bilibili": collect_bilibili,
    "kuaishou": collect_kuaishou,
    "hupu": collect_hupu,
    "tieba": collect_tieba,
    "x_trends": collect_x_trends,
    "gtrends": collect_gtrends,
    "bluesky": collect_bluesky,
    "hackernews": collect_hackernews,
    "producthunt": collect_producthunt,
}


def collect_all() -> List[SourceResult]:
    def run(spec):
        name, key, _region, _country, url, note = spec
        try:
            result = COLLECTORS[key]()
            if not result.url:
                result.url = url
            return result
        except Exception as exc:  # 单个来源失败不影响整份报告
            return SourceResult(name, "failed", [], "%s：%s" % (note, str(exc)[:140]), url)

    specs = SOURCE_SPECS
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(run, specs))
    return results


# ---------------------------------------------------------------------------
# 评分与聚合
# ---------------------------------------------------------------------------

def score_items(results: Sequence[SourceResult]) -> None:
    """按平台内位次/热度值归一化，写入 item.rel 与 item.engage。"""
    by_platform: Dict[str, List[Item]] = {}
    for result in results:
        for item in result.items:
            by_platform.setdefault(item.platform, []).append(item)

    platform_weight = PLATFORM_REL_WEIGHT
    for platform, items in by_platform.items():
        ranked = [it for it in items if not it.unranked]
        ranked.sort(key=lambda it: it.rank)
        total = len(ranked)
        hots = [it.hot for it in ranked if it.hot is not None and it.hot > 0]
        max_hot = max(hots) if hots else None
        max_answers = max([it.answers for it in ranked if it.answers is not None] or [0]) or None
        max_views = max([it.views for it in ranked if it.views is not None] or [0]) or None
        max_likes = max([it.likes for it in ranked if it.likes is not None] or [0]) or None
        max_comments = max([it.comments for it in ranked if it.comments is not None] or [0]) or None

        for idx, item in enumerate(ranked):
            rank_score = 1.0 - (idx / (total - 1)) if total > 1 else 1.0
            if item.hot is not None and max_hot:
                hot_score = min(1.0, item.hot / max_hot)
            else:
                hot_score = rank_score
            item.rel = (0.5 * rank_score + 0.5 * hot_score) * platform_weight.get(platform, 1.0)
            if platform == "X" and item.hot is None:
                # 无推文量的趋势词仅按位次近似；无中文释义的再降权，避免“ethan”这类低信息量词条刷榜
                item.rel *= 0.8 if _topic_note(item.title) else 0.65

            engage_parts = []
            if platform == "知乎" and item.answers is not None and max_answers:
                engage_parts.append(item.answers / max_answers)
            if platform == "哔哩哔哩" and max_likes and item.likes is not None:
                engage_parts.append(item.likes / max_likes)
            elif platform == "哔哩哔哩" and max_views and item.views is not None:
                engage_parts.append(item.views / max_views)
            if platform == "Hacker News" and max_comments and item.comments is not None:
                engage_parts.append(item.comments / max_comments)
            if platform == "虎扑" and max_comments and item.comments is not None:
                engage_parts.append(item.comments / max_comments)
            item.engage = sum(engage_parts) / len(engage_parts) if engage_parts else None

        for item in items:
            if item.unranked:
                item.rel = 0.30 * (1.0 - min(1.0, (item.rank - 1) / 10.0))
                item.engage = None


def _token_set(title: str) -> set:
    text = html_lib.unescape(title or "")
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    tokens = set()
    for seg in re.findall(r"[\u4e00-\u9fff]+", text):
        if len(seg) == 1:
            tokens.add(seg)
        else:
            tokens.update(seg[i:i + 2] for i in range(len(seg) - 1))
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        if word in STOPWORDS:
            continue
        if len(word) <= 1 and not word.isdigit():
            continue
        tokens.add(word)
    return tokens or {text.lower()}


def _unigram_set(title: str) -> set:
    text = html_lib.unescape(title or "")
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    tokens = set(re.findall(r"[\u4e00-\u9fff]", text))
    tokens.update(w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOPWORDS and len(w) > 1)
    return tokens or {text.lower()}


def _tfidf_vectors(titles: Sequence[str], token_fn=_token_set) -> List[Dict[str, float]]:
    docs = [token_fn(t) for t in titles]
    df = Counter()
    for doc in docs:
        df.update(doc)
    n = len(docs)
    idf = {tok: math.log((n + 1) / (count + 1)) + 1.0 for tok, count in df.items()}
    vectors = []
    for doc in docs:
        vec = {tok: idf[tok] for tok in doc}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        vectors.append({tok: v / norm for tok, v in vec.items()})
    return vectors


def _cosine(a: Dict[str, float], b: Dict[str, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(v * b.get(k, 0.0) for k, v in a.items())


def _norm_title(title: str) -> str:
    text = html_lib.unescape(title or "").lower()
    text = re.sub(r"https?://\S+", "", text)
    return re.sub(r"[\s\W_]+", "", text, flags=re.UNICODE)


def _representative_title(items: Sequence[Item]) -> str:
    ranked = sorted(items, key=lambda it: (-it.rel, -len(it.title)))
    top = [it.title for it in ranked[:4] if it.title]
    if not top:
        return ""
    return max(top, key=len)[:56]


def _pick_link(items: Sequence[Item], title: str) -> str:
    """链接优先取与代表标题一致的条目，避免标题来自 A 源、链接跳到 B 源。"""
    candidates = [it for it in items if it.url]
    if not candidates:
        return ""
    rep_norm = _norm_title(title)
    exact = [it for it in candidates if _norm_title(it.title) == rep_norm]
    if exact:
        return max(exact, key=lambda it: (it.rel, -it.rank)).url
    if len(rep_norm) >= 8:
        prefixed = [it for it in candidates if _norm_title(it.title).startswith(rep_norm)]
        if prefixed:
            return max(prefixed, key=lambda it: (it.rel, -it.rank)).url
    scored = [
        (difflib.SequenceMatcher(None, _norm_title(it.title), rep_norm).ratio(), it)
        for it in candidates
    ]
    ratio, best = max(scored, key=lambda pair: (pair[0], pair[1].rel))
    return best.url if ratio >= 0.25 else ""


def _lcs_len(a: str, b: str) -> int:
    """最长公共子串长度（用于中文近似标题聚类）。"""
    if not a or not b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    prev = [0] * (len(b) + 1)
    best = 0
    for ca in a:
        cur = [0] * (len(b) + 1)
        for j, cb in enumerate(b, 1):
            if ca == cb:
                val = prev[j - 1] + 1
                cur[j] = val
                if val > best:
                    best = val
        prev = cur
    return best


_ACTION_WORDS = {
    "发布", "推出", "发售", "上线", "官宣", "宣布", "回应", "通报", "曝光", "取消", "延期",
    "开启", "举行", "开播", "定档", "上映", "上市", "涨价", "降价", "被罚", "处罚", "公布",
    "启动", "新增", "调整", "更新",
    "launch", "launches", "unveil", "unveils", "release", "releases", "announce", "announces",
    "win", "wins", "beat", "beats", "hit", "hits", "get", "gets", "report", "reports",
}


def _looks_like_subject_swap(a: str, b: str) -> bool:
    """识别“同模板换主体”的短标题，如 苹果/小米发布新款手机、官方回应苹果/小米事件。"""
    if not a or not b or a == b:
        return False
    if not (_has_cjk(a) or _has_cjk(b)):
        return False
    limit = min(len(a), len(b))
    prefix = 0
    while prefix < limit and a[prefix] == b[prefix]:
        prefix += 1
    suffix = 0
    while suffix < limit - prefix and a[-1 - suffix] == b[-1 - suffix]:
        suffix += 1
    # 情况一：主体在开头，后半段是同一模板（苹果发布新款手机 / 小米发布新款手机）
    if prefix == 0 and suffix >= max(4, int(limit * 0.60)):
        left = a[:len(a) - suffix]
        right = b[:len(b) - suffix]
        if 0 < len(left) <= 8 and 0 < len(right) <= 8:
            if not (left in _ACTION_WORDS and right in _ACTION_WORDS):
                return True
    # 情况二：前后都是同一模板，中间换主体（官方回应苹果事件 / 官方回应小米事件）
    if prefix > 0 and suffix > 0 and prefix + suffix >= max(5, int(limit * 0.65)):
        left = a[prefix:len(a) - suffix]
        right = b[prefix:len(b) - suffix]
        if 0 < len(left) <= 8 and 0 < len(right) <= 8 and left != right:
            if not (left in _ACTION_WORDS and right in _ACTION_WORDS):
                return True
    return False


_LEAD_WORDS = {
    "how", "where", "what", "when", "why", "who", "live", "latest",
    "breaking", "watch", "new", "update", "updates",
}


def _is_action_or_lead(left, right) -> bool:
    if len(left) != 1 or len(right) != 1:
        return False
    if left[0] in _ACTION_WORDS and right[0] in _ACTION_WORDS:
        return True
    return left[0] in _LEAD_WORDS and right[0] in _LEAD_WORDS


def _looks_like_subject_swap_en(a: str, b: str) -> bool:
    """英文词级同模板换主体检测：Apple launches new phone / Xiaomi launches new phone。"""
    wa = re.findall(r"[A-Za-z0-9]+", (a or "").lower())
    wb = re.findall(r"[A-Za-z0-9]+", (b or "").lower())
    if not wa or not wb or wa == wb:
        return False
    limit = min(len(wa), len(wb))
    prefix = 0
    while prefix < limit and wa[prefix] == wb[prefix]:
        prefix += 1
    suffix = 0
    while suffix < limit - prefix and wa[-1 - suffix] == wb[-1 - suffix]:
        suffix += 1
    if prefix == 0 and suffix >= max(2, int(limit * 0.60)):
        left = wa[:len(wa) - suffix]
        right = wb[:len(wb) - suffix]
        if 0 < len(left) <= 3 and 0 < len(right) <= 3:
            if not _is_action_or_lead(left, right):
                return True
    if prefix > 0 and suffix > 0 and prefix + suffix >= max(3, int(limit * 0.65)):
        left = wa[prefix:len(wa) - suffix]
        right = wb[prefix:len(wb) - suffix]
        if left and right and left != right and len(left) <= 3 and len(right) <= 3:
            if not _is_action_or_lead(left, right):
                return True
    return False


def _pair_similarity(i: int, j: int, vectors, uni_vectors, norms, cjk_flags) -> float:
    cos = _cosine(vectors[i], vectors[j])
    both_cjk = cjk_flags[i] and cjk_flags[j]
    if both_cjk:
        # 单字 TF-IDF 能补足“武契奇重任…”与“武契奇全票当选…”这类同实体不同措辞
        cos = max(cos, 0.85 * _cosine(uni_vectors[i], uni_vectors[j]))
    threshold = 0.42 if both_cjk else 0.45
    sim = cos
    if sim < threshold and both_cjk and cos >= 0.20:
        na, nb = norms[i], norms[j]
        # LCS 只对足够长且覆盖率高的中文标题生效，避免模板短串误合并
        if len(na) >= 5 and len(nb) >= 5:
            lcs = _lcs_len(na, nb)
            coverage = lcs / min(len(na), len(nb))
            if lcs >= 4 and coverage >= 0.45:
                sim = max(sim, 0.85 * coverage)
    return sim


def build_clusters(items: List[Item]) -> List[Cluster]:
    """按 TF-IDF 余弦 + 中文最长公共子串相似度做平均链接聚合，防止链式误合并。"""
    if not items:
        return []
    n = len(items)
    vectors = _tfidf_vectors([it.title for it in items])
    uni_vectors = _tfidf_vectors([it.title for it in items], token_fn=_unigram_set)
    norms = [_norm_title(it.title) for it in items]
    cjk_flags = [_has_cjk(it.title) for it in items]
    sims = [[0.0] * n for _ in range(n)]
    edges = []
    for i in range(n):
        for j in range(i + 1, n):
            sim = _pair_similarity(i, j, vectors, uni_vectors, norms, cjk_flags)
            if cjk_flags[i] or cjk_flags[j]:
                blocked = _looks_like_subject_swap(norms[i], norms[j]) or _looks_like_subject_swap_en(items[i].title, items[j].title)
            else:
                blocked = _looks_like_subject_swap_en(items[i].title, items[j].title)
            if blocked:
                sim = 0.0
            sims[i][j] = sims[j][i] = sim
            both_cjk = cjk_flags[i] and cjk_flags[j]
            threshold = 0.42 if both_cjk else 0.45
            if sim >= threshold:
                edges.append((sim, i, j, threshold))
    edges.sort(key=lambda edge: (-edge[0], edge[1], edge[2]))

    parent = list(range(n))
    members = {i: [i] for i in range(n)}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for _sim, i, j, threshold in edges:
        ri, rj = find(i), find(j)
        if ri == rj:
            continue
        if len(members[ri]) + len(members[rj]) > 16:
            continue
        # 平均链接校验：边缘相似但整体差异大的两个簇不合并，避免 A-B-C 链式误合并
        cross = [sims[a][b] for a in members[ri] for b in members[rj]]
        if cross and sum(cross) / len(cross) < threshold * 0.80:
            continue
        if len(members[ri]) < len(members[rj]):
            ri, rj = rj, ri
        parent[rj] = ri
        members[ri].extend(members[rj])
        del members[rj]

    grouped: Dict[int, List[Item]] = {}
    for i, item in enumerate(items):
        grouped.setdefault(find(i), []).append(item)
    clusters = []
    for group_items in grouped.values():
        group = sorted(group_items, key=lambda it: -it.rel)
        clusters.append(Cluster(items=group))
    return clusters


def _source_region_counts(cluster: Cluster) -> Tuple[int, int]:
    cn = {it.platform for it in cluster.items if it.region == "cn"}
    intl = {it.platform for it in cluster.items if it.region == "intl"}
    return len(cn), len(intl)


def _match_prev(cluster: Cluster, prev_snapshot: Optional[List[dict]]) -> Optional[dict]:
    if not prev_snapshot:
        return None
    candidates = [_norm_title(t) for t in [cluster.title] + [it.title for it in cluster.items[:4]]]
    best = None
    best_ratio = 0.0
    for row in prev_snapshot:
        if not isinstance(row, dict):
            continue
        prev_norm = row.get("n") or _norm_title(row.get("t") or "")
        if not prev_norm:
            continue
        for text in candidates:
            if not text:
                continue
            if text == prev_norm:
                return row
            ratio = difflib.SequenceMatcher(None, text, prev_norm).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
                best = row
    return best if best_ratio >= 0.82 else None


def _normalize_history(history) -> List[dict]:
    """兼容旧的 snapshot 列表，并统一成按日期升序的 [{date, rows}] 历史。"""
    if not history:
        return []
    if isinstance(history, dict):
        history = [history]
    if not isinstance(history, (list, tuple)):
        return []
    entries = []
    legacy_rows = []
    for item in history:
        if not isinstance(item, dict):
            continue
        if "rows" in item:
            rows = [row for row in (item.get("rows") or []) if isinstance(row, dict)]
            if rows:
                entries.append({"date": str(item.get("date") or ""), "rows": rows})
        else:
            legacy_rows.append(item)
    if not entries and legacy_rows:
        return [{"date": "", "rows": legacy_rows}]
    if entries and all(entry["date"] for entry in entries):
        entries.sort(key=lambda entry: entry["date"])
    return entries


def _history_before_today(daily: Dict, today: str) -> List[dict]:
    """取严格早于今天的快照，避免同日 --force 把今天旧快照当作昨日基线。"""
    entries = _normalize_history(daily.get("history"))
    if not entries and daily.get("snapshot"):
        last_sent = str(daily.get("last_sent_date") or "")
        if last_sent:
            entries = [{"date": last_sent, "rows": daily.get("snapshot") or []}]
    return [entry for entry in entries if str(entry.get("date") or "") != today]


def score_clusters(clusters: List[Cluster], prev_snapshot: Optional[Sequence[dict]]) -> None:
    history = _normalize_history(prev_snapshot)
    first_run = not history
    for cluster in clusters:
        items = cluster.items
        cluster.title = _representative_title(items)
        cluster.member_titles = list(dict.fromkeys(it.title for it in items))
        categories = Counter(it.category for it in items if it.category)
        if categories:
            top_cat = items[0].category or ""
            best_count = categories.most_common(1)[0][1]
            cluster.category = top_cat if categories.get(top_cat) == best_count else categories.most_common(1)[0][0]
        else:
            cluster.category = classify(cluster.title)

        platform_order = []
        for it in items:
            if it.platform not in platform_order:
                platform_order.append(it.platform)
        cluster.platforms = platform_order

        cn_n, intl_n = _source_region_counts(cluster)
        cn_rel = max([it.rel for it in items if it.region == "cn"] or [0.0])
        intl_rel = max([it.rel for it in items if it.region == "intl"] or [0.0])
        if cn_n > 0 and _has_cjk(cluster.title):
            # 有国内来源且代表标题为中文时优先归国内，避免 HN 高 rel 把中文话题划进海外榜
            cluster.region = "cn"
        elif intl_n > 0 and (intl_rel > cn_rel or cn_n == 0):
            cluster.region = "intl"
        else:
            cluster.region = "cn" if cn_n > 0 else "intl"
        if cluster.region == "intl":
            countries = Counter(it.country for it in items if it.region == "intl")
            cluster.country = countries.most_common(1)[0][0] if countries else "全球"
        else:
            cluster.country = "中国"

        cluster.rel = max(it.rel for it in items)
        cross_reach = sum(PLATFORM_REACH_WEIGHT.get(p, 0.75) for p in cluster.platforms)
        cluster.cross = min(1.0, cross_reach / REGION_REACH_NORM.get(cluster.region, 4.0))
        eng = [it.engage for it in items if it.engage is not None]
        cluster.engage = sum(eng) / len(eng) if eng else 0.5
        cluster.labels = list(dict.fromkeys(it.label for it in items if it.label))
        for it in items:
            if it.context:
                cluster.context = it.context
                cluster.context_kind = it.context_kind
                break

        matches = []
        for entry in history:
            row = _match_prev(cluster, entry.get("rows") or [])
            if row:
                matches.append(row)
        prev = matches[-1] if matches else None
        if first_run:
            cluster.growth_estimated = True
            growth = 0.55
            if any(("新进展" in lab or "新事件" in lab or "新上榜" in lab) for lab in cluster.labels):
                growth += 0.15
            if len(items) >= 3 or len(cluster.platforms) >= 3:
                growth += 0.10
            if len(items) >= 5:
                growth += 0.05
            cluster.growth = min(0.90, growth)
            cluster.is_new = True
        else:
            cluster.growth_estimated = False
            if prev is None:
                growth = 0.64
                if len(items) >= 2:
                    growth += 0.06
                if len(cluster.platforms) >= 2:
                    growth += 0.08
                if len(cluster.platforms) >= 3 or len(items) >= 5:
                    growth += 0.04
                cluster.growth = min(0.82, growth)
                cluster.is_new = True
            else:
                delta = cluster.rel - float(prev.get("rel") or 0.0)
                # 连续在榜奖励：2 天 +0.05，满 3 天 +0.10，缓解一次性新话题挤压
                stay_bonus = min(0.10, 0.05 * max(0, len(matches) - 1))
                cluster.growth = max(0.05, min(0.95, 0.5 + delta * 2.5 + stay_bonus))
                cluster.is_new = False

        impact = CATEGORY_IMPACT.get(cluster.category, 0.58)
        if len(cluster.platforms) >= 3 and cluster.cross >= 0.60:
            impact += 0.05
        cluster.impact = min(1.0, impact)
        raw = 0.30 * cluster.rel + 0.25 * cluster.growth + 0.20 * cluster.cross + 0.15 * cluster.engage + 0.10 * cluster.impact
        raw *= CATEGORY_SCORE_MULTIPLIER.get(cluster.category, 1.0)
        cluster.score = int(round(max(0.0, min(100.0, 100.0 * raw))))

        if first_run:
            if any("新进展" in lab for lab in cluster.labels):
                cluster.trend = "↑ 新进展"
            elif any(("新事件" in lab or "新上榜" in lab) for lab in cluster.labels):
                cluster.trend = "★ 新上榜"
            elif len(cluster.platforms) >= 3:
                cluster.trend = "↑ 多平台扩散"
            else:
                cluster.trend = "→ 首日采样"
        else:
            if prev is None:
                cluster.trend = "↑↑ 新上榜"
            else:
                delta = cluster.rel - float(prev.get("rel") or 0.0)
                if delta > 0.08:
                    cluster.trend = "↑↑ 升温"
                elif delta > 0.02:
                    cluster.trend = "↑ 上升"
                elif delta < -0.08:
                    cluster.trend = "↓ 回落"
                else:
                    cluster.trend = "→ 平稳"


def _is_near_duplicate(cluster: Cluster, picked: Sequence[Cluster]) -> bool:
    title = _norm_title(cluster.title)
    if not title:
        return False
    for other in picked:
        other_title = _norm_title(other.title)
        if not other_title:
            continue
        if title == other_title or difflib.SequenceMatcher(None, title, other_title).ratio() >= 0.88:
            return True
    return False


def select_top(clusters: List[Cluster], region: str, limit: int = 10, per_category: int = 4,
               per_platform: int = 3) -> List[Cluster]:
    """按评分降序选榜；同类最多 4 条；同主平台默认最多 3 条（X 更严为 2 条）。"""
    pool = [c for c in clusters if c.region == region]
    pool.sort(key=lambda c: (-c.score, -c.rel))
    picked = []
    category_counts = Counter()
    platform_counts = Counter()
    for c in pool:
        if category_counts[c.category] >= per_category:
            continue
        primary = c.platforms[0] if c.platforms else ""
        cap = PLATFORM_SELECT_CAP.get(primary, per_platform)
        if primary and platform_counts[primary] >= cap:
            continue
        if _is_near_duplicate(c, picked):
            continue
        picked.append(c)
        category_counts[c.category] += 1
        if primary:
            platform_counts[primary] += 1
        if len(picked) >= limit:
            break
    return picked


# ---------------------------------------------------------------------------
# 翻译与海外标题释义（可选、best-effort）
# ---------------------------------------------------------------------------

# 常见话题的中文释义：优先于机器直译，避免 "#FTTB"→"光纤到户" 这类误译。
# 未收录的 #标签 不强行机翻，只标注“X 美国趋势话题”；Google Trends 会带新闻背景。
_TOPIC_NOTES = [
    (re.compile(r"avengers[\s:：-]*doomsday", re.I), "漫威《复仇者联盟5：毁灭之日》相关"),
    (re.compile(r"secret wars", re.I), "漫威《复仇者联盟6：秘密战争》相关"),
    (re.compile(r"\bloki\b", re.I), "漫威角色洛基"),
    (re.compile(r"\bthor\b", re.I), "漫威角色雷神"),
    (re.compile(r"steve rogers", re.I), "漫威角色美国队长"),
    (re.compile(r"shang[- ]?chi", re.I), "漫威角色尚气"),
    (re.compile(r"\bmagneto\b", re.I), "漫威角色万磁王"),
    (re.compile(r"\bgambit\b", re.I), "漫威角色牌皇（Gambit）"),
    (re.compile(r"infinity war|endgame", re.I), "漫威《复仇者联盟》系列旧片相关"),
    (re.compile(r"\bdune\b", re.I), "电影《沙丘》系列相关"),
    (re.compile(r"sf\s*vs\s*lac|49ers.*chargers|chargers.*49ers", re.I), "NFL：旧金山49人 vs 洛杉矶闪电"),
    (re.compile(r"tnfonprime", re.I), "NFL周四夜赛 · Prime Video 直播"),
    (re.compile(r"boltup", re.I), "NFL洛杉矶闪电队相关话题"),
    (re.compile(r"^#?fttb$", re.I), "NFL旧金山49人队相关话题"),
    (re.compile(r"^#?chargers$", re.I), "NFL洛杉矶闪电队"),
    (re.compile(r"^#?niners$", re.I), "NFL旧金山49人队"),
    (re.compile(r"^#?herbert$", re.I), "NFL洛杉矶闪电队四分卫贾斯汀·赫伯特"),
    (re.compile(r"^#?purdy$", re.I), "NFL旧金山49人队四分卫布罗克·珀迪"),
    (re.compile(r"survivor\s*51", re.I), "真人秀《幸存者》第51季"),
    (re.compile(r"trumpisapedorapist", re.I), "针对特朗普的抗议标签"),
    (re.compile(r"internet friends", re.I), "xkcd 漫画《网络朋友》"),
    (re.compile(r"bill c-?22|lawful access", re.I), "加拿大《合法访问法案》Bill C-22"),
    (re.compile(r"claude conjectures", re.I), "Anthropic“Claude猜想”AI 科研计划"),
    (re.compile(r"mistral 5", re.I), "Mistral 5 轻量模型发布"),
    (re.compile(r"own your phone", re.I), "手机系统自主权倡议"),
    (re.compile(r"1password", re.I), "1Password 自动填充泄露"),
    (re.compile(r"keycloak", re.I), "Keycloak 认证绕过漏洞"),
    (re.compile(r"house of lords", re.I), "英国拟废除上议院"),
    (re.compile(r"green card|n-400", re.I), "美国绿卡/入籍申请社交媒体审查"),
    (re.compile(r"gukesh", re.I), "国际象棋棋手古克什相关"),
    (re.compile(r"\bdexter\b", re.I), "美剧《嗜血法医：复活》"),
    (re.compile(r"kendall jenner", re.I), "模特肯达尔·詹娜"),
    (re.compile(r"tom hiddleston", re.I), "演员汤姆·希德勒斯顿"),
    (re.compile(r"vanessa kirby", re.I), "演员凡妮莎·柯比"),
    (re.compile(r"carolina hurricanes|utah mammoth", re.I), "NHL：卡罗莱纳飓风 vs 犹他猛犸"),
    (re.compile(r"google\s+search.*30\s+results|30\s+results.*google", re.I), "Google 搜索 30 条后强制登录"),
]


def _topic_note(title: str) -> str:
    for pattern, note in _TOPIC_NOTES:
        if pattern.search(title or ""):
            return note
    return ""


_COUNTRY_EN = {
    "eng": "England", "england": "England",
    "sa": "South Africa", "rsa": "South Africa", "southafrica": "South Africa",
    "aus": "Australia", "australia": "Australia", "ind": "India", "india": "India",
    "nz": "New Zealand", "newzealand": "New Zealand", "pak": "Pakistan", "pakistan": "Pakistan",
    "wi": "West Indies", "westindies": "West Indies", "sl": "Sri Lanka", "srilanka": "Sri Lanka",
    "ban": "Bangladesh", "bangladesh": "Bangladesh", "afg": "Afghanistan", "afghanistan": "Afghanistan",
    "ire": "Ireland", "ireland": "Ireland", "sco": "Scotland", "scotland": "Scotland",
    "wal": "Wales", "wales": "Wales", "usa": "United States", "unitedstates": "United States",
    "uk": "United Kingdom", "unitedkingdom": "United Kingdom", "ger": "Germany", "germany": "Germany",
    "fra": "France", "france": "France", "bra": "Brazil", "brazil": "Brazil",
    "arg": "Argentina", "argentina": "Argentina", "mex": "Mexico", "mexico": "Mexico",
    "jpn": "Japan", "japan": "Japan", "kor": "South Korea", "southkorea": "South Korea",
    "chn": "China", "china": "China", "can": "Canada", "canada": "Canada",
    "esp": "Spain", "spain": "Spain", "ita": "Italy", "italy": "Italy",
    "por": "Portugal", "portugal": "Portugal", "ned": "Netherlands", "netherlands": "Netherlands",
    "bel": "Belgium", "belgium": "Belgium", "sui": "Switzerland", "switzerland": "Switzerland",
    "swe": "Sweden", "sweden": "Sweden", "nor": "Norway", "norway": "Norway",
    "den": "Denmark", "denmark": "Denmark", "fin": "Finland", "finland": "Finland",
    "pol": "Poland", "poland": "Poland", "cro": "Croatia", "croatia": "Croatia",
    "ser": "Serbia", "serbia": "Serbia", "gre": "Greece", "greece": "Greece",
    "tur": "Turkey", "turkey": "Turkey", "egy": "Egypt", "egypt": "Egypt",
    "mar": "Morocco", "morocco": "Morocco",
}

_ZH_COUNTRY = {
    "england": "英格兰", "southafrica": "南非", "australia": "澳大利亚", "india": "印度",
    "newzealand": "新西兰", "pakistan": "巴基斯坦", "westindies": "西印度群岛", "srilanka": "斯里兰卡",
    "bangladesh": "孟加拉国", "afghanistan": "阿富汗", "ireland": "爱尔兰", "scotland": "苏格兰",
    "wales": "威尔士", "unitedstates": "美国", "unitedkingdom": "英国", "germany": "德国",
    "france": "法国", "brazil": "巴西", "argentina": "阿根廷", "mexico": "墨西哥",
    "japan": "日本", "southkorea": "韩国", "china": "中国", "canada": "加拿大",
    "spain": "西班牙", "italy": "意大利", "portugal": "葡萄牙", "netherlands": "荷兰",
    "belgium": "比利时", "switzerland": "瑞士", "sweden": "瑞典", "norway": "挪威",
    "denmark": "丹麦", "finland": "芬兰", "poland": "波兰", "croatia": "克罗地亚",
    "serbia": "塞尔维亚", "greece": "希腊", "turkey": "土耳其", "egypt": "埃及", "morocco": "摩洛哥",
}

_MATCHUP_RE = re.compile(
    r"^\s*#?([A-Za-z][A-Za-z .'-]{0,18}[A-Za-z])\s+(?:vs\.?|v\.?)\s+([A-Za-z][A-Za-z .'-]{0,18}[A-Za-z])\s*$",
    re.I,
)


def _country_key(text: str) -> str:
    return re.sub(r"[^a-z]", "", (text or "").lower())


def _sport_label(context: str) -> str:
    low = (context or "").lower()
    if re.search(r"cricket|test match|wicket|innings|\bodi\b|\bt20\b|\btest\b", low):
        return "板球测试赛" if ("test" in low) else "板球"
    if re.search(r"football|soccer|premier league|la liga|serie a|bundesliga|champions league", low):
        return "足球"
    if re.search(r"rugby|six nations", low):
        return "橄榄球"
    if re.search(r"basketball|\bnba\b|\bwnba\b", low):
        return "篮球"
    if re.search(r"tennis|wimbledon|australian open|french open|us open|\batp\b|\bwta\b", low):
        return "网球"
    if re.search(r"formula\s*1|\bf1\b|grand prix", low):
        return "F1"
    return ""


def _matchup_zh(title: str, context: str = "") -> str:
    """对阵缩写结合上下文释义，如 eng vs sa + Test -> 英格兰 vs 南非·板球测试赛。"""
    match = _MATCHUP_RE.match(title or "")
    if not match:
        return ""
    left_key, right_key = _country_key(match.group(1)), _country_key(match.group(2))
    if left_key not in _COUNTRY_EN or right_key not in _COUNTRY_EN:
        return ""
    left_en, right_en = _country_key(_COUNTRY_EN[left_key]), _country_key(_COUNTRY_EN[right_key])
    left_zh, right_zh = _ZH_COUNTRY.get(left_en, ""), _ZH_COUNTRY.get(right_en, "")
    if not left_zh or not right_zh:
        return ""
    sport = _sport_label(context)
    return "%s vs %s%s" % (left_zh, right_zh, ("·" + sport) if sport else "")


def _translation_enabled() -> bool:
    return (get("HOT_TRANSLATE", "1") or "1").strip().lower() not in ("0", "false", "no", "off")


def _is_cryptic_trend(title: str) -> bool:
    text = (title or "").strip()
    if not text:
        return False
    if text.startswith("#"):
        return True
    words = re.findall(r"[A-Za-z0-9]+", text)
    # 仅把全小写单 token（如 ethan）视为难懂趋势；Apple/Christmas 这类正常词允许翻译
    return len(words) <= 1 and len(text) <= 24 and text.islower()


def _should_translate_title(cluster: Cluster) -> bool:
    title = cluster.title
    if not title or _has_cjk(title):
        return False
    if _matchup_zh(title, cluster.context):
        return False
    if "X" in cluster.platforms and title.startswith("#"):
        return False
    words = re.findall(r"[A-Za-z0-9]+", title)
    if _topic_note(title) and len(words) <= 5:
        return False
    if _is_cryptic_trend(title) and ("X" in cluster.platforms or (cluster.context and not title.startswith("#"))):
        return False
    return True


def _cache_get(cache: Dict[str, str], text: str) -> str:
    """缓存命中时移到末尾，让 dict 保持 LRU 顺序。"""
    if text in cache:
        value = cache.pop(text)
        cache[text] = value
        return value
    return ""


def translate_text(text: str, cache: Dict[str, str], enabled: bool = True) -> str:
    if not enabled or not text or _has_cjk(text):
        return _cache_get(cache, text)
    if text in cache:
        return _cache_get(cache, text)
    query = urllib.parse.quote(text[:240])
    url = ("https://translate.googleapis.com/translate_a/single"
           "?client=gtx&sl=auto&tl=zh-CN&dt=t&q=" + query)
    for attempt in range(3):
        try:
            raw = fetch_text(url, timeout=8, retries=1)
            data = json.loads(raw)
            translated = "".join(seg[0] for seg in data[0] if seg and seg[0]).strip()
            translated = _clean_inline(translated)
            if translated:
                cache[text] = translated
            return translated
        except Exception:
            if attempt < 2:
                time.sleep(1.0 + attempt * 1.0)
    # Google 限流时回退 MyMemory（英文→中文）
    try:
        fallback_url = ("https://api.mymemory.translated.net/get?q="
                        + urllib.parse.quote(text[:240]) + "&langpair=en|zh-CN")
        raw = fetch_text(fallback_url, timeout=8, retries=1)
        data = json.loads(raw)
        translated = _clean_inline((data.get("responseData") or {}).get("translatedText") or "")
        if data.get("responseStatus") == 200 and translated and "MYMEMORY WARNING" not in translated.upper():
            cache[text] = translated
            return translated
    except Exception:
        pass
    return ""


def _compact_context(text: str, limit: int = 150) -> str:
    """截取较短背景再送翻译，减少无效长文本与限流压力。"""
    text = _clean_inline(text)
    if len(text) <= limit:
        return text
    cut = text[:limit]
    ends = [cut.rfind(mark) for mark in ("。", "！", "？", ". ", "! ", "? ")]
    end = max(ends)
    if end >= 40:
        return cut[:end + 1].strip()
    return text[:limit - 1].rstrip() + "…"


def _trim_cache(cache: Dict[str, str], limit: int = 400) -> Dict[str, str]:
    """按 dict 的 LRU 顺序只保留最近 limit 条。"""
    if len(cache) > limit:
        return dict(list(cache.items())[-limit:])
    return cache


def translate_clusters(clusters: Sequence[Cluster], cache: Dict[str, str]) -> Dict[str, int]:
    enabled = _translation_enabled()
    for cluster in clusters:
        if not cluster.title_zh:
            preset = _matchup_zh(cluster.title, cluster.context)
            if preset:
                cluster.title_zh = preset
    title_targets = [c for c in clusters if enabled and not c.title_zh and _should_translate_title(c)]
    # 来源域名（如 xkcd.com、openmedia.org）不送翻译，保留原域名更有用
    ctx_targets = [c for c in clusters if enabled and c.context and c.context_kind != "source"
                   and not _has_cjk(c.context)]
    consecutive_failures = 0
    aborted = False

    def attempt(text: str) -> str:
        nonlocal consecutive_failures, aborted
        if aborted:
            return ""
        if text in cache:
            value = _cache_get(cache, text)
            consecutive_failures = 0
            return value
        value = translate_text(text, cache, enabled)
        if value:
            consecutive_failures = 0
        else:
            consecutive_failures += 1
            # 连续 3 条失败视为网络/限流异常，停止继续请求，避免长时间拖慢任务
            if consecutive_failures >= 3:
                aborted = True
        return value

    def work_title(c: Cluster) -> str:
        return attempt(c.title)

    def work_ctx(c: Cluster) -> str:
        return attempt(_compact_context(c.context))

    # 串行翻译，避免并发触发 Google 翻译接口的瞬时限流
    title_res = [work_title(c) for c in title_targets]
    ctx_res = [work_ctx(c) for c in ctx_targets]

    # 若首轮有少量失败（通常是瞬时限流），稍等后只重试失败项一次；已熔断则跳过
    failed_titles = [i for i, zh in enumerate(title_res) if not zh]
    failed_ctx = [i for i, zh in enumerate(ctx_res) if not zh]
    if enabled and not aborted and (len(failed_titles) + len(failed_ctx)) >= 2 and (failed_titles or failed_ctx):
        time.sleep(2.0)
        for i in failed_titles:
            if aborted:
                break
            title_res[i] = work_title(title_targets[i])
        for i in failed_ctx:
            if aborted:
                break
            ctx_res[i] = work_ctx(ctx_targets[i])

    title_ok = 0
    for cluster, zh in zip(title_targets, title_res):
        cluster.title_zh = zh
        if zh and zh.strip("# ").lower() != cluster.title.strip("# ").lower():
            title_ok += 1
    ctx_ok = 0
    for cluster, zh in zip(ctx_targets, ctx_res):
        cluster.context_zh = zh
        if zh and zh.strip().lower() != cluster.context.strip().lower():
            ctx_ok += 1
    return {
        "title_ok": title_ok,
        "title_total": len(title_targets),
        "context_ok": ctx_ok,
        "context_total": len(ctx_targets),
    }


def _display_segments(cluster: Cluster, translated: bool = True) -> Tuple[str, List[str]]:
    title = cluster.title
    if not translated:
        return title, []
    parts = []
    if not _has_cjk(title):
        note = _topic_note(title)
        words = re.findall(r"[A-Za-z0-9]+", title)
        zh = cluster.title_zh
        if zh and zh.strip("# ").lower() != title.strip("# ").lower():
            if (not title.startswith("#") or "X" not in cluster.platforms) and not (note and len(words) <= 5):
                parts.append(zh)
        if note:
            parts.append(note)
        elif "X" in cluster.platforms and (title.startswith("#") or _is_cryptic_trend(title)):
            parts.append("X 美国趋势话题")
    if cluster.context and cluster.context_kind != "source":
        label = {"news": "背景：", "bluesky": "背景：", "tagline": "简介："}.get(cluster.context_kind, "附注：")
        if cluster.context_zh:
            parts.append(label + _short(cluster.context_zh, 42))
        elif _has_cjk(cluster.context):
            parts.append(label + _short(cluster.context, 42))
        else:
            parts.append(label + ("英文原文 " if cluster.context_kind in ("news", "bluesky") else "") + _short(cluster.context, 38))
    if not _has_cjk(title) and not any(_has_cjk(part) for part in parts):
        parts.append("英文话题，中文释义暂缺")
    return title, parts


def display_title(cluster: Cluster, translated: bool = True) -> str:
    title, parts = _display_segments(cluster, translated)
    if parts:
        return "%s（%s）" % (title, "；".join(parts))
    return title


# ---------------------------------------------------------------------------
# 飞书卡片
# ---------------------------------------------------------------------------

def _short(text: str, limit: int) -> str:
    text = _WS_RE.sub(" ", text or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit - 1] + "…"


def _balance_parens(text: str) -> str:
    """丢弃无匹配的右括号，并为未闭合的左括号补右括号。"""
    out = []
    depth = 0
    for ch in text or "":
        if ch == "（":
            depth += 1
            out.append(ch)
        elif ch == "）":
            if depth > 0:
                depth -= 1
                out.append(ch)
        else:
            out.append(ch)
    if depth:
        out.append("）" * depth)
    return "".join(out)


_COMPACT_NOTES = [
    (re.compile(r"avengers[\s:：-]*doomsday.*reviews?", re.I), "《复联5》评价"),
    (re.compile(r"avengers[\s:：-]*doomsday|avengersdoomsday", re.I), "漫威《复联5》"),
    (re.compile(r"secret wars", re.I), "漫威《复联6》"),
    (re.compile(r"internet friends", re.I), "xkcd 漫画"),
    (re.compile(r"sf\s*vs\s*lac", re.I), "NFL：49人 vs 闪电"),
    (re.compile(r"bill c-?22|lawful access", re.I), "加拿大《合法访问法案》"),
    (re.compile(r"\bdune\b", re.I), "《沙丘》系列"),
    (re.compile(r"daily trivia scores?|\btrivia scores?\b", re.I), "每日问答得分"),
    (re.compile(r"\bwnba\b|valkyries", re.I), "WNBA"),
]


def _compact_topic_note(title: str) -> str:
    for pattern, note in _COMPACT_NOTES:
        if pattern.search(title or ""):
            return note
    return _topic_note(title).replace("相关", "").strip()


def _visual_width(text: str) -> int:
    """飞书单行估算宽度：ASCII=1，中文/全角字符=2。"""
    return sum(2 if ord(ch) > 127 else 1 for ch in (text or ""))


def _truncate_visual(text: str, limit_units: int) -> str:
    """按可视宽度截断，保证中文括号配对。"""
    text = _balance_parens(text or "")
    if limit_units <= 0:
        return ""
    if _visual_width(text) <= limit_units:
        return text
    if limit_units <= 2:
        return "…" if limit_units >= 2 else ""
    best = ""
    lo, hi = 0, len(text)
    while lo <= hi:
        mid = (lo + hi) // 2
        cut = text[:mid].rstrip("；;，,、 ")
        diff = cut.count("（") - cut.count("）")
        if diff < 0:
            hi = mid - 1
            continue
        cand = cut + "…" + "）" * diff
        if _visual_width(cand) <= limit_units:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best or ("…" if limit_units >= 2 else "")


def _card_title(cluster: Cluster, limit_units: int = CARD_LINE_WIDTH) -> str:
    """单行卡片标题：控制可见宽度，英文优先中文释义，放不下时只保留中文释义。"""
    title = cluster.title
    if not title or limit_units <= 0:
        return ""
    if _has_cjk(title):
        return _truncate_visual(title, limit_units)
    gloss = _matchup_zh(title, cluster.context)
    if not gloss:
        note = _compact_topic_note(title)
        zh = cluster.title_zh
        ctx = cluster.context_zh if _has_cjk(cluster.context_zh) else ""
        if note:
            gloss = note
        elif zh and _has_cjk(zh):
            gloss = ctx if (ctx and _is_cryptic_trend(title)) else zh
        elif ctx:
            gloss = ctx
        elif zh:
            gloss = zh
        else:
            gloss = "英文话题，中文释义暂缺"
    if not _has_cjk(gloss):
        gloss = "英文话题，中文释义暂缺"
    bilingual = "%s（%s）" % (title, gloss)
    if _visual_width(bilingual) <= limit_units:
        return bilingual
    return _truncate_visual(gloss, limit_units)


def build_card(now: datetime, cn_sel: List[Cluster], intl_sel: List[Cluster]) -> Tuple[Dict, str]:
    used_urls = set()

    def line_tail(c: Cluster) -> str:
        category = (c.category or "").strip()
        return (" · " + md_escape(category)) if category else ""

    def line_title(rank: int, c: Cluster, tail: str) -> str:
        prefix = "%d. " % rank
        return _card_title(c, CARD_LINE_WIDTH - _visual_width(prefix) - _visual_width(tail))

    def card_line(rank: int, c: Cluster) -> str:
        prefix = "%d. " % rank
        tail = line_tail(c)
        title = line_title(rank, c, tail)
        link = _pick_link(c.items, c.title)
        url = _safe_url(link) if link else ""
        if url and url in used_urls:
            url = ""
        if url:
            used_urls.add(url)
        label = feishu.link(title, url) if url else md_escape(title)
        return prefix + label + tail

    def plain_line(rank: int, c: Cluster) -> str:
        prefix = "%d. " % rank
        tail = line_tail(c)
        return prefix + line_title(rank, c, tail) + tail

    elements = [
        feishu.md("**国内热点 TOP 10**\n" + "\n".join(card_line(i, c) for i, c in enumerate(cn_sel[:10], 1))),
        feishu.md("**海外热点 TOP 10**\n" + "\n".join(card_line(i, c) for i, c in enumerate(intl_sel[:10], 1))),
    ]
    subtitle = "%s 周%s · %s 播报" % (now.strftime("%Y-%m-%d"), WEEKDAYS[now.weekday()], now.strftime("%H:%M"))
    card = feishu.make_card("全球社媒热点日报", subtitle, "blue", elements)
    fallback_lines = [
        "全球社媒热点日报（%s）" % subtitle,
        "国内 TOP 5：",
        *[plain_line(i, c) for i, c in enumerate(cn_sel[:5], 1)],
        "",
        "海外 TOP 5：",
        *[plain_line(i, c) for i, c in enumerate(intl_sel[:5], 1)],
    ]
    return card, "\n".join(fallback_lines)


def _snapshot(clusters: List[Cluster]) -> List[dict]:
    rows = []
    for c in sorted(clusters, key=lambda x: -x.score)[:150]:
        rows.append({
            "t": _short(c.title, 80),
            "n": _norm_title(c.title),
            "rel": round(c.rel, 4),
            "score": c.score,
            "region": c.region,
        })
    return rows


def _append_history(daily: Dict, today: str, rows: List[dict]) -> List[dict]:
    """保留最近 4 次快照（含今天），供次日最多 3 天历史对比与连续在榜奖励。"""
    entries = []
    for entry in (daily.get("history") or []):
        if isinstance(entry, dict) and entry.get("rows") and str(entry.get("date") or "") != today:
            entries.append({"date": str(entry.get("date") or ""), "rows": entry["rows"]})
    last_sent = str(daily.get("last_sent_date") or "")
    if not entries and daily.get("snapshot") and last_sent and last_sent != today:
        entries.append({"date": last_sent, "rows": daily["snapshot"]})
    entries.append({"date": today, "rows": rows})
    return entries[-4:]


def _print_preview(results: List[SourceResult], cn_sel: List[Cluster], intl_sel: List[Cluster],
                  card: Dict, trans: Dict[str, int]) -> None:
    for result in results:
        if result.items:
            print("  [%s] %s %d 条：%s" % (result.status, result.name, len(result.items), _short(result.items[0].title, 30)))
        else:
            print("  [failed] %s：%s" % (result.name, _short(result.note, 80)))
    failed = [r.name for r in results if not r.items]
    print("  来源状态：%d/%d 成功%s" % (
        len(results) - len(failed), len(results),
        ("；失败：" + "、".join(failed)) if failed else ""))
    print("  国内 TOP 5：")
    for i, c in enumerate(cn_sel[:5], 1):
        print("    %d. %s（%s）" % (i, _short(c.title, 44), c.category))
    print("  海外 TOP 5：")
    for i, c in enumerate(intl_sel[:5], 1):
        print("    %d. %s（%s）" % (i, _short(display_title(c), 76), c.category))
    print("  翻译：标题 %d/%d，背景 %d/%d" % (
        trans.get("title_ok", 0), trans.get("title_total", 0),
        trans.get("context_ok", 0), trans.get("context_total", 0)))
    print("  飞书卡片 JSON：%d bytes（飞书限制约 30KB，超出会自动回退文本）" % len(json.dumps(card, ensure_ascii=False).encode("utf-8")))


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def run(dry_run: bool = False, force: bool = False) -> int:
    if dry_run:
        # dry-run 不写状态，也不去创建/截断 .state.json.lock
        return _run(dry_run=True, force=force)
    with state.locked():
        return _run(dry_run=dry_run, force=force)


def _run(dry_run: bool = False, force: bool = False) -> int:
    now = now_beijing()
    today = now.strftime("%Y-%m-%d")
    st = state.load()
    daily = st.setdefault(STATE_KEY, {})
    if not dry_run and not force and daily.get("last_sent_date") == today:
        print("全球热点日报：今日（%s）已播报，跳过。需要重发请加 --force。" % today)
        return 0

    results = collect_all()
    all_items = [it for r in results for it in r.items]
    if not all_items:
        details = "；".join("%s:%s" % (r.name, _short(r.note, 50)) for r in results)
        raise RuntimeError("所有数据源均未取到数据，无法生成日报：%s" % details[:400])

    score_items(results)
    clusters = build_clusters(all_items)
    history = _history_before_today(daily, today)
    score_clusters(clusters, history)

    cn_sel = select_top(clusters, "cn")
    intl_sel = select_top(clusters, "intl")

    cache = dict(daily.get("translations") or {})
    trans = translate_clusters(intl_sel, cache)
    cache = _trim_cache(cache)

    card, fallback = build_card(now, cn_sel, intl_sel)

    if dry_run:
        print("[dry-run] 已生成推送预览（未发送、不写状态、不保存本地报告）：")
        _print_preview(results, cn_sel, intl_sel, card, trans)
        return 0

    card_bytes = len(json.dumps(card, ensure_ascii=False).encode("utf-8"))
    if card_bytes > CARD_BYTES_LIMIT:
        print("卡片 JSON %d bytes 超出预检上限 %d，直接改发文本" % (card_bytes, CARD_BYTES_LIMIT), file=sys.stderr)
        feishu.send_text(fallback)
    else:
        feishu.send_card(card, fallback)
    rows = _snapshot(clusters)
    daily["history"] = _append_history(daily, today, rows)
    daily["snapshot"] = rows
    daily["last_sent_date"] = today
    daily["last_run"] = now.isoformat()
    daily["translations"] = cache
    daily["last_sources"] = {r.name: r.status for r in results}
    daily["last_failed_sources"] = [r.name for r in results if not r.items]
    st[STATE_KEY] = daily
    state.save(st)
    print("全球热点日报：已发送 %s" % today)
    _print_preview(results, cn_sel, intl_sel, card, trans)
    return 0
