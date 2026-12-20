"""每天的学习提醒：8:00、13:00、20:00 开场励志语录，24:00 今日总结与明日计划。"""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Optional

from . import feishu, state
from .config import BEIJING, WEEKDAYS, md_escape, now_beijing

# 学习时段 -> 卡片上的叫法。cron 整点触发，按小时匹配即可；手动在其他时间跑就不带时段。
SESSIONS = {
    8: ("上午", "8:00–12:00"),
    13: ("下午", "13:00–17:30"),
    20: ("晚上", "20:00–24:00"),
}
# 收尾卡片上列出明天的学习时段，排计划时照着填
TOMORROW_SLOTS = "明天学习时段 %s" % " · ".join(slot for _, slot in SESSIONS.values())

# 内置励志语录，不依赖网络；出处只写有把握的。
QUOTES = [
    ("学不可以已。", "荀子《劝学》"),
    ("锲而舍之，朽木不折；锲而不舍，金石可镂。", "荀子《劝学》"),
    ("不积跬步，无以至千里；不积小流，无以成江海。", "荀子《劝学》"),
    ("学而时习之，不亦说乎？", "孔子《论语·学而》"),
    ("学而不思则罔，思而不学则殆。", "孔子《论语·为政》"),
    ("知之者不如好之者，好之者不如乐之者。", "孔子《论语·雍也》"),
    ("譬如为山，未成一篑，止，吾止也；譬如平地，虽覆一篑，进，吾往也。", "孔子《论语·子罕》"),
    ("三军可夺帅也，匹夫不可夺志也。", "孔子《论语·子罕》"),
    ("士不可以不弘毅，任重而道远。", "曾子《论语·泰伯》"),
    ("博学之，审问之，慎思之，明辨之，笃行之。", "《礼记·中庸》"),
    ("苟日新，日日新，又日新。", "《礼记·大学》"),
    ("天行健，君子以自强不息。", "《周易·象传》"),
    ("千里之行，始于足下。", "老子《道德经》"),
    ("路漫漫其修远兮，吾将上下而求索。", "屈原《离骚》"),
    ("少壮不努力，老大徒伤悲。", "汉乐府《长歌行》"),
    ("盛年不重来，一日难再晨。及时当勉励，岁月不待人。", "陶渊明《杂诗》"),
    ("业精于勤，荒于嬉；行成于思，毁于随。", "韩愈《进学解》"),
    ("读书破万卷，下笔如有神。", "杜甫《奉赠韦左丞丈二十二韵》"),
    ("长风破浪会有时，直挂云帆济沧海。", "李白《行路难》"),
    ("欲穷千里目，更上一层楼。", "王之涣《登鹳雀楼》"),
    ("黑发不知勤学早，白首方悔读书迟。", "颜真卿《劝学》"),
    ("少年辛苦终身事，莫向光阴惰寸功。", "杜荀鹤《题弟侄书堂》"),
    ("莫等闲，白了少年头，空悲切。", "岳飞《满江红》"),
    ("旧书不厌百回读，熟读深思子自知。", "苏轼《送安惇秀才失解西归》"),
    ("古之立大事者，不惟有超世之才，亦必有坚忍不拔之志。", "苏轼《晁错论》"),
    ("不畏浮云遮望眼，自缘身在最高层。", "王安石《登飞来峰》"),
    ("纸上得来终觉浅，绝知此事要躬行。", "陆游《冬夜读书示子聿》"),
    ("问渠那得清如许？为有源头活水来。", "朱熹《观书有感》"),
    ("知是行之始，行是知之成。", "王阳明《传习录》"),
    ("咬定青山不放松，立根原在破岩中。", "郑燮《竹石》"),
    ("聪明在于勤奋，天才在于积累。", "华罗庚"),
    ("天才是百分之一的灵感，加上百分之九十九的汗水。", "爱迪生"),
    ("想象力比知识更重要。", "爱因斯坦"),
    ("如果说我看得更远，那是因为我站在巨人的肩膀上。", "牛顿"),
    ("开端是工作中最重要的部分。", "柏拉图《理想国》"),
    ("我们反复做的事情造就了我们。卓越不是一种行为，而是一种习惯。", "威尔·杜兰特"),
    ("那些杀不死我的，使我更强大。", "尼采"),
    ("试过，失败过，没关系。再试，再失败，败得更好。", "贝克特"),
    ("肤浅的人相信运气，坚强的人相信因果。", "爱默生"),
    ("你热爱生命吗？那么别浪费时间，因为时间是生命的材料。", "富兰克林"),
    ("跌倒七次，站起来八次。", "日本谚语"),
    ("世界上只有一种真正的英雄主义，那就是在认清生活的真相之后依然热爱生活。", "罗曼·罗兰"),
]

START_TIP = "学习时间到了，先坐下学 25 分钟，状态会自己跟上来。"
END_TIP = "回顾今天学了什么、哪里卡住，再写下明天要学什么、从哪开始。"


def pick(last_index: Optional[int] = None) -> int:
    """随机挑一条语录，避开上一条。"""
    return random.choice([i for i in range(len(QUOTES)) if i != last_index])


def _date_text(now: datetime) -> str:
    return "%s 周%s" % (now.strftime("%Y-%m-%d"), WEEKDAYS[now.weekday()])


def build_start(now: datetime, index: int):
    """开场卡片：本次学习时段、随机励志语录。"""
    quote, author = QUOTES[index]
    date_text = _date_text(now)
    session = SESSIONS.get(now.hour)
    subtitle = "%s · %s %s" % (date_text, session[0], session[1]) if session else date_text
    slot = "本次学习时段 %s" % session[1] if session else ""
    elements = [feishu.md(slot)] if slot else []
    elements += [
        feishu.md("**「%s」**" % md_escape(quote)),
        feishu.md("—— %s" % md_escape(author)),
        feishu.note(START_TIP),
    ]
    card = feishu.make_card("学习时间到", subtitle, "orange", elements)
    lines = ["学习时间到（%s）" % subtitle]
    if slot:
        lines.append(slot)
    lines += ["「%s」" % quote, "—— %s" % author, START_TIP]
    fallback = "\n".join(lines)
    return card, fallback, subtitle


def build_end(now: datetime):
    """收尾卡片：今日总结、明日计划、明天的学习时段。"""
    # cron 的 24:00 是次日 0 点触发，算作刚结束的那一天
    day = now - timedelta(days=1) if now.hour == 0 else now
    date_text = _date_text(day)
    elements = [
        feishu.md("**今天的收尾两件事**"),
        feishu.md("☐ 做今天的总结\n☐ 制定明天的计划"),
        feishu.md(TOMORROW_SLOTS),
        feishu.note(END_TIP),
    ]
    card = feishu.make_card("24:00 今日总结与明日计划", date_text, "blue", elements)
    fallback = (
        "24:00 今日总结与明日计划（%s）\n"
        "1. 做今天的总结\n"
        "2. 制定明天的计划\n"
        "%s\n"
        "%s" % (date_text, TOMORROW_SLOTS, END_TIP)
    )
    return card, fallback, date_text


def _recently_sent(record, now: datetime, mode: str) -> bool:
    last = record.get("last_sent_at")
    # 旧状态没有 last_mode，视为收尾提醒
    if not last or record.get("last_mode", "end") != mode:
        return False
    try:
        sent = datetime.fromisoformat(last)
    except ValueError:
        return False
    if sent.tzinfo is None:
        sent = sent.replace(tzinfo=BEIJING)
    return abs((now - sent).total_seconds()) < 600


def run(dry_run: bool = False, force: bool = False, mode: str = "end") -> int:
    with state.locked():
        return _run(dry_run=dry_run, force=force, mode=mode)


def _run(dry_run: bool = False, force: bool = False, mode: str = "end") -> int:
    now = now_beijing()
    st = state.load()
    record = st.get("reminder") or {}
    if not force and _recently_sent(record, now, mode):
        print("Reminder：10 分钟内已经发过，跳过。")
        return 0
    index = None
    if mode == "start":
        index = pick(record.get("last_index"))
        card, fallback, subtitle = build_start(now, index)
    else:
        card, fallback, subtitle = build_end(now)
    if dry_run:
        print("[dry-run] 将发送：")
        print(fallback)
        return 0
    feishu.send_card(card, fallback)
    record["last_sent_at"] = now.isoformat()
    record["last_mode"] = mode
    if index is not None:
        record["last_index"] = index
    st["reminder"] = record
    state.save(st)
    print("Reminder：已发送 %s 的学习%s提醒。" % (subtitle, "开场" if mode == "start" else "收尾"))
    return 0
