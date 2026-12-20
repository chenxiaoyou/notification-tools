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
        self.assertEqual(header["title"]["content"], "北邮人论坛十大热门话题")
        self.assertEqual(header["icon"]["token"], "larkcommunity_colorful")
        self.assertEqual(header["subtitle"]["content"], "12-20 周日 · 11:00 推送")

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


if __name__ == "__main__":
    unittest.main()
