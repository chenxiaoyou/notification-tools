"""离线回归测试：不访问网络、不读写 .state.json。"""

from __future__ import annotations

import contextlib
import datetime
import io
import json
import unittest
from unittest.mock import DEFAULT, patch

from notifier import byr_hot as b

ELEVEN = datetime.datetime(2026, 12, 20, 11, 0)
RSS = (
    '<?xml version="1.0" encoding="gb2312"?>\n'
    "<rss version=\"2.0\"><channel>\n"
    "<item><title>测试话题</title><link>https://bbs.byr.cn/article/PIE/100</link>\n"
    "<description><![CDATA[发信站: 北邮人论坛 (Sun Dec 20 11:00:00 2026), 站内<br><br>"
    "正文第一行<br>--<br>]]></description></item>\n"
    "</channel></rss>"
).encode("gb18030")
EMPTY_RSS = b'<?xml version="1.0" encoding="utf-8"?><rss><channel></channel></rss>'


def offline(send=DEFAULT):
    """把联网、取热评和发送全部打桩；send 是 feishu.send_payload 的替身，默认是 MagicMock。"""
    stack = contextlib.ExitStack()
    mocks = {
        "http_get": stack.enter_context(patch.object(b, "http_get", return_value=RSS)),
        "enrich": stack.enter_context(patch.object(b, "enrich_topics")),
        "send": stack.enter_context(patch.object(b.feishu, "send_payload", send)),
    }
    stack.enter_context(patch.object(b, "now_beijing", return_value=ELEVEN))
    return stack, mocks


class TestRun(unittest.TestCase):
    def test_dry_run_prints_preview_and_sends_nothing(self):
        stack, m = offline()
        with stack, contextlib.redirect_stdout(io.StringIO()) as out:
            rc = b.run(dry_run=True)
        self.assertEqual(rc, 0)
        m["send"].assert_not_called()
        m["http_get"].assert_called_once_with(b.FEED_URL)
        self.assertIn("测试话题", out.getvalue())
        self.assertNotIn("数据来源", out.getvalue())

    def test_sends_one_interactive_card_with_header_icon(self):
        sent = []
        stack, _ = offline(send=sent.append)
        with stack:
            rc = b.run()
        self.assertEqual(rc, 0)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["msg_type"], "interactive")
        header = sent[0]["card"]["header"]
        self.assertEqual(header["title"]["content"], "BYR 十大 · 12-20 周日")
        self.assertEqual(header["icon"]["token"], "larkcommunity_colorful")
        self.assertNotIn("subtitle", header)

    def test_rejected_card_falls_back_to_rich_text_post(self):
        sent = []

        def flaky(payload):
            if payload["msg_type"] == "interactive":
                raise b.feishu.FeishuError("飞书拒绝了消息")
            sent.append(payload)

        stack, _ = offline(send=flaky)
        with stack, contextlib.redirect_stderr(io.StringIO()):
            rc = b.run()
        self.assertEqual(rc, 0)
        self.assertEqual([p["msg_type"] for p in sent], ["post"])
        self.assertIn("测试话题", json.dumps(sent[0], ensure_ascii=False))

    def test_empty_feed_raises(self):
        stack, m = offline()
        m["http_get"].return_value = EMPTY_RSS
        with stack:
            with self.assertRaises(RuntimeError):
                b.run()
        m["send"].assert_not_called()

    def test_fetch_failure_propagates(self):
        stack, m = offline()
        m["http_get"].side_effect = RuntimeError("请求失败")
        with stack:
            with self.assertRaises(RuntimeError):
                b.run()
        m["send"].assert_not_called()


class TestCardStyle(unittest.TestCase):
    def sample_items(self):
        return [
            {
                "title": "测试话题",
                "link": "https://bbs.byr.cn/article/PIE/100",
                "excerpt": "这是摘要",
                "replies": [(12, "第一条热评"), (3, "第二条热评")],
                "reply_count": 25,
            },
            {
                "title": "无热评话题",
                "link": "https://bbs.byr.cn/article/PIE/101",
                "excerpt": "这是无热评摘要",
                "replies": [],
                "reply_count": 7,
            },
            {
                "title": "【重复标题】",
                "link": "https://bbs.byr.cn/article/PIE/102",
                "excerpt": "【重复标题】",
                "replies": [],
                "reply_count": None,
            },
        ]

    def topic_blocks(self, card):
        return [
            col["elements"][0]
            for row in card["body"]["elements"]
            for col in row["columns"]
        ]

    def test_two_column_rows_pair_topics_and_odd_last_in_own_row(self):
        card = b.build_card(self.sample_items(), ELEVEN)["card"]
        rows = card["body"]["elements"]
        self.assertEqual([len(row["columns"]) for row in rows], [2, 1])
        self.assertTrue(all(row["tag"] == "column_set" for row in rows))
        first, second, third = self.topic_blocks(card)
        self.assertIn("测试话题", first["elements"][0]["content"])
        self.assertIn("无热评话题", second["elements"][0]["content"])
        self.assertIn("【重复标题】", third["elements"][0]["content"])
        # 排名内联在标题行, 不再单独占 28px 列
        self.assertIn("<font color='orange'>1.</font>", first["elements"][0]["content"])
        self.assertIn("<font color='orange'>2.</font>", second["elements"][0]["content"])

    def test_title_excerpt_and_replies_are_layered(self):
        card = b.build_card(self.sample_items(), ELEVEN)["card"]
        first, second, third = self.topic_blocks(card)
        title, excerpt, replies = first["elements"]  # 有热评也保留摘要
        self.assertNotIn("text_size", title)  # 标题用正常字号, 避免卡片过长
        self.assertIn("测试话题", title["content"])
        self.assertIn('<text_tag color="neutral">25 回复</text_tag>', title["content"])
        self.assertNotIn("text_size", excerpt)
        self.assertIn("这是摘要", excerpt["content"])
        # 热评直接放在浅灰底小框里, 不再加「热评」标题
        self.assertEqual(replies["tag"], "interactive_container")
        self.assertEqual(replies["background_style"], "grey-50")
        self.assertEqual(
            [el["content"] for el in replies["elements"]],
            ["<font color='grey'>👍 12</font>  第一条热评"],  # 每条话题最多 1 条热评
        )
        # 无热评: 标题 + 摘要 (正常字号)
        second_content = second["elements"]
        self.assertEqual(len(second_content), 2)
        self.assertNotIn("text_size", second_content[1])
        self.assertIn("这是无热评摘要", second_content[1]["content"])
        # 摘要与标题重复时也省略摘要
        self.assertEqual(len(third["elements"]), 1)

    def test_compact_spacing_without_button_or_footer(self):
        card = b.build_card(self.sample_items(), ELEVEN)["card"]
        body = card["body"]
        self.assertEqual(body["vertical_spacing"], "4px")
        self.assertEqual(body["padding"], "8px 8px 12px 8px")
        rows = body["elements"]
        self.assertTrue(all(row["tag"] == "column_set" for row in rows))
        first = rows[0]["columns"][0]["elements"][0]
        self.assertEqual(first["padding"], "6px 8px 6px 8px")
        self.assertEqual(first["vertical_spacing"], "2px")
        self.assertEqual(first["elements"][2]["padding"], "4px 6px 4px 6px")

    def test_limits_keep_content_compact(self):
        self.assertLessEqual(b.EXCERPT_LEN, 20)
        self.assertLessEqual(b.REPLY_LEN, 20)
        self.assertLessEqual(b.MAX_REPLIES, 1)

    def test_top_three_ranks_highlighted_without_reply_boxes(self):
        items = [
            {
                "title": "话题 %d" % rank,
                "link": "https://bbs.byr.cn/article/PIE/%d" % rank,
                "excerpt": "",
                "replies": [],
                "reply_count": None,
            }
            for rank in range(1, 11)
        ]
        card = b.build_card(items, ELEVEN)["card"]
        rows = card["body"]["elements"]
        self.assertEqual(len(rows), 5)  # 10 条排成 5 行, 每行 2 栏
        self.assertTrue(all(len(row["columns"]) == 2 for row in rows))
        blocks = self.topic_blocks(card)
        title_lines = [block["elements"][0]["content"] for block in blocks]
        for rank in range(3):
            self.assertIn("<font color='orange'>%d.</font>" % (rank + 1), title_lines[rank])
        for rank in range(3, 10):
            self.assertIn("<font color='grey'>%d.</font>" % (rank + 1), title_lines[rank])
        self.assertTrue(all("text_size" not in block["elements"][0] for block in blocks))
        self.assertTrue(all(len(block["elements"]) == 1 for block in blocks))

    def test_worst_case_card_stays_under_feishu_limit(self):
        items = [
            {
                "title": "测" * 80,
                "link": "https://bbs.byr.cn/article/Talking/1234567890",
                "excerpt": "摘" * b.EXCERPT_LEN,
                "replies": [(9999, "评" * b.REPLY_LEN)] * b.MAX_REPLIES,
                "reply_count": 99999,
            }
            for _ in range(10)
        ]
        size = len(
            json.dumps(b.build_card(items, ELEVEN), ensure_ascii=False).encode("utf-8")
        )
        self.assertLess(size, 28000)


if __name__ == "__main__":
    unittest.main()
