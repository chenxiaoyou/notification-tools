"""离线测试：飞书发送的限流重试与卡片降级。"""

from __future__ import annotations

import contextlib
import io
import json
import unittest
from unittest.mock import patch

from notifier import feishu as f

HOOK = "https://example.com/hook"


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def responses(*codes):
    return [
        FakeResponse({"code": code, "msg": "frequency limited" if code == 11232 else "error"})
        for code in codes
    ]


def sent_types(mock_open):
    return [
        json.loads(call.args[0].data.decode("utf-8"))["msg_type"]
        for call in mock_open.call_args_list
    ]


class TestSendPayload(unittest.TestCase):
    def test_rate_limit_retries_same_card_until_success(self):
        with patch.object(
            f.urllib.request, "urlopen", side_effect=responses(11232, 0)
        ) as mock_open, patch.object(f.time, "sleep") as mock_sleep, \
             contextlib.redirect_stderr(io.StringIO()):
            f.send_card({"schema": "2.0"}, fallback_text="降级文本", webhook=HOOK, secret="")
        self.assertEqual(sent_types(mock_open), ["interactive", "interactive"])
        self.assertEqual(mock_sleep.call_args_list[0].args, (f.RATE_LIMIT_DELAYS[0],))

    def test_chat_rate_limit_retries_same_card_until_success(self):
        with patch.object(
            f.urllib.request, "urlopen", side_effect=responses(11233, 0)
        ) as mock_open, patch.object(f.time, "sleep") as mock_sleep, \
             contextlib.redirect_stderr(io.StringIO()):
            f.send_card({"schema": "2.0"}, fallback_text="降级文本", webhook=HOOK, secret="")
        self.assertEqual(sent_types(mock_open), ["interactive", "interactive"])
        self.assertEqual(mock_sleep.call_args_list[0].args, (f.RATE_LIMIT_DELAYS[0],))

    def test_retries_all_rate_limit_delays_without_text_fallback(self):
        codes = [11232] * (len(f.RATE_LIMIT_DELAYS) + 1) + [0]
        with patch.object(
            f.urllib.request, "urlopen", side_effect=responses(*codes)
        ) as mock_open, patch.object(f.time, "sleep") as mock_sleep, \
             contextlib.redirect_stderr(io.StringIO()):
            f.send_card({"schema": "2.0"}, fallback_text="降级文本", webhook=HOOK, secret="")
        self.assertEqual(sent_types(mock_open), ["interactive"] * (len(f.RATE_LIMIT_DELAYS) + 1) + ["text"])
        self.assertEqual(
            [call.args[0] for call in mock_sleep.call_args_list],
            list(f.RATE_LIMIT_DELAYS),
        )

    def test_other_rejection_does_not_retry_card(self):
        with patch.object(
            f.urllib.request, "urlopen", side_effect=responses(230001)
        ) as mock_open, patch.object(f.time, "sleep") as mock_sleep:
            with self.assertRaises(f.FeishuError):
                f.send_payload({"msg_type": "interactive"}, webhook=HOOK, secret="")
        self.assertEqual(mock_open.call_count, 1)
        mock_sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
