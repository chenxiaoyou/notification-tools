"""normalize-doc 规则测试：全角转半角、间距、行内代码与 payload 规范化。"""
from __future__ import annotations

import unittest

from notifier.textnorm import normalize_payload, normalize_text


class TestNormalizeText(unittest.TestCase):
    def test_fullwidth_and_punctuation_examples(self):
        cases = [
            (
                "He said：「Okay！Try again？」Then he continued。",
                'He said: " Okay! Try again? " Then he continued.',
            ),
            (
                "However,from a personal long term life planning perspective",
                "However, from a personal long term life planning perspective",
            ),
            (
                "Use ＧＰＴ５ to write ３ articles，taking １０ minutes。",
                "Use GPT5 to write 3 articles, taking 10 minutes.",
            ),
            (
                "Version ２ supports Python３.１２，progress is ５０%，price is ￥９９。",
                "Version 2 supports Python3.12, progress is 50%, price is ¥99.",
            ),
            (
                "Chinese（ＡＢＣ１２３）test。",
                "Chinese( ABC123) test.",
            ),
            (
                "“单向依赖”允许上层直接复用更底层的通用能力",
                '"单向依赖"允许上层直接复用更底层的通用能力',
            ),
            (
                "架构原则：“单向依赖”，上层模块直接复用更底层的通用能力。",
                '架构原则: "单向依赖", 上层模块直接复用更底层的通用能力.',
            ),
            (
                "这是一段普通中文，温度是25度。",
                "这是一段普通中文, 温度是 25 度.",
            ),
            (
                "**Task05 保 2 冲 3 策略**:官方 Task05 评审要求任选 1–2 章,本计划按 4 天冲刺全部 3 章排期,同时",
                "**Task05 保 2 冲 3 策略**: 官方 Task05 评审要求任选 1–2 章, 本计划按 4 天冲刺全部 3 章排期, 同时",
            ),
            (
                "先执行brew install ffmpeg，进度到达50%后开始转码。",
                "先执行 `brew install ffmpeg`, 进度到达 50% 后开始转码.",
            ),
        ]
        for raw, expected in cases:
            self.assertEqual(normalize_text(raw), expected)

    def test_technical_terms_and_protected_spans(self):
        out = normalize_text("调用kimi code和GLM-5.4接口，见https://example.com/a?x=1&y=2。")
        self.assertIn("`kimi code`", out)
        self.assertIn("`GLM-5.4`", out)
        self.assertIn("调用 `kimi code` 和 `GLM-5.4` 接口, 见 https://example.com/a?x=1&y=2.", out.replace("kimi code", "kimi code"))
        self.assertIn("https://example.com/a?x=1&y=2", out)

    def test_markdown_and_html_tags_preserved(self):
        raw = "**<font color='orange'>官方公告</font>**\n- 额度调整，速度变快了。"
        out = normalize_text(raw)
        self.assertIn("<font color='orange'>官方公告</font>", out)
        self.assertIn("**<font color='orange'>官方公告</font>**", out)
        self.assertIn("- 额度调整, 速度变快了.", out)

    def test_bold_titles_keep_plain_terms(self):
        self.assertEqual(normalize_text("**Kimi Code**"), "**Kimi Code**")
        self.assertEqual(normalize_text("**GLM Coding**"), "**GLM Coding**")
        self.assertEqual(normalize_text("**StepFun**"), "**StepFun**")
        self.assertEqual(normalize_text("**Kimi Code** 更新"), "**Kimi Code** 更新")
        self.assertEqual(normalize_text("**标题** 普通 Kimi"), "**标题** 普通 `Kimi`")

    def test_existing_inline_code_untouched(self):
        raw = "运行 `./run.sh groupdigest --dry-run`，然后看日志。"
        out = normalize_text(raw)
        self.assertIn("`./run.sh groupdigest --dry-run`", out)
        self.assertEqual(out, "运行 `./run.sh groupdigest --dry-run`, 然后看日志.")

    def test_normalize_payload_only_touches_text_fields(self):
        payload = {
            "msg_type": "interactive",
            "card": {
                "header": {"title": {"tag": "plain_text", "content": "AI热点榜，每日更新。"}},
                "body": {"elements": [{"tag": "markdown", "content": "**官方公告**:ok"}, {"tag": "link", "url": "https://example.com/a?x=1"}]},
                "template": "turquoise",
            },
        }
        out = normalize_payload(payload)
        self.assertEqual(out["card"]["header"]["title"]["content"], "AI 热点榜, 每日更新.")
        self.assertEqual(out["card"]["body"]["elements"][0]["content"], "**官方公告**: ok")
        self.assertEqual(out["card"]["body"]["elements"][1]["url"], "https://example.com/a?x=1")
        self.assertEqual(out["card"]["template"], "turquoise")
        self.assertEqual(payload["card"]["header"]["title"]["content"], "AI热点榜，每日更新。")


if __name__ == "__main__":
    unittest.main()
