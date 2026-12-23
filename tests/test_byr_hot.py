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

    def test_title_excerpt_and_replies_are_layered(self):
        card = b.build_card(self.sample_items(), ELEVEN)["card"]
        first, second, third = card["body"]["elements"][:3]
        title_col = first["elements"][0]["columns"][1]
        title, excerpt = title_col["elements"]  # 有热评也保留摘要
        self.assertNotIn("text_size", title)  # 标题用正常字号, 避免卡片过长
        self.assertIn("测试话题", title["content"])
        self.assertIn('<text_tag color="neutral">25 回复</text_tag>', title["content"])
        self.assertIn("这是摘要", excerpt["content"])
        # 热评直接放在浅灰底小框里, 不再加「热评」标题, 左缘与标题对齐
        replies = first["elements"][1]
        self.assertEqual(replies["tag"], "interactive_container")
        self.assertEqual(replies["background_style"], "grey-50")
        self.assertEqual(replies["margin"], "0px 0px 0px 36px")
        self.assertEqual(
            [el["content"] for el in replies["elements"]],
            [
                "<font color='grey'>👍 12</font>  第一条热评",
                "<font color='grey'>👍 3</font>  第二条热评",
            ],
        )
        # 摘要用正常字号
        second_content = second["elements"][0]["columns"][1]["elements"]
        self.assertEqual(len(second_content), 2)
        _, excerpt = second_content
        self.assertNotIn("text_size", excerpt)
        self.assertIn("这是无热评摘要", excerpt["content"])
        self.assertEqual(len(second["elements"]), 1)
        # 摘要与标题重复时也省略摘要
        self.assertEqual(len(third["elements"]), 1)
        self.assertEqual(len(third["elements"][0]["columns"][1]["elements"]), 1)

    def test_compact_spacing_and_footer_link_without_button(self):
        card = b.build_card(self.sample_items(), ELEVEN)["card"]
        body = card["body"]
        self.assertEqual(body["vertical_spacing"], "6px")
        first = body["elements"][0]
        self.assertEqual(first["padding"], "8px 8px 8px 8px")
        self.assertEqual(first["vertical_spacing"], "4px")
        self.assertEqual(first["elements"][1]["padding"], "6px 8px 6px 8px")
        self.assertTrue(all(el["tag"] != "button" for el in body["elements"]))
        footer = body["elements"][-1]
        self.assertEqual(footer["tag"], "markdown")
        self.assertIn("[来源 bbs.byr.cn](https://bbs.byr.cn/)", footer["content"])
        self.assertEqual(footer["text_size"], "notation")

    def test_limits_keep_content_compact(self):
        self.assertLessEqual(b.EXCERPT_LEN, 40)
        self.assertLessEqual(b.REPLY_LEN, 40)
        self.assertLessEqual(b.MAX_REPLIES, 2)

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
        blocks = b.build_card(items, ELEVEN)["card"]["body"]["elements"][:10]
        ranks = [
            block["elements"][0]["columns"][0]["elements"][0]["content"]
            for block in blocks
        ]
        self.assertTrue(all(
            "text_size" not in block["elements"][0]["columns"][0]["elements"][0]
            for block in blocks
        ))
        for rank in range(3):
            self.assertIn("orange", ranks[rank])
        for rank in range(3, 10):
            self.assertIn("grey", ranks[rank])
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
