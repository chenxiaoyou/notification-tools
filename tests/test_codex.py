"""离线回归测试：不访问网络、不读写 .state.json。"""

from __future__ import annotations

import contextlib
import datetime
import gzip
import io
import json
import unittest
from unittest.mock import patch

from notifier import codex as c

NOW = datetime.datetime(2026, 12, 20, 10, 0, tzinfo=c.BEIJING)


def signal(index):
    return c.Signal(
        event_id="reset-%d" % index,
        post_id=str(1000 + index),
        created=NOW - datetime.timedelta(hours=index),
        title="Codex 额度重置已确认",
        text="回到 100% 了。",
        url="https://x.com/thsottiaux/status/%d" % (1000 + index),
        kind="completed",
        label="额度重置",
        schedule="北京时间预计 12月20日 08:00 前",
        scope="所有付费用户",
    )


def event_payload(**overrides):
    event = {
        "id": "reset-2134162240869916889-1-1",
        "type": "direct_reset",
        "label": "全员重置",
        "displayLabel": "额度重置",
        "presentation": {
            "status": "confirmed", "scopeKnown": False, "scopeLabel": None,
            "kindExplicit": True, "timeInferred": False,
            "audienceZh": None, "productsZh": "Codex",
        },
        "status": "confirmed",
        "title": "Codex 额度重置已完成",
        "scope": "",
        "createdAt": "2026-12-19T13:41:43.000+08:00",
        "updatedAt": "2026-12-20T06:21:11.000+08:00",
        "confirmedAt": "2026-12-20T06:21:11.000+08:00",
        "schedule": {
            "precision": "deadline",
            "from": "2026-12-20T08:00:00.000+08:00",
            "through": "2026-12-20T08:00:00.000+08:00",
            "label": "北京时间预计 12月20日 08:00 前",
        },
        "posts": [
            {
                "id": "2134413765903069224",
                "author": "thsottiaux",
                "publishedAt": "2026-12-20T06:21:11.000+08:00",
                "stage": "确认完成",
                "text": "回到 100% 了。这个周末你打算做什么？",
                "url": "https://x.com/thsottiaux/status/2134413765903069224",
            },
            {
                "id": "2134162240869916889",
                "author": "thsottiaux",
                "publishedAt": "2026-12-19T13:41:43.000+08:00",
                "stage": "预告",
                "text": "重置将于明天太平洋时间下午 4 点前落地。",
                "url": "https://x.com/thsottiaux/status/2134162240869916889",
            },
        ],
        "url": "https://aihot.news/codex-reset",
    }
    event.update(overrides)
    return {"schemaVersion": 1, "timezone": "Asia/Shanghai", "checkedAt": "2026-12-20T09:40:00+08:00",
            "historyFrom": "2026-12-13T00:00:00+08:00", "count": 1, "events": [event],
            "activities": [], "monitor": {"status": "healthy"}, "outage": None}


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


class TestParseEvents(unittest.TestCase):
    def test_confirmed_event_uses_latest_post_as_dedup_key(self):
        signals = c.parse_events(event_payload())
        self.assertEqual(len(signals), 1)
        signal = signals[0]
        self.assertEqual(signal.key, "aihot:reset-2134162240869916889-1-1:2134413765903069224")
        self.assertEqual(signal.kind, "completed")
        self.assertEqual(signal.created.strftime("%Y-%m-%d %H:%M"), "2026-12-20 06:21")
        self.assertEqual(signal.text, "回到 100% 了。这个周末你打算做什么？")
        self.assertEqual(signal.title, "Codex 额度重置已完成")
        self.assertEqual(signal.label, "额度重置")
        self.assertEqual(signal.schedule, "北京时间预计 12月20日 08:00 前")
        self.assertEqual(signal.url, "https://x.com/thsottiaux/status/2134413765903069224")

    def test_announced_event_is_scheduled(self):
        payload = event_payload(status="announced", presentation={
            "status": "announced", "scopeKnown": True, "scopeLabel": "Plus 用户",
            "kindExplicit": True, "timeInferred": False,
            "audienceZh": "所有付费用户", "productsZh": "Codex",
        })
        payload["events"][0]["posts"] = [payload["events"][0]["posts"][1]]
        signal = c.parse_events(payload)[0]
        self.assertEqual(signal.kind, "scheduled")
        self.assertEqual(signal.scope, "所有付费用户")
        self.assertEqual(signal.key, "aihot:reset-2134162240869916889-1-1:2134162240869916889")

    def test_duplicate_events_for_same_post_are_deduped(self):
        payload = event_payload()
        duplicate = json.loads(json.dumps(payload["events"][0]))
        duplicate["id"] = "reset-another-event-2-1"
        payload["events"].append(duplicate)
        signals = c.parse_events(payload)
        self.assertEqual(len(signals), 1)
        self.assertEqual(signals[0].post_id, "2134413765903069224")

    def test_event_without_posts_falls_back_to_updated_at(self):
        payload = event_payload(posts=[])
        signal = c.parse_events(payload)[0]
        self.assertEqual(signal.created.strftime("%Y-%m-%d %H:%M"), "2026-12-20 06:21")
        self.assertEqual(signal.text, "Codex 额度重置已完成")
        self.assertTrue(signal.key.startswith("aihot:reset-2134162240869916889-1-1:"))

    def test_missing_events_raises(self):
        with self.assertRaises(RuntimeError):
            c.parse_events({"events": None})


class TestFetch(unittest.TestCase):
    def test_fetch_json_requests_gzip_and_decodes(self):
        body = gzip.compress(json.dumps(event_payload(), ensure_ascii=False).encode("utf-8"))
        class Resp:
            headers = {"Content-Encoding": "gzip"}
            def read(self): return body
            def __enter__(self): return self
            def __exit__(self, *a): return False
        with patch.object(c.urllib.request, "urlopen", return_value=Resp()) as mock_open:
            payload = c._fetch_json()
        self.assertEqual(payload["count"], 1)
        req = mock_open.call_args.args[0]
        self.assertEqual(req.get_header("Accept-encoding"), "gzip")
        self.assertEqual(req.get_header("User-agent"), c.AIHOT_UA)

    def test_fetch_signals_warns_when_monitor_not_healthy(self):
        payload = event_payload()
        payload["monitor"] = {"status": "delayed"}
        with patch.object(c, "_fetch_json", return_value=payload), \
             contextlib.redirect_stderr(io.StringIO()) as err:
            signals = c.fetch_signals()
        self.assertEqual(len(signals), 1)
        self.assertIn("delayed", err.getvalue())


class TestRun(unittest.TestCase):
    def test_first_run_only_records_baseline(self):
        rc, sent, saved = run({}, [signal(1), signal(2), signal(3)])
        self.assertEqual(rc, 0)
        self.assertEqual(sent, [])
        self.assertTrue(saved["codex"]["baseline_done"])
        self.assertEqual(saved["codex"]["seen_ids"],
                         ["aihot:reset-1:1001", "aihot:reset-2:1002", "aihot:reset-3:1003"])

    def test_forced_first_run_still_records_baseline(self):
        rc, sent, saved = run({}, [signal(1), signal(2), signal(3)], force=True)
        self.assertEqual(rc, 0)
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0]["header"]["title"]["content"], "Codex 重置了")
        body = json.dumps(sent[0], ensure_ascii=False)
        self.assertIn("AIHOT", body)
        self.assertIn("aihot.news/codex-reset", body)
        # --force 只影响这次发什么，不能让旧的动态在下次运行时被当成新的
        self.assertEqual(saved["codex"]["seen_ids"],
                         ["aihot:reset-1:1001", "aihot:reset-2:1002", "aihot:reset-3:1003"])

    def test_scheduled_card_title_is_codex_reset_without_source_note(self):
        scheduled = signal(1)
        scheduled.kind = "scheduled"
        card = c._signal_card(scheduled)
        self.assertEqual(card["header"]["title"]["content"], "Codex 重置")
        body = json.dumps(card, ensure_ascii=False)
        self.assertNotIn("来源：", body)
        self.assertNotIn("请以 Codex 设置页的实际用量为准", body)

    def test_new_signal_is_sent_once(self):
        state = {"codex": {"baseline_done": True,
                           "seen_ids": ["aihot:reset-1:1001", "aihot:reset-2:1002", "aihot:reset-3:1003"]}}
        rc, sent, saved = run(state, [signal(1), signal(4), signal(2), signal(3)])
        self.assertEqual(rc, 0)
        self.assertEqual(len(sent), 1)
        self.assertIn("aihot:reset-4:1004", saved["codex"]["seen_ids"])
        rc, sent, _ = run({"codex": saved["codex"]}, [signal(1), signal(4), signal(2), signal(3)])
        self.assertEqual(sent, [])

    def test_duplicate_post_with_new_event_id_is_not_resent(self):
        original = signal(1)
        duplicate = signal(1)
        duplicate.event_id = "reset-renamed-event"
        state = {"codex": {"baseline_done": True, "seen_ids": [original.key]}}
        rc, sent, _ = run(state, [duplicate])
        self.assertEqual(rc, 0)
        self.assertEqual(sent, [])

    def test_confirmation_post_on_same_event_counts_as_new_signal(self):
        announced = signal(2)
        announced.post_id = "2001"
        confirmed = signal(2)
        confirmed.post_id = "2002"
        confirmed.kind = "completed"
        state = {"codex": {"baseline_done": True, "seen_ids": [announced.key]}}
        rc, sent, saved = run(state, [confirmed])
        self.assertEqual(len(sent), 1)
        self.assertIn(confirmed.key, saved["codex"]["seen_ids"])


class TestRecentWindow(unittest.TestCase):
    def test_ignores_signal_older_than_24_hours(self):
        state = {"codex": {"baseline_done": True, "seen_ids": []}}
        old = signal(1)
        old.created = NOW - datetime.timedelta(hours=24, seconds=1)
        rc, sent, saved = run(state, [old])
        self.assertEqual(sent, [])
        self.assertNotIn(old.key, saved["codex"]["seen_ids"])

    def test_keeps_signal_at_24_hour_boundary(self):
        state = {"codex": {"baseline_done": True, "seen_ids": []}}
        edge = signal(1)
        edge.created = NOW - datetime.timedelta(hours=24)
        rc, sent, saved = run(state, [edge])
        self.assertEqual(len(sent), 1)
        self.assertIn(edge.key, saved["codex"]["seen_ids"])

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
        self.assertIn(new.key, saved["codex"]["seen_ids"])
        self.assertNotIn(old.key, saved["codex"]["seen_ids"])


if __name__ == "__main__":
    unittest.main()
