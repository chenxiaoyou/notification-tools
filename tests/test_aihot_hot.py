"""离线回归测试：不访问网络、不读写 .state.json。"""

from __future__ import annotations

import contextlib
import datetime
import io
import json
import unittest
from unittest.mock import patch

from notifier import aihot_hot as a

NOW = datetime.datetime(2026, 12, 23, 11, 0)
STORY = "fa8510e6-c5d0-405a-b6a2-0640ff768777"


def hot_payload():
    rows = []
    for rank in range(1, 11):
        rows.append({
            "rank": rank,
            "storyPublicId": STORY if rank == 1 else f"story-{rank}",
            "title": f"热点话题 {rank}",
            "links": {
                "story": f"https://aihot.news/story/{rank}",
                "aihot": f"https://aihot.news/items/{rank}",
            },
        })
    return json.dumps({"count": len(rows), "items": rows}, ensure_ascii=False).encode()


def story_payload(digest="这是 AI 综述第一段。\n第二段不展示。"):
    return json.dumps({"story": {"digest": digest}}, ensure_ascii=False).encode()


def offline(send=None):
    calls = []

    def fake_get(url, *args, **kwargs):
        calls.append(url)
        if url == a.HOT_URL:
            return hot_payload()
        return story_payload()

    stack = contextlib.ExitStack()
    mocks = {
        "http_get": stack.enter_context(patch.object(a, "http_get", side_effect=fake_get)),
        "send": stack.enter_context(
            patch.object(a.feishu, "send_payload", send or (lambda payload: None))
        ),
        "calls": calls,
    }
    stack.enter_context(patch.object(a, "now_beijing", return_value=NOW))
    return stack, mocks


class TestRun(unittest.TestCase):
    def test_dry_run_prints_top5_and_fetches_only_five_stories(self):
        stack, m = offline()
        with stack, contextlib.redirect_stdout(io.StringIO()) as out:
            rc = a.run(dry_run=True)
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("热点话题 1", text)
        self.assertIn("热点话题 5", text)
        self.assertNotIn("热点话题 6", text)
        story_calls = [u for u in m["calls"] if "/stories/" in u]
        self.assertEqual(len(story_calls), 5)

    def test_sends_one_interactive_card(self):
        sent = []
        stack, _ = offline(send=sent.append)
        with stack:
            rc = a.run()
        self.assertEqual(rc, 0)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["msg_type"], "interactive")
        self.assertEqual(sent[0]["card"]["header"]["title"]["content"], "AI 热点榜 · 12-23 周三")
        blocks = sent[0]["card"]["body"]["elements"]
        self.assertEqual(len(blocks), 5)
        self.assertIn("热点话题 1", json.dumps(blocks[0], ensure_ascii=False))
        self.assertIn("这是 AI 综述第一段。", json.dumps(blocks[0], ensure_ascii=False))
        self.assertIn("https://aihot.news/story/1", json.dumps(blocks[0], ensure_ascii=False))

    def test_rejected_card_falls_back_to_rich_text_post(self):
        sent = []

        def flaky(payload):
            if payload["msg_type"] == "interactive":
                raise a.feishu.FeishuError("飞书拒绝了消息")
            sent.append(payload)

        stack, _ = offline(send=flaky)
        with stack, contextlib.redirect_stderr(io.StringIO()):
            rc = a.run()
        self.assertEqual(rc, 0)
        self.assertEqual([p["msg_type"] for p in sent], ["post"])
        dumped = json.dumps(sent[0], ensure_ascii=False)
        self.assertIn("热点话题 5", dumped)
        self.assertIn("数据来源: aihot.news", dumped)

    def test_empty_hot_list_raises(self):
        sent = []
        stack, m = offline(send=sent.append)
        m["http_get"].side_effect = lambda url, *a, **k: json.dumps({"items": []}).encode()
        with stack:
            with self.assertRaises(RuntimeError):
                a.run()
        self.assertEqual(sent, [])

    def test_digest_failure_keeps_title_only(self):
        sent = []
        stack, m = offline(send=sent.append)

        def fake_get(url, *args, **kwargs):
            if url == a.HOT_URL:
                return hot_payload()
            raise RuntimeError("超时")

        m["http_get"].side_effect = fake_get
        with stack, contextlib.redirect_stderr(io.StringIO()):
            rc = a.run()
        self.assertEqual(rc, 0)
        dumped = json.dumps(sent[0], ensure_ascii=False)
        self.assertIn("热点话题 1", dumped)
        self.assertNotIn("这是 AI 综述第一段。", dumped)


class TestParsing(unittest.TestCase):
    def test_parse_sorts_by_rank_and_takes_five(self):
        rows = [{"rank": 9, "title": "九", "links": {"story": "s9"}},
                {"rank": 2, "title": "二", "links": {"aihot": "i2"}},
                {"rank": 1, "title": "一", "links": {"story": "s1"}}]
        items = a.parse_hot(json.dumps({"items": rows}).encode())
        self.assertEqual([it["title"] for it in items], ["一", "二", "九"])
        self.assertEqual(items[1]["link"], "i2")

    def test_clean_digest_takes_first_paragraph_and_cuts(self):
        self.assertEqual(a.clean_digest("第一段  内容\n第二段"), "第一段 内容")
        self.assertEqual(a.clean_digest(""), "")
        long = a.clean_digest("长" * 200)
        self.assertEqual(len(long), a.DIGEST_LEN)
        self.assertTrue(long.endswith("…"))

    def test_bad_payload_raises(self):
        with self.assertRaises(RuntimeError):
            a.parse_hot(b"not json")


class TestCardStyle(unittest.TestCase):
    def test_top_three_ranked_orange_and_worst_case_size(self):
        items = [
            {
                "title": "标" * 80,
                "link": "https://aihot.news/story/" + "x" * 36,
                "story": "x",
                "digest": "摘" * a.DIGEST_LEN,
            }
            for _ in range(5)
        ]
        card = a.build_card(items, NOW)["card"]
        blocks = card["body"]["elements"]
        ranks = [
            block["elements"][0]["columns"][0]["elements"][0]["content"]
            for block in blocks
        ]
        for i in range(3):
            self.assertIn("orange", ranks[i])
        for i in range(3, 5):
            self.assertIn("grey", ranks[i])
        size = len(json.dumps(card, ensure_ascii=False).encode("utf-8"))
        self.assertLess(size, 28000)

    def test_long_title_truncated_but_link_kept(self):
        item = {"title": "标" * 80, "link": "https://aihot.news/story/1",
                "story": "1", "digest": ""}
        block = a.topic_block(1, item)
        title_line = block["elements"][0]["columns"][1]["elements"][0]["content"]
        self.assertIn(a.cut(item["title"], a.TITLE_LEN), title_line)
        self.assertNotIn("标" * 80, title_line)
        self.assertIn("](https://aihot.news/story/1)", title_line)


if __name__ == "__main__":
    unittest.main()
