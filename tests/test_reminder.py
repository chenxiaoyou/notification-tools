"""离线回归测试：不访问网络、不读写 .state.json。"""

from __future__ import annotations

import datetime
import unittest
from unittest.mock import patch

from notifier import reminder as r

MORNING = datetime.datetime(2026, 12, 20, 8, 0, tzinfo=r.BEIJING)
NIGHT = datetime.datetime(2026, 12, 20, 23, 0, tzinfo=r.BEIJING)


class TestStartCard(unittest.TestCase):
    def test_pick_avoids_last_index(self):
        for last in range(len(r.QUOTES)):
            self.assertNotEqual(r.pick(last), last)
        self.assertIn(r.pick(None), range(len(r.QUOTES)))

    def test_build_start_shows_quote_and_session(self):
        index = r.pick(0)
        quote, author = r.QUOTES[index]
        card, fallback, subtitle = r.build_start(MORNING, index)
        self.assertEqual(subtitle, "2026-12-20 周日 · 上午 8:00–12:00")
        self.assertEqual(card["header"]["subtitle"]["content"], subtitle)
        self.assertIn("「%s」" % quote, fallback)
        self.assertIn(author, fallback)

    def test_build_start_outside_session_has_no_session(self):
        _, _, subtitle = r.build_start(MORNING.replace(hour=15), 0)
        self.assertEqual(subtitle, "2026-12-20 周日")

    def test_build_end_lists_summary_and_plan(self):
        _, fallback, subtitle = r.build_end(NIGHT)
        self.assertEqual(subtitle, "2026-12-20 周日")
        self.assertIn("做今天的总结", fallback)
        self.assertIn("制定明天的计划", fallback)

    def test_build_end_at_midnight_belongs_to_previous_day(self):
        midnight = datetime.datetime(2026, 12, 21, 0, 0, tzinfo=r.BEIJING)
        card, fallback, subtitle = r.build_end(midnight)
        self.assertEqual(subtitle, "2026-12-20 周日")
        self.assertEqual(card["header"]["subtitle"]["content"], "2026-12-20 周日")
        self.assertIn("2026-12-20 周日", fallback)


class TestRun(unittest.TestCase):
    def test_start_sends_and_remembers_quote(self):
        st = {"reminder": {"last_index": 0}}
        with patch.object(r, "now_beijing", return_value=MORNING), \
             patch.object(r.state, "load", return_value=st), \
             patch.object(r.state, "save") as mock_save, \
             patch.object(r.feishu, "send_card") as mock_send:
            rc = r._run(dry_run=False, force=False, mode="start")
        self.assertEqual(rc, 0)
        mock_send.assert_called_once()
        mock_save.assert_called_once()
        record = mock_save.call_args[0][0]["reminder"]
        self.assertEqual(record["last_sent_at"], MORNING.isoformat())
        self.assertEqual(record["last_mode"], "start")
        self.assertNotEqual(record["last_index"], 0)

    def test_end_sends_task_card_and_keeps_quote_index(self):
        st = {"reminder": {"last_index": 0}}
        with patch.object(r, "now_beijing", return_value=NIGHT), \
             patch.object(r.state, "load", return_value=st), \
             patch.object(r.state, "save") as mock_save, \
             patch.object(r.feishu, "send_card") as mock_send:
            rc = r._run(dry_run=False, force=False)
        self.assertEqual(rc, 0)
        mock_send.assert_called_once()
        record = mock_save.call_args[0][0]["reminder"]
        self.assertEqual(record["last_mode"], "end")
        self.assertEqual(record["last_index"], 0)

    def test_same_mode_within_ten_minutes_is_skipped(self):
        st = {"reminder": {"last_sent_at": "2026-12-20T07:55:00+08:00", "last_mode": "start"}}
        with patch.object(r, "now_beijing", return_value=MORNING), \
             patch.object(r.state, "load", return_value=st), \
             patch.object(r.state, "save") as mock_save, \
             patch.object(r.feishu, "send_card") as mock_send:
            rc = r._run(dry_run=False, force=False, mode="start")
        self.assertEqual(rc, 0)
        mock_send.assert_not_called()
        mock_save.assert_not_called()

    def test_other_mode_within_ten_minutes_still_sends(self):
        st = {"reminder": {"last_sent_at": "2026-12-20T22:55:00+08:00", "last_mode": "start"}}
        with patch.object(r, "now_beijing", return_value=NIGHT), \
             patch.object(r.state, "load", return_value=st), \
             patch.object(r.state, "save"), \
             patch.object(r.feishu, "send_card") as mock_send:
            rc = r._run(dry_run=False, force=False)
        self.assertEqual(rc, 0)
        mock_send.assert_called_once()

    def test_legacy_state_without_mode_counts_as_end(self):
        st = {"reminder": {"last_sent_at": "2026-12-20T22:55:00+08:00"}}
        with patch.object(r, "now_beijing", return_value=NIGHT), \
             patch.object(r.state, "load", return_value=st), \
             patch.object(r.state, "save") as mock_save, \
             patch.object(r.feishu, "send_card") as mock_send:
            rc = r._run(dry_run=False, force=False)
        self.assertEqual(rc, 0)
        mock_send.assert_not_called()
        mock_save.assert_not_called()

    def test_dry_run_sends_and_saves_nothing(self):
        with patch.object(r, "now_beijing", return_value=MORNING), \
             patch.object(r.state, "load", return_value={}), \
             patch.object(r.state, "save") as mock_save, \
             patch.object(r.feishu, "send_card") as mock_send:
            rc = r._run(dry_run=True, force=False, mode="start")
        self.assertEqual(rc, 0)
        mock_send.assert_not_called()
        mock_save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
