"""离线测试：coding plan 群日报的抓取、分层保留、摘要、卡片、重试与缓存（不访问网络）。"""

from __future__ import annotations

import contextlib
import datetime
import io
import json
import os
import time
import unittest
from unittest.mock import patch

from notifier import groupdigest as g
from notifier.config import ConfigError

BJ = datetime.timezone(datetime.timedelta(hours=8))
NOW = datetime.datetime(2026, 12, 23, 12, 0, 19, tzinfo=BJ)
START = NOW - datetime.timedelta(hours=g.WINDOW_HOURS)


def msg(sender, content, mtype="text", time="2026-12-23 10:00", **extra):
    data = {
        "message_id": "om_x", "msg_type": mtype, "content": content,
        "create_time": time, "deleted": False,
        "sender": {"name": sender, "id": "ou_x"},
    }
    data.update(extra)
    return data


def llm_reply(indices=(0, 1, 2, 3)):
    return json.dumps({"groups": [
        {
            "index": i,
            "releases": ["默认消息的进展要点一（12-23 10:00 张三）"],
            "tests": ["默认消息的踩坑要点二（12-23 10:00 李四）"],
        }
        for i in indices
    ]}, ensure_ascii=False)


def compress_reply(messages):
    return "[12-23 10:00] 张三: 压缩后的中间要点"


class TestFormatting(unittest.TestCase):
    def test_clean_content_converts_media_and_at_tags(self):
        self.assertEqual(g.clean_content("image", "[Image: img_x]"), "[图片]")
        self.assertEqual(g.clean_content("sticker", "[Sticker]"), "[表情]")
        self.assertEqual(g.clean_content("file", '<file key="file_x" name="demo.html"/>'), "[文件: demo.html]")
        self.assertEqual(
            g.clean_content("post", '<at user_id="all"></at> **关于套餐调整**'),
            "@所有人 **关于套餐调整**",
        )
        self.assertEqual(
            g.clean_content("post", "![Image](img_v3_xx)\n正文  第一行\n第二行"),
            "[图片] 正文 第一行 第二行",
        )

    def test_format_message_skips_deleted_and_system_and_includes_replies(self):
        self.assertEqual(g.format_message(msg("a", "x", deleted=True)), [])
        self.assertEqual(g.format_message(msg("a", "x", mtype="system")), [])
        lines = g.format_message(msg(
            "张三", "主楼消息", time="2026-12-23 10:05",
            thread_replies=[
                msg("李四", "回复一", time="2026-12-23 10:06"),
                msg("王五", "已撤回", time="2026-12-23 10:07", deleted=True),
            ],
        ))
        self.assertEqual(lines[0], "[12-23 10:05] 张三: 主楼消息")
        self.assertEqual(len(lines), 2)
        self.assertIn("↳ [12-23 10:06] 李四: 回复一", lines[1])

    def test_format_message_truncates_long_content(self):
        lines = g.format_message(msg("张三", "长" * 400))
        self.assertTrue(lines[0].endswith("…"))
        self.assertLessEqual(len(lines[0]), len("[12-23 10:00] 张三: ") + g.MESSAGE_LEN)

    def test_group_lines_folds_consecutive_short_repeated_messages(self):
        messages = [
            msg("甲", "退款", time="2026-12-23 10:00"),
            msg("乙", "退款", time="2026-12-23 10:01"),
            msg("丙", "退款", time="2026-12-23 10:02"),
            msg("丁", "另一条消息", time="2026-12-23 10:03"),
        ]
        lines = g.group_lines(messages)
        self.assertEqual(len(lines), 2)
        self.assertIn("退款（×3）", lines[0][0])

    def test_line_priority_order(self):
        self.assertEqual(g.line_priority("[12-23 10:00] 【官方公告】甲: 公告"), 3)
        self.assertEqual(g.line_priority("[12-23 10:00] 甲: 看 https://a.cn/x"), 2)
        self.assertEqual(g.line_priority("[12-23 10:00] 甲: " + "长" * 60), 1)
        self.assertEqual(g.line_priority("[12-23 10:00] 甲: 短消息"), 0)

    def test_render_lines_keeps_high_priority_and_drops_low_priority(self):
        lines = [
            ("[12-23 09:00] 甲: 短消息0", 0),
            ("[12-23 09:01] 甲: 短消息1", 0),
            ("[12-23 10:00] 【官方公告】乙: 重要公告", 3),
            ("[12-23 10:05] 丙: https://a.cn", 2),
        ]
        text, kept, omitted = g.render_lines(lines, 70)
        self.assertIn("【官方公告】", text)
        self.assertIn("https://a.cn", text)
        self.assertNotIn("短消息0", text)
        self.assertEqual(omitted, 2)
        self.assertEqual(kept, 2)
        self.assertIn("已省略较早或较低优先级的 2 行", text)


class TestBudget(unittest.TestCase):
    def test_large_group_gets_more_budget_than_small_group(self):
        def group(name, target_chars):
            lines = []
            raw = 0
            i = 0
            while raw < target_chars:
                text = "[12-23 10:%02d] 甲: 短消息%04d" % (i % 60, i)
                lines.append((text, 0))
                raw += len(text) + 1
                i += 1
            return {"name": name, "all_lines": lines, "raw_chars": raw,
                    "error": "", "lines_total": 0, "lines_kept": 0, "lines_omitted": 0,
                    "budget": 0, "transcript": "", "prompt_text": "", "note": ""}
        big = group("big", 110000)
        mid = group("mid", 50000)
        small = group("small", 3000)
        g._allocate_budgets([big, mid, small])
        self.assertEqual(big["budget"], g.MAX_GROUP_CHARS_BUDGET)
        self.assertGreater(big["budget"], mid["budget"])
        self.assertGreater(mid["budget"], small["budget"])
        self.assertGreaterEqual(big["budget"], g.MIN_GROUP_CHARS_BUDGET)
        self.assertLessEqual(big["budget"], g.MAX_GROUP_CHARS_BUDGET)
        self.assertEqual(small["lines_omitted"], 0)


class TestParseSummary(unittest.TestCase):
    def test_parses_fenced_json_points(self):
        raw = '```json\n{"highlights":["必看"],"groups":[{"index":0,"points":[" 要点 A ",""," 要点 B "]}]}\n```'
        highlights, groups = g.parse_report(raw)
        self.assertEqual(highlights, ["必看"])
        self.assertEqual(groups[0]["points"], ["要点 A", "要点 B"])

    def test_accepts_dict_points_and_strips_citations(self):
        raw = json.dumps({"groups": [{"index": 0, "points": [{"text": "要点 A（12-23 10:00 张三）"}, {"summary": "要点 B"}, {"other": "跳过"}]}]}, ensure_ascii=False)
        self.assertEqual(g.parse_summary(raw)[0]["points"], ["要点 A", "要点 B"])

    def test_accepts_legacy_dimensions_flat(self):
        parsed = g.parse_summary('{"groups":[{"index":1,"releases":["发布"],"tests":["实测"]}]}')
        self.assertEqual(parsed[1]["points"], ["发布", "实测"])

    def test_dedupes_similar_points_and_normalizes_entities(self):
        raw = json.dumps({"groups": [{"index": 0, "points": [
            "kimi code 发布新版本", "Kimi Code 发布新版本！", "minimax 和 opencode 对比"
        ]}]}, ensure_ascii=False)
        points = g.parse_summary(raw)[0]["points"]
        self.assertEqual(len(points), 2)
        self.assertTrue(points[0].startswith("Kimi Code"))
        self.assertIn("MiniMax", points[1])
        self.assertIn("OpenCode", points[1])

    def test_raises_when_not_json_or_no_points(self):
        with self.assertRaises(RuntimeError):
            g.parse_summary("")
        with self.assertRaises(RuntimeError):
            g.parse_summary("no json here")
        with self.assertRaises(RuntimeError):
            g.parse_summary('{"groups":[{"index":0,"points":[]}]}')

class TestCard(unittest.TestCase):
    def results(self):
        return [
            {"index": 0, "name": g.GROUPS[0][0], "title": g.GROUPS[0][1], "count": 10, "error": "", "note": "",
             "official": [{"text": "关于套餐额度调整的说明"}],
             "announcements": ["老套餐取消周限并重置月额度"],
             "points": ["K3.2 Flash 上线", "实用文档"]},
            {"index": 1, "name": g.GROUPS[1][0], "title": g.GROUPS[1][1], "count": 20, "error": "", "note": "",
             "official": [], "points": ["集中吐槽 GLM-5.4"]},
            {"index": 2, "name": g.GROUPS[2][0], "title": g.GROUPS[2][1], "count": 0, "error": "",
             "note": "过去 24 小时暂无新消息", "official": [], "points": []},
            {"index": 3, "name": g.GROUPS[3][0], "title": g.GROUPS[3][1], "count": 0, "error": "xxx",
             "note": "消息获取失败：xxx", "official": [], "points": []},
        ]

    def test_build_card_has_official_and_flat_points(self):
        card = g.build_card(self.results(), NOW, START)
        self.assertEqual(card["header"]["title"]["content"], "coding plan 日报 · 12-23 周三")
        self.assertEqual(card["header"]["subtitle"]["content"], "过去 24 小时 · 共 30 条消息")
        body = json.dumps(card["body"], ensure_ascii=False)
        for name, _title, _cid in g.GROUPS:
            self.assertIn("**%s**" % g.md_escape(name), body)
        self.assertEqual(body.count('"tag": "interactive_container"'), 4)
        self.assertIn("官方公告</font>", body)
        self.assertIn('"tag": "hr"', body)
        self.assertIn("老套餐取消周限并重置月额度", body)
        self.assertNotIn("关于套餐额度调整的说明", body)
        self.assertNotIn("Young", body)
        self.assertIn("• K3.2 Flash 上线", body)
        self.assertIn("• 集中吐槽 GLM-5.4", body)
        for label in ("本群焦点", "新模型与发布", "实测与踩坑", "争议与吐槽", "实用资源", "其他讨论", "collapsible_panel"):
            self.assertNotIn(label, body)
        self.assertIn("过去 24 小时暂无新消息", body)
        self.assertIn("<font color='red'>获取失败</font>", body)
        self.assertNotIn("待核实", body)

    def test_fallback_text_has_official_and_points(self):
        text = g.build_fallback_text(self.results(), NOW, START)
        for name, _title, _cid in g.GROUPS:
            self.assertIn(name, text)
        self.assertIn("Kimi Code 10", text)
        self.assertIn("【官方公告】老套餐取消周限并重置月额度", text)
        self.assertIn("• 集中吐槽 GLM-5.4", text)
        self.assertNotIn("本群焦点", text)

class TestFetch(unittest.TestCase):
    def raw_payload(self, items=None, ok=True, error=None, has_more=False):
        data = {"ok": ok, "identity": "user"}
        if ok:
            data["data"] = {"items": items or [], "has_more": has_more}
        else:
            data["error"] = error or {"message": "missing scope"}
        return json.dumps(data)

    def fresh_cache(self, names=None):
        return {"oc_abc": {"fetched_at": time.time(), "names": names or {"ou_1": "张三"}}}

    def run_fetch(self, stdout="", returncode=0, stderr="", cache=None):
        proc = type("P", (), {"stdout": stdout, "stderr": stderr, "returncode": returncode})()
        with patch.object(g.subprocess, "run", return_value=proc) as mock_run, \
             patch.object(g, "lark_cli_path", return_value="/bin/lark-cli"), \
             patch.object(g, "_load_member_cache", return_value=self.fresh_cache() if cache is None else cache), \
             patch.object(g, "_save_member_cache") as save:
            messages = g.fetch_messages("oc_abc", START, NOW, write_cache=False)
        return messages, mock_run, save

    def test_parses_raw_items_and_passes_second_window(self):
        item = {
            "message_id": "om_1", "msg_type": "text", "parent_id": None,
            "create_time": str(int(START.timestamp() * 1000) + 60000),
            "deleted": False, "sender": {"id": "ou_1"},
            "body": {"content": json.dumps({"text": "hi @_user_1"}, ensure_ascii=False)},
            "mentions": [{"key": "@_user_1", "name": "李四"}],
        }
        msgs, mock_run, _save = self.run_fetch(self.raw_payload(items=[item]))
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["content"], "hi @李四")
        self.assertEqual(msgs[0]["sender"]["name"], "张三")
        self.assertEqual(msgs[0]["msg_type"], "text")
        cmd = mock_run.call_args.args[0]
        self.assertIn("api", cmd)
        self.assertIn("GET", cmd)
        self.assertIn(g.RAW_MESSAGES_PATH, cmd)
        self.assertIn("--as", cmd)
        self.assertIn("--page-all", cmd)
        params = json.loads(cmd[cmd.index("--params") + 1])
        self.assertEqual(params["container_id"], "oc_abc")
        self.assertEqual(params["start_time"], int(START.timestamp()))
        self.assertEqual(params["end_time"], int(NOW.timestamp()))
        self.assertEqual(params["sort_type"], "ByCreateTimeAsc")

    def test_ok_false_with_exit_zero_raises(self):
        with self.assertRaisesRegex(RuntimeError, "missing scope"):
            self.run_fetch(self.raw_payload(ok=False, error={"message": "missing scope"}))

    def test_nonzero_exit_raises(self):
        with self.assertRaises(RuntimeError):
            self.run_fetch("", returncode=1, stderr="boom")

    def test_non_json_output_raises(self):
        with self.assertRaises(RuntimeError):
            self.run_fetch("page 1: 0 groups")

    def test_member_names_are_fetched_and_cached_when_missing(self):
        items = [
            {"message_id": "om_1", "msg_type": "text", "parent_id": None, "create_time": "1798000000000",
             "deleted": False, "sender": {"id": "ou_1"}, "body": {"content": '{"text":"hi"}'}},
            {"message_id": "om_2", "msg_type": "text", "parent_id": None, "create_time": "1798000060000",
             "deleted": False, "sender": {"id": "ou_9"}, "body": {"content": '{"text":"yo"}'}},
        ]
        with patch.object(g, "_load_member_cache", return_value={}), \
             patch.object(g, "_fetch_raw_items", return_value=items) as raw, \
             patch.object(g, "_fetch_member_names", return_value={"ou_1": "张三"}) as members, \
             patch.object(g, "_save_member_cache") as save:
            msgs = g.fetch_messages("oc_abc", START, NOW, write_cache=True)
        self.assertEqual([m["sender"]["name"] for m in msgs], ["张三", "群友ou_9"])
        raw.assert_called_once()
        members.assert_called_once_with("oc_abc")
        save.assert_called_once()
        self.assertEqual(save.call_args.args[2], {"ou_1", "ou_9"})

    def test_member_failure_falls_back_to_placeholder_names(self):
        items = [{"message_id": "om_1", "msg_type": "text", "parent_id": None, "create_time": "1798000000000",
                  "deleted": False, "sender": {"id": "ou_1"}, "body": {"content": '{"text":"hi"}'}}]
        with patch.object(g, "_load_member_cache", return_value={}), \
             patch.object(g, "_fetch_raw_items", return_value=items), \
             patch.object(g, "_fetch_member_names", side_effect=RuntimeError("无权限")), \
             patch.object(g, "_save_member_cache") as save, \
             contextlib.redirect_stderr(io.StringIO()):
            msgs = g.fetch_messages("oc_abc", START, NOW, write_cache=True)
        self.assertEqual(msgs[0]["sender"]["name"], "群友ou_1")
        save.assert_not_called()


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload, ensure_ascii=False).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestCallLlm(unittest.TestCase):
    def test_missing_config_raises(self):
        with patch.dict(os.environ, {"DIGEST_LLM_BASE_URL": "", "DIGEST_LLM_API_KEY": ""}, clear=False):
            with self.assertRaises(ConfigError):
                g.call_llm([{"role": "user", "content": "hi"}])

    def test_posts_openai_compatible_request_and_records_metrics(self):
        payload = {"choices": [{"message": {"content": "{\"groups\":[]}"}}], "usage": {"prompt_tokens": 12, "completion_tokens": 5}}
        env = {
            "DIGEST_LLM_BASE_URL": "https://llm.example.com/v1/",
            "DIGEST_LLM_API_KEY": "test-key", "DIGEST_LLM_MODEL": "",
        }
        metrics = {"llm_calls": []}
        with patch.dict(os.environ, env, clear=False), patch.object(g.urllib.request, "urlopen", return_value=FakeResponse(payload)) as mock_open:
            text = g.call_llm([{"role": "user", "content": "hi"}], metrics=metrics)
        self.assertIn("groups", text)
        req = mock_open.call_args.args[0]
        self.assertEqual(req.full_url, "https://llm.example.com/v1/chat/completions")
        self.assertEqual(req.get_header("Authorization"), "Bearer test-key")
        body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(body["model"], g.DEFAULT_LLM_MODEL)
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(body["reasoning_effort"], "none")
        self.assertNotIn("x-opencode-session", req.headers)
        self.assertEqual(metrics["llm_calls"][0]["model"], g.DEFAULT_LLM_MODEL)
        self.assertEqual(metrics["llm_calls"][0]["prompt_tokens"], 12)

    def test_json_mode_can_be_disabled_for_plain_text(self):
        payload = {"choices": [{"message": {"content": "纯文本要点"}}]}
        env = {"DIGEST_LLM_BASE_URL": "https://llm.example.com/v1", "DIGEST_LLM_API_KEY": "test-key"}
        with patch.dict(os.environ, env, clear=False), patch.object(g.urllib.request, "urlopen", return_value=FakeResponse(payload)) as mock_open:
            text = g.call_llm([{"role": "user", "content": "hi"}], json_mode=False, max_tokens=123)
        self.assertEqual(text, "纯文本要点")
        body = json.loads(mock_open.call_args.args[0].data.decode("utf-8"))
        self.assertNotIn("response_format", body)
        self.assertEqual(body["max_tokens"], 123)

    def test_empty_output_retries_with_doubled_max_tokens(self):
        first = {"choices": [{"finish_reason": "length", "message": {"content": ""}}], "usage": {"prompt_tokens": 10, "completion_tokens": 800}}
        second = {"choices": [{"finish_reason": "stop", "message": {"content": "{\"groups\":[]}"}}], "usage": {"prompt_tokens": 10, "completion_tokens": 50}}
        env = {"DIGEST_LLM_BASE_URL": "https://llm.example.com/v1", "DIGEST_LLM_API_KEY": "test-key"}
        metrics = {"llm_calls": []}
        with patch.dict(os.environ, env, clear=False), patch.object(g.urllib.request, "urlopen", side_effect=[FakeResponse(first), FakeResponse(second)]) as mock_open, contextlib.redirect_stderr(io.StringIO()):
            text = g.call_llm([{"role": "user", "content": "hi"}], max_tokens=100, metrics=metrics)
        self.assertIn("groups", text)
        bodies = [json.loads(c.args[0].data.decode("utf-8")) for c in mock_open.call_args_list]
        self.assertEqual([b["max_tokens"] for b in bodies], [100, 200])
        self.assertEqual(len(metrics["llm_calls"]), 2)
        self.assertFalse(metrics["llm_calls"][0]["ok"])
        self.assertTrue(metrics["llm_calls"][1]["ok"])

    def test_opencode_session_header(self):
        payload = {"choices": [{"message": {"content": "ok"}}]}
        env = {"DIGEST_LLM_BASE_URL": "https://opencode.ai/inference/go/openai/v1", "DIGEST_LLM_API_KEY": "test-key"}
        with patch.dict(os.environ, env, clear=False), patch.object(g.urllib.request, "urlopen", return_value=FakeResponse(payload)) as mock_open:
            g.call_llm([{"role": "user", "content": "hi"}])
        req = mock_open.call_args.args[0]
        self.assertTrue(req.get_header("X-opencode-session"))
        self.assertEqual(json.loads(req.data.decode("utf-8"))["model"], g.DEFAULT_LLM_MODEL)


class TestRun(unittest.TestCase):
    def fake_fetch(self, by_chat=None, failing=()):
        by_chat = by_chat or {}
        def fetch(chat_id, start, end, *args, **kwargs):
            if chat_id in failing:
                raise RuntimeError("HTTP 500")
            return by_chat.get(chat_id, [msg("张三", "默认消息")])
        return fetch

    def run_main(self, fetch, llm_text=None, llm_seq=None):
        calls = {"llm": [], "cards": [], "alerts": [], "models": []}
        cache_store = {}
        seq = list(llm_seq) if llm_seq is not None else None
        def fake_llm(messages, **kwargs):
            calls["llm"].append(messages)
            calls["models"].append(kwargs.get("model"))
            if seq is not None:
                return seq.pop(0) if seq else llm_text
            if callable(llm_text):
                return llm_text(messages)
            return llm_text if llm_text is not None else llm_reply()
        def fake_send(card, fallback_text=None):
            calls["cards"].append((card, fallback_text))
        stack = contextlib.ExitStack()
        stack.enter_context(patch.object(g, "now_beijing", return_value=NOW))
        stack.enter_context(patch.object(g, "fetch_messages", side_effect=fetch))
        stack.enter_context(patch.object(g, "call_llm", side_effect=fake_llm))
        stack.enter_context(patch.object(g.feishu, "send_card", side_effect=fake_send))
        stack.enter_context(patch.object(g, "sync_tag_groups", return_value=([], [])))
        stack.enter_context(patch.object(g, "lark_cli_preflight", return_value=None))
        stack.enter_context(patch.object(g, "record_success", return_value=None))
        stack.enter_context(patch.object(g, "send_alert", side_effect=lambda m: calls["alerts"].append(m)))
        stack.enter_context(patch.object(g, "load_cache", side_effect=lambda: dict(cache_store)))
        stack.enter_context(patch.object(g, "save_cache", side_effect=lambda c: (cache_store.clear(), cache_store.update(c))))
        calls["cache"] = cache_store
        return stack, calls

    def test_dry_run_prints_preview_and_metrics_without_sending(self):
        stack, calls = self.run_main(self.fake_fetch())
        with stack, contextlib.redirect_stdout(io.StringIO()) as out:
            rc = g.run(dry_run=True)
        self.assertEqual(rc, 0)
        self.assertEqual(calls["cards"], [])
        self.assertEqual(calls["cache"], {})
        self.assertEqual(len(calls["llm"]), 1)
        text = out.getvalue()
        self.assertIn("coding plan 日报", text)
        for name, _title, _ in g.GROUPS:
            self.assertIn(name, text)
        self.assertIn("默认消息的进展要点一", text)
        self.assertNotIn("新模型与发布", text)
        self.assertIn("metrics: ", text)
        self.assertIn('"llm_calls"', text)
        prompt = calls["llm"][0][-1]["content"]
        self.assertIn("统计：", prompt)

    def test_dry_run_metrics_include_phase_breakdown(self):
        stack, calls = self.run_main(self.fake_fetch())
        with stack, contextlib.redirect_stdout(io.StringIO()) as out:
            rc = g.run(dry_run=True)
        self.assertEqual(rc, 0)
        metrics_line = next(l for l in out.getvalue().splitlines() if l.startswith("metrics: "))
        metrics = json.loads(metrics_line[len("metrics: "):])
        phases = metrics["phases"]
        for name in ("fetch", "process", "enrich_links", "llm_summary"):
            self.assertIn(name, phases)
            self.assertGreaterEqual(phases[name], 0)
        self.assertNotIn("preflight", phases)
        self.assertNotIn("push", phases)
        self.assertEqual(sum(phases.values()) + metrics["unaccounted_ms"], metrics["duration_ms"])

    def test_sends_one_card_and_second_run_uses_cache(self):
        stack, calls = self.run_main(self.fake_fetch())
        with stack, contextlib.redirect_stdout(io.StringIO()):
            rc1 = g.run()
            rc2 = g.run()
        self.assertEqual((rc1, rc2), (0, 0))
        self.assertEqual(len(calls["cards"]), 2)
        self.assertEqual(len(calls["llm"]), 1)
        self.assertEqual(len(calls["cache"]), 4)
        card, fallback = calls["cards"][0]
        body = json.dumps(card["body"], ensure_ascii=False)
        for name, _title, _ in g.GROUPS:
            self.assertIn("**%s**" % g.md_escape(name), body)
        self.assertIn("默认消息的进展要点一", body)
        self.assertTrue(fallback)

    def test_prompt_only_contains_groups_with_messages(self):
        empty = [msg("x", "sys", mtype="system")]
        stack, calls = self.run_main(self.fake_fetch({g.GROUPS[1][2]: empty}))
        with stack, contextlib.redirect_stdout(io.StringIO()) as out:
            rc = g.run(dry_run=True)
        self.assertEqual(rc, 0)
        prompt = calls["llm"][0][-1]["content"]
        self.assertIn("### 群 0：", prompt)
        self.assertNotIn("### 群 1：", prompt)
        self.assertIn("### 群 2：", prompt)
        self.assertIn("过去 24 小时暂无新消息", out.getvalue())

    def test_one_group_failure_alerts_and_returns_one(self):
        failing = {g.GROUPS[2][2]}
        stack, calls = self.run_main(self.fake_fetch(failing=failing))
        with stack, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = g.run()
        self.assertEqual(rc, 1)
        self.assertEqual(len(calls["cards"]), 1)
        card, _ = calls["cards"][0]
        body = json.dumps(card["body"], ensure_ascii=False)
        self.assertIn("消息获取失败", body)
        self.assertIn("获取失败", body)
        self.assertEqual(len(calls["alerts"]), 1)
        self.assertIn(g.GROUPS[2][0], calls["alerts"][0])
        prompt = calls["llm"][0][-1]["content"]
        self.assertNotIn("### 群 2：", prompt)

    def test_all_groups_failing_raises_alerts_and_sends_nothing(self):
        failing = {item[2] for item in g.GROUPS}
        stack, calls = self.run_main(self.fake_fetch(failing=failing))
        with stack, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(RuntimeError):
                g.run()
        self.assertEqual(calls["cards"], [])
        self.assertEqual(calls["llm"], [])
        self.assertEqual(len(calls["alerts"]), 1)
        self.assertIn("4 个群的消息都读取失败", calls["alerts"][0])

    def test_no_messages_skips_llm(self):
        empty = [msg("x", "sys", mtype="system")]
        stack, calls = self.run_main(self.fake_fetch({item[2]: empty for item in g.GROUPS}))
        with stack, contextlib.redirect_stdout(io.StringIO()):
            rc = g.run(dry_run=True)
        self.assertEqual(rc, 0)
        self.assertEqual(calls["llm"], [])
        self.assertEqual(calls["cards"], [])

    def test_invalid_json_retries_once_then_succeeds(self):
        stack, calls = self.run_main(self.fake_fetch(), llm_seq=["not json", llm_reply()])
        with stack, contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            rc = g.run(dry_run=True)
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls["llm"]), 2)
        self.assertIn("上一次输出无效或缺少群", calls["llm"][1][-1]["content"])
        self.assertIn("默认消息的进展要点一", out.getvalue())

    def test_missing_group_is_retried_then_gets_placeholder(self):
        partial = llm_reply(indices=(0, 1, 2))
        stack, calls = self.run_main(self.fake_fetch(), llm_seq=[partial, partial])
        with stack, contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            rc = g.run(dry_run=True)
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls["llm"]), 2)
        self.assertIn("AI 未返回该群摘要", out.getvalue())
        self.assertIn("OpenCode 1", out.getvalue())

    def test_oversized_group_is_compressed_in_chunks(self):
        big = [msg("张三", "长消息" + "a" * 130, time="2026-12-23 10:00") for _ in range(260)]
        def reply(messages):
            if messages[0]["content"] == g.COMPRESS_PROMPT:
                return compress_reply(messages)
            return llm_reply()
        stack, calls = self.run_main(self.fake_fetch({g.GROUPS[0][2]: big}), llm_text=reply)
        with stack, contextlib.redirect_stdout(io.StringIO()) as out:
            rc = g.run(dry_run=True)
        self.assertEqual(rc, 0)
        compress_calls = [m for m in calls["llm"] if m[0]["content"] == g.COMPRESS_PROMPT]
        self.assertGreaterEqual(len(compress_calls), 2)
        self.assertIn('"compressed": true', out.getvalue())
        metrics_line = next(l for l in out.getvalue().splitlines() if l.startswith("metrics: "))
        phases = json.loads(metrics_line[len("metrics: "):])["phases"]
        self.assertIn("llm_compress", phases)
        self.assertGreaterEqual(phases["llm_compress"], 0)
        final_prompt = calls["llm"][-1][-1]["content"]
        self.assertIn("压缩后的中间要点", final_prompt)

class TestRawMessageAssembly(unittest.TestCase):
    def raw_item(self, mid, parent=None, ts=1798000000000, msg_type="text", content=None, sender="ou_1"):
        return {"message_id": mid, "msg_type": msg_type, "parent_id": parent,
                "create_time": str(ts), "deleted": False, "sender": {"id": sender},
                "body": {"content": content if content is not None else json.dumps({"text": "hi"})}}

    def test_replies_are_grouped_under_root_and_keep_latest(self):
        items = [self.raw_item("om_root")]
        for i in range(60):
            items.append(self.raw_item("om_r%d" % i, parent="om_root", ts=1798000000000 + i * 1000,
                                       content=json.dumps({"text": "r%d" % i})))
        items.append(self.raw_item("om_orphan", parent="om_gone"))
        msgs = g._assemble_messages(items, {"ou_1": "张三"})
        self.assertEqual([m["message_id"] for m in msgs], ["om_root"])
        replies = msgs[0]["thread_replies"]
        self.assertEqual(len(replies), g.THREAD_REPLIES_PER_THREAD)
        self.assertEqual(replies[0]["content"], "r10")
        self.assertEqual(replies[-1]["content"], "r59")

    def test_total_replies_capped_across_threads_prefers_recent(self):
        items = [self.raw_item("om_root%d" % i) for i in range(11)]
        counts = {0: 60, 10: 30}
        for i in range(11):
            for j in range(counts.get(i, 50)):
                items.append(self.raw_item("om_r%d_%d" % (i, j), parent="om_root%d" % i,
                                           ts=1798000000000 + i * 100000 + j * 1000,
                                           content=json.dumps({"text": "r%d_%d" % (i, j)})))
        msgs = g._assemble_messages(items, {})
        by_id = {m["message_id"]: m for m in msgs}
        self.assertEqual(sum(len(m["thread_replies"]) for m in msgs), g.THREAD_REPLIES_TOTAL)
        self.assertEqual(len(by_id["om_root10"]["thread_replies"]), 30)
        # 最早的话题先被截，且保留的是它最近的 20 条（0..59 中的最后 20 条）
        oldest = by_id["om_root0"]["thread_replies"]
        self.assertEqual(len(oldest), 20)
        self.assertEqual(oldest[0]["content"], "r0_40")
        self.assertEqual(oldest[-1]["content"], "r0_59")

    def test_post_rendering_keeps_text_images_mentions_and_title(self):
        post = {"title": "标题", "content": [
            [{"tag": "text", "text": "你好 @_user_1"}],
            [{"tag": "emotion", "emoji_type": "SMILE"}, {"tag": "img", "image_key": "img_1"},
             {"tag": "a", "text": "链接", "href": "https://example.com"}],
        ]}
        content = g._render_content(
            "post", json.dumps(post, ensure_ascii=False), [{"key": "@_user_1", "name": "张三"}])
        self.assertIn("**标题**", content)
        self.assertIn("你好 @张三", content)
        self.assertIn(":SMILE:", content)
        self.assertIn("![Image](img_1)", content)
        self.assertIn("[链接](https://example.com)", content)

    def test_file_interactive_and_placeholder_types(self):
        self.assertEqual(g._render_content("file", json.dumps({"file_name": "a.html"}), None), '<file name="a.html"/>')
        self.assertEqual(g._render_content("interactive", json.dumps({"title": "额度日报"}), None), "[卡片] 额度日报")
        self.assertEqual(g._render_content("image", "{}", None), "")
        self.assertEqual(g._render_content("sticker", "{}", None), "")
        self.assertEqual(g._render_content("text", '{"text":"hi"}', None), "hi")

    def test_placeholder_name_uses_last_four_chars(self):
        items = [self.raw_item("om_1", sender="ou_abcdef123456")]
        msgs = g._assemble_messages(items, {})
        self.assertEqual(msgs[0]["sender"]["name"], "群友3456")


if __name__ == "__main__":
    unittest.main()
