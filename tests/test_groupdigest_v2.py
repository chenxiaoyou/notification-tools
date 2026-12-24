"""群日报新采纳项测试：TL;DR、焦点、自适应篇幅、推广过滤、链接标题、引用校验、标签同步、缓存 TTL、占位卡、配置自检。"""
from __future__ import annotations

import contextlib
import datetime
import io
import json
import os
import tempfile
import time
import unittest
from unittest.mock import patch

from notifier import groupdigest as g

BJ = datetime.timezone(datetime.timedelta(hours=8))
NOW = datetime.datetime(2026, 12, 24, 12, 0, 19, tzinfo=BJ)
START = NOW - datetime.timedelta(hours=24)


def msg(sender, content, mtype="text", time="2026-12-23 10:00", **extra):
    data = {"message_id": "om_x", "msg_type": mtype, "content": content, "create_time": time,
            "deleted": False, "sender": {"name": sender, "id": "ou_x"}}
    data.update(extra)
    return data


def report(highlights=None, points=None):
    if highlights is None:
        highlights = ["今日要点（12-23 10:00 张三）"]
    if points is None:
        points = [
            "发布新版本（12-23 10:00 张三）", "第二条发布（12-23 10:00 张三）",
            "实测不错（12-23 10:00 张三）", "有人吐槽（12-23 10:00 张三）",
            "实用链接（12-23 10:00 张三）", "其他消息（12-23 10:00 张三）",
        ]
    return json.dumps({"highlights": highlights, "groups": [{"index": 0, "points": points}]}, ensure_ascii=False)

class TestAdaptiveLength(unittest.TestCase):
    def test_total_points_limit_by_group_size(self):
        self.assertEqual(g.total_points_limit(120), 4)
        self.assertEqual(g.total_points_limit(50), 3)
        self.assertEqual(g.total_points_limit(10), 2)

class TestPromo(unittest.TestCase):
    def test_promo_detection_and_filter(self):
        self.assertTrue(g._is_promo(msg("甲", "加微信领免费额度扫码领"), "加微信领免费额度扫码领"))
        official_msg = {"content": "加微信", "msg_type": "text", "deleted": False, "sender": {"name": "甲", "id": "ou_admin"}}
        self.assertTrue(g.is_official(official_msg, ("ou_admin",)))
        self.assertFalse(g._is_promo(official_msg, "加微信", ("ou_admin",)))
        self.assertFalse(g._is_promo(msg("甲", "普通讨论"), "普通讨论"))
        lines = g.group_lines([msg("甲", "加微信领免费额度扫码领"), msg("乙", "正常聊模型")])
        self.assertEqual(len(lines), 1)
        self.assertIn("正常聊模型", lines[0][0])
        self.assertEqual(g._count_promo([msg("甲", "加微信领免费额度扫码领")]), 1)


class TestLinks(unittest.TestCase):
    def test_extract_links_skips_images(self):
        urls = g._extract_links([
            msg("甲", "看 https://github.com/a/b 和 https://x.cn/a.png"),
            msg("乙", "再来 https://github.com/a/b"),
        ])
        self.assertEqual(urls, ["https://github.com/a/b"])

    def test_fetch_link_title_and_enrich(self):
        html = b"<html><head><title>Hello Repo</title><meta name='description' content='A demo repo'></head></html>"
        class Resp:
            headers = {"Content-Type": "text/html"}
            def read(self, *a): return html
            def __enter__(self): return self
            def __exit__(self, *a): return False
        class Opener:
            def open(self, req, timeout=None):
                return Resp()
        with patch.object(g, "detect_proxy", return_value=None), \
             patch.object(g.urllib.request, "build_opener", return_value=Opener()):
            info = g._fetch_link_title("https://example.com/x")
        self.assertIn("Hello Repo", info)
        self.assertIn("A demo repo", info)
        with patch.object(g, "detect_proxy", return_value="http://127.0.0.1:7890"), \
             patch.object(g.urllib.request, "build_opener", return_value=Opener()) as mock_build:
            g.enrich_link_titles([{"error": "", "msg_urls": ["https://example.com/x"]}])
        handler = mock_build.call_args.args[0]
        self.assertIn("http://127.0.0.1:7890", handler.proxies.values())
        results = [{"error": "", "msg_urls": ["https://example.com/x"]}]
        with patch.object(g, "detect_proxy", return_value=None), \
             patch.object(g, "_fetch_link_title", return_value="标题"):
            g.enrich_link_titles(results)
        self.assertEqual(results[0]["link_info"], ["https://example.com/x → 标题"])


class TestSummarizeV2(unittest.TestCase):
    def make_results(self, count=120):
        return [{"index": 0, "name": "Kimi Code", "title": "Kimi Code用户群 3️⃣", "count": count,
                 "prompt_text": "[12-23 10:00] 张三: 发布新版本", "transcript": "[12-23 10:00] 张三: 发布新版本",
                 "source_text": "[12-23 10:00] 张三: 发布新版本", "points": []}]

    def test_summarize_sets_highlights_points_limit_and_cache(self):
        results = self.make_results(count=10)
        cache = {}
        calls = []
        def fake_llm(messages, **kwargs):
            calls.append(messages)
            return report()
        with patch.object(g, "load_cache", return_value={}), \
             patch.object(g, "save_cache", side_effect=lambda c: cache.update(c)), \
             patch.object(g, "call_llm", side_effect=fake_llm):
            highlights = g.summarize(results, START, NOW, write_cache=True)
        self.assertEqual(highlights, ["今日要点"])
        self.assertTrue(calls)
        self.assertEqual(results[0]["points"], ["发布新版本", "第二条发布"])
        point_entries = [v for v in cache.values() if "points" in v]
        hl_entries = [v for v in cache.values() if "highlights" in v]
        self.assertEqual(len(point_entries), 1)
        self.assertEqual(len(hl_entries), 1)
        results2 = self.make_results(count=10)
        calls.clear()
        saved = json.loads(json.dumps(cache))
        with patch.object(g, "load_cache", return_value=saved), \
             patch.object(g, "call_llm", side_effect=fake_llm):
            highlights2 = g.summarize(results2, START, NOW, write_cache=False)
        self.assertEqual(calls, [])
        self.assertEqual(highlights2, ["今日要点"])
        self.assertEqual(results2[0]["points"], ["发布新版本", "第二条发布"])

    def test_announcements_summary_and_fallback(self):
        results = self.make_results(count=10)
        results[0]["official"] = [{"text": "关于额度调整的说明。感谢大家支持。"}]
        def fake_llm(messages, **kwargs):
            return json.dumps({"highlights": [], "groups": [{"index": 0, "points": ["要点一"], "announcements": ["老套餐取消周限"]}]}, ensure_ascii=False)
        with patch.object(g, "load_cache", return_value={}), patch.object(g, "save_cache"), patch.object(g, "call_llm", side_effect=fake_llm):
            g.summarize(results, START, NOW, write_cache=False)
        self.assertEqual(results[0]["announcements"], ["老套餐取消周限"])
        results2 = self.make_results(count=10)
        results2[0]["official"] = [{"text": "关于额度调整的说明。感谢大家支持。"}]
        def fake_llm2(messages, **kwargs):
            return json.dumps({"groups": [{"index": 0, "points": ["要点一"]}]}, ensure_ascii=False)
        with patch.object(g, "load_cache", return_value={}), patch.object(g, "save_cache"), patch.object(g, "call_llm", side_effect=fake_llm2):
            g.summarize(results2, START, NOW, write_cache=False)
        self.assertEqual(results2[0]["announcements"], ["关于额度调整的说明。感谢大家支持。"])

    def test_announcement_summary_keeps_more_detail(self):
        detail = "额" * 100
        self.assertEqual(g._points([detail], 2, g.ANNOUNCEMENT_SUMMARY_MAX), [detail])
        kept = g._points(["细" * 200], 2, g.ANNOUNCEMENT_SUMMARY_MAX)[0]
        self.assertEqual(len(kept), g.ANNOUNCEMENT_SUMMARY_MAX)
        self.assertTrue(kept.endswith("…"))
        self.assertIn("不超过 140 字", g.SYSTEM_PROMPT)
        messages = g.build_llm_messages(
            [{"index": 0, "title": "T", "count": 1, "official": [{"text": "公告原文"}]}], START, NOW)
        self.assertIn("不超过 140 字", messages[1]["content"])
        self.assertEqual(g._fallback_announcement("第一句。第二句。第三句。"), "第一句。第二句。")

    def test_prune_cache_removes_expired_entries(self):
        now_ts = int(datetime.datetime.now().timestamp())
        cache = {"keep": {"created_at": now_ts, "points": ["a"]},
                 "old": {"created_at": now_ts - 8 * 86400, "points": ["b"]}}
        kept, pruned = g._prune_cache(cache)
        self.assertIn("keep", kept)
        self.assertNotIn("old", kept)
        self.assertEqual(pruned, 1)

class TestTagSync(unittest.TestCase):
    def test_sync_updates_config_file_and_reports_changes(self):
        config = {"feed_group_id": "ofg_x", "groups": [
            {"name": "A", "title": "A群", "chat_id": "oc_1", "official_senders": []},
            {"name": "B", "title": "B群", "chat_id": "oc_2", "official_senders": ["ou_b"]},
        ]}
        with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8") as f:
            json.dump(config, f); f.flush()
            tag_rows = [{"chat_id": "oc_1", "title": "A群"}, {"chat_id": "oc_3", "title": "C用户群 1"}]
            with patch.dict(os.environ, {"DIGEST_GROUPS_FILE": f.name}), \
                 patch.object(g, "fetch_tag_groups", return_value=tag_rows):
                specs, changes = g.sync_tag_groups(write=True)
                saved = json.loads(open(f.name, encoding="utf-8").read())
        self.assertEqual([s["chat_id"] for s in specs], ["oc_1", "oc_3"])
        self.assertEqual(specs[1]["name"], "C")
        self.assertTrue(any("新增群" in c for c in changes))
        self.assertTrue(any("移除群" in c for c in changes))
        self.assertEqual([r["chat_id"] for r in saved["groups"]], ["oc_1", "oc_3"])


class TestPlaceholderAndConfig(unittest.TestCase):
    def test_placeholder_send_and_update_use_lark_cli(self):
        sent = {"stdout": json.dumps({"ok": True, "data": {"message_id": "om_1"}}), "stderr": "", "returncode": 0}
        proc = type("P", (), sent)()
        with patch.dict(os.environ, {"DIGEST_PUSH_CHAT_ID": "oc_chat", "DIGEST_PUSH_AS": "user"}), \
             patch.object(g, "lark_cli_path", return_value="/bin/lark-cli"), \
             patch.object(g.subprocess, "run", return_value=proc) as mock_run:
            mid = g.send_placeholder_card(NOW)
            g.update_placeholder_card(mid, {"schema": "2.0"})
        self.assertEqual(mid, "om_1")
        first = mock_run.call_args_list[0].args[0]
        self.assertIn("+messages-send", first)
        self.assertIn("oc_chat", first)
        second = mock_run.call_args_list[1].args[0]
        self.assertIn("PATCH", second)
        self.assertTrue(second[3].endswith("/messages/om_1"))

    def test_check_config_ok_and_missing_key(self):
        env = {"DIGEST_LLM_BASE_URL": "https://llm.example.com/v1", "DIGEST_LLM_API_KEY": "test-key",
               "FEISHU_WEBHOOK": "https://open.feishu.cn/open-apis/bot/v2/hook/xxx"}
        with patch.dict(os.environ, env, clear=False), patch.object(g, "lark_cli_path", return_value="/bin/lark-cli"), \
             patch.object(g, "lark_cli_preflight", return_value=None), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            rc = g.check_config()
        self.assertEqual(rc, 0)
        self.assertIn("配置检查通过", out.getvalue())
        with patch.dict(os.environ, {"DIGEST_LLM_BASE_URL": "", "DIGEST_LLM_API_KEY": ""}, clear=False), \
             patch.object(g, "lark_cli_path", return_value="/bin/lark-cli"), \
             patch.object(g, "lark_cli_preflight", return_value=None), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc2 = g.check_config()
        self.assertEqual(rc2, 2)

    def test_call_llm_metrics_include_reasoning_and_cost(self):
        payload = {"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}],
                   "usage": {"prompt_tokens": 10, "completion_tokens": 5,
                             "completion_tokens_details": {"reasoning_tokens": 0},
                             "opencode": {"list_cost": 0.0012}}}
        class Resp:
            def read(self): return json.dumps(payload).encode()
            def __enter__(self): return self
            def __exit__(self, *a): return False
        env = {"DIGEST_LLM_BASE_URL": "https://llm.example.com/v1", "DIGEST_LLM_API_KEY": "test-key"}
        metrics = {"llm_calls": []}
        with patch.dict(os.environ, env, clear=False), patch.object(g.urllib.request, "urlopen", return_value=Resp()):
            g.call_llm([{"role": "user", "content": "hi"}], metrics=metrics)
        call = metrics["llm_calls"][0]
        self.assertEqual(call["reasoning_tokens"], 0)
        self.assertAlmostEqual(call["list_cost_usd"], 0.0012)
        self.assertEqual(call["label"], "summary")

    def test_call_llm_label_is_recorded_for_compress(self):
        payload = {"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}],
                   "usage": {"prompt_tokens": 1, "completion_tokens": 1}}
        class Resp:
            def read(self): return json.dumps(payload).encode()
            def __enter__(self): return self
            def __exit__(self, *a): return False
        env = {"DIGEST_LLM_BASE_URL": "https://llm.example.com/v1", "DIGEST_LLM_API_KEY": "test-key"}
        metrics = {"llm_calls": []}
        with patch.dict(os.environ, env, clear=False), patch.object(g.urllib.request, "urlopen", return_value=Resp()):
            g.call_llm([{"role": "user", "content": "hi"}], metrics=metrics, label="compress")
        self.assertEqual(metrics["llm_calls"][0]["label"], "compress")

    def test_mark_phase_accumulates_and_ignores_missing_metrics(self):
        g._mark_phase(None, "fetch", time.monotonic())
        metrics = {}
        g._mark_phase(metrics, "fetch", time.monotonic() - 0.05)
        g._mark_phase(metrics, "fetch", time.monotonic())
        self.assertGreaterEqual(metrics["phases"]["fetch"], 50)
        self.assertNotIn("fetch", {k for k in metrics if k != "phases"})


class TestAutosyncDefaults(unittest.TestCase):
    def test_autosync_off_by_default(self):
        with patch.dict(os.environ, {"DIGEST_GROUP_AUTOSYNC": ""}, clear=False):
            self.assertFalse(g._autosync_enabled())
        with patch.dict(os.environ, {"DIGEST_GROUP_AUTOSYNC": "1"}, clear=False):
            self.assertTrue(g._autosync_enabled())

    def test_manual_sync_groups_reports_and_alerts(self):
        with patch.object(g, "lark_cli_preflight", return_value=None), \
             patch.object(g, "sync_tag_groups", return_value=(["A"], ["新增群：X"])), \
             patch.object(g, "send_alert") as alert, \
             contextlib.redirect_stdout(io.StringIO()) as out:
            rc = g.sync_groups()
        self.assertEqual(rc, 0)
        self.assertIn("新增群：X", out.getvalue())
        alert.assert_called_once()

    def test_manual_sync_groups_no_changes(self):
        with patch.object(g, "lark_cli_preflight", return_value=None), \
             patch.object(g, "sync_tag_groups", return_value=(["A"], [])), \
             patch.object(g, "send_alert") as alert, \
             contextlib.redirect_stdout(io.StringIO()) as out:
            rc = g.sync_groups()
        self.assertEqual(rc, 0)
        self.assertIn("无需更新", out.getvalue())
        alert.assert_not_called()


class TestSortResults(unittest.TestCase):
    def test_sorted_by_message_count_desc(self):
        results = [
            {"index": 0, "name": "A", "count": 10},
            {"index": 1, "name": "B", "count": 30},
            {"index": 2, "name": "C", "count": 20},
            {"index": 3, "name": "D", "count": 0, "error": "x"},
        ]
        ordered = g.sort_results(results)
        self.assertEqual([r["name"] for r in ordered], ["B", "C", "A", "D"])


class TestCardV2(unittest.TestCase):
    def test_card_renders_highlights_and_flat_points_without_categories(self):
        results = [{"index": 0, "name": "Kimi Code", "title": "Kimi Code用户群 3️⃣", "count": 10,
                    "error": "", "note": "", "official": [{"text": "公告原文"}],
                    "announcements": ["公告简要摘要"],
                    "points": ["要点一", "要点二", "要点三"]}]
        card = g.build_card(results, NOW, START, ["今日必看一"])
        body = json.dumps(card["body"], ensure_ascii=False)
        self.assertIn("今日必看", body)
        self.assertIn("• 要点一", body)
        self.assertIn("• 公告简要摘要", body)
        self.assertNotIn("公告原文", body)
        for label in ("本群焦点", "新模型与发布", "实测与踩坑", "争议与吐槽", "实用资源", "其他讨论", "collapsible_panel"):
            self.assertNotIn(label, body)
        text = g.build_fallback_text(results, NOW, START, ["今日必看一"])
        self.assertIn("今日必看", text)
        self.assertIn("【官方公告】公告简要摘要", text)
        self.assertIn("• 要点一", text)
        prev = g.preview(results, NOW, START, ["今日必看一"])
        self.assertIn("今日必看", prev)
        self.assertIn("• 要点一", prev)

if __name__ == "__main__":
    unittest.main()
