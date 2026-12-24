"""离线回归测试：不访问网络、不读写 .state.json。"""

from __future__ import annotations

import contextlib
import datetime
import json
import re
import unittest
from unittest.mock import patch

from notifier import globalhot as g


def make_item(platform="微博", region="cn", rank=1, title="测试事件",
              url="https://example.com/1", **kwargs):
    return g.Item(platform, region, rank, title, url, **kwargs)


class TestSourceSpecs(unittest.TestCase):
    def test_sources_and_collectors_match(self):
        names = [spec[0] for spec in g.SOURCE_SPECS]
        self.assertEqual(len(names), 14)
        self.assertIn("贴吧", names)
        self.assertIn("Bluesky", names)
        self.assertNotIn("Reddit", names)
        for spec in g.SOURCE_SPECS:
            self.assertIn(spec[1], g.COLLECTORS)


class TestClassification(unittest.TestCase):
    def test_common_and_esports_topics(self):
        cases = {
            "TES官宣多人离队": "游戏动漫",
            "LCK年度第一阵容出炉": "游戏动漫",
            "海贼王1202话:世界之王VS灵魂之王": "游戏动漫",
            "快手被罚4.17亿元": "财经商业",
            "千问版siri上线你打几分": "AI与科技",
            "外网搞每日投票淘汰国家": "网络文化与流行梗",
            "A吧和大肥鱼的二创宇宙还在加码": "网络文化与流行梗",
            "复联5豆瓣评分低于牛来": "娱乐影视",
            "#AvengersDoomsday": "娱乐影视",
            "iG官宣与TheShy续约": "游戏动漫",
            "florence pugh doomsday dune black widow thriller marvel streaming": "娱乐影视",
            "羊年春晚主题不飙生僻字": "娱乐影视",
            "今年粮食总产量1.4447万亿斤": "国内时政",
            "高校女生向服务员泼咖啡 店长回应": "社会民生",
            "今冬首个暴雪橙色预警来了": "突发事件",
        }
        for title, category in cases.items():
            with self.subTest(title=title):
                self.assertEqual(g.classify(title), category)

    def test_english_substrings_do_not_false_match(self):
        expected = {
            "The author won a prize": "新兴趋势",
            "Thorough review of the plan": "新兴趋势",
            "Greenhouse gas emissions rise": "新兴趋势",
            "New research on battery life": "新兴趋势",
            "define the new policy": "新兴趋势",
            "Startup raises $10M Series A funding": "新兴趋势",
            "seasonal flu cases rise": "新兴趋势",
            "Trumpet player wins award": "新兴趋势",
            "Dexterity test results": "新兴趋势",
            "Pineapple prices surge": "新兴趋势",
            "brainstorm ideas for product": "新兴趋势",
            "supermarket chain expands": "新兴趋势",
            "viral infection reported": "新兴趋势",
            "memento from the war": "新兴趋势",
            "Phone chargers recalled over fire risk": "新兴趋势",
            "The fine art of doing nothing": "新兴趋势",
            "She shares her morning routine": "新兴趋势",
            "Cyber attack hits hospitals": "新兴趋势",
            "F1 score improves in benchmark": "新兴趋势",
            "random RNG bug in library": "新兴趋势",
            "Steam engine history": "新兴趋势",
            "Gemini horoscope today": "新兴趋势",
            "House prices rise": "新兴趋势",
        }
        for title, category in expected.items():
            with self.subTest(title=title):
                self.assertEqual(g.classify(title), category)
        self.assertNotEqual(g.classify("film shooting starts in city"), "突发事件")

    def test_ambiguous_chinese_words(self):
        expected = {
            "暴雪宣布《魔兽世界》新资料片上线": "游戏动漫",
            "Blizzard announces new game": "游戏动漫",
            "暴雪国服回归时间定了": "游戏动漫",
            "中央空调清洗指南": "社会民生",
            "小米粥的做法大全": "社会民生",
            "苹果价格创下新高": "社会民生",
            "俄罗斯方块新版本上线": "游戏动漫",
            "比亚迪登顶全球销量冠军": "财经商业",
            "AIGC工具发布": "AI与科技",
            "苹果发布新款手机": "AI与科技",
            "苹果收紧Apple账户限制": "AI与科技",
            "小米汽车发布": "AI与科技",
            "火箭队加时险胜": "体育赛事",
            "火箭发射成功": "AI与科技",
            "三角洲行动新赛季": "游戏动漫",
            "黄金周出行人数创新高": "消费与生活方式",
            "海南旅游迎来旺季": "消费与生活方式",
            "海南自贸港封关运作": "国内时政",
            "今冬首个暴雪橙警来了": "突发事件",
            "国足夺冠": "体育赛事",
            "F1赛车大奖赛": "体育赛事",
            "长江三角洲一体化提速": "社会民生",
        }
        for title, category in expected.items():
            with self.subTest(title=title):
                self.assertEqual(g.classify(title), category)
        self.assertNotEqual(g.classify("F1签证最新政策"), "体育赛事")


class TestItemScoring(unittest.TestCase):
    def test_platform_relative_weights(self):
        cases = [
            ("虎扑", "cn", "虎扑热帖", 0.55),
            ("贴吧", "cn", "贴吧热议", 0.85),
            ("Bluesky", "intl", "Bluesky topic", 0.90),
        ]
        for platform, region, title, expected in cases:
            with self.subTest(platform=platform):
                result = g.SourceResult(platform, "ok", [
                    make_item(platform, region, 1, title, "https://example.com/x", hot=100)
                ])
                g.score_items([result])
                self.assertAlmostEqual(result.items[0].rel, expected)

    def test_x_hot_not_double_counted_in_engage(self):
        result = g.SourceResult("X", "ok", [
            make_item("X", "intl", 1, "Some trend", "https://x.com/1", hot=100)
        ])
        g.score_items([result])
        self.assertIsNone(result.items[0].engage)

    def test_x_no_volume_discount(self):
        for title, expected in (("#FTTB", 0.72), ("ethan", 0.585)):
            with self.subTest(title=title):
                result = g.SourceResult("X", "ok", [
                    make_item("X", "intl", 1, title, "https://x.com/1")
                ])
                g.score_items([result])
                self.assertAlmostEqual(result.items[0].rel, expected)

    def test_producthunt_unranked(self):
        result = g.SourceResult("Product Hunt", "ok", [
            make_item("Product Hunt", "intl", 1, "New product", "https://ph.example/1", unranked=True)
        ])
        g.score_items([result])
        self.assertAlmostEqual(result.items[0].rel, 0.30)
        self.assertIsNone(result.items[0].engage)


class TestClusterScoring(unittest.TestCase):
    def test_first_run_formula_and_weighted_cross(self):
        items = [
            make_item("微博", title="测试事件", url="https://a", rel=0.8, category="社会民生"),
            make_item("今日头条", title="测试事件", url="https://b", rel=0.7, category="社会民生"),
            make_item("贴吧", title="测试事件", url="https://c", rel=0.6, category="社会民生"),
        ]
        cluster = g.Cluster(items=items)
        g.score_clusters([cluster], None)
        self.assertAlmostEqual(cluster.rel, 0.8)
        self.assertAlmostEqual(cluster.cross, 2.8 / 3.0)
        self.assertAlmostEqual(cluster.impact, 0.83)
        self.assertAlmostEqual(cluster.growth, 0.65)
        self.assertEqual(cluster.score, 75)

    def test_ai_tech_category_gets_modest_score_boost(self):
        ai = g.Cluster(items=[make_item(title="AI模型发布", rel=0.8, category="AI与科技")])
        base = g.Cluster(items=[make_item(title="公司财报发布", rel=0.8, category="财经商业")])
        g.score_clusters([ai, base], None)
        self.assertEqual(g.CATEGORY_SCORE_MULTIPLIER["AI与科技"], 1.05)
        self.assertAlmostEqual(ai.impact, 0.80)
        self.assertAlmostEqual(base.impact, 0.80)
        self.assertGreater(ai.score, base.score)
        self.assertEqual(ai.score, int(round(base.score * 1.05)))

    def test_overseas_cross_normalized_with_region_weights(self):
        items = [
            make_item("X", "intl", 1, "Global event", "https://x.com/1", rel=0.8, category="国际局势"),
            make_item("Google Trends", "intl", 1, "Global event", "https://g.co/1", rel=0.7, category="国际局势"),
            make_item("Hacker News", "intl", 1, "Global event", "https://news.ycombinator.com/1", rel=0.6, category="国际局势"),
        ]
        cluster = g.Cluster(items=items)
        g.score_clusters([cluster], [{"date": "2026-12-18", "rows": []}])
        self.assertEqual(cluster.region, "intl")
        self.assertAlmostEqual(cluster.cross, 1.0)
        self.assertAlmostEqual(cluster.impact, 0.90)

    def test_chinese_title_with_cn_source_stays_domestic(self):
        items = [
            make_item("Hacker News", "intl", 1, "如何评价Mistral模型", "https://news.ycombinator.com/1",
                      rel=0.9, category="AI与科技"),
            make_item("知乎", "cn", 1, "如何评价Mistral模型", "https://zhihu.com/1",
                      rel=0.2, category="AI与科技"),
        ]
        cluster = g.Cluster(items=items)
        g.score_clusters([cluster], None)
        self.assertEqual(cluster.region, "cn")

    def test_history_three_days_continuity_bonus(self):
        history = [
            {"date": "2026-12-15", "rows": [{"n": g._norm_title("测试事件"), "t": "测试事件", "rel": 0.5}]},
            {"date": "2026-12-16", "rows": [{"n": g._norm_title("测试事件"), "t": "测试事件", "rel": 0.5}]},
            {"date": "2026-12-17", "rows": [{"n": g._norm_title("测试事件"), "t": "测试事件", "rel": 0.5}]},
        ]
        cluster = g.Cluster(items=[make_item(title="测试事件", rel=0.6, category="社会民生")])
        g.score_clusters([cluster], history)
        self.assertAlmostEqual(cluster.growth, 0.85)

    def test_history_growth_and_continuity(self):
        history = [
            {"date": "2026-12-16", "rows": [{"n": g._norm_title("测试事件"), "t": "测试事件", "rel": 0.5}]},
            {"date": "2026-12-17", "rows": [{"n": g._norm_title("测试事件"), "t": "测试事件", "rel": 0.5}]},
        ]
        cluster = g.Cluster(items=[make_item(title="测试事件", rel=0.6, category="社会民生")])
        g.score_clusters([cluster], history)
        self.assertAlmostEqual(cluster.growth, 0.80)

    def test_new_topic_growth(self):
        history = [{"date": "2026-12-17", "rows": [{"n": "完全不同", "t": "完全不同", "rel": 0.5}]}]
        cluster = g.Cluster(items=[make_item(title="全新事件", rel=0.6, category="社会民生")])
        g.score_clusters([cluster], history)
        self.assertAlmostEqual(cluster.growth, 0.64)

    def test_legacy_snapshot_is_supported(self):
        history = [{"n": g._norm_title("测试事件"), "t": "测试事件", "rel": 0.5}]
        cluster = g.Cluster(items=[make_item(title="测试事件", rel=0.6, category="社会民生")])
        g.score_clusters([cluster], history)
        self.assertAlmostEqual(cluster.growth, 0.75)


class TestClustering(unittest.TestCase):
    def _items(self):
        return [
            make_item("微博", title="alpha beta", url="https://a", rel=0.9),
            make_item("微博", title="alpha gamma", url="https://b", rel=0.8),
            make_item("微博", title="beta delta", url="https://c", rel=0.7),
        ]

    def test_average_link_prevents_chaining(self):
        matrix = {(0, 1): 0.90, (1, 2): 0.50, (0, 2): 0.10}

        def fake_similarity(i, j, *args):
            return matrix.get((i, j), matrix.get((j, i), 0.0))

        with patch.object(g, "_pair_similarity", side_effect=fake_similarity):
            clusters = g.build_clusters(self._items())
        self.assertEqual(sorted(len(c.items) for c in clusters), [1, 2])

    def test_similar_items_still_merge(self):
        matrix = {(0, 1): 0.90, (1, 2): 0.90, (0, 2): 0.90}

        def fake_similarity(i, j, *args):
            return matrix.get((i, j), matrix.get((j, i), 0.0))

        with patch.object(g, "_pair_similarity", side_effect=fake_similarity):
            clusters = g.build_clusters(self._items())
        self.assertEqual([len(c.items) for c in clusters], [3])

    def test_chinese_subject_swap_not_merged(self):
        titles = ["苹果发布新款手机", "小米发布新款手机", "华为发布新款手机"]
        items = [make_item("微博", title=t, url="https://example.com/%d" % i, rel=0.8)
                 for i, t in enumerate(titles)]
        clusters = g.build_clusters(items)
        self.assertEqual(len(clusters), 3)

    def test_chinese_same_subject_action_variants_merge(self):
        items = [
            make_item("微博", title="苹果发布新款手机", url="https://a", rel=0.8),
            make_item("百度", title="苹果推出新款手机", url="https://b", rel=0.7),
        ]
        clusters = g.build_clusters(items)
        self.assertEqual(len(clusters), 1)

    def test_english_subject_swap_not_merged(self):
        items = [
            make_item("Bluesky", "intl", 1, "Apple launches new phone", "https://a", rel=0.8),
            make_item("Hacker News", "intl", 1, "Xiaomi launches new phone", "https://b", rel=0.7),
        ]
        self.assertEqual(len(g.build_clusters(items)), 2)
        same = [
            make_item("Bluesky", "intl", 1, "Apple launches new phone", "https://a", rel=0.8),
            make_item("Hacker News", "intl", 1, "Apple unveils new phone", "https://b", rel=0.7),
        ]
        self.assertEqual(len(g.build_clusters(same)), 1)

    def test_mixed_language_subject_swap_not_merged(self):
        items = [
            make_item("Bluesky", "intl", 1, "苹果 launches new phone", "https://a", rel=0.8),
            make_item("Hacker News", "intl", 1, "Xiaomi launches new phone", "https://b", rel=0.7),
        ]
        self.assertEqual(len(g.build_clusters(items)), 2)

    def test_english_lead_word_differences_not_subject_swap(self):
        self.assertFalse(g._looks_like_subject_swap_en("How to watch tonight game", "Where to watch tonight game"))
        self.assertFalse(g._looks_like_subject_swap_en("Live updates on the storm", "Latest updates on the storm"))
        items = [
            make_item("Bluesky", "intl", 1, "How to watch tonight game", "https://a", rel=0.8),
            make_item("Hacker News", "intl", 1, "Where to watch tonight game", "https://b", rel=0.7),
        ]
        self.assertEqual(len(g.build_clusters(items)), 1)

    def test_subject_swap_middle_not_merged(self):
        items = [
            make_item("微博", title="官方回应苹果事件", url="https://a", rel=0.8),
            make_item("百度", title="官方回应小米事件", url="https://b", rel=0.7),
        ]
        self.assertEqual(len(g.build_clusters(items)), 2)

    def test_template_corpus_does_not_form_giant_cluster(self):
        subjects = ["苹果", "小米", "华为", "三星", "荣耀", "魅族", "一加", "OPPO"]
        templates = ["%s发布新款手机", "官方回应%s事件", "%s推出新款产品"]
        items = []
        for i, subject in enumerate(subjects):
            for j, tpl in enumerate(templates):
                items.append(make_item("微博", title=tpl % subject, url="https://e/%d/%d" % (i, j), rel=0.5))
        clusters = g.build_clusters(items)
        self.assertLessEqual(max(len(c.items) for c in clusters), 2)


class TestLinkAndTitle(unittest.TestCase):
    def test_link_prefers_title_match(self):
        items = [
            make_item("快手", title="A 标题", url="https://a", rel=0.9, rank=1),
            make_item("百度", title="B 标题", url="https://b", rel=0.5, rank=1),
        ]
        self.assertEqual(g._pick_link(items, "B 标题"), "https://b")

    def test_link_handles_truncated_representative_title(self):
        long_title = "测试标题" * 20
        items = [
            make_item("微博", title=long_title, url="https://long", rel=0.4, rank=1),
            make_item("抖音", title="其他标题", url="https://other", rel=0.9, rank=1),
        ]
        self.assertEqual(g._pick_link(items, long_title[:56]), "https://long")

    def test_card_title_keeps_chinese_and_balanced_parens(self):
        cluster = g.Cluster(
            items=[make_item("Bluesky", "intl", 1, "Arrest warrant for Border Patrol agent", "https://bsky.app/x")],
            title="Arrest warrant for Border Patrol agent",
            title_zh="边境巡逻队探员遭逮捕令",
            context="Jesus Ochoa faces a state murder complaint over Alex Pretti's death.",
            context_zh="赫苏斯·奥乔亚因亚历克斯·普雷蒂之死面临州谋杀指控。",
            context_kind="bluesky", category="国际局势", platforms=["Bluesky"],
        )
        title = g._card_title(cluster, 84)
        self.assertLessEqual(len(title), 84)
        self.assertEqual(title.count("（"), title.count("）"))
        self.assertIn("（", title)
        self.assertTrue(g._has_cjk(title))

    def test_display_title_fallback(self):
        cluster = g.Cluster(
            items=[make_item("Bluesky", "intl", 1, "Unknown English topic", "https://bsky.app/x")],
            title="Unknown English topic", category="新兴趋势", platforms=["Bluesky"],
        )
        self.assertIn("英文话题，中文释义暂缺", g.display_title(cluster))

    def test_compact_context(self):
        long_text = "Users discuss the latest events in detail. " * 10
        compact = g._compact_context(long_text)
        self.assertLessEqual(len(compact), 150)
        self.assertTrue(compact.endswith(".") or compact.endswith("…"))
        hard_cut = g._compact_context("x" * 200)
        self.assertEqual(len(hard_cut), 150)
        self.assertTrue(hard_cut.endswith("…"))

    def test_safe_url_whitelist(self):
        self.assertEqual(g._safe_url("javascript:alert(1)"), "")
        self.assertEqual(g._safe_url("data:text/html,<script>"), "")
        self.assertEqual(g._safe_url("/relative/path"), "")
        out = g._safe_url("https://example.com/a b(中文)")
        self.assertTrue(out.startswith("https://example.com/a%20b%28"))

    def test_pick_link_rejects_unrelated_titles(self):
        items = [
            make_item("微博", title="完全无关的甲事件", url="https://a", rel=0.9),
            make_item("抖音", title="完全无关的乙事件", url="https://b", rel=0.2),
        ]
        self.assertEqual(g._pick_link(items, "另一个主题"), "")

    def test_card_title_nested_parentheses_property(self):
        title = "某地发布新规（" + "测" * 74 + "（" + "）" + "后续" * 5
        cluster = g.Cluster(items=[make_item(title=title)], title=title,
                            category="社会民生", platforms=["微博"])
        for limit in range(1, 101):
            out = g._card_title(cluster, limit)
            self.assertLessEqual(len(out), limit)
            self.assertEqual(out.count("（"), out.count("）"))

    def test_balanced_truncation_unmatched_parens(self):
        self.assertEqual(g._truncate_visual("某地回应）后续内容", 20), "某地回应后续内容")
        for limit in range(0, 30):
            out = g._truncate_visual("某地回应）后续（内容", limit)
            self.assertLessEqual(g._visual_width(out), limit)
            self.assertEqual(out.count("（"), out.count("）"))
        cluster = g.Cluster(items=[make_item(title="某地回应）后续内容")], title="某地回应）后续内容",
                            category="社会民生", platforms=["微博"])
        self.assertEqual(g._card_title(cluster, 1), "")

    def test_matchup_context_translation(self):
        self.assertEqual(
            g._matchup_zh("eng vs sa", "South Africa vs England: first men's Test, day two - live"),
            "英格兰 vs 南非·板球测试赛",
        )
        self.assertEqual(g._matchup_zh("ind vs aus", "Australia vs India, 3rd ODI"), "印度 vs 澳大利亚·板球")
        self.assertEqual(g._matchup_zh("us vs them", "some debate"), "")

    def test_matchup_skips_literal_title_machine_translation(self):
        cluster = g.Cluster(
            items=[make_item("Google Trends", "intl", 1, "eng vs sa", "https://g.co/1",
                             context="South Africa vs England: first men's Test, day two - live",
                             context_kind="news")],
            title="eng vs sa", context="South Africa vs England: first men's Test, day two - live",
            context_kind="news", category="体育赛事", platforms=["Google Trends"],
        )
        with patch.object(g, "_translation_enabled", return_value=True), \
             patch.object(g, "translate_text", return_value="南非对英格兰：男子板球测试赛第二天直播") as mock_tr:
            trans = g.translate_clusters([cluster], {})
        self.assertEqual(cluster.title_zh, "英格兰 vs 南非·板球测试赛")
        self.assertEqual(trans["title_total"], 0)
        self.assertEqual(trans["context_ok"], 1)
        self.assertNotIn("eng vs sa", [call.args[0] for call in mock_tr.call_args_list])

    def test_compact_overseas_gloss_prefers_context_for_cryptic(self):
        cluster = g.Cluster(
            items=[make_item("Google Trends", "intl", 1, "xqc", "https://g.co/1")],
            title="xqc", context_zh="xQc 的愤怒编程直播展示了为什么 AI 提示工程已经正式宣告死亡",
            category="AI与科技", platforms=["Google Trends"],
        )
        title = g._card_title(cluster, 48)
        self.assertLessEqual(g._visual_width(title), 48)
        self.assertIn("xQc", title)
        self.assertTrue(g._has_cjk(title))
        self.assertNotIn("英文话题，中文释义暂缺", title)

    def test_source_context_not_in_display_title(self):
        cluster = g.Cluster(
            items=[make_item("Hacker News", "intl", 1, "Internet Friends", "https://xkcd.com/1",
                             context="xkcd.com", context_kind="source")],
            title="Internet Friends", context="xkcd.com", context_kind="source",
            category="网络文化与流行梗", platforms=["Hacker News"],
        )
        displayed = g.display_title(cluster)
        self.assertNotIn("来源：", displayed)
        self.assertNotIn("xkcd.com", displayed)

    def test_compact_card_lines_add_category_without_source(self):
        cn = [g.Cluster(
            items=[make_item("微博", title="测试标题", url="https://example.com/1")],
            title="测试标题", category="社会民生", region="cn", score=80, rel=0.8,
            platforms=["微博", "百度"],
        )]
        intl = [g.Cluster(
            items=[make_item("Google Trends", "intl", 1, "eng vs sa", "https://example.com/2")],
            title="eng vs sa", title_zh="英格兰 vs 南非·板球测试赛",
            context="South Africa vs England: first men's Test, day two - live", context_kind="news",
            category="体育赛事", region="intl", score=70, rel=0.7, platforms=["Google Trends", "Bluesky"],
        )]
        card, fallback = g.build_card(datetime.datetime(2026, 12, 18, 12, 0), cn, intl)
        self.assertEqual(g.CARD_LINE_WIDTH, 80)
        self.assertNotIn("width_mode", card["config"])
        for element in card["body"]["elements"]:
            for line in element["content"].splitlines()[1:]:
                visible = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line)
                self.assertLessEqual(g._visual_width(visible), g.CARD_LINE_WIDTH)
                self.assertNotIn("来源", visible)
                self.assertNotIn("—", visible)
                self.assertNotIn("Google Trends", visible)
                self.assertNotIn("Bluesky", visible)
                self.assertRegex(visible, r" · (社会民生|体育赛事)$")
        intl_line = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", card["body"]["elements"][1]["content"].splitlines()[1])
        self.assertIn("eng vs sa（英格兰 vs 南非·板球测试赛） · 体育赛事", intl_line)
        for line in fallback.splitlines():
            if line.strip()[:1].isdigit():
                self.assertLessEqual(g._visual_width(line), g.CARD_LINE_WIDTH)
                self.assertRegex(line, r" · (社会民生|体育赛事)$")

    def test_long_title_keeps_category_on_single_line(self):
        long_title = "某地发布新规加强管理" * 8
        cluster = g.Cluster(
            items=[make_item("微博", title=long_title, url="https://example.com/1")],
            title=long_title, category="社会民生", region="cn", score=80, rel=0.8,
            platforms=["微博"],
        )
        card, fallback = g.build_card(
            datetime.datetime(2026, 12, 18, 12, 0), [cluster],
            [g.Cluster(items=[make_item("X", "intl", 1, "Some long overseas topic", "https://x.com/1")],
                       title="Some long overseas topic", title_zh="某个很长的海外话题标题" * 4,
                       category="国际局势", region="intl", score=70, rel=0.7, platforms=["X"])],
        )
        lines = [line for element in card["body"]["elements"]
                 for line in element["content"].splitlines()[1:]]
        for line in lines:
            visible = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line)
            self.assertLessEqual(g._visual_width(visible), g.CARD_LINE_WIDTH)
        self.assertTrue(lines[0].endswith(" · 社会民生"))
        self.assertTrue(lines[1].endswith(" · 国际局势"))
        for line in fallback.splitlines():
            if line.strip()[:1].isdigit():
                self.assertLessEqual(g._visual_width(line), g.CARD_LINE_WIDTH)
                self.assertRegex(line, r" · (社会民生|国际局势)$")

    def test_card_title_long_english_keeps_chinese(self):
        title = "Stick Renewed For Season 3 At Apple TV; Owen Wilson Returns For More Golf Comedy"
        cluster = g.Cluster(
            items=[make_item("Bluesky", "intl", 1, title, "https://bsky.app/x")],
            title=title, title_zh="《棍子》续订第三季，欧文·威尔逊回归高尔夫喜剧",
            context="The comedy series returns for a third season.",
            context_zh="这部喜剧剧集将回归第三季。",
            context_kind="bluesky", category="娱乐影视", platforms=["Bluesky"],
        )
        for limit in (84, 76, 48):
            out = g._card_title(cluster, limit)
            self.assertLessEqual(g._visual_width(out), limit)
            self.assertEqual(out.count("（"), out.count("）"))
            self.assertTrue(g._has_cjk(out))

    def test_x_label_only_for_x_titles(self):
        non_x = g.Cluster(
            items=[make_item("Google Trends", "intl", 1, "#Climate", "https://g.co")],
            title="#Climate", title_zh="#气候", category="新兴趋势", platforms=["Google Trends"],
        )
        self.assertNotIn("X 美国趋势话题", g.display_title(non_x))
        self.assertIn("#气候", g.display_title(non_x))
        x = g.Cluster(
            items=[make_item("X", "intl", 1, "#Unknown", "https://x.com")],
            title="#Unknown", category="新兴趋势", platforms=["X"],
        )
        self.assertIn("X 美国趋势话题", g.display_title(x))
        self.assertFalse(g._should_translate_title(x))

    def test_x_capitalized_single_word_not_cryptic(self):
        self.assertFalse(g._is_cryptic_trend("Apple"))
        self.assertFalse(g._is_cryptic_trend("Christmas"))
        self.assertTrue(g._is_cryptic_trend("ethan"))
        cluster = g.Cluster(
            items=[make_item("X", "intl", 1, "Apple", "https://x.com")],
            title="Apple", title_zh="苹果", category="AI与科技", platforms=["X"],
        )
        self.assertTrue(g._should_translate_title(cluster))
        self.assertIn("苹果", g.display_title(cluster))


class TestSelection(unittest.TestCase):
    def test_near_duplicate_skipped(self):
        def cluster(title, score, category="社会民生"):
            return g.Cluster(items=[make_item(title=title)], title=title, category=category,
                             region="cn", score=score, rel=score / 100.0)

        clusters = [
            cluster("测试事件进展", 90),
            cluster("测试事件进展", 80),
            cluster("另一个事件", 70),
        ]
        picked = g.select_top(clusters, "cn", limit=15, per_category=4)
        self.assertEqual([c.title for c in picked], ["测试事件进展", "另一个事件"])

    def test_category_cap_four(self):
        platforms = ["微博", "百度", "抖音", "快手", "知乎", "今日头条"]
        clusters = [
            g.Cluster(items=[make_item(title="同类%d" % i)], title="同类%d" % i, category="社会民生",
                      region="cn", score=100 - i, rel=0.9, platforms=[platforms[i]])
            for i in range(6)
        ]
        picked = g.select_top(clusters, "cn", limit=10, per_category=4, per_platform=10)
        self.assertEqual(len(picked), 4)

    def test_default_platform_cap_three(self):
        categories = ["国际局势", "娱乐影视", "AI与科技", "财经商业"]
        clusters = [
            g.Cluster(items=[make_item("Bluesky", "intl", 1, "话题%d" % i, "https://bsky.app/x")],
                      title="话题%d" % i, category=categories[i], region="intl", score=100 - i,
                      rel=0.9, platforms=["Bluesky"])
            for i in range(4)
        ]
        picked = g.select_top(clusters, "intl", limit=10, per_category=4)
        self.assertEqual(len(picked), 3)

    def test_same_platform_cap(self):
        def cluster(title, score, platform="Bluesky"):
            return g.Cluster(
                items=[make_item(platform, "intl", 1, title, "https://bsky.app/x")],
                title=title, category="国际局势", region="intl", score=score,
                rel=score / 100.0, platforms=[platform],
            )

        clusters = [cluster("事件A", 90), cluster("事件B", 80), cluster("事件C", 70)]
        picked = g.select_top(clusters, "intl", limit=15, per_category=4, per_platform=2)
        self.assertEqual([c.title for c in picked], ["事件A", "事件B"])

        x_clusters = [cluster("X事件A", 90, "X"), cluster("X事件B", 80, "X"), cluster("X事件C", 70, "X")]
        x_picked = g.select_top(x_clusters, "intl", limit=15, per_category=4)
        self.assertEqual([c.title for c in x_picked], ["X事件A", "X事件B"])

    def test_cross_category_near_duplicate_skipped(self):
        def cluster(title, score, category):
            return g.Cluster(
                items=[make_item(title=title)], title=title, category=category,
                region="cn", score=score, rel=score / 100.0, platforms=[],
            )

        picked = g.select_top([cluster("同一事件", 90, "国际局势"), cluster("同一事件", 80, "社会民生")],
                              "cn", limit=15, per_category=4)
        self.assertEqual(len(picked), 1)


class TestHistoryState(unittest.TestCase):
    def test_append_history_keeps_four_snapshots_and_replaces_today(self):
        daily = {"last_sent_date": "2026-12-15", "snapshot": [{"n": "old", "rel": 0.5}]}
        h1 = g._append_history(daily, "2026-12-16", [{"n": "new", "rel": 0.6}])
        self.assertEqual([e["date"] for e in h1], ["2026-12-15", "2026-12-16"])

        daily.update({"last_sent_date": "2026-12-16", "snapshot": h1[-1]["rows"], "history": h1})
        h2 = g._append_history(daily, "2026-12-17", [{"n": "n2", "rel": 0.7}])
        daily.update({"last_sent_date": "2026-12-17", "snapshot": h2[-1]["rows"], "history": h2})
        h3 = g._append_history(daily, "2026-12-18", [{"n": "n3", "rel": 0.8}])
        self.assertEqual([e["date"] for e in h3], ["2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"])

        daily["history"] = h3
        h4 = g._append_history(daily, "2026-12-18", [{"n": "n3b", "rel": 0.9}])
        self.assertEqual([e["date"] for e in h4], ["2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"])
        self.assertEqual(h4[-1]["rows"], [{"n": "n3b", "rel": 0.9}])

        daily.update({"last_sent_date": "2026-12-18", "snapshot": h4[-1]["rows"], "history": h4})
        h5 = g._append_history(daily, "2026-12-19", [{"n": "n4", "rel": 1.0}])
        self.assertEqual([e["date"] for e in h5], ["2026-12-16", "2026-12-17", "2026-12-18", "2026-12-19"])

    def test_normalize_history(self):
        legacy = g._normalize_history([{"n": "a", "rel": 0.5}])
        self.assertEqual(legacy, [{"date": "", "rows": [{"n": "a", "rel": 0.5}]}])
        wrapped = g._normalize_history([{"date": "2026-12-17", "rows": [{"n": "a", "rel": 0.5}]}])
        self.assertEqual(wrapped[0]["date"], "2026-12-17")

    def test_history_before_today_excludes_today(self):
        daily = {"last_sent_date": "2026-12-18", "history": [
            {"date": "2026-12-18", "rows": [{"n": "today"}]},
            {"date": "2026-12-16", "rows": [{"n": "d16"}]},
            {"date": "2026-12-17", "rows": [{"n": "d17"}]},
        ]}
        history = g._history_before_today(daily, "2026-12-18")
        self.assertEqual([entry["date"] for entry in history], ["2026-12-16", "2026-12-17"])

        legacy_today = {"last_sent_date": "2026-12-18", "snapshot": [{"n": "old"}]}
        self.assertEqual(g._history_before_today(legacy_today, "2026-12-18"), [])
        legacy_prev = g._history_before_today(legacy_today, "2026-12-19")
        self.assertEqual([entry["date"] for entry in legacy_prev], ["2026-12-18"])

    def test_malformed_history_rows_are_ignored(self):
        normalized = g._normalize_history([None, {"rows": [None, {"n": "a"}]}])
        self.assertEqual(normalized, [{"date": "", "rows": [{"n": "a"}]}])


class TestCollectorsOffline(unittest.TestCase):
    def test_tieba_parse_and_fallback_link(self):
        payload = {
            "data": {"bang_topic": {"topic_list": [
                {"idx_num": 2, "topic_name": "海贼王1202话", "topic_desc": "动画讨论",
                 "discuss_num": 98765, "topic_url": "", "topic_id": 22},
                {"idx_num": 1, "topic_name": "快手被罚4.17亿元", "topic_desc": "罚款",
                 "discuss_num": 43210, "topic_url": "https://tieba.baidu.com/x?a=1&amp;b=2", "topic_id": 11},
            ]}}
        }
        with patch.object(g, "_http_text", return_value=json.dumps(payload, ensure_ascii=False)):
            result = g.collect_tieba()
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(result.items), 2)
        first, second = result.items
        self.assertEqual(first.rank, 1)
        self.assertEqual(first.title, "快手被罚4.17亿元")
        self.assertEqual(first.category, "财经商业")
        self.assertEqual(first.url, "https://tieba.baidu.com/x?a=1&b=2")
        self.assertEqual(first.hot, 43210)
        self.assertEqual(second.category, "游戏动漫")
        self.assertIn("topic_id=22", second.url)

    def test_bluesky_primary_path(self):
        payload = {"trends": [{
            "displayName": "Test topic", "description": "A description",
            "postCount": 123, "category": "business", "link": "/profile/x/feed/1",
        }]}
        with patch.object(g, "_http_text", return_value=json.dumps(payload)):
            result = g.collect_bluesky()
        self.assertEqual(result.status, "partial")
        item = result.items[0]
        self.assertEqual(item.platform, "Bluesky")
        self.assertEqual(item.hot, 123)
        self.assertEqual(item.category, "财经商业")
        self.assertEqual(item.url, "https://bsky.app/profile/x/feed/1")
        self.assertEqual(item.context, "A description")

    def test_bluesky_fallback_path(self):
        topics = [
            {"displayName": "Burnham's House of Lords plan", "description": "UK policy",
             "link": "/profile/x/feed/0"}
        ] + [
            {"displayName": "Topic %d" % i, "description": "Description %d" % i,
             "link": "/profile/x/feed/%d" % i}
            for i in range(1, 8)
        ]

        def fake_http(url, *args, **kwargs):
            if "getTrends" in url:
                raise RuntimeError("forced primary failure")
            return json.dumps({"topics": topics})

        with patch.object(g, "_http_text", side_effect=fake_http):
            result = g.collect_bluesky()
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(result.items), 8)
        self.assertIn("getTrendingTopics", result.url)
        self.assertEqual(result.items[0].platform, "Bluesky")
        self.assertIsNone(result.items[0].hot)
        self.assertEqual(result.items[0].category, "国际局势")
        self.assertEqual(result.items[0].url, "https://bsky.app/profile/x/feed/0")

    def test_producthunt_category_uses_title_and_tagline(self):
        xml = """<feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>AI code review tool</title><link href="https://www.producthunt.com/posts/ai-review"/>
<content type="html">&lt;p&gt;AI code review helper for developers. &lt;a href="https://x"&gt;Discussion&lt;/a&gt;&lt;/p&gt;</content>
<updated>2026-12-18T00:00:00Z</updated></entry>
<entry><title>Cozy notebook</title><link href="https://www.producthunt.com/posts/notebook"/>
<content type="html">&lt;p&gt;A paper notebook for daily notes. &lt;a href="https://x"&gt;Discussion&lt;/a&gt;&lt;/p&gt;</content>
<updated>2026-12-18T00:00:00Z</updated></entry>
</feed>"""
        with patch.object(g, "_http_text", return_value=xml):
            result = g.collect_producthunt()
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.items[0].category, "AI与科技")
        self.assertEqual(result.items[1].category, "消费与生活方式")

    def test_gtrends_category_uses_news_title_and_url_slug(self):
        xml = """<rss xmlns:ht="https://trends.google.com/trending/rss" version="2.0"><channel>
<item><title>florence pugh</title><ht:approx_traffic>100+</ht:approx_traffic>
<news_item><news_item_title>5 Years Later, Florence Pugh’s 133-Minute Adventure</news_item_title>
<news_item_url>https://collider.com/florence-pugh-dune-black-widow-thriller-streaming/</news_item_url></news_item>
</item></channel></rss>"""
        with patch.object(g, "_http_text", return_value=xml):
            result = g.collect_gtrends()
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(result.items), 1)
        self.assertEqual(result.items[0].category, "娱乐影视")
        self.assertIn("collider.com", result.items[0].url)
        self.assertEqual(result.items[0].context, "5 Years Later, Florence Pugh’s 133-Minute Adventure")


class TestTranslation(unittest.TestCase):
    def test_cache_hit_moves_to_end_without_network(self):
        cache = {"a": "甲", "b": "乙"}
        with patch.object(g, "fetch_text") as mock_fetch:
            self.assertEqual(g.translate_text("a", cache), "甲")
            mock_fetch.assert_not_called()
        self.assertEqual(list(cache.keys()), ["b", "a"])

    def test_circuit_breaker_stops_after_three_failures(self):
        clusters = []
        for i in range(8):
            item = make_item("Bluesky", "intl", i + 1, "English topic %d" % i,
                             "https://bsky.app/x", context="Some English background", context_kind="bluesky")
            clusters.append(g.Cluster(items=[item], title="English topic %d" % i,
                                      context="Some English background", context_kind="bluesky",
                                      category="新兴趋势", platforms=["Bluesky"]))
        with patch.object(g, "_translation_enabled", return_value=True), \
             patch.object(g, "fetch_text", side_effect=RuntimeError("down")) as mock_fetch, \
             patch.object(g.time, "sleep") as mock_sleep:
            trans = g.translate_clusters(clusters, {})
        self.assertEqual(mock_fetch.call_count, 12)
        self.assertEqual(mock_sleep.call_count, 6)
        self.assertEqual(trans["title_total"], 8)
        self.assertEqual(trans["title_ok"], 0)
        self.assertEqual(trans["context_total"], 8)
        self.assertEqual(trans["context_ok"], 0)
        self.assertFalse(any(c.title_zh or c.context_zh for c in clusters))

    def test_trim_cache_keeps_most_recent_400(self):
        cache = {str(i): "译文%d" % i for i in range(405)}
        trimmed = g._trim_cache(cache)
        self.assertEqual(len(trimmed), 400)
        self.assertNotIn("0", trimmed)
        self.assertIn("404", trimmed)

    def test_disabled_translation_makes_no_requests(self):
        cluster = g.Cluster(
            items=[make_item("Bluesky", "intl", 1, "English topic", "https://bsky.app/x")],
            title="English topic", category="新兴趋势", platforms=["Bluesky"],
        )
        with patch.object(g, "_translation_enabled", return_value=False), \
             patch.object(g, "fetch_text") as mock_fetch:
            result = g.translate_clusters([cluster], {})
        mock_fetch.assert_not_called()
        self.assertEqual(result["title_total"], 0)
        self.assertEqual(result["context_total"], 0)


class TestRunIntegration(unittest.TestCase):
    def test_send_updates_history_and_source_status(self):
        legacy = {"hotdaily": {
            "last_sent_date": "2026-12-18",
            "snapshot": [{"t": "旧事件", "n": g._norm_title("旧事件"), "rel": 0.5, "score": 50, "region": "cn"}],
        }}
        result = g.SourceResult("微博", "ok", [
            make_item("微博", title="今日事件", url="https://example.com/today", hot=100)
        ])
        with patch.object(g, "collect_all", return_value=[result]), \
             patch.object(g, "now_beijing", return_value=datetime.datetime(2026, 12, 19, 12, 0)), \
             patch.object(g, "translate_clusters", return_value={
                 "title_ok": 0, "title_total": 0, "context_ok": 0, "context_total": 0
             }), \
             patch.object(g.state, "load", return_value=legacy), \
             patch.object(g.state, "save") as mock_save, \
             patch.object(g.feishu, "send_card") as mock_send:
            rc = g._run(dry_run=False, force=False)
        self.assertEqual(rc, 0)
        mock_send.assert_called_once()
        mock_save.assert_called_once()
        daily = mock_save.call_args[0][0]["hotdaily"]
        self.assertEqual(daily["last_sent_date"], "2026-12-19")
        self.assertEqual([entry["date"] for entry in daily["history"]], ["2026-12-18", "2026-12-19"])
        self.assertEqual(len(daily["snapshot"]), 1)
        self.assertEqual(daily["last_sources"], {"微博": "ok"})
        self.assertEqual(daily["last_failed_sources"], [])

    def test_oversized_card_falls_back_to_text(self):
        legacy = {"hotdaily": {"last_sent_date": "2026-12-18", "snapshot": []}}
        result = g.SourceResult("微博", "ok", [
            make_item("微博", title="今日事件", url="https://example.com/today", hot=100)
        ])
        with patch.object(g, "collect_all", return_value=[result]), \
             patch.object(g, "now_beijing", return_value=datetime.datetime(2026, 12, 19, 12, 0)), \
             patch.object(g, "translate_clusters", return_value={
                 "title_ok": 0, "title_total": 0, "context_ok": 0, "context_total": 0
             }), \
             patch.object(g, "CARD_BYTES_LIMIT", 1), \
             patch.object(g.state, "load", return_value=legacy), \
             patch.object(g.state, "save"), \
             patch.object(g.feishu, "send_text") as mock_text, \
             patch.object(g.feishu, "send_card") as mock_card:
            rc = g._run(dry_run=False, force=False)
        self.assertEqual(rc, 0)
        mock_text.assert_called_once()
        mock_card.assert_not_called()


class TestSaveAndPrefilter(unittest.TestCase):
    def test_save_daily_preserves_other_state_keys(self):
        store = {"reminder": {"x": 1}, "hotdaily": {"old": True}}
        def load():
            return json.loads(json.dumps(store))
        def save(data):
            store.clear()
            store.update(json.loads(json.dumps(data)))
        with patch.object(g.state, "locked", side_effect=lambda: contextlib.nullcontext()), \
             patch.object(g.state, "load", side_effect=load), \
             patch.object(g.state, "save", side_effect=save):
            g._save_daily({"last_sent_date": "2026-12-24"})
        self.assertEqual(store["reminder"], {"x": 1})
        self.assertEqual(store["hotdaily"], {"last_sent_date": "2026-12-24"})

    def test_unrelated_titles_stay_in_separate_clusters(self):
        items = [
            g.Item("微博", "cn", 1, "苹果发布新款手机", "https://a", hot=100, category="AI与科技"),
            g.Item("知乎", "cn", 2, "地震救援最新进展", "https://b", hot=90, category="突发事件"),
        ]
        for item in items:
            item.rel = 1.0
        clusters = g.build_clusters(items)
        self.assertEqual(len(clusters), 2)


if __name__ == "__main__":
    unittest.main()
