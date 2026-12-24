"""群日报新增能力测试：脱敏、公告抽取、统计、幻觉标注、实体规范和告警。"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from notifier import groupdigest as g
from notifier.config import ConfigError


def msg(sender, content, mtype="text", time="2026-12-23 10:00", **extra):
    data = {"msg_type": mtype, "content": content, "create_time": time,
            "deleted": False, "sender": {"name": sender, "id": "ou_" + sender}}
    data.update(extra)
    return data


class TestRedaction(unittest.TestCase):
    def test_masks_keys_assignments_and_url_secrets(self):
        raw = (
            "sk-abcdefghijklmn oc_sk_abcdefgh_123456 "
            "api_key=my-secret-value authorization=Bearer abc.def.ghi "
            "https://example.com/cb?code=ok&access_token=url-secret&x=1"
        )
        result = g.redact_text(raw)
        for secret in ("abcdefghijklmn", "my-secret-value", "abc.def.ghi", "url-secret"):
            self.assertNotIn(secret, result)
        self.assertIn("code=ok", result)
        self.assertIn("x=1", result)
        self.assertIn("[已脱敏]", result)


class TestOfficial(unittest.TestCase):
    def test_detects_all_mentions_and_configured_sender(self):
        self.assertTrue(g.is_official({"content": '@所有人 通知', "sender": {"id": "ou_a"}}))
        self.assertTrue(g.is_official({"msg_type": "post", "content": '<at user_id="all"></at> 说明', "sender": {"id": "ou_a"}}))
        self.assertTrue(g.is_official({"content": "通知", "mentions": [{"name": "所有人"}]}))
        self.assertTrue(g.is_official({"content": "通知", "sender": {"id": "ou_admin"}}, ("ou_admin",)))
        self.assertFalse(g.is_official({"content": "普通讨论", "sender": {"id": "ou_a"}}))

    def test_forwarded_message_is_not_official(self):
        forwarded = {"msg_type": "merge_forward", "content": "<forwarded_messages>\n@所有人 关于套餐额度调整的说明", "sender": {"id": "ou_a"}}
        self.assertFalse(g.is_official(forwarded))

    def test_extract_official_uses_original_text_and_truncates(self):
        messages = [
            msg("Young", '<at user_id="all"></at> :XmasHat: **关于套餐额度调整的说明** ' + "细节" * 80,
                mtype="post", time="2026-12-23 14:00"),
            msg("用户1", "转发：@所有人 公告", mtype="merge_forward"),
            msg("小助手", "重复公告", time="2026-12-23 14:10"),
        ]
        items = g.extract_official(messages, ("ou_小助手",))
        self.assertEqual(len(items), 2)
        self.assertEqual(set(items[0].keys()), {"text"})
        self.assertTrue(items[0]["text"].startswith("关于套餐额度调整的说明"))
        self.assertLessEqual(len(items[0]["text"]), g.OFFICIAL_MAX_CHARS)
        self.assertTrue(all("转发" not in item["text"] for item in items))

    def test_long_official_text_not_cut_to_100(self):
        long_text = "关于套餐额度调整的说明 " + "说明内容" * 40
        items = g.extract_official([msg("Young", long_text)], ("ou_Young",))
        self.assertGreater(len(items[0]["text"]), 100)
        self.assertLessEqual(len(items[0]["text"]), g.OFFICIAL_MAX_CHARS)

    def test_clean_content_keeps_entity_and_link(self):
        self.assertEqual(g.clean_content("text", "<at user_id=\"ou_1\">张三</at> 看这里"), "@张三 看这里")


class TestTruncationAndFallback(unittest.TestCase):
    def test_merge_forward_keeps_longer_content(self):
        lines = g.format_message(msg("张三", "转发内容" + "x" * 800, mtype="merge_forward"))
        prefix_len = len("[12-23 10:00] 张三: ")
        self.assertGreater(len(lines[0]), prefix_len + g.MESSAGE_LEN)
        self.assertLessEqual(len(lines[0]), prefix_len + g.MERGE_FORWARD_LEN)

    def test_compress_chunk_failure_falls_back_to_raw_excerpt(self):
        import datetime
        chunk = "原始记录" * 100
        with patch.object(g, "call_llm", side_effect=RuntimeError("boom")):
            out = g._compress_chunk(
                {"title": "群"}, chunk,
                datetime.datetime(2026, 12, 24, 10, 0),
                datetime.datetime(2026, 12, 24, 11, 0),
                None,
            )
        self.assertEqual(out, g.cut(chunk, 3500))


class TestStatsAndVerify(unittest.TestCase):
    def test_group_stats_counts_senders_words_replies_links(self):
        messages = [
            msg("张三", "Kimi 额度又调整了吗 https://a.cn/x", thread_replies=[msg("李四", "退款吧")]),
            msg("李四", "套餐退款"),
        ]
        stats = g.group_stats(messages)
        self.assertIn("活跃发言", stats)
        self.assertIn("张三", stats)
        self.assertIn("热词", stats)
        self.assertIn("额度", stats)
        self.assertIn("话题回复 1 条", stats)
        self.assertIn("含链接 1 条", stats)

    def test_normalize_entities(self):
        text = g.normalize_entities("kimi code、minimax、opencode go、deepseek 和 glm-5.4")
        self.assertIn("Kimi Code", text)
        self.assertIn("MiniMax", text)
        self.assertIn("OpenCode Go", text)
        self.assertIn("DeepSeek", text)
        self.assertIn("GLM-5.4", text)


class TestConfiguration(unittest.TestCase):
    def test_loads_external_group_file(self):
        payload = {"groups": [{"name": "短名", "title": "完整群名", "chat_id": "oc_test", "official_senders": ["ou_admin"]}]}
        with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8") as f:
            json.dump(payload, f)
            f.flush()
            with patch.dict(os.environ, {"DIGEST_GROUPS_FILE": f.name}):
                specs = g.group_specs()
        self.assertEqual(specs[0]["name"], "短名")
        self.assertEqual(specs[0]["official_senders"], ["ou_admin"])

    def test_window_must_be_positive_integer(self):
        with patch.dict(os.environ, {"DIGEST_WINDOW_HOURS": "0"}):
            with self.assertRaises(ConfigError):
                g.window_hours()
        with patch.dict(os.environ, {"DIGEST_WINDOW_HOURS": "36"}):
            self.assertEqual(g.window_hours(), 36)


class TestAlerts(unittest.TestCase):
    def test_fatal_failure_alerts_user(self):
        with patch.object(g, "collect", side_effect=RuntimeError("网络失败")), \
             patch.object(g, "lark_cli_preflight", return_value=None), \
             patch.object(g, "send_alert") as alert:
            with self.assertRaises(RuntimeError):
                g.run()
        alert.assert_called_once()
        self.assertIn("网络失败", alert.call_args.args[0])

    def test_placeholder_updated_with_error_card_when_pipeline_fails(self):
        with patch.dict(os.environ, {"DIGEST_PUSH_CHAT_ID": "oc_chat"}), \
             patch.object(g, "lark_cli_preflight", return_value=None), \
             patch.object(g, "sync_tag_groups", return_value=([], [])), \
             patch.object(g, "send_placeholder_card", return_value="om_1"), \
             patch.object(g, "collect", side_effect=RuntimeError("全部超时")), \
             patch.object(g, "update_placeholder_card") as update, \
             patch.object(g, "send_alert"), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(RuntimeError):
                g.run()
        update.assert_called_once()
        self.assertEqual(update.call_args.args[0], "om_1")
        card = update.call_args.args[1]
        dumped = json.dumps(card, ensure_ascii=False)
        self.assertIn("生成失败", dumped)
        self.assertIn("全部超时", dumped)

    def test_dry_run_never_alerts(self):
        with patch.object(g, "collect", side_effect=RuntimeError("网络失败")), patch.object(g, "send_alert") as alert:
            with self.assertRaises(RuntimeError):
                g.run(dry_run=True)
        alert.assert_not_called()


if __name__ == "__main__":
    unittest.main()
