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
        # 父消息已看过，但它下面的回复尚未看过：仍应命中回复，不能整条跳过
        reply_hits = gw._collect_hits(results, ["重置", "降价"], {"om_main"})
        self.assertEqual(len(reply_hits), 1)
        self.assertEqual(reply_hits[0]["sender"], "李四")
        self.assertEqual(gw._collect_hits(results, ["重置", "降价"], {"om_main", "om_main:r:om_x"}), [])

    def test_exclude_keywords_and_overflow_note(self):
        messages = [msg("张三", "重置 %d" % i, message_id="om_%d" % i) for i in range(10)]
        results = [{"name": "Kimi Code", "error": "", "messages": messages}]
        all_hits = gw._collect_hits(results, ["重置"], set(), ["排除词"])
        self.assertEqual(len(all_hits), 10)
        card, _ = gw.build_card(all_hits[:gw.MAX_HITS], NOW, extra=2)
        self.assertIn("另有 2 条命中未展示", json.dumps(card, ensure_ascii=False))
        refused = [{"name": "Kimi Code", "error": "", "messages": [msg("张三", "官方重置公告", message_id="om_a")]}]
        self.assertEqual(gw._collect_hits(refused, ["重置"], set(), ["官方"]), [])

    def test_partial_failure_does_not_mark_that_groups_messages_seen(self):
        store = {}
        specs = [
            {"chat_id": "oc_0", "name": "Kimi Code", "title": "A", "official_senders": []},
            {"chat_id": "oc_1", "name": "GLM Coding", "title": "B", "official_senders": []},
        ]
        def fake_fetch(chat_id, start, end, *args, **kwargs):
            if chat_id == "oc_0":
                return [msg("张三", "官方将重置额度", message_id="om_ok")], ""
            return [msg("李四", "重置了", message_id="om_fail")], "读取超时"
        with patch.object(gw, "now_beijing", return_value=NOW), \
             patch.object(gw, "_load_state", side_effect=lambda: json.loads(json.dumps(store.get(gw.STATE_KEY, {})))), \
             patch.object(gw, "_save_state", side_effect=lambda data: store.__setitem__(gw.STATE_KEY, json.loads(json.dumps(data)))), \
             patch.object(gw, "watch_keywords", return_value=["重置"]), \
             patch.object(gw, "watch_excludes", return_value=[]), \
             patch.object(gw.groupdigest, "group_specs", return_value=specs), \
             patch.object(gw.groupdigest, "_fetch_group", side_effect=fake_fetch), \
             patch.object(gw.feishu, "send_card", return_value=None), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = gw.run()
        self.assertEqual(rc, 1)  # 部分群失败应记为失败，运行器/doctor 才能看到
        seen = store[gw.STATE_KEY]["seen_ids"]
        self.assertIn("om_ok", seen)
        self.assertNotIn("om_fail", seen)
        self.assertEqual(store[gw.STATE_KEY]["group_last_success"], {"oc_0": NOW.isoformat(timespec="seconds")})

    def test_broad_keywords_need_release_or_service_context(self):
        msgs = [
            msg("张三", "感觉模型发布节奏就是三个月一发", message_id="om_1"),
            msg("李四", "GLM-5.4 新模型发布", message_id="om_2"),
            msg("王五", "海外版峰谷机制上线比国内晚", message_id="om_3"),
            msg("赵六", "新版本更新已上线", message_id="om_4"),
            msg("管理员", "这条消息先帮您收起了，欢迎点击这里恢复显示", message_id="om_5"),
            msg("钱七", "官方服务已恢复", message_id="om_6"),
        ]
        results = [{"name": "Kimi Code", "error": "", "messages": msgs}]
        hits = gw._collect_hits(results, ["发布", "上线", "恢复"], set())
        self.assertEqual([h["content"] for h in hits],
                         ["GLM-5.4 新模型发布", "新版本更新已上线", "官方服务已恢复"])
        with patch.dict(os.environ, {"GROUPWATCH_SMART_MATCH": "0"}, clear=False):
            raw = gw._collect_hits(results, ["发布", "上线", "恢复"], set())
        self.assertEqual(len(raw), 6)

    def test_reply_key_without_parent_id_and_seen_ttl(self):
        message = {
            "message_id": "", "msg_type": "text", "content": "普通聊天", "deleted": False,
            "sender": {"name": "张三"},
            "thread_replies": [{"message_id": "om_r1", "msg_type": "text", "content": "确实重置了",
                                "deleted": False, "sender": {"name": "李四"}}],
        }
        self.assertEqual(gw._message_keys(message), ["r:om_r1"])
        results = [{"name": "Kimi Code", "error": "", "messages": [message]}]
        self.assertEqual(gw._collect_hits(results, ["重置"], {"r:om_r1"}), [])
        hits = gw._collect_hits(results, ["重置"], set())
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["sender"], "李四")
        self.assertEqual(set(gw._seen_map({"seen_ids": ["om_1"]}, 500.0)), {"om_1"})
        pruned = gw._prune_seen({"old": 100.0, "new": 299000.0}, 300000.0)
        self.assertEqual(set(pruned), {"new"})

    def test_catchup_start_uses_last_success_per_group(self):
        now = datetime.datetime(2026, 12, 24, 13, 0, tzinfo=BJ)
        spec = {"chat_id": "oc_0", "name": "A", "title": "A"}
        prev = (now - datetime.timedelta(hours=3)).isoformat()
        self.assertEqual(gw._fetch_start(spec, now, {"oc_0": prev}),
                         now - datetime.timedelta(hours=3) - datetime.timedelta(minutes=10))
        ancient = (now - datetime.timedelta(days=30)).isoformat()
        self.assertEqual(gw._fetch_start(spec, now, {"oc_0": ancient}), now - datetime.timedelta(days=7))
        self.assertEqual(gw._fetch_start(spec, now, {}), now - datetime.timedelta(minutes=130))

    def test_dry_run_prints_hits_without_sending(self):
        def fake_fetch(chat_id, start, end, *args, **kwargs):
            if chat_id == "oc_0":
                return [msg("张三", "官方将重置额度", message_id="om_1")], ""
            return [], ""
        with patch.object(gw, "now_beijing", return_value=NOW), \
             patch.object(gw.groupdigest, "group_specs", return_value=[{"chat_id": "oc_0", "name": "Kimi Code", "title": "Kimi Code用户群 3️⃣", "official_senders": []}]), \
             patch.object(gw.groupdigest, "_fetch_group", side_effect=fake_fetch), \
             patch.object(gw, "_load_state", return_value={}), \
             patch.object(gw.feishu, "send_card") as send, \
             contextlib.redirect_stdout(io.StringIO()) as out:
            rc = gw.run(dry_run=True)
        self.assertEqual(rc, 0)
        send.assert_not_called()
        self.assertIn("官方将重置额度", out.getvalue())

    def test_run_sends_card_and_dedupes_seen_ids(self):
        store = {}
        sent = []
        def fake_fetch(chat_id, start, end, *args, **kwargs):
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

    def test_auth_read_failure_is_reported_and_alerts_once(self):
        store = {"groupdigest_last_success": {"at": NOW.timestamp() - 3600, "iso": "2026-12-24T08:30:00+08:00"}}
        alerts = []
        def save_all(data): store.clear(); store.update(json.loads(json.dumps(data)))
        with patch.object(h, "now_beijing", return_value=NOW), \
             patch.object(h.state, "load", side_effect=lambda: json.loads(json.dumps(store))), \
             patch.object(h.state, "save", side_effect=save_all), \
             patch.object(h.state, "locked", side_effect=lambda: contextlib.nullcontext()), \
             patch.object(h, "_auth_refresh_expiry", return_value=("keychain Get failed: keychain not initialized", None)), \
             patch("notifier.groupdigest.send_alert", side_effect=alerts.append), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc1 = h.run()
            rc2 = h.run()
        self.assertEqual((rc1, rc2), (1, 1))
        self.assertEqual(len(alerts), 1)
        self.assertIn("keychain-downgrade", alerts[0])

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
