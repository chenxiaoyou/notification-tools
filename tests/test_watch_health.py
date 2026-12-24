"""群关键词提醒与日报健康检查的离线测试。"""
from __future__ import annotations

import contextlib
import datetime
import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from notifier import digest_health as h
from notifier import groupwatch as gw

BJ = datetime.timezone(datetime.timedelta(hours=8))
NOW = datetime.datetime(2026, 12, 24, 9, 30, 19, tzinfo=BJ)


def msg(sender, content, time="2026-12-24 09:10", message_id="om_x", **extra):
    data = {"message_id": message_id, "msg_type": "text", "content": content,
            "create_time": time, "deleted": False, "sender": {"name": sender, "id": "ou_x"}}
    data.update(extra)
    return data


class TestGroupWatch(unittest.TestCase):
    def test_watch_keywords_precedence(self):
        with patch.dict(os.environ, {"GROUPWATCH_KEYWORDS": "重置，降价,新模型"}, clear=False):
            self.assertEqual(gw.watch_keywords(), ["重置", "降价", "新模型"])
        config = {"watch_keywords": ["限额", "发布"]}
        with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8") as f:
            json.dump(config, f); f.flush()
            with patch.dict(os.environ, {"GROUPWATCH_KEYWORDS": "", "DIGEST_GROUPS_FILE": f.name}, clear=False):
                from notifier.config import get as _get
                with patch.object(gw, "get", side_effect=lambda name, default=None: None if name == "GROUPWATCH_KEYWORDS" else _get(name, default)):
                    self.assertEqual(gw.watch_keywords(), ["限额", "发布"])

    def test_collect_hits_detects_main_and_reply_and_respects_seen(self):
        results = [{"name": "Kimi Code", "error": "", "messages": [
            msg("张三", "老套餐重置额度了", message_id="om_main", thread_replies=[msg("李四", "限时降价吗", time="2026-12-24 09:12")]),
            msg("王五", "普通闲聊", message_id="om_other"),
        ]}]
        hits = gw._collect_hits(results, ["重置", "降价"], set())
        self.assertEqual(len(hits), 2)
        self.assertEqual(hits[0]["keywords"], ["重置"])
        self.assertEqual(hits[1]["sender"], "李四")
        self.assertEqual(gw._collect_hits(results, ["重置", "降价"], {"om_main"}), [])

    def test_dry_run_prints_hits_without_sending(self):
        def fake_fetch(chat_id, start, end):
            if chat_id == "oc_0":
                return [msg("张三", "官方将重置额度", message_id="om_1")], ""
            return [], ""
        with patch.object(gw, "now_beijing", return_value=NOW), \
             patch.object(gw.groupdigest, "group_specs", return_value=[{"chat_id": "oc_0", "name": "Kimi Code", "title": "Kimi Code用户群 3️⃣", "official_senders": []}]), \
             patch.object(gw.groupdigest, "_fetch_group", side_effect=fake_fetch), \
             patch.object(gw.feishu, "send_card") as send, \
             contextlib.redirect_stdout(io.StringIO()) as out:
            rc = gw.run(dry_run=True)
        self.assertEqual(rc, 0)
        send.assert_not_called()
        self.assertIn("官方将重置额度", out.getvalue())

    def test_run_sends_card_and_dedupes_seen_ids(self):
        store = {}
        sent = []
        def fake_fetch(chat_id, start, end):
            return [msg("张三", "官方将重置额度", message_id="om_1")], ""
        def fake_load(): return json.loads(json.dumps(store))
        def fake_save(data): store.clear(); store.update(json.loads(json.dumps(data)))
        specs = [{"chat_id": "oc_0", "name": "Kimi Code", "title": "Kimi Code用户群 3️⃣", "official_senders": []}]
        with patch.object(gw, "now_beijing", return_value=NOW), \
             patch.object(gw, "_load_state", side_effect=lambda: json.loads(json.dumps(store.get(gw.STATE_KEY, {})))), \
             patch.object(gw, "_save_state", side_effect=lambda data: store.__setitem__(gw.STATE_KEY, json.loads(json.dumps(data)))), \
             patch.object(gw, "watch_keywords", return_value=["重置"]), \
             patch.object(gw.groupdigest, "group_specs", return_value=specs), \
             patch.object(gw.groupdigest, "_fetch_group", side_effect=fake_fetch), \
             patch.object(gw.feishu, "send_card", side_effect=lambda c, t=None: sent.append((c, t))), \
             contextlib.redirect_stdout(io.StringIO()):
            rc1 = gw.run()
            rc2 = gw.run()
        self.assertEqual((rc1, rc2), (0, 0))
        self.assertEqual(len(sent), 1)
        self.assertIn("om_1", store[gw.STATE_KEY]["seen_ids"])
        self.assertIn("群关键词提醒", json.dumps(sent[0][0], ensure_ascii=False))


class TestHealth(unittest.TestCase):
    def make_env(self, store, expiry_days=10):
        expiry = NOW + datetime.timedelta(days=expiry_days)
        return expiry

    def test_seeds_baseline_without_alert(self):
        store = {}
        alerts = []
        def save_all(data): store.clear(); store.update(json.loads(json.dumps(data)))
        with patch.object(h, "now_beijing", return_value=NOW), \
             patch.object(h.state, "load", side_effect=lambda: json.loads(json.dumps(store))), \
             patch.object(h.state, "save", side_effect=save_all), \
             patch.object(h.state, "locked", side_effect=lambda: contextlib.nullcontext()), \
             patch.object(h, "_auth_refresh_expiry", return_value=("", NOW + datetime.timedelta(days=10))), \
             patch("notifier.groupdigest.send_alert", side_effect=alerts.append), \
             contextlib.redirect_stdout(io.StringIO()):
            rc = h.run()
        self.assertEqual(rc, 0)
        self.assertEqual(alerts, [])
        self.assertIn("baseline_at", store[h.HEALTH_STATE_KEY])

    def test_dead_man_alerts_once_per_day(self):
        store = {"groupdigest_last_success": {"at": NOW.timestamp() - 30 * 3600, "iso": "2026-12-23T03:30:00+08:00"}}
        alerts = []
        def save_all(data): store.clear(); store.update(json.loads(json.dumps(data)))
        with patch.object(h, "now_beijing", return_value=NOW), \
             patch.object(h.state, "load", side_effect=lambda: json.loads(json.dumps(store))), \
             patch.object(h.state, "save", side_effect=save_all), \
             patch.object(h.state, "locked", side_effect=lambda: contextlib.nullcontext()), \
             patch.object(h, "_auth_refresh_expiry", return_value=("", NOW + datetime.timedelta(days=10))), \
             patch("notifier.groupdigest.send_alert", side_effect=alerts.append), \
             contextlib.redirect_stdout(io.StringIO()):
            rc1 = h.run()
            rc2 = h.run()
        self.assertEqual(rc1, 1)
        self.assertEqual(len(alerts), 1)
        self.assertIn("没有成功记录", alerts[0])

    def test_expiry_alert_when_within_three_days(self):
        store = {"groupdigest_last_success": {"at": NOW.timestamp() - 3600, "iso": "2026-12-24T08:30:00+08:00"}}
        alerts = []
        def save_all(data): store.clear(); store.update(json.loads(json.dumps(data)))
        with patch.object(h, "now_beijing", return_value=NOW), \
             patch.object(h.state, "load", side_effect=lambda: json.loads(json.dumps(store))), \
             patch.object(h.state, "save", side_effect=save_all), \
             patch.object(h.state, "locked", side_effect=lambda: contextlib.nullcontext()), \
             patch.object(h, "_auth_refresh_expiry", return_value=("", NOW + datetime.timedelta(days=2))), \
             patch("notifier.groupdigest.send_alert", side_effect=alerts.append), \
             contextlib.redirect_stdout(io.StringIO()):
            rc = h.run()
        self.assertEqual(rc, 1)
        self.assertEqual(len(alerts), 1)
        self.assertIn("refresh token", alerts[0])

    def test_dry_run_does_not_alert_or_save(self):
        store = {"groupdigest_last_success": {"at": NOW.timestamp() - 30 * 3600, "iso": "2026-12-24T03:30:00+08:00"}}
        alerts = []
        with patch.object(h, "now_beijing", return_value=NOW), \
             patch.object(h.state, "load", side_effect=lambda: json.loads(json.dumps(store))), \
             patch.object(h, "_auth_refresh_expiry", return_value=("", NOW + datetime.timedelta(days=10))), \
             patch("notifier.groupdigest.send_alert", side_effect=alerts.append), \
             contextlib.redirect_stdout(io.StringIO()):
            rc = h.run(dry_run=True)
        self.assertEqual(rc, 1)
        self.assertEqual(alerts, [])
        self.assertNotIn(h.HEALTH_STATE_KEY, store)


if __name__ == "__main__":
    unittest.main()
