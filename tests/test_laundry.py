"""离线测试：洗衣服提醒卡片与发送。"""

from __future__ import annotations

import contextlib
import datetime
import io
import unittest
from unittest.mock import patch

from notifier import laundry
from notifier.config import BEIJING

NOW = datetime.datetime(2026, 12, 25, 21, 0, tzinfo=BEIJING)


class TestLaundryCard(unittest.TestCase):
    def test_build_card_title_subtitle_and_text(self):
        card, fallback, subtitle = laundry.build_card(NOW)
        self.assertEqual(subtitle, "2026-12-25 周五 · 21:00")
        self.assertEqual(card["header"]["title"]["content"], "🧺 该洗衣服了")
        self.assertEqual(card["header"]["subtitle"]["content"], subtitle)
        texts = "\n".join(e["content"] for e in card["body"]["elements"])
        self.assertIn("洗衣服", texts)
        self.assertIn("洗衣服", fallback)


class TestRun(unittest.TestCase):
    def test_run_sends_card(self):
        with patch.object(laundry, "now_beijing", return_value=NOW), \
             patch.object(laundry.feishu, "send_card") as mock_send, \
             contextlib.redirect_stdout(io.StringIO()):
            rc = laundry.run()
        self.assertEqual(rc, 0)
        mock_send.assert_called_once()
        card, fallback = mock_send.call_args[0]
        self.assertIn("洗衣服", card["header"]["title"]["content"])
        self.assertIn("洗衣服", fallback)

    def test_dry_run_does_not_send(self):
        with patch.object(laundry, "now_beijing", return_value=NOW), \
             patch.object(laundry.feishu, "send_card") as mock_send, \
             contextlib.redirect_stdout(io.StringIO()) as out:
            rc = laundry.run(dry_run=True)
        self.assertEqual(rc, 0)
        mock_send.assert_not_called()
        self.assertIn("洗衣服", out.getvalue())


if __name__ == "__main__":
    unittest.main()
