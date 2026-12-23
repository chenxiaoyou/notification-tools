"""离线测试：coding plan 群日报的抓取、分层保留、摘要、卡片、重试与缓存（不访问网络）。"""

from __future__ import annotations

import contextlib
import datetime
import io
import json
import os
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
        lines = g.format_message(msg("张三", "长" * 300))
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
    def test_parses_fenced_json_sections(self):
        raw = '```json\n{"groups":[{"index":0,"releases":[" 要点 A ",""," 要点 B "],"tests":["实测"],"controversy":[],"resources":[]}]}\n```'
        parsed = g.parse_summary(raw)
        self.assertEqual(parsed[0]["releases"], ["要点 A", "要点 B"])
        self.assertEqual(parsed[0]["tests"], ["实测"])
        self.assertNotIn("controversy", parsed[0])

    def test_accepts_dict_points_with_summary_key(self):
        raw = json.dumps({"groups": [{"index": 0, "tests": [{"summary": "要点 A"}, {"text": "要点 B"}, {"other": "跳过"}]}]}, ensure_ascii=False)
        self.assertEqual(g.parse_summary(raw)[0]["tests"], ["要点 A", "要点 B"])

    def test_accepts_legacy_summary_as_general(self):
        parsed = g.parse_summary('{"groups":[{"index":1,"summary":["旧要点"]}]}')
        self.assertEqual(parsed[1]["general"], ["旧要点"])

    def test_dedupes_similar_points_and_normalizes_entities(self):
        raw = json.dumps({"groups": [{"index": 0, "releases": [
            "kimi code 发布新版本", "Kimi Code 发布新版本！", "minimax 和 opencode 对比"
        ]}]}, ensure_ascii=False)
        points = g.parse_summary(raw)[0]["releases"]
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
            g.parse_summary('{"groups":[{"index":0,"releases":[]}]}')


class TestCard(unittest.TestCase):
    def results(self):
        return [
            {"index": 0, "name": g.GROUPS[0][0], "title": g.GROUPS[0][1], "count": 10, "error": "", "note": "",
             "official": [{"time": "12-23 14:00", "sender": "Young", "text": "关于套餐额度调整的说明"}],
             "sections": {"releases": ["K3.2 Flash 上线（12-23 10:00 张三）"], "resources": ["实用文档（12-23 10:00 李四）"]}},
            {"index": 1, "name": g.GROUPS[1][0], "title": g.GROUPS[1][1], "count": 20, "error": "", "note": "",
             "official": [], "sections": {"controversy": ["集中吐槽（12-23 10:00 王五）"]}},
            {"index": 2, "name": g.GROUPS[2][0], "title": g.GROUPS[2][1], "count": 0, "error": "",
             "note": "过去 24 小时暂无新消息", "official": [], "sections": {}},
            {"index": 3, "name": g.GROUPS[3][0], "title": g.GROUPS[3][1], "count": 0, "error": "xxx",
             "note": "消息获取失败：xxx", "official": [], "sections": {}},
        ]

    def test_build_card_contains_sections_and_official(self):
        card = g.build_card(self.results(), NOW, START)
        self.assertEqual(card["header"]["title"]["content"], "coding plan 日报 · 12-23 周三")
        self.assertEqual(card["header"]["subtitle"]["content"], "过去 24 小时 · 共 30 条消息")
        body = json.dumps(card["body"], ensure_ascii=False)
        for name, _title, _cid in g.GROUPS:
            self.assertIn("**%s**" % g.md_escape(name), body)
        self.assertEqual(body.count('"tag": "interactive_container"'), 4)
        self.assertIn("<font color='orange'>官方公告</font>", body)
        self.assertIn("官方公告</font>", body)
        self.assertIn("关于套餐额度调整的说明", body)
        self.assertIn("12-23 14:00 Young", body)
        self.assertIn("**新模型与发布**", body)
        self.assertIn("**实用资源**", body)
        self.assertIn("**争议与吐槽**", body)
        self.assertNotIn("**实测与踩坑**", body)
        self.assertIn("过去 24 小时暂无新消息", body)
        self.assertIn("<font color='red'>获取失败</font>", body)
        self.assertNotIn("摘要由 AI 生成", body)
        self.assertNotIn("时间范围", body)

    def test_fallback_text_mentions_groups_and_sections(self):
        text = g.build_fallback_text(self.results(), NOW, START)
        for name, _title, _cid in g.GROUPS:
            self.assertIn(name, text)
        self.assertIn("Kimi Code 10", text)
        self.assertIn("【官方公告】关于套餐额度调整的说明", text)
        self.assertIn("【新模型与发布】K3.2 Flash 上线", text)
        self.assertIn("【争议与吐槽】集中吐槽", text)


class TestCardFormatting(unittest.TestCase):
    def test_md_point_highlights_citation_and_pending_flag(self):
        self.assertEqual(
            g._md_point("K3.2 上线（12-23 10:00 张三）"),
            "K3.2 上线 <font color='grey'>（12-23 10:00 张三）</font>",
        )
        rendered = g._md_point("夸张结论（12-23 10:00 李四）（待核实）")
        self.assertIn("<font color='grey'>（12-23 10:00 李四）</font>", rendered)
        self.assertIn("<font color='red'>待核实</font>", rendered)

    def test_fit_point_keeps_citation_when_truncating_body(self):
        point = "长" * 120 + "（12-23 10:00 张三）"
        fitted = g._fit_point(point)
        self.assertTrue(fitted.endswith("（12-23 10:00 张三）"))
        self.assertLessEqual(len(fitted), g.POINT_CUT_CHARS)


class TestFetch(unittest.TestCase):
    def payload(self, ok=True, messages=None, error=None):
        data = {"ok": ok, "identity": "user"}
        if ok:
            data["data"] = {"messages": messages or [], "has_more": False}
        else:
            data["error"] = error or {"message": "missing scope"}
        return json.dumps(data)

    def run_fetch(self, stdout="", returncode=0, stderr=""):
        proc = type("P", (), {"stdout": stdout, "stderr": stderr, "returncode": returncode})()
        with patch.object(g.subprocess, "run", return_value=proc) as mock_run, patch.object(g, "lark_cli_path", return_value="/bin/lark-cli"):
            messages = g.fetch_messages("oc_abc", START, NOW)
        return messages, mock_run

    def test_parses_messages_and_passes_time_window(self):
        msgs, mock_run = self.run_fetch(self.payload(messages=[msg("张三", "hi")]))
        self.assertEqual(len(msgs), 1)
        cmd = mock_run.call_args.args[0]
        self.assertIn("oc_abc", cmd)
        self.assertIn("--as", cmd)
        self.assertIn(START.isoformat(timespec="seconds"), cmd)
        self.assertIn(NOW.isoformat(timespec="seconds"), cmd)
        self.assertIn("--page-all", cmd)

    def test_ok_false_with_exit_zero_raises(self):
        with self.assertRaisesRegex(RuntimeError, "missing scope"):
            self.run_fetch(self.payload(ok=False, error={"message": "missing scope"}))

    def test_nonzero_exit_raises(self):
        with self.assertRaises(RuntimeError):
            self.run_fetch("", returncode=1, stderr="boom")

    def test_non_json_output_raises(self):
        with self.assertRaises(RuntimeError):
            self.run_fetch("page 1: 0 groups")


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
        def fetch(chat_id, start, end):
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
        self.assertIn("新模型与发布", text)
        self.assertIn("实测与踩坑", text)
        self.assertIn("metrics: ", text)
        self.assertIn('"llm_calls"', text)
        prompt = calls["llm"][0][-1]["content"]
        self.assertIn("统计：", prompt)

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
        self.assertIn("四个群的消息都读取失败", calls["alerts"][0])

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
        final_prompt = calls["llm"][-1][-1]["content"]
        self.assertIn("压缩后的中间要点", final_prompt)

if __name__ == "__main__":
    unittest.main()
