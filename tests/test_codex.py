"""离线回归测试：不访问网络、不读写 .state.json。"""

from __future__ import annotations

import contextlib
import datetime
import io
import os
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


class TestAccountsAndFallback(unittest.TestCase):
    def test_accounts_can_be_configured(self):
        with patch.dict(os.environ, {"CODEX_X_HANDLES": "@thsottiaux, another"}, clear=False):
            self.assertEqual([h for h, _ in c.accounts()], ["thsottiaux", "another"])
        with patch.dict(os.environ, {"CODEX_X_HANDLES": ""}, clear=False):
            self.assertEqual([h for h, _ in c.accounts()], ["thsottiaux"])

    def test_parse_news_signals_filters_relevant_titles(self):
        rss = """<?xml version="1.0" encoding="UTF-8"?>
        <rss><channel>
          <item><title>Codex usage reset is live now</title>
            <link>https://news.example.com/1</link>
            <pubDate>Thu, 24 Dec 2026 01:00:00 GMT</pubDate></item>
          <item><title>Unrelated tech news</title>
            <link>https://news.example.com/2</link>
            <pubDate>Thu, 24 Dec 2026 01:00:00 GMT</pubDate></item>
        </channel></rss>"""
        signals = c.parse_news_signals(rss)
        self.assertEqual(len(signals), 1)
        self.assertEqual(signals[0].handle, "google-news")
        self.assertTrue(signals[0].tweet_id.startswith("news-"))
        self.assertEqual(signals[0].url, "https://news.example.com/1")
        self.assertEqual(signals[0].kind, "completed")

    def test_fetch_signals_falls_back_to_news_when_x_fails(self):
        news = [c.Signal(handle="google-news", account="Google News 备用源", tweet_id="news-1",
                         created=NOW, text="Codex reset announced", url="https://news.example.com/1",
                         kind="general")]
        with patch.dict(os.environ, {"CODEX_NEWS_FALLBACK": "1"}, clear=False), \
             patch.object(c, "accounts", return_value=[("thsottiaux", "Tibo")]), \
             patch.object(c, "fetch_profile_tweets", side_effect=RuntimeError("HTTP 404 User not found")), \
             patch.object(c, "fetch_news_signals", return_value=news) as fallback, \
             contextlib.redirect_stderr(io.StringIO()):
            signals = c.fetch_signals()
        self.assertEqual(signals, news)
        fallback.assert_called_once()

    def test_fetch_signals_raises_when_fallback_disabled(self):
        with patch.dict(os.environ, {"CODEX_NEWS_FALLBACK": "0"}, clear=False), \
             patch.object(c, "accounts", return_value=[("thsottiaux", "Tibo")]), \
             patch.object(c, "fetch_profile_tweets", side_effect=RuntimeError("HTTP 404 User not found")), \
             patch.object(c, "fetch_news_signals") as fallback, \
             contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(RuntimeError):
                c.fetch_signals()
        fallback.assert_not_called()


class TestRelevanceGuards(unittest.TestCase):
    def test_noise_reset_phrases_are_not_relevant(self):
        self.assertFalse(c.is_relevant(
            "thsottiaux",
            "Sound on. You can now generate sound for all your animation work, game dev, podcasts, "
            "videos, ... or just for fun (generating one for my reset button right now). Things were weirdly silent before."))
        self.assertFalse(c.is_relevant("thsottiaux", "How to reset your password in settings"))
        self.assertFalse(c.is_relevant("thsottiaux", "Click reset to restore the default theme"))

    def test_real_reset_signals_still_relevant(self):
        self.assertTrue(c.is_relevant("thsottiaux", "Codex usage reset is done"))
        self.assertTrue(c.is_relevant("thsottiaux", "Reset landing tomorrow by 4pm PST."))
        self.assertTrue(c.is_relevant("thsottiaux", "已重置，额度恢复"))
        self.assertTrue(c.is_relevant("thsottiaux", "Resetting usage limits in 1 hour"))
        self.assertFalse(c.is_relevant("thsottiaux", "Resetting the theme to default"))
        self.assertEqual(c.classify("Reset landing tomorrow by 4pm PST."), "scheduled")

    def test_ignored_tweet_ids_are_skipped(self):
        tweets = [
            {"id": "2135894450614550969", "created_ms": 1798000000000,
             "text": "Codex usage reset is done", "url": "https://x.com/a/status/1"},
            {"id": "2", "created_ms": 1798000000000,
             "text": "Codex usage reset is done", "url": "https://x.com/a/status/2"},
        ]
        with patch.object(c, "accounts", return_value=[("thsottiaux", "Tibo")]), \
             patch.object(c, "fetch_profile_tweets", return_value=tweets):
            signals = c.fetch_signals()
        self.assertEqual([s.tweet_id for s in signals], ["2"])


if __name__ == "__main__":
    unittest.main()
