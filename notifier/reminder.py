"""每天的日程提醒：按时间块推送开始提醒，0:00 提醒收尾、睡觉与明天安排。"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List, Optional, Tuple

from . import feishu, state
from .config import BEIJING, WEEKDAYS, md_escape, now_beijing


@dataclass(frozen=True)
class Slot:
    start: Tuple[int, int]
    end: Tuple[int, int]
    name: str
    titles: Tuple[str, ...]
    tips: Tuple[str, ...]
    templates: Tuple[str, ...]
    lines: Tuple[str, ...]
    quote: bool = False

    @property
    def period(self) -> str:
        return "%d:%02d–%d:%02d" % (self.start + self.end)


# 随机打气语：给每个时段添一点趣味和劲头，尽量不连续重复。
FOCUS_LINES = (
    "💪 先动起来，状态会跟上。",
    "🎯 完成比完美重要，先开个头。",
    "⏱️ 专注一小会儿，胜过焦虑一整天。",
    "🌱 慢一点没关系，别停下来就好。",
    "🍀 今天也要把时间花在刀刃上。",
    "🔥 稳住节奏，一件一件来。",
    "😎 你现在做的，都是在给未来的自己铺路。",
    "🎉 每完成一件小事，都值得给自己鼓个掌。",
)
REST_LINES = (
    "🍽️ 干饭不积极，思想有问题，先去吃好。",
    "😋 天大地大，吃饭最大。",
    "🛋️ 会休息的人，才会工作。",
    "🔋 先给自己充个电，回来继续发光。",
    "🚶 离开屏幕走两步，灵感可能就在路上。",
    "😌 歇一会儿不是偷懒，是为了跑得更远。",
    "🥳 辛苦啦，这顿饭请吃得理直气壮一点。",
)
SLEEP_LINES = (
    "🌙 今天没做完的，留给明天的自己；现在先把自己关机充电。",
    "😴 熬夜不会让任务变少，只会让明天的自己更困。",
    "🛏️ 早睡是明天高效的第一行代码。",
    "💤 别卷了，梦里什么都有，明天再战。",
    "⭐ 今天辛苦了，好好睡一觉，明天继续闪闪发光。",
    "🤖 Agent 都下班了，你也该休息了。",
)
RUN_LINES = (
    "🏃 先迈出门，剩下的交给双腿。",
    "💨 跑起来，风会替你醒神。",
    "🔥 2km 不算远，一步一步就到了。",
    "🌅 早起跑一跑，一整天都清醒。",
    "👟 系好鞋带，出发就赢了一半。",
    "🥇 跑完这 2km，今天没有过不去的坎。",
)

# 每天的时间块。cron 在各块开始时刻运行 `remind start`；0:00–7:00 睡觉由 0:00 的收尾卡片提醒。
# 标题、提示语、打气语和配色都是随机选的 (文案尽量避开上一次)，语录避开最近 28 条，让每天同一时段有点新鲜感。
DAY_SLOTS = (
    Slot(
        start=(7, 30), end=(8, 0), name="跑步 2km",
        titles=("🏃 跑步时间到", "🏃 出门跑 2km", "👟 2km，出发", "🏃 晨跑 2km 开跑"),
        tips=(
            "🏃 换好鞋出门，先慢跑热身，今天目标 2km，8:00 回来接着 Agent。",
            "🏃 别纠结配速，先跑起来，2km 跑完回来洗个澡，8:00 开工。",
            "🏃 7:30–8:00 跑完 2km，跑完记得拉伸，8:00 精神满满进 Agent。",
        ),
        templates=("green", "turquoise"),
        lines=RUN_LINES,
    ),
    Slot(
        start=(8, 0), end=(12, 0), name="Agent", quote=True,
        titles=("🤖 Agent 时间到", "🤖 上午场，让 Agent 动起来", "☕ 上午 Agent 开工", "🤖 给 Agent 派活了"),
        tips=(
            "☕ 先列清楚今天要交给 Agent 的任务，拆小一点，剩下的交给它跑。",
            "📝 给 Agent 派活前，先花两分钟把目标和验收标准写清楚。",
            "🚀 挑一件最值得自动化的事，让 Agent 先跑起来。",
        ),
        templates=("orange", "yellow"),
        lines=FOCUS_LINES,
    ),
    Slot(
        start=(12, 0), end=(13, 0), name="午餐午休",
        titles=("🍱 午餐午休", "🍱 干饭时间到", "😋 先吃饭，再午休", "🥢 午饭 + 充电时间"),
        tips=(
            "放下手头的事，先去吃饭、午休一会儿；13:00 回来继续 Agent。",
            "离开屏幕，好好吃顿饭、眯一会儿，13:00 满电回来。",
            "先去干饭，再午休一小会儿；13:00 Agent 继续开工。",
        ),
        templates=("green", "turquoise"),
        lines=REST_LINES,
    ),
    Slot(
        start=(13, 0), end=(17, 30), name="Agent", quote=True,
        titles=("🤖 Agent 时间到", "🤖 下午场，继续指挥 Agent", "🚀 下午 Agent 开工", "💻 Agent 下午场"),
        tips=(
            "🚀 下午继续推进 Agent 任务，先挑最要紧的一件，你负责拍板和验收。",
            "🎯 挑一件最要紧的任务丢给 Agent，盯住关键节点就好。",
            "🔍 先看看上午 Agent 的产出，再安排下午的活。",
        ),
        templates=("orange", "yellow"),
        lines=FOCUS_LINES,
    ),
    Slot(
        start=(17, 30), end=(19, 0), name="晚餐晚休",
        titles=("🍜 晚餐晚休", "🍜 干饭 + 散步时间", "🌆 收工，先吃晚饭", "🥗 晚饭时间到"),
        tips=(
            "先去准备晚餐，吃完散散步、休息一下；19:00 开始专业课。",
            "收一收今天的 Agent 活，准备晚餐，吃完走走；19:00 专业课见。",
            "准备晚餐，吃完放松一下；19:00 回来上专业课。",
        ),
        templates=("green", "turquoise"),
        lines=REST_LINES,
    ),
    Slot(
        start=(19, 0), end=(24, 0), name="专业课", quote=True,
        titles=("📚 专业课时间到", "📚 今晚，拿下专业课", "✍️ 专业课开工", "🧠 晚上场：专业课"),
        tips=(
            "✍️ 把手机放远一点，先专注 25 分钟，状态会自己跟上来。",
            "📖 先翻开专业课资料，学 25 分钟再说。",
            "🧠 今晚啃下一个知识点，就算赢。",
        ),
        templates=("orange", "yellow"),
        lines=FOCUS_LINES,
    ),
)
SLEEP_SLOT = Slot(
    start=(0, 0), end=(7, 0), name="💤",
    titles=("💤 该睡觉了 · 今日收尾", "🌙 收工睡觉，明天再战", "🛏️ 关灯，今天到此为止", "😴 睡前收个尾，然后好梦"),
    tips=(
        "回顾今天做了什么、哪里卡住，再写下明天要做什么、从哪开始。写完就睡，晚安。",
        "花两分钟做完今天的总结和明天的计划，然后关灯睡觉。",
        "写下明天最重要的三件事，剩下的交给明天的自己。",
    ),
    templates=("blue", "indigo", "violet"),
    lines=SLEEP_LINES,
)
ALL_SLOTS = DAY_SLOTS + (SLEEP_SLOT,)
# 不在任何固定时间块内（7:00–7:30）时用：发一张通用专注提醒，同样标明专注的时间段。
GENERIC_MINUTES = 25
GENERIC_SLOT = Slot(
    start=(0, 0), end=(0, 0), name="专注 %d 分钟" % GENERIC_MINUTES, quote=True,
    titles=("🎯 专注时间到", "🎯 先干 25 分钟", "✨ 来，开个头"),
    tips=(
        "先坐下专注 25 分钟，状态会自己跟上来。",
        "别想太多，先做 25 分钟。",
        "挑最小的一步，现在就开始。",
    ),
    templates=("orange", "wathet"),
    lines=FOCUS_LINES,
)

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
    ("生于忧患，死于安乐。", "孟子《告子下》"),
    ("富贵不能淫，贫贱不能移，威武不能屈。", "孟子《滕文公下》"),
    ("穷则独善其身，达则兼善天下。", "孟子《尽心上》"),
    ("知人者智，自知者明。胜人者有力，自胜者强。", "老子《道德经》"),
    ("合抱之木，生于毫末；九层之台，起于累土。", "老子《道德经》"),
    ("玉不琢，不成器；人不学，不知道。", "《礼记·学记》"),
    ("凡事预则立，不预则废。", "《礼记·中庸》"),
    ("博观而约取，厚积而薄发。", "苏轼《稼说送张琥》"),
    ("粗缯大布裹生涯，腹有诗书气自华。", "苏轼《和董传留别》"),
    ("会当凌绝顶，一览众山小。", "杜甫《望岳》"),
    ("山重水复疑无路，柳暗花明又一村。", "陆游《游山西村》"),
    ("千淘万漉虽辛苦，吹尽狂沙始到金。", "刘禹锡《浪淘沙》"),
    ("沉舟侧畔千帆过，病树前头万木春。", "刘禹锡《酬乐天扬州初逢席上见赠》"),
    ("天生我材必有用，千金散尽还复来。", "李白《将进酒》"),
    ("黄沙百战穿金甲，不破楼兰终不还。", "王昌龄《从军行》"),
    ("明日复明日，明日何其多。我生待明日，万事成蹉跎。", "钱福《明日歌》"),
    ("志不立，天下无可成之事。", "王阳明《教条示龙场诸生》"),
    ("非淡泊无以明志，非宁静无以致远。", "诸葛亮《诫子书》"),
    ("勤能补拙是良训，一分辛苦一分才。", "华罗庚"),
    ("读万卷书，行万里路。", "董其昌《画禅室随笔》"),
    ("三人行，必有我师焉。", "孔子《论语·述而》"),
    ("工欲善其事，必先利其器。", "孔子《论语·卫灵公》"),
    ("骐骥一跃，不能十步；驽马十驾，功在不舍。", "荀子《劝学》"),
    ("青，取之于蓝，而青于蓝；冰，水为之，而寒于水。", "荀子《劝学》"),
    ("读书使人充实，讨论使人机智，笔记使人准确。", "培根《论读书》"),
    ("书籍是人类进步的阶梯。", "高尔基"),
    ("行百里者半九十。", "《战国策·秦策五》"),
    ("有志者事竟成。", "《后汉书·耿弇传》"),
    ("少年易老学难成，一寸光阴不可轻。", "朱熹《劝学诗》"),
    ("好记性不如烂笔头。", "中国谚语"),
    ("天将降大任于是人也，必先苦其心志，劳其筋骨，饿其体肤，空乏其身，行拂乱其所为，所以动心忍性，曾益其所不能。", "孟子《告子下》"),
    ("尽信书，则不如无书。", "孟子《尽心下》"),
    ("自暴者不可与有言也，自弃者不可与有为也。", "孟子《离娄上》"),
    ("上善若水，水善利万物而不争。", "老子《道德经》"),
    ("千里之堤，溃于蚁穴。", "《韩非子·喻老》"),
    ("不飞则已，一飞冲天；不鸣则已，一鸣惊人。", "《史记·滑稽列传》"),
    ("桃李不言，下自成蹊。", "《史记·李将军列传》"),
    ("燕雀安知鸿鹄之志哉。", "《史记·陈涉世家》"),
    ("究天人之际，通古今之变，成一家之言。", "司马迁《报任安书》"),
    ("读书百遍，其义自见。", "《三国志·魏志·王肃传》裴松之注"),
    ("耳闻之不如目见之，目见之不如足践之。", "刘向《说苑》"),
    ("书犹药也，善读之可以医愚。", "刘向《说苑》"),
    ("非学无以广才，非志无以成学。", "诸葛亮《诫子书》"),
    ("静以修身，俭以养德。", "诸葛亮《诫子书》"),
    ("志当存高远。", "诸葛亮《诫外甥书》"),
    ("风声雨声读书声声声入耳，家事国事天下事事事关心。", "顾宪成"),
    ("为天地立心，为生民立命，为往圣继绝学，为万世开太平。", "张载"),
    ("海纳百川，有容乃大；壁立千仞，无欲则刚。", "林则徐"),
    ("书卷多情似故人，晨昏忧乐每相亲。", "于谦《观书》"),
    ("眼前直下三千字，胸次全无一点尘。", "于谦《观书》"),
    ("退笔如山未足珍，读书万卷始通神。", "苏轼《柳氏二外甥求笔迹》"),
    ("古人学问无遗力，少壮工夫老始成。", "陆游《冬夜读书示子聿》"),
    ("看似寻常最奇崛，成如容易却艰辛。", "王安石《题张司业诗》"),
    ("梅须逊雪三分白，雪却输梅一段香。", "卢梅坡《雪梅》"),
    ("宝剑锋从磨砺出，梅花香自苦寒来。", "《警世贤文·勤奋篇》"),
    ("不经一番寒彻骨，怎得梅花扑鼻香。", "黄檗禅师《上堂开示颂》"),
    ("温故而知新，可以为师矣。", "孔子《论语·为政》"),
    ("敏而好学，不耻下问。", "孔子《论语·公冶长》"),
    ("逝者如斯夫，不舍昼夜。", "孔子《论语·子罕》"),
    ("人无远虑，必有近忧。", "孔子《论语·卫灵公》"),
    ("士别三日，即更刮目相待。", "《三国志·吴志·吕蒙传》裴松之注"),
    ("吾尝终日而思矣，不如须臾之所学也。", "荀子《劝学》"),
    ("不登高山，不知天之高也；不临深溪，不知地之厚也。", "荀子《劝学》"),
    ("好问则裕，自用则小。", "《尚书·仲虺之诰》"),
    ("其实地上本没有路，走的人多了，也便成了路。", "鲁迅《故乡》"),
    ("哪里有天才，我是把别人喝咖啡的工夫都用在工作上了。", "鲁迅"),
    ("有一分热，发一分光。", "鲁迅《热风·随感录四十一》"),
    ("千教万教教人求真，千学万学学做真人。", "陶行知"),
    ("凡事都要脚踏实地去做，不驰于空想，不骛于虚声。", "李大钊"),
    ("为中华之崛起而读书。", "周恩来"),
    ("与有肝胆人共事，从无字句处读书。", "周恩来"),
    ("吾爱吾师，吾更爱真理。", "亚里士多德"),
    ("求知是人类的本性。", "亚里士多德《形而上学》"),
    ("我唯一知道的，就是我一无所知。", "苏格拉底"),
    ("未经审视的人生不值得过。", "苏格拉底《申辩篇》"),
    ("知识就是力量。", "培根"),
    ("读一本好书，就是和许多高尚的人谈话。", "歌德"),
    ("我扑在书籍上，像饥饿的人扑在面包上。", "高尔基"),
]


# 最近多少条提醒内不重复同一条语录（每天 3 条学习提醒，28 条约 9 天）。
QUOTE_COOLDOWN = 28


def pick_quote(record: dict) -> Tuple[int, List[int]]:
    """随机抽一条语录，避开最近用过的若干条，尽量不重复。"""
    total = len(QUOTES)
    raw = record.get("quote_recent")
    recent: List[int] = []
    if isinstance(raw, list):
        for value in raw:
            if isinstance(value, int) and 0 <= value < total and value not in recent:
                recent.append(value)
    last = record.get("last_index")
    if not recent and isinstance(last, int) and 0 <= last < total:
        recent = [last]
    recent = recent[:QUOTE_COOLDOWN]
    excluded = set(recent)
    candidates = [i for i in range(total) if i not in excluded]
    if not candidates:
        candidates = [i for i in range(total) if i != last] or list(range(total))
    index = random.choice(candidates)
    return index, ([index] + recent)[:QUOTE_COOLDOWN]


def pick_line(lines, last=None) -> str:
    """从一组文案里随机挑一条，尽量避开上一次。"""
    choices = [line for line in lines if line != last]
    return random.choice(choices or list(lines))


@dataclass(frozen=True)
class Flavor:
    title: str
    tip: str
    cheer: str
    template: str


def choose_flavor(slot: Slot, record: dict) -> Flavor:
    """为一个时段随机选标题、提示语、打气语和配色，并避开上一次的文案。"""
    return Flavor(
        title=pick_line(slot.titles, record.get("last_title")),
        tip=pick_line(slot.tips, record.get("last_tip")),
        cheer=pick_line(slot.lines, record.get("last_cheer")),
        template=random.choice(slot.templates),
    )


def _minutes(hm: Tuple[int, int]) -> int:
    return hm[0] * 60 + hm[1]


def slot_at(now: datetime) -> Optional[Slot]:
    """找当前时刻所在的时间块（含开始、不含结束）；7:00–7:30 之外都在某个块里。"""
    current = _minutes((now.hour, now.minute))
    for slot in ALL_SLOTS:
        if _minutes(slot.start) <= current < _minutes(slot.end):
            return slot
    return None


def _date_text(now: datetime) -> str:
    return "%s 周%s" % (now.strftime("%Y-%m-%d"), WEEKDAYS[now.weekday()])


def _schedule_name(slot: Slot) -> str:
    """排期展示名：补全睡觉时段，并区分上午/下午两个 Agent 时段。"""
    if slot is SLEEP_SLOT:
        return "💤 睡觉"
    if slot.name == "Agent":
        return "上午 Agent" if slot.start == (8, 0) else "下午 Agent"
    return slot.name


def _tomorrow_schedule() -> str:
    return "\n".join("· %s %s" % (slot.period, _schedule_name(slot)) for slot in ALL_SLOTS)


def _checklist_block(flavor: Flavor) -> dict:
    return {
        "tag": "interactive_container", "width": "fill",
        "background_style": "grey-50", "corner_radius": "8px",
        "padding": "8px 10px 10px 10px", "vertical_spacing": "6px",
        "elements": [
            feishu.md("**今天的收尾两件事**"),
            feishu.md("☐ **做今天的总结**"),
            feishu.md("☐ **制定明天的计划**"),
            feishu.note(md_escape(flavor.tip)),
        ],
    }


def _schedule_block(tomorrow_text: str) -> dict:
    rows = []
    for slot in ALL_SLOTS:
        rows.append({
            "tag": "column_set", "flex_mode": "none", "horizontal_spacing": "8px",
            "columns": [
                {"tag": "column", "width": "92px", "elements": [
                    {"tag": "markdown", "content": "<font color='grey'>%s</font>" % slot.period},
                ]},
                {"tag": "column", "width": "weighted", "weight": 1, "elements": [
                    {"tag": "markdown", "content": "**%s**" % md_escape(_schedule_name(slot))},
                ]},
            ],
        })
    return {
        "tag": "interactive_container", "width": "fill", "has_border": True,
        "border_color": "grey-300", "corner_radius": "8px",
        "padding": "8px 10px 10px 10px", "vertical_spacing": "6px",
        "elements": [feishu.md("**明天安排** <font color='grey'>%s</font>" % md_escape(tomorrow_text))] + rows,
    }


def build_start(now: datetime, index: Optional[int], flavor: Optional[Flavor] = None):
    """时段开始卡片：本次时间块、提示与随机打气语；Agent/专业课另附随机语录。"""
    date_text = _date_text(now)
    slot = slot_at(now)
    if slot:
        flavor = flavor or choose_flavor(slot, {})
        subtitle = "%s · %s" % (date_text, slot.period)
        slot_line = "本次时段：%s %s" % (slot.period, slot.name)
        elements = [feishu.md(slot_line)]
        lines = ["%s（%s）" % (flavor.title, subtitle), slot_line]
        if slot.quote:
            quote, author = QUOTES[0 if index is None else index]
            elements += [
                feishu.md("**「%s」**" % md_escape(quote)),
                feishu.md("—— %s" % md_escape(author)),
                feishu.md(flavor.cheer),
                feishu.note(flavor.tip),
            ]
            lines += ["「%s」" % quote, "—— %s" % author, flavor.cheer, flavor.tip]
        else:
            elements += [feishu.md(flavor.tip), feishu.note(flavor.cheer)]
            lines += [flavor.tip, flavor.cheer]
        card = feishu.make_card(flavor.title, subtitle, flavor.template, elements)
        return card, "\n".join(lines), subtitle

    # 落在 7:00–7:30 空档：给一张通用的专注提醒，同样带上本次专注的时间段
    flavor = flavor or choose_flavor(GENERIC_SLOT, {})
    quote, author = QUOTES[0 if index is None else index]
    focus_end = now + timedelta(minutes=GENERIC_MINUTES)
    period = "%d:%02d–%d:%02d" % (
        now.hour, now.minute, focus_end.hour, focus_end.minute
    )
    slot_line = "本次时段：%s %s" % (period, GENERIC_SLOT.name)
    subtitle = "%s · %s" % (date_text, period)
    elements = [
        feishu.md(slot_line),
        feishu.md("**「%s」**" % md_escape(quote)),
        feishu.md("—— %s" % md_escape(author)),
        feishu.md(flavor.cheer),
        feishu.note(flavor.tip),
    ]
    card = feishu.make_card(flavor.title, subtitle, flavor.template, elements)
    fallback = "\n".join([
        "%s（%s）" % (flavor.title, subtitle),
        slot_line,
        "「%s」" % quote,
        "—— %s" % author,
        flavor.cheer,
        flavor.tip,
    ])
    return card, fallback, subtitle


def build_end(now: datetime, flavor: Optional[Flavor] = None):
    """0:00 收尾卡片：今日总结、明日计划、明天全天安排与随机晚安语。"""
    # cron 的 24:00 是次日 0 点触发，算作刚结束的那一天
    day = now - timedelta(days=1) if now.hour == 0 else now
    date_text = _date_text(day)
    subtitle = date_text
    tomorrow = day + timedelta(days=1)
    tomorrow_text = "%s 周%s" % (tomorrow.strftime("%m-%d"), WEEKDAYS[tomorrow.weekday()])
    schedule = _tomorrow_schedule()
    flavor = flavor or choose_flavor(SLEEP_SLOT, {})
    elements = [
        _checklist_block(flavor),
        _schedule_block(tomorrow_text),
        feishu.md(flavor.cheer),
    ]
    card = feishu.make_card(flavor.title, subtitle, flavor.template, elements)
    fallback = "\n".join([
        "%s（%s）" % (flavor.title, subtitle),
        "1. 做今天的总结",
        "2. 制定明天的计划",
        flavor.tip,
        "",
        "明天安排：",
        schedule,
        "",
        flavor.cheer,
    ])
    return card, fallback, subtitle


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
    quote_recent: Optional[List[int]] = None
    if mode == "start":
        slot = slot_at(now)
        target = slot or GENERIC_SLOT
        if target.quote:
            index, quote_recent = pick_quote(record)
        flavor = choose_flavor(target, record)
        card, fallback, subtitle = build_start(now, index, flavor)
    else:
        flavor = choose_flavor(SLEEP_SLOT, record)
        card, fallback, subtitle = build_end(now, flavor)
    if dry_run:
        print("[dry-run] 将发送：")
        print(fallback)
        return 0
    feishu.send_card(card, fallback)
    record["last_sent_at"] = now.isoformat()
    record["last_mode"] = mode
    if index is not None:
        record["last_index"] = index
        record["quote_recent"] = quote_recent
    record["last_cheer"] = flavor.cheer
    record["last_title"] = flavor.title
    record["last_tip"] = flavor.tip
    st["reminder"] = record
    state.save(st)
    print("Reminder：已发送 %s 的提醒。" % subtitle)
    return 0
