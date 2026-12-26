"""离线回归测试：不访问网络、不调用模型、不发送飞书消息。"""

from __future__ import annotations

import contextlib
import datetime
import io
import json
import unittest
from unittest.mock import patch

from notifier import stocks as s

NOW = datetime.datetime(2026, 12, 26, 10, 0)  # 周六
START = datetime.date(2026, 12, 21)
END = datetime.date(2026, 12, 25)
NAMES = [stock.name for stock in s.STOCKS]


def make_bars(pcts, start_close=100.0):
    """构造截至 2026-12-25 的日 K：pcts 为从第二周开始每周的周涨跌幅（%）。"""
    weeks = len(pcts) + 1
    end_monday = datetime.date(2026, 12, 21)
    bars = []
    close = start_close
    for wi in range(weeks):
        monday = end_monday - datetime.timedelta(weeks=weeks - 1 - wi)
        target = close if wi == 0 else close * (1 + pcts[wi - 1] / 100.0)
        for day in range(5):
            d = monday + datetime.timedelta(days=day)
            if wi == 0:
                value = target
            else:
                value = close + (target - close) * (day + 1) / 5.0
            bars.append({"date": d.isoformat(), "close": round(value, 4)})
        close = target
    return bars


def sina_text(bars):
    rows = [
        {"d": b["date"], "o": str(b["close"]), "h": str(b["close"]), "l": str(b["close"]),
         "c": str(b["close"]), "v": "1", "a": "1"}
        for b in bars
    ]
    return json.dumps(rows)


def tencent_text(symbol, bars, key="qfqday"):
    rows = [
        [b["date"], str(b["close"]), str(b["close"]), str(b["close"]), str(b["close"]), "1"]
        for b in bars
    ]
    return json.dumps({"code": 0, "data": {symbol: {key: rows}}})


NEWS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>test</title>
<item><title>智谱发布 GLM-5.4 - 财联社</title><pubDate>Wed, 23 Dec 2026 02:00:00 GMT</pubDate></item>
<item><title>智谱旧闻 - 东方财富</title><pubDate>Fri, 11 Dec 2026 02:00:00 GMT</pubDate></item>
<item><title>智谱发布 GLM-5.4 - 财联社</title><pubDate>Wed, 23 Dec 2026 02:00:00 GMT</pubDate></item>
<item><title>MiniMax 与 EDA 企业合作 - 中国新闻网</title><pubDate>Tue, 22 Dec 2026 02:00:00 GMT</pubDate></item>
</channel></rss>"""


def offline(trends=None, news=None, analysis=None, analysis_error=None):
    sent = []
    calls = {"news_start": [], "analyze": []}
    if trends is None:
        trends = {name: s.weekly_summary(make_bars([5.0, -2.0, 4.0, 3.0])) for name in NAMES}
    if news is None:
        news = {}
    if analysis is None:
        analysis = {
            "summary": "本周大模型板块整体走强。",
            "reasons": [{"name": "Anthropic", "text": "AI 语音与智能体热度升温。"}],
        }

    def fake_news(stocks, start):
        calls["news_start"].append(start)
        return news

    def fake_analyze(items, news_by_name, start, end):
        calls["analyze"].append((start, end))
        if analysis_error:
            raise RuntimeError(analysis_error)
        return analysis

    stack = contextlib.ExitStack()
    stack.enter_context(patch.object(s, "collect_trends", side_effect=lambda: trends))
    stack.enter_context(patch.object(s, "fetch_all_news", side_effect=fake_news))
    stack.enter_context(patch.object(s, "analyze", side_effect=fake_analyze))
    stack.enter_context(
        patch.object(s.feishu, "send_card", side_effect=lambda card, fallback=None: sent.append((card, fallback)))
    )
    stack.enter_context(patch.object(s, "now_beijing", return_value=NOW))
    return stack, sent, calls


class TestWeekly(unittest.TestCase):
    def test_weekly_summary_computes_change_series_and_streak(self):
        summary = s.weekly_summary(make_bars([5.0, -2.0, 4.0, 3.0]))
        self.assertTrue(summary["has_data"])
        self.assertEqual(summary["week_start"], "2026-12-21")
        self.assertEqual(summary["last_date"], "2026-12-25")
        self.assertAlmostEqual(summary["change"], 3.0, places=2)
        self.assertEqual(len(summary["pct_series"]), 4)
        for got, want in zip(summary["pct_series"], [5.0, -2.0, 4.0, 3.0]):
            self.assertAlmostEqual(got, want, places=1)
        self.assertEqual(summary["up_days"], 5)
        self.assertEqual(summary["down_days"], 0)
        self.assertEqual(summary["trend"], "连涨 2 周")

    def test_trend_labels(self):
        self.assertEqual(s.trend_label([5.0, -2.0]), "本周转跌")
        self.assertEqual(s.trend_label([5.0, -2.0, 3.0]), "本周转涨")
        self.assertEqual(s.trend_label([-1.0, -2.0, -3.0]), "连跌 3 周")
        self.assertEqual(s.trend_label([1.0, 0.01]), "本周持平")
        self.assertEqual(s.trend_label([2.0]), "本周上涨")
        self.assertEqual(s.trend_label([-2.0]), "本周下跌")
        self.assertEqual(s.trend_label([]), "")

    def test_insufficient_history_gives_no_change(self):
        summary = s.weekly_summary(make_bars([]))
        self.assertTrue(summary["has_data"])
        self.assertIsNone(summary["change"])
        self.assertEqual(summary["pct_series"], [])

    def test_empty_bars(self):
        summary = s.weekly_summary([])
        self.assertFalse(summary["has_data"])
        self.assertIsNone(summary["change"])


class TestParsing(unittest.TestCase):
    def test_parse_sina_bars(self):
        bars = make_bars([1.0, 2.0])
        got = s.parse_sina_bars(sina_text(bars))
        self.assertEqual(len(got), len(bars))
        self.assertEqual(got[-1]["date"], "2026-12-25")
        self.assertAlmostEqual(got[-1]["close"], bars[-1]["close"])

    def test_parse_sina_bars_bad_payload(self):
        with self.assertRaises(RuntimeError):
            s.parse_sina_bars("not json")
        with self.assertRaises(RuntimeError):
            s.parse_sina_bars(json.dumps({"error": "x"}))

    def test_parse_tencent_bars_qfq_and_day_keys(self):
        bars = make_bars([1.0, 2.0])
        for key in ("qfqday", "day"):
            got = s.parse_tencent_bars(tencent_text("hk02513", bars, key=key), "hk02513")
            self.assertEqual(len(got), len(bars))
            self.assertEqual(got[-1]["date"], "2026-12-25")

    def test_parse_tencent_bars_bad_payload(self):
        with self.assertRaises(RuntimeError):
            s.parse_tencent_bars("not json", "hk02513")
        with self.assertRaises(RuntimeError):
            s.parse_tencent_bars(json.dumps({"data": {}}), "hk02513")

    def test_fetch_bars_dispatches_by_market(self):
        urls = []

        def fake_fetch(url, *args, **kwargs):
            urls.append(url)
            if "sina.com.cn" in url:
                return sina_text(make_bars([1.0]))
            return tencent_text("hk02513", make_bars([1.0]))

        with patch.object(s, "fetch_text", side_effect=fake_fetch):
            s.fetch_bars(s.STOCKS[0])
            s.fetch_bars(next(stock for stock in s.STOCKS if stock.market == "HK"))
        self.assertIn("symbol=ANT", urls[0])
        self.assertIn("hk02513", urls[1])

    def test_parse_news_filters_week_dedupes_and_strips_source(self):
        items = s.parse_news(NEWS_XML, START)
        self.assertEqual([it["title"] for it in items], ["智谱发布 GLM-5.4", "MiniMax 与 EDA 企业合作"])
        self.assertEqual(items[0]["date"], "12-23")

    def test_parse_news_bad_xml(self):
        with self.assertRaises(RuntimeError):
            s.parse_news("<rss><channel>", START)


class TestAnalysis(unittest.TestCase):
    def test_parse_analysis_fenced_json_filters_and_orders(self):
        raw = (
            "```json\n"
            '{"summary": "总结", "reasons": ['
            '{"name": "智谱", "text": "发布 GLM-5.4"},'
            '{"name": "不存在", "text": "x"},'
            '{"name": "智谱", "text": "重复"},'
            '{"name": "Anthropic", "text": "AI 热度升温"}]}'
            "\n```"
        )
        result = s.parse_analysis(raw, ["Anthropic", "智谱"])
        self.assertEqual(result["summary"], "总结")
        self.assertEqual([r["name"] for r in result["reasons"]], ["Anthropic", "智谱"])
        self.assertEqual(result["reasons"][1]["text"], "发布 GLM-5.4")

    def test_parse_analysis_invalid_raises(self):
        with self.assertRaises(ValueError):
            s.parse_analysis("不是 JSON", NAMES)
        with self.assertRaises(ValueError):
            s.parse_analysis('{"summary": "", "reasons": []}', NAMES)

    def test_build_analysis_messages_contains_trends_and_news(self):
        items = s.build_items({name: s.weekly_summary(make_bars([5.0, -2.0, 4.0, 3.0])) for name in NAMES})
        news = {"Anthropic": [{"date": "12-23", "title": "Anthropic 发布新模型"}]}
        messages = s.build_analysis_messages(items, news, START, END)
        self.assertEqual(messages[0]["role"], "system")
        content = messages[1]["content"]
        self.assertIn("Anthropic（ANT，美股）", content)
        self.assertIn("本周 +3.00%", content)
        self.assertIn("连涨 2 周", content)
        self.assertIn("Anthropic 发布新模型", content)
        self.assertIn("本周相关新闻：无", content)
        self.assertIn("以上 5 家公司", content)

    def test_analyze_calls_llm_and_parses(self):
        items = s.build_items({name: s.weekly_summary(make_bars([1.0])) for name in NAMES})
        raw = json.dumps({"summary": "整体上涨", "reasons": [{"name": "谷歌", "text": "AI 投入增加"}]}, ensure_ascii=False)
        with patch.object(s, "call_llm", return_value=raw) as llm:
            result = s.analyze(items, {}, START, END)
        self.assertEqual(result["summary"], "整体上涨")
        self.assertEqual(result["reasons"][0]["name"], "谷歌")
        self.assertTrue(llm.call_args.kwargs["json_mode"])

    def test_parse_analysis_accepts_dict_reasons_and_aliases(self):
        raw = json.dumps(
            {"summary": "总结", "reasons": {"SpaceX": "Grok 订阅整合", "Google": "Gemini 进展"}},
            ensure_ascii=False,
        )
        result = s.parse_analysis(raw, ["谷歌", "SpaceXAI"])
        self.assertEqual([r["name"] for r in result["reasons"]], ["谷歌", "SpaceXAI"])
        self.assertEqual(result["reasons"][0]["text"], "Gemini 进展")

    def test_parse_analysis_accepts_zhipu_and_google_aliases(self):
        raw = json.dumps(
            {
                "summary": "总结",
                "reasons": [
                    {"name": "智谱AI", "text": "发布 GLM-5.4"},
                    {"name": "Google", "text": "Gemini 进展"},
                    {"name": "Alphabet", "text": "云业务增长"},
                ],
            },
            ensure_ascii=False,
        )
        result = s.parse_analysis(raw, ["谷歌", "智谱"])
        self.assertEqual([r["name"] for r in result["reasons"]], ["谷歌", "智谱"])
        self.assertEqual(result["reasons"][1]["text"], "发布 GLM-5.4")

    def test_analyze_logs_raw_output_and_mismatch_reasons_when_reasons_empty(self):
        items = s.build_items({name: s.weekly_summary(make_bars([1.0])) for name in NAMES})
        first = json.dumps(
            {"summary": "第一次", "reasons": [{"name": "OpenAI", "text": "未列出的公司"}]},
            ensure_ascii=False,
        )
        second = json.dumps({"summary": "第二次", "reasons": []}, ensure_ascii=False)
        with patch.object(s, "call_llm", side_effect=[first, second]), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            result = s.analyze(items, {}, START, END)
        self.assertEqual(result["reasons"], [])
        logged = err.getvalue()
        self.assertIn("首次模型未返回可用 reasons", logged)
        self.assertIn(first, logged)
        self.assertIn("公司名未匹配：OpenAI", logged)
        self.assertIn("未覆盖公司", logged)
        self.assertIn("追问模型未返回可用 reasons", logged)
        self.assertIn("未覆盖公司", logged)

    def test_analyze_retries_when_reasons_missing(self):
        items = s.build_items({name: s.weekly_summary(make_bars([1.0])) for name in NAMES})
        first = json.dumps({"summary": "第一次", "reasons": []}, ensure_ascii=False)
        second = json.dumps(
            {"summary": "第二次", "reasons": [{"name": "xAI", "text": "Grok 生态整合"}]},
            ensure_ascii=False,
        )
        with patch.object(s, "call_llm", side_effect=[first, second]) as llm:
            result = s.analyze(items, {}, START, END)
        self.assertEqual(result["summary"], "第二次")
        self.assertEqual(result["reasons"][0]["name"], "SpaceXAI")
        self.assertEqual(llm.call_count, 2)


class TestCard(unittest.TestCase):
    def make_items(self):
        trends = {name: s.weekly_summary(make_bars([5.0, -2.0, 4.0, 3.0])) for name in NAMES}
        trends["谷歌"] = s.weekly_summary(make_bars([2.0, -1.0, 1.0, -3.0]))
        trends["Anthropic"] = s.weekly_summary([])
        return s.build_items(trends)

    def test_trend_lines_color_up_and_down(self):
        items = self.make_items()
        anthropic = next(it for it in items if it["name"] == "Anthropic")
        self.assertEqual(s.stats_line_md(anthropic), "")
        self.assertEqual(s.weeks_line_md(anthropic), "")
        google = next(it for it in items if it["name"] == "谷歌")
        stats = s.stats_line_md(google)
        weeks = s.weeks_line_md(google)
        self.assertIn("<font color='green'>本周转跌</font>", stats)
        self.assertIn("<font color='green'>5 跌</font>", stats)
        self.assertIn("5 个交易日", stats)
        self.assertIn("<font color='red'>+2.0%</font>", weeks)
        self.assertIn("<font color='green'>-3.0%</font>", weeks)
        self.assertIn("<font color='grey'>近 4 周</font>", weeks)
        zipu = next(it for it in items if it["name"] == "智谱")
        self.assertIn("<font color='red'>连涨 2 周</font>", s.stats_line_md(zipu))
        self.assertIn("<font color='red'>5 涨</font>", s.stats_line_md(zipu))
        self.assertEqual(s.pct_span(0.0), "<font color='grey'>0.0%</font>")
        self.assertEqual(s.trend_color("连涨 3 周"), "red")
        self.assertEqual(s.trend_color("本周持平"), "grey")

    def test_card_contains_trend_reasons_and_note(self):
        items = self.make_items()
        analysis = {
            "summary": "本周大模型板块整体走强。",
            "reasons": [{"name": "智谱", "text": "发布 GLM-5.4。"}],
        }
        card = s.build_card(items, analysis, NOW, START, END)
        self.assertEqual(card["header"]["title"]["content"], "股价周报 · 12-26 周六")
        self.assertNotIn("subtitle", card["header"])
        self.assertEqual(card["header"]["template"], "blue")
        elements = card["body"]["elements"]
        blocks = [el for el in elements if el.get("tag") == "interactive_container"]
        self.assertEqual(len(blocks), 6)
        self.assertEqual(len(elements), 11)
        dumped = json.dumps(card, ensure_ascii=False)
        for text in ("本周概览", "美股", "港股", "Anthropic", "谷歌", "SpaceXAI", "SPCX", "智谱", "02513.HK",
                     "MiniMax", "连涨 2 周", "近 4 周", "本周转跌", "暂无数据", "原因分析", "发布 GLM-5.4"):
            self.assertIn(text, dumped)
        for removed in ("Meta", "微软", "亚马逊", "阿里巴巴", "百度", "腾讯", "商汤", "科大讯飞", "A 股",
                        "仅供参考", "未上市", "阶跃星辰", "本周行情与公开新闻"):
            self.assertNotIn(removed, dumped)
        self.assertIn("color='red'", dumped)
        self.assertIn("color='green'", dumped)
        self.assertIn("<font color='red'>连涨 2 周</font>", dumped)
        self.assertIn("<font color='green'>本周转跌</font>", dumped)
        self.assertIn("<font color='red'>+5.0%</font>", dumped)
        self.assertIn("<font color='green'>-3.0%</font>", dumped)
        self.assertNotIn("HK$", dumped)  # 不推股价, 只推趋势
        self.assertNotIn("¥", dumped)

    def test_card_layout_is_scannable(self):
        items = self.make_items()
        analysis = {"summary": "整体走强", "reasons": [{"name": "智谱", "text": "发布 GLM-5.4。"}]}
        elements = s.build_card(items, analysis, NOW, START, END)["body"]["elements"]
        overview = elements[0]
        self.assertEqual(overview["tag"], "interactive_container")
        self.assertEqual(overview["background_style"], "grey-50")
        self.assertEqual(len(overview["elements"]), 2)
        blocks = [el for el in elements if el.get("tag") == "interactive_container" and el.get("has_border")]
        self.assertEqual(len(blocks), 5)
        header = blocks[1]["elements"][0]
        self.assertEqual(header["tag"], "column_set")
        self.assertIn("GOOGL", header["columns"][0]["elements"][0]["content"])
        self.assertEqual(header["columns"][1]["elements"][0]["text_align"], "right")
        lines = [el["content"] for el in blocks[1]["elements"] if el.get("tag") == "markdown"]
        self.assertTrue(any("个交易日" in line for line in lines))
        self.assertTrue(any("近 4 周" in line for line in lines))
        reason_blocks = [el for el in elements if el.get("tag") == "markdown" and "发布 GLM-5.4" in el.get("content", "")]
        self.assertEqual(len(reason_blocks), 1)
        self.assertTrue(reason_blocks[0]["content"].startswith("**智谱**"))

    def test_card_without_analysis_shows_fallback_note(self):
        items = self.make_items()
        card = s.build_card(items, {"summary": "", "reasons": []}, NOW, START, END)
        dumped = json.dumps(card, ensure_ascii=False)
        self.assertIn("AI 原因分析暂不可用", dumped)
        self.assertNotIn("原因分析</", dumped)

    def test_plain_text_lists_trends_and_reasons(self):
        items = self.make_items()
        analysis = {"summary": "整体走强", "reasons": [{"name": "智谱", "text": "发布 GLM-5.4"}]}
        text = s.plain_text(items, analysis, NOW, START, END)
        for part in ("股价周报 · 12-26 周六", "整体走强",
                     "Anthropic (ANT)  暂无数据", "智谱 (02513.HK)  ▲ +3.00%", "连涨 2 周", "原因分析",
                     "• 智谱: 发布 GLM-5.4"):
            self.assertIn(part, text)
        self.assertNotIn("统计区间", text)
        self.assertNotIn("HK$", text)
        self.assertNotIn("仅供参考", text)
        self.assertNotIn("未上市", text)


class TestRun(unittest.TestCase):
    def test_dry_run_previews_without_sending(self):
        stack, sent, calls = offline()
        with stack, contextlib.redirect_stdout(io.StringIO()) as out:
            rc = s.run(dry_run=True)
        self.assertEqual(rc, 0)
        self.assertEqual(sent, [])
        self.assertEqual(calls["news_start"], [START])
        self.assertEqual(calls["analyze"], [(START, END)])
        text = out.getvalue()
        self.assertIn("[dry-run]", text)
        self.assertIn("股价周报 · 12-26 周六", text)
        self.assertIn("Anthropic (ANT)", text)
        self.assertIn("原因分析", text)

    def test_run_sends_one_card_with_fallback(self):
        stack, sent, _calls = offline()
        with stack, contextlib.redirect_stdout(io.StringIO()) as out:
            rc = s.run()
        self.assertEqual(rc, 0)
        self.assertEqual(len(sent), 1)
        card, fallback = sent[0]
        self.assertEqual(card["header"]["title"]["content"], "股价周报 · 12-26 周六")
        self.assertIn("智谱", fallback)
        self.assertIn("已推送大模型厂商股价周报：5 家，原因分析 1 条", out.getvalue())

    def test_analysis_failure_still_pushes_trends(self):
        stack, sent, _calls = offline(analysis_error="模型超时")
        with stack, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            rc = s.run()
        self.assertEqual(rc, 0)
        self.assertEqual(len(sent), 1)
        self.assertIn("AI 原因分析暂不可用", json.dumps(sent[0][0], ensure_ascii=False))
        self.assertIn("原因分析失败：模型超时", err.getvalue())

    def test_partial_missing_still_pushes(self):
        trends = {name: s.weekly_summary(make_bars([1.0, 2.0])) for name in NAMES}
        trends["Anthropic"] = s.weekly_summary([])
        stack, sent, _calls = offline(trends=trends)
        with stack:
            rc = s.run()
        self.assertEqual(rc, 0)
        self.assertEqual(len(sent), 1)
        self.assertIn("暂无数据", json.dumps(sent[0][0], ensure_ascii=False))

    def test_all_missing_raises_and_does_not_send(self):
        trends = {name: s.weekly_summary([]) for name in NAMES}
        stack, sent, calls = offline(trends=trends)
        with stack:
            with self.assertRaises(RuntimeError):
                s.run()
        self.assertEqual(sent, [])
        self.assertEqual(calls["news_start"], [])


class TestStaleness(unittest.TestCase):
    def make_items(self):
        fresh = {
            "name": "Anthropic", "ticker": "ANT", "market": "US", "has_data": True,
            "week_start": "2026-12-21", "last_date": "2026-12-25", "change": 2.0,
            "pct_series": [2.0], "trend": "本周上涨", "up_days": 3, "down_days": 2,
        }
        stale = {
            "name": "智谱", "ticker": "02513.HK", "market": "HK", "has_data": True,
            "week_start": "2026-12-14", "last_date": "2026-12-18", "change": 1.5,
            "pct_series": [1.5], "trend": "本周上涨", "up_days": 2, "down_days": 3,
        }
        return [fresh, stale]

    def test_older_week_is_marked_stale_and_rendered(self):
        items = self.make_items()
        s.mark_staleness(items, datetime.date(2026, 12, 26))
        self.assertFalse(items[0]["stale"])
        self.assertTrue(items[1]["stale"])
        self.assertIn("本周数据未更新", items[1]["stale_note"])
        self.assertEqual(s.describe_trend(items[1]), items[1]["stale_note"])
        card = s.build_card(items, {"summary": "", "reasons": []}, NOW, START, END)
        self.assertIn("本周数据未更新", json.dumps(card, ensure_ascii=False))
        self.assertIn("本周数据未更新", s.plain_text(items, {}, NOW, START, END))

    def test_too_old_data_marks_all_stale(self):
        items = self.make_items()
        s.mark_staleness(items, datetime.date(2027, 1, 20))
        self.assertTrue(all(item["stale"] for item in items))
        self.assertIn("陈旧", items[1]["stale_note"])


class TestProxyReuse(unittest.TestCase):
    def test_fetch_all_news_probes_proxy_once_for_all_stocks(self):
        with patch.object(s, "detect_proxy", return_value="http://127.0.0.1:7890") as probe, \
             patch.object(s, "fetch_text", return_value="<rss></rss>") as fetch, \
             patch.object(s, "parse_news", return_value=[]):
            s.fetch_all_news(s.STOCKS[:3], datetime.date(2026, 12, 21))
        probe.assert_called_once()
        self.assertEqual(len(fetch.call_args_list), 3)
        for call in fetch.call_args_list:
            self.assertEqual(call.kwargs["proxy"], "http://127.0.0.1:7890")


if __name__ == "__main__":
    unittest.main()
