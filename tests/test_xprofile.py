"""离线回归测试：X 推文解析与 FxTwitter 接口映射。"""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from notifier import xprofile as x

SAMPLE_PAYLOAD = {
    "code": 200,
    "results": [
        {
            "id": "2134162240869916889",
            "text": "OK fine. Reset landing tomorrow by 4pm PST.",
            "created_timestamp": 1797658903,
            "url": "https://x.com/thsottiaux/status/2134162240869916889",
        },
        {
            "id": "2134413765903069224",
            "text": "Back to 100%. What will you do this weekend?",
            "created_timestamp": 1797718871,
            "url": "https://x.com/thsottiaux/status/2134413765903069224",
        },
        {"id": "bad", "created_timestamp": "oops", "text": "skip"},
    ],
}


class TestParseFxTwitter(unittest.TestCase):
    def test_maps_results_and_sorts_newest_first(self):
        tweets = x.parse_fxtwitter(SAMPLE_PAYLOAD, "thsottiaux")
        self.assertEqual([t["id"] for t in tweets], [
            "2134413765903069224",
            "2134162240869916889",
        ])
        newest = tweets[0]
        self.assertEqual(newest["created_ms"], 1797718871 * 1000)
        self.assertEqual(newest["text"], "Back to 100%. What will you do this weekend?")
        self.assertEqual(newest["url"], "https://x.com/thsottiaux/status/2134413765903069224")
        self.assertEqual(newest["handle"], "thsottiaux")

    def test_rejects_missing_or_empty_results(self):
        with self.assertRaises(RuntimeError):
            x.parse_fxtwitter({}, "thsottiaux")
        with self.assertRaises(RuntimeError):
            x.parse_fxtwitter({"results": []}, "thsottiaux")


class TestFetchProfileTweets(unittest.TestCase):
    def test_uses_fxtwitter_api_first(self):
        with patch.object(x, "fetch_text", return_value=json.dumps(SAMPLE_PAYLOAD)) as mock_fetch:
            tweets = x.fetch_profile_tweets("thsottiaux", proxy="http://127.0.0.1:7890")
        self.assertEqual(len(tweets), 2)
        self.assertIn("api.fxtwitter.com/2/profile/thsottiaux/statuses", mock_fetch.call_args.args[0])

    def test_falls_back_to_html_parser_when_api_fails(self):
        with patch.object(x, "fetch_text", side_effect=[RuntimeError("Fx 挂了"), "<html>"]), \
             patch.object(x, "parse_tweets", return_value=[{"id": "1"}]) as mock_parse:
            tweets = x.fetch_profile_tweets("thsottiaux", proxy=None)
        self.assertEqual(tweets, [{"id": "1"}])
        mock_parse.assert_called_once_with("<html>", "thsottiaux")

    def test_marks_account_not_found_without_html_retry(self):
        not_found = (
            '请求 https://api.fxtwitter.com/2/profile/thsottiaux/statuses?count=20 失败：'
            'HTTP 404 {"code":404,"message":"User not found"}'
        )
        with patch.object(x, "fetch_text", side_effect=[RuntimeError(not_found)]) as mock_fetch:
            with self.assertRaises(x.AccountNotFoundError) as ctx:
                x.fetch_profile_tweets("thsottiaux", proxy=None)
        self.assertEqual(mock_fetch.call_count, 1)
        self.assertIn("更新账号", str(ctx.exception))

    def test_marks_empty_404_results_as_account_missing(self):
        not_found = (
            '请求 https://api.fxtwitter.com/2/profile/thsottiaux/statuses?count=20 失败：'
            'HTTP 404 {"code":404,"results":[],"cursor":{"top":null,"bottom":null}}'
        )
        with patch.object(x, "fetch_text", side_effect=[RuntimeError(not_found)]) as mock_fetch:
            with self.assertRaises(x.AccountNotFoundError):
                x.fetch_profile_tweets("thsottiaux", proxy=None)
        self.assertEqual(mock_fetch.call_count, 1)

    def test_reports_both_failures(self):
        with patch.object(x, "fetch_text", side_effect=[RuntimeError("Fx 挂了"), RuntimeError("X 页面挂了")]):
            with self.assertRaises(RuntimeError) as ctx:
                x.fetch_profile_tweets("thsottiaux", proxy=None)
        self.assertIn("Fx 挂了", str(ctx.exception))
        self.assertIn("X 页面挂了", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
