"""normalize-doc 规则测试：全角转半角、间距、行内代码与 payload 规范化。"""
from __future__ import annotations

import unittest

from notifier.textnorm import normalize_payload, normalize_plain_text, normalize_text


class TestNormalizeText(unittest.TestCase):
    def test_fullwidth_and_punctuation_examples(self):
        cases = [
            (
                "He said：「Okay！Try again？」Then he continued。",
                'He said: " Okay! Try again? " Then he continued.',
            ),
            (
                "However,from a personal long term life planning perspective",
                "However, from a personal long term life planning perspective",
            ),
            (
                "Use ＧＰＴ５ to write ３ articles，taking １０ minutes。",
                "Use GPT5 to write 3 articles, taking 10 minutes.",
            ),
            (
                "Version ２ supports Python３.１２，progress is ５０%，price is ￥９９。",
                "Version 2 supports Python3.12, progress is 50%, price is ¥99.",
            ),
            (
                "Chinese（ＡＢＣ１２３）test。",
                "Chinese( ABC123) test.",
            ),
            (
                "“单向依赖”允许上层直接复用更底层的通用能力",
                '"单向依赖"允许上层直接复用更底层的通用能力',
            ),
            (
                "架构原则：“单向依赖”，上层模块直接复用更底层的通用能力。",
                '架构原则: "单向依赖", 上层模块直接复用更底层的通用能力.',
            ),
            (
                "这是一段普通中文，温度是25度。",
                "这是一段普通中文, 温度是 25 度.",
            ),
            (
                "**Task05 保 2 冲 3 策略**:官方 Task05 评审要求任选 1–2 章,本计划按 4 天冲刺全部 3 章排期,同时",
                "**Task05 保 2 冲 3 策略**: 官方 Task05 评审要求任选 1–2 章, 本计划按 4 天冲刺全部 3 章排期, 同时",
            ),
            (
                "先执行brew install ffmpeg，进度到达50%后开始转码。",
                "先执行 `brew install ffmpeg`, 进度到达 50% 后开始转码.",
            ),
        ]
        for raw, expected in cases:
            self.assertEqual(normalize_text(raw), expected)

    def test_technical_terms_and_protected_spans(self):
        out = normalize_text("调用kimi code和GLM-5.4接口，见https://example.com/a?x=1&y=2。")
        self.assertIn("`kimi code`", out)
        self.assertIn("`GLM-5.4`", out)
        self.assertIn("调用 `kimi code` 和 `GLM-5.4` 接口, 见 https://example.com/a?x=1&y=2.", out.replace("kimi code", "kimi code"))
        self.assertIn("https://example.com/a?x=1&y=2", out)

    def test_markdown_and_html_tags_preserved(self):
        raw = "**<font color='orange'>官方公告</font>**\n- 额度调整，速度变快了。"
        out = normalize_text(raw)
        self.assertIn("<font color='orange'>官方公告</font>", out)
        self.assertIn("**<font color='orange'>官方公告</font>**", out)
        self.assertIn("- 额度调整, 速度变快了.", out)

    def test_bold_titles_keep_plain_terms(self):
        self.assertEqual(normalize_text("**Kimi Code**"), "**Kimi Code**")
        self.assertEqual(normalize_text("**GLM Coding**"), "**GLM Coding**")
        self.assertEqual(normalize_text("**StepFun**"), "**StepFun**")
        self.assertEqual(normalize_text("**Kimi Code** 更新"), "**Kimi Code** 更新")
        self.assertEqual(normalize_text("**标题** 普通 Kimi"), "**标题** 普通 `Kimi`")

    def test_existing_inline_code_untouched(self):
        raw = "运行 `./run.sh groupdigest --dry-run`，然后看日志。"
        out = normalize_text(raw)
        self.assertIn("`./run.sh groupdigest --dry-run`", out)
        self.assertEqual(out, "运行 `./run.sh groupdigest --dry-run`, 然后看日志.")

    def test_normalize_payload_only_touches_text_fields(self):
        payload = {
            "msg_type": "interactive",
            "card": {
                "header": {"title": {"tag": "plain_text", "content": "AI热点榜，每日更新。"}},
                "body": {"elements": [{"tag": "markdown", "content": "**官方公告**:ok"}, {"tag": "link", "url": "https://example.com/a?x=1"}]},
                "template": "turquoise",
            },
        }
        out = normalize_payload(payload)
        self.assertEqual(out["card"]["header"]["title"]["content"], "AI 热点榜, 每日更新.")
        self.assertEqual(out["card"]["body"]["elements"][0]["content"], "**官方公告**: ok")
        self.assertEqual(out["card"]["body"]["elements"][1]["url"], "https://example.com/a?x=1")
        self.assertEqual(out["card"]["template"], "turquoise")
        self.assertEqual(payload["card"]["header"]["title"]["content"], "AI热点榜，每日更新。")


class TestNormalizationRegressions(unittest.TestCase):
    """回归：时间、点文件、plain_text 标题与书名号不能再被误伤。"""

    def test_times_are_not_split(self):
        self.assertEqual(normalize_text("本次时段：7:30–8:00 跑步 5km"), "本次时段: 7:30–8:00 跑步 5km")
        self.assertEqual(normalize_text("时间 12:00 至 13:00"), "时间 12:00 至 13:00")
        self.assertEqual(normalize_text("12:00:05 开始"), "12:00:05 开始")
        self.assertEqual(normalize_plain_text("7:30 跑步"), "7:30 跑步")

    def test_dotfiles_paths_and_book_titles(self):
        self.assertEqual(normalize_text("请配置 .env 文件"), "请配置 `.env` 文件")
        self.assertEqual(normalize_plain_text("请配置 .env 文件"), "请配置 .env 文件")
        self.assertEqual(normalize_text("—— 荀子《劝学》"), "—— 荀子《劝学》")
        self.assertEqual(normalize_text("运行 ./run.sh groupdigest --dry-run"),
                         "运行 `./run.sh` groupdigest `--dry-run`")
        self.assertEqual(normalize_plain_text("运行 ./run.sh groupdigest"), "运行 ./run.sh groupdigest")

    def test_plain_text_headers_and_post_text_have_no_backticks(self):
        payload = {
            "msg_type": "interactive",
            "card": {
                "header": {
                    "title": {"tag": "plain_text", "content": "BYR 十大 · 12-24 周四"},
                    "subtitle": {"tag": "plain_text", "content": "7:30–8:00"},
                },
                "body": {"elements": [
                    {"tag": "markdown", "content": "**BYR 十大**"},
                    {"tag": "markdown", "content": "请配置 .env 文件"},
                ]},
            },
        }
        out = normalize_payload(payload)
        self.assertEqual(out["card"]["header"]["title"]["content"], "BYR 十大 · 12-24 周四")
        self.assertEqual(out["card"]["header"]["subtitle"]["content"], "7:30–8:00")
        self.assertEqual(out["card"]["body"]["elements"][0]["content"], "**BYR 十大**")
        self.assertEqual(out["card"]["body"]["elements"][1]["content"], "请配置 `.env` 文件")

        text_msg = normalize_payload({"msg_type": "text", "content": {"text": "运行 ./run.sh 并配置 .env"}})
        self.assertEqual(text_msg["content"]["text"], "运行 ./run.sh 并配置 .env")

        post = normalize_payload({"msg_type": "post", "content": {"post": {"zh_cn": {
            "title": "BYR 十大",
            "content": [[{"tag": "a", "text": "BYR 十大", "href": "https://example.com"}]],
        }}}})
        self.assertEqual(post["content"]["post"]["zh_cn"]["title"], "BYR 十大")
        self.assertEqual(post["content"]["post"]["zh_cn"]["content"][0][0]["text"], "BYR 十大")


class TestEdgeTokens(unittest.TestCase):
    def test_other_dotfiles_ratios_and_windows_paths(self):
        self.assertEqual(normalize_text(".state.json"), "`.state.json`")
        self.assertEqual(normalize_text("请检查 .gitignore 与 .env.local"), "请检查 `.gitignore` 与 `.env.local`")
        self.assertEqual(normalize_plain_text("请检查 .gitignore 与 .env.local"), "请检查 .gitignore 与 .env.local")
        self.assertEqual(normalize_text("1:1 比例"), "1:1 比例")
        self.assertEqual(normalize_plain_text("1:1 比例"), "1:1 比例")
        self.assertEqual(normalize_text("第1:2章"), "第 1:2 章")
        self.assertEqual(normalize_text(r"C:\Users\a"), r"C:\Users\a")
        self.assertNotIn("`Next`", normalize_text("见).Next"))


class TestReminderCardNormalization(unittest.TestCase):
    def test_reminder_card_keeps_times_and_plain_title(self):
        from datetime import datetime
        from notifier import reminder
        from notifier.config import BEIJING
        now = datetime(2026, 12, 24, 8, 0, tzinfo=BEIJING)
        card, _fallback, _subtitle = reminder.build_start(
            now, 1, reminder.choose_flavor(reminder.slot_at(now), {}))
        out = normalize_payload({"msg_type": "interactive", "card": card})
        self.assertNotIn("`", out["card"]["header"]["title"]["content"])
        self.assertEqual(out["card"]["header"]["subtitle"]["content"].split(" · ")[1], "8:00–12:00")
        self.assertTrue(out["card"]["body"]["elements"][0]["content"].startswith("本次时段: 8:00–12:00"))


class TestAllCardBuildersNormalized(unittest.TestCase):
    """契约测试：所有卡片构建器在发送前规范化后不拆时间、不在纯文本字段插入反引号。"""

    def test_all_card_payloads_after_normalize_payload(self):
        import json
        import re
        from datetime import datetime, date
        from notifier import byr_hot, aihot_hot, stocks, groupdigest, groupwatch, globalhot, reminder
        from notifier.config import BEIJING
        now = datetime(2026, 12, 24, 11, 0, tzinfo=BEIJING)
        payloads = [
            ("byr", byr_hot.build_card([{"title": "测试标题 BYR", "link": "https://bbs.byr.cn/x",
                                         "excerpt": "摘要 7:30 开始", "replies": [(6, "热评 .env")],
                                         "reply_count": 5}], now)),
            ("aihot", aihot_hot.build_card([{"title": "AI 热点", "link": "https://aihot.news/x",
                                             "digest": "12:00 发布"}], now)),
        ]
        st_items = stocks.build_items({n: stocks.weekly_summary([]) for n in [s.name for s in stocks.STOCKS]})
        for item in st_items:
            item.update({"has_data": True, "week_start": "2026-12-21", "last_date": "2026-12-25",
                         "change": 1.2, "pct_series": [1.2], "trend": "本周上涨", "up_days": 1, "down_days": 0})
        payloads.append(("stocks", stocks.build_card(
            st_items, {"summary": "概览 7:30", "reasons": [{"name": "谷歌", "text": "原因"}]},
            now, date(2026, 12, 21), date(2026, 12, 25))))
        results = [{"index": 0, "name": "Kimi Code", "title": "群", "count": 10, "error": "", "note": "",
                    "official": [{"text": "公告"}], "announcements": ["公告摘要"], "points": ["要点 BYR 7:30"]}]
        payloads.append(("groupdigest", groupdigest.build_card(results, now, now, ["今日必看 1"])))
        card, _ = groupwatch.build_card([{"group": "Kimi Code", "time": "12-24 11:00", "sender": "张三",
                                          "content": "重置 .env", "keywords": ["重置"]}], now, extra=2)
        payloads.append(("groupwatch", {"msg_type": "interactive", "card": card}))
        hot_card, _ = globalhot.build_card(now, [], [])
        payloads.append(("globalhot", {"msg_type": "interactive", "card": hot_card}))
        rcard, _, _ = reminder.build_end(now)
        payloads.append(("reminder", {"msg_type": "interactive", "card": rcard}))
        for name, payload in payloads:
            out = normalize_payload(payload)
            text = json.dumps(out, ensure_ascii=False)
            self.assertIsNone(re.search(r"\d:\s+\d\d", text), name)

            def walk(node):
                if isinstance(node, dict):
                    value = node.get("content", node.get("text", ""))
                    if node.get("tag") in ("plain_text", "text", "a"):
                        self.assertNotIn("`", str(value), name)
                    for child in node.values():
                        walk(child)
                elif isinstance(node, list):
                    for child in node:
                        walk(child)

            walk(out)


if __name__ == "__main__":
    unittest.main()
