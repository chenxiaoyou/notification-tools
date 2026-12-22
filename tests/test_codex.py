"""离线回归测试：不访问网络、不读写 .state.json。"""

from __future__ import annotations

import contextlib
import datetime
import io
import unittest
from unittest.mock import patch

from notifier import codex as c

NOW = datetime.datetime(2026, 12, 20, 10, 0, tzinfo=c.BEIJING)


def signal(index):
    return c.Signal(
        handle="thsottiaux",
        account="Tibo · Codex 负责人",
        tweet_id=str(index),
        created=NOW - datetime.timedelta(hours=index),
        text="Codex usage reset is done",
        url="https://x.com/thsottiaux/status/%d" % index,
        kind="completed",
    )


def run(state, signals, **kwargs):
    """跑一次 codex 任务，返回 (退出码, 发送的卡片, 保存的状态)。"""
    sent, saved = [], []
    with patch.object(c, "fetch_signals", return_value=signals), \
         patch.object(c, "now_beijing", return_value=NOW), \
         patch.object(c.state, "load", return_value=state), \
         patch.object(c.state, "save", side_effect=saved.append), \
         patch.object(c.feishu, "send_card", side_effect=lambda card, fallback: sent.append(card)), \
         contextlib.redirect_stdout(io.StringIO()):
        rc = c._run(**kwargs)
    return rc, sent, saved[0] if saved else None


class TestDetection(unittest.TestCase):
    def test_back_to_100_percent_is_not_tracked(self):
        text = "Back to 100%. What will you do this weekend?"
        self.assertFalse(c.is_relevant("thsottiaux", text))

    def test_scheduled_reset_still_classified_as_scheduled(self):
        text = "OK fine. Reset landing tomorrow by 4pm PST."
        self.assertTrue(c.is_relevant("thsottiaux", text))
        self.assertEqual(c.classify(text), "scheduled")

    def test_only_tracks_thsottiaux(self):
        self.assertEqual([handle for handle, _ in c.ACCOUNTS], ["thsottiaux"])


class TestRun(unittest.TestCase):
    def test_first_run_only_records_baseline(self):
        rc, sent, saved = run({}, [signal(1), signal(2), signal(3)])
        self.assertEqual(rc, 0)
        self.assertEqual(sent, [])
        self.assertTrue(saved["codex"]["baseline_done"])
        self.assertEqual(saved["codex"]["seen_ids"], ["thsottiaux:1", "thsottiaux:2", "thsottiaux:3"])

    def test_forced_first_run_still_records_baseline(self):
        rc, sent, saved = run({}, [signal(1), signal(2), signal(3)], force=True)
        self.assertEqual(rc, 0)
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0]["header"]["title"]["content"], "Codex 重置了")
        # --force 只影响这次发什么，不能让旧的动态在下次运行时被当成新的
        self.assertEqual(saved["codex"]["seen_ids"], ["thsottiaux:1", "thsottiaux:2", "thsottiaux:3"])

    def test_new_signal_is_sent_once(self):
        state = {"codex": {"baseline_done": True,
                           "seen_ids": ["thsottiaux:1", "thsottiaux:2", "thsottiaux:3"]}}
        rc, sent, saved = run(state, [signal(1), signal(4), signal(2), signal(3)])
        self.assertEqual(rc, 0)
        self.assertEqual(len(sent), 1)
        self.assertIn("thsottiaux:4", saved["codex"]["seen_ids"])
        rc, sent, _ = run({"codex": saved["codex"]}, [signal(1), signal(4), signal(2), signal(3)])
        self.assertEqual(sent, [])


class TestRecentWindow(unittest.TestCase):
    def test_ignores_signal_older_than_24_hours(self):
        state = {"codex": {"baseline_done": True, "seen_ids": []}}
        old = signal(1)
        old.created = NOW - datetime.timedelta(hours=24, seconds=1)
        rc, sent, saved = run(state, [old])
        self.assertEqual(sent, [])
        self.assertNotIn("thsottiaux:1", saved["codex"]["seen_ids"])

    def test_keeps_signal_at_24_hour_boundary(self):
        state = {"codex": {"baseline_done": True, "seen_ids": []}}
        edge = signal(1)
        edge.created = NOW - datetime.timedelta(hours=24)
        rc, sent, saved = run(state, [edge])
        self.assertEqual(len(sent), 1)
        self.assertIn("thsottiaux:1", saved["codex"]["seen_ids"])

    def test_old_signal_is_ignored_even_with_force(self):
        state = {"codex": {"baseline_done": True, "seen_ids": []}}
        old = signal(25)
        rc, sent, _ = run(state, [old], force=True)
        self.assertEqual(sent, [])

    def test_old_signal_does_not_block_newer_one(self):
        state = {"codex": {"baseline_done": True, "seen_ids": []}}
        old, new = signal(30), signal(2)
        rc, sent, saved = run(state, [old, new])
        self.assertEqual(len(sent), 1)
        self.assertIn("thsottiaux:2", saved["codex"]["seen_ids"])
        self.assertNotIn("thsottiaux:30", saved["codex"]["seen_ids"])


if __name__ == "__main__":
    unittest.main()
