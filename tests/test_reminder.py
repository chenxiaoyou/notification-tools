"""离线回归测试：不访问网络、不读写 .state.json。"""

from __future__ import annotations

import datetime
import unittest
from unittest.mock import patch

from notifier import reminder as r

MORNING = datetime.datetime(2026, 12, 20, 8, 0, tzinfo=r.BEIJING)
NOON = datetime.datetime(2026, 12, 20, 12, 0, tzinfo=r.BEIJING)
NIGHT = datetime.datetime(2026, 12, 20, 23, 0, tzinfo=r.BEIJING)
MORNING_AGENT = next(s for s in r.DAY_SLOTS if s.start == (8, 0))
LUNCH = next(s for s in r.DAY_SLOTS if s.name == "午餐午休锻炼")


def card_texts(card):
    """卡片正文各元素的文本（递归包含容器与分栏里的 markdown）。"""
    texts = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("tag") == "markdown" and isinstance(node.get("content"), str):
                texts.append(node["content"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(card["body"]["elements"])
    return texts


def at(hour, minute=0):
    return MORNING.replace(hour=hour, minute=minute)


class TestStartCard(unittest.TestCase):
    def test_quote_pool_has_no_duplicates(self):
        texts = [quote for quote, _author in r.QUOTES]
        self.assertEqual(len(texts), len(set(texts)))

    def test_pick_quote_avoids_recent_cooldown(self):
        record = {"last_index": 0}
        drawn = []
        for step in range(len(r.QUOTES) * 3):
            index, recent = r.pick_quote(record)
            if step == 0:
                self.assertNotEqual(index, 0)
            self.assertNotIn(index, drawn[-r.QUOTE_COOLDOWN:])
            drawn.append(index)
            record["last_index"] = index
            record["quote_recent"] = recent
        self.assertEqual(len(recent), r.QUOTE_COOLDOWN)
        self.assertEqual(sorted(recent), sorted(drawn[-r.QUOTE_COOLDOWN:]))
        self.assertGreater(len(set(drawn)), r.QUOTE_COOLDOWN)

    def test_pick_quote_ignores_corrupt_recent(self):
        record = {"last_index": None, "quote_recent": "bad"}
        index, recent = r.pick_quote(record)
        self.assertIn(index, range(len(r.QUOTES)))
        self.assertEqual(recent, [index])

    def test_pick_line_avoids_last(self):
        self.assertNotEqual(r.pick_line(("a", "b"), "a"), "a")
        self.assertEqual(r.pick_line(("only",), "only"), "only")

    def test_focus_slot_shows_slot_quote_cheer_and_tip(self):
        index, _recent = r.pick_quote({"last_index": 0})
        quote, author = r.QUOTES[index]
        card, fallback, subtitle = r.build_start(MORNING, index)
        self.assertEqual(subtitle, "2026-12-20 周日 · 8:00–12:00")
        slot = MORNING_AGENT
        self.assertIn(card["header"]["title"]["content"], slot.titles)
        self.assertEqual(card["header"]["subtitle"]["content"], subtitle)
        self.assertIn("本次时段：8:00–12:00 Agent", card_texts(card))
        self.assertIn("本次时段：8:00–12:00 Agent", fallback)
        self.assertIn("「%s」" % quote, fallback)
        self.assertIn(author, fallback)
        self.assertTrue(any(tip in fallback for tip in slot.tips))
        cheer = next(line for line in slot.lines if line in fallback)
        self.assertIn(cheer, card_texts(card))
        self.assertIn(card["header"]["template"], slot.templates)

    def test_every_start_slot_states_its_own_slot(self):
        for slot in r.DAY_SLOTS:
            card, fallback, subtitle = r.build_start(at(*slot.start), 0)
            line = "本次时段：%s %s" % (slot.period, slot.name)
            self.assertIn(card["header"]["title"]["content"], slot.titles)
            self.assertEqual(card["header"]["subtitle"]["content"], subtitle)
            self.assertEqual(subtitle, "2026-12-20 周日 · %s" % slot.period)
            self.assertIn(line, card_texts(card))
            self.assertIn(line, fallback)
            self.assertTrue(any(tip in fallback for tip in slot.tips))
            self.assertTrue(any(cheer in fallback for cheer in slot.lines))

    def test_rest_slots_remind_rest_without_quote(self):
        for slot in (s for s in r.DAY_SLOTS if not s.quote):
            card, fallback, _ = r.build_start(at(*slot.start), 0)
            texts = card_texts(card)
            self.assertEqual(texts[0], "本次时段：%s %s" % (slot.period, slot.name))
            self.assertIn(texts[1], slot.tips)
            cheer = next(line for line in slot.lines if line in fallback)
            self.assertIn("<font color='grey'>%s</font>" % cheer, texts)
            self.assertNotIn("「", fallback)
            self.assertIn(card["header"]["template"], slot.templates)

    def test_slot_at_returns_block_covering_now(self):
        self.assertEqual(r.slot_at(at(8, 0)).name, "Agent")
        self.assertEqual(r.slot_at(at(12, 30)).name, "午餐午休锻炼")
        self.assertEqual(r.slot_at(at(17, 0)).name, "Agent")
        self.assertEqual(r.slot_at(at(17, 29)).name, "Agent")
        self.assertEqual(r.slot_at(at(17, 30)).name, "晚餐晚休")
        self.assertEqual(r.slot_at(at(18, 0)).name, "晚餐晚休")
        self.assertEqual(r.slot_at(at(18, 30)).name, "晚餐晚休")
        self.assertEqual(r.slot_at(at(19, 0)).name, "专业课")
        self.assertEqual(r.slot_at(at(20, 0)).name, "专业课")
        self.assertEqual(r.slot_at(at(0, 30)).name, "💤")
        self.assertEqual(r.slot_at(at(7, 49)).name, "💤")
        self.assertEqual(r.slot_at(at(7, 50)).name, "起床洗漱")
        self.assertEqual(r.slot_at(at(7, 59)).name, "起床洗漱")

    def test_slots_cover_whole_day(self):
        for minute in range(24 * 60):
            self.assertIsNotNone(r.slot_at(at(minute // 60, minute % 60)), minute)

    def test_reminder_inside_study_block_states_period(self):
        card, fallback, subtitle = r.build_start(at(20), 0)
        self.assertEqual(subtitle, "2026-12-20 周日 · 19:00–24:00")
        self.assertIn("本次时段：19:00–24:00 专业课", card_texts(card))
        self.assertIn("本次时段：19:00–24:00 专业课", fallback)

    def test_wake_slot_card_states_period(self):
        slot = next(s for s in r.DAY_SLOTS if s.name == "起床洗漱")
        card, fallback, subtitle = r.build_start(at(7, 50), 0)
        self.assertEqual(subtitle, "2026-12-20 周日 · 7:50–8:00")
        self.assertIn(card["header"]["title"]["content"], slot.titles)
        self.assertEqual(card["header"]["subtitle"]["content"], subtitle)
        self.assertIn("本次时段：7:50–8:00 起床洗漱", card_texts(card))
        self.assertIn("本次时段：7:50–8:00 起床洗漱", fallback)
        self.assertTrue(any(tip in fallback for tip in slot.tips))
        self.assertIn(card["header"]["template"], slot.templates)

    def test_build_end_lists_summary_plan_sleep_and_tomorrow_schedule(self):
        card, fallback, subtitle = r.build_end(NIGHT)
        self.assertEqual(subtitle, "2026-12-20 周日")
        self.assertIn(card["header"]["title"]["content"], r.SLEEP_SLOT.titles)
        self.assertEqual(card["header"]["subtitle"]["content"], subtitle)
        self.assertIn("做今天的总结", fallback)
        self.assertIn("制定明天的计划", fallback)
        joined = "\n".join(card_texts(card))
        for slot in r.ALL_SLOTS:
            name = r._schedule_name(slot)
            self.assertIn("· %s %s" % (slot.period, name), fallback)
            self.assertIn(slot.period, joined)
            self.assertIn("**%s**" % name, joined)
        cheer = next(line for line in r.SLEEP_LINES if line in fallback)
        self.assertIn(cheer, joined)
        self.assertTrue(any(tip in fallback for tip in r.SLEEP_SLOT.tips))
        self.assertIn(card["header"]["template"], r.SLEEP_SLOT.templates)
        blocks = [el for el in card["body"]["elements"] if el.get("tag") == "interactive_container"]
        self.assertEqual(len(blocks), 2)
        self.assertEqual(blocks[0]["background_style"], "grey-50")
        self.assertTrue(blocks[1]["has_border"])
        rows = [el for el in blocks[1]["elements"] if el.get("tag") == "column_set"]
        self.assertEqual(len(rows), len(r.ALL_SLOTS))
        self.assertIn("💤 睡觉", joined)
        self.assertIn("**明天安排** <font color='grey'>12-21 周一</font>", joined)
        self.assertIn("· 8:00–12:00 上午 Agent", fallback)
        self.assertIn("· 13:00–17:30 下午 Agent", fallback)
        self.assertIn("☐ **做今天的总结**", joined)
        self.assertIn("☐ **制定明天的计划**", joined)

    def test_build_end_at_midnight_belongs_to_previous_day(self):
        midnight = datetime.datetime(2026, 12, 21, 0, 0, tzinfo=r.BEIJING)
        card, fallback, subtitle = r.build_end(midnight)
        self.assertEqual(subtitle, "2026-12-20 周日")
        self.assertEqual(card["header"]["subtitle"]["content"], "2026-12-20 周日")
        self.assertIn("2026-12-20 周日", fallback)
        joined = "\n".join(card_texts(card))
        self.assertIn("**明天安排** <font color='grey'>12-21 周一</font>", joined)


class TestRun(unittest.TestCase):
    def test_every_slot_start_time_sends_matching_card(self):
        for slot in r.DAY_SLOTS:
            with patch.object(r, "now_beijing", return_value=at(*slot.start)), \
                 patch.object(r.state, "load", return_value={}), \
                 patch.object(r.state, "save"), \
                 patch.object(r.feishu, "send_card") as mock_send:
                rc = r._run(dry_run=False, force=False, mode="start")
            self.assertEqual(rc, 0)
            mock_send.assert_called_once()
            self.assertIn(
                mock_send.call_args[0][0]["header"]["title"]["content"], slot.titles
            )

    def test_start_sends_and_remembers_quote(self):
        st = {"reminder": {"last_index": 0}}
        with patch.object(r, "now_beijing", return_value=MORNING), \
             patch.object(r.state, "load", return_value=st), \
             patch.object(r.state, "save") as mock_save, \
             patch.object(r.feishu, "send_card") as mock_send:
            rc = r._run(dry_run=False, force=False, mode="start")
        self.assertEqual(rc, 0)
        mock_send.assert_called_once()
        mock_save.assert_called_once()
        record = mock_save.call_args[0][0]["reminder"]
        self.assertEqual(record["last_sent_at"], MORNING.isoformat())
        self.assertEqual(record["last_mode"], "start")
        self.assertNotEqual(record["last_index"], 0)
        self.assertEqual(record["quote_recent"], [record["last_index"], 0])
        slot = MORNING_AGENT
        self.assertIn(record["last_cheer"], slot.lines)
        self.assertIn(record["last_title"], slot.titles)
        self.assertIn(record["last_tip"], slot.tips)

    def test_start_avoids_repeating_last_choices(self):
        slot = MORNING_AGENT
        st = {"reminder": {
            "last_index": 0,
            "last_cheer": slot.lines[0],
            "last_title": slot.titles[0],
            "last_tip": slot.tips[0],
        }}
        with patch.object(r, "now_beijing", return_value=MORNING), \
             patch.object(r.state, "load", return_value=st), \
             patch.object(r.state, "save") as mock_save, \
             patch.object(r.feishu, "send_card"):
            rc = r._run(dry_run=False, force=False, mode="start")
        self.assertEqual(rc, 0)
        record = mock_save.call_args[0][0]["reminder"]
        self.assertIn(record["last_cheer"], slot.lines)
        self.assertNotEqual(record["last_cheer"], slot.lines[0])
        self.assertIn(record["last_title"], slot.titles)
        self.assertNotEqual(record["last_title"], slot.titles[0])
        self.assertIn(record["last_tip"], slot.tips)
        self.assertNotEqual(record["last_tip"], slot.tips[0])

    def test_rest_start_sends_without_consuming_quote(self):
        st = {"reminder": {"last_index": 0}}
        with patch.object(r, "now_beijing", return_value=NOON), \
             patch.object(r.state, "load", return_value=st), \
             patch.object(r.state, "save") as mock_save, \
             patch.object(r.feishu, "send_card") as mock_send:
            rc = r._run(dry_run=False, force=False, mode="start")
        self.assertEqual(rc, 0)
        mock_send.assert_called_once()
        record = mock_save.call_args[0][0]["reminder"]
        self.assertEqual(record["last_mode"], "start")
        self.assertEqual(record["last_index"], 0)
        lunch = LUNCH
        self.assertIn(record["last_cheer"], lunch.lines)
        self.assertIn(record["last_title"], lunch.titles)
        self.assertIn(record["last_tip"], lunch.tips)

    def test_end_sends_task_card_and_keeps_quote_index(self):
        st = {"reminder": {"last_index": 0}}
        with patch.object(r, "now_beijing", return_value=NIGHT), \
             patch.object(r.state, "load", return_value=st), \
             patch.object(r.state, "save") as mock_save, \
             patch.object(r.feishu, "send_card") as mock_send:
            rc = r._run(dry_run=False, force=False)
        self.assertEqual(rc, 0)
        mock_send.assert_called_once()
        record = mock_save.call_args[0][0]["reminder"]
        self.assertEqual(record["last_mode"], "end")
        self.assertEqual(record["last_index"], 0)
        self.assertIn(record["last_cheer"], r.SLEEP_LINES)
        self.assertIn(record["last_title"], r.SLEEP_SLOT.titles)
        self.assertIn(record["last_tip"], r.SLEEP_SLOT.tips)

    def test_same_slot_within_ten_minutes_is_skipped(self):
        st = {"reminder": {"last_sent_at": "2026-12-20T08:05:00+08:00", "last_mode": "start"}}
        with patch.object(r, "now_beijing", return_value=at(8, 10)), \
             patch.object(r.state, "load", return_value=st), \
             patch.object(r.state, "save") as mock_save, \
             patch.object(r.feishu, "send_card") as mock_send:
            rc = r._run(dry_run=False, force=False, mode="start")
        self.assertEqual(rc, 0)
        mock_send.assert_not_called()
        mock_save.assert_not_called()

    def test_next_slot_within_ten_minutes_still_sends(self):
        # 7:50 起床卡与 8:00 开工卡正好隔 10 分钟，两次 cron 启动耗时略有抖动时不能被去重吞掉
        st = {"reminder": {"last_sent_at": "2026-12-20T07:50:19+08:00", "last_mode": "start"}}
        with patch.object(r, "now_beijing", return_value=at(8, 0) + datetime.timedelta(seconds=18)), \
             patch.object(r.state, "load", return_value=st), \
             patch.object(r.state, "save") as mock_save, \
             patch.object(r.feishu, "send_card") as mock_send:
            rc = r._run(dry_run=False, force=False, mode="start")
        self.assertEqual(rc, 0)
        mock_send.assert_called_once()
        mock_save.assert_called_once()

    def test_other_mode_within_ten_minutes_still_sends(self):
        st = {"reminder": {"last_sent_at": "2026-12-20T22:55:00+08:00", "last_mode": "start"}}
        with patch.object(r, "now_beijing", return_value=NIGHT), \
             patch.object(r.state, "load", return_value=st), \
             patch.object(r.state, "save"), \
             patch.object(r.feishu, "send_card") as mock_send:
            rc = r._run(dry_run=False, force=False)
        self.assertEqual(rc, 0)
        mock_send.assert_called_once()

    def test_legacy_state_without_mode_counts_as_end(self):
        st = {"reminder": {"last_sent_at": "2026-12-20T22:55:00+08:00"}}
        with patch.object(r, "now_beijing", return_value=NIGHT), \
             patch.object(r.state, "load", return_value=st), \
             patch.object(r.state, "save") as mock_save, \
             patch.object(r.feishu, "send_card") as mock_send:
            rc = r._run(dry_run=False, force=False)
        self.assertEqual(rc, 0)
        mock_send.assert_not_called()
        mock_save.assert_not_called()

    def test_dry_run_sends_and_saves_nothing(self):
        with patch.object(r, "now_beijing", return_value=MORNING), \
             patch.object(r.state, "load", return_value={}), \
             patch.object(r.state, "save") as mock_save, \
             patch.object(r.feishu, "send_card") as mock_send:
            rc = r._run(dry_run=True, force=False, mode="start")
        self.assertEqual(rc, 0)
        mock_send.assert_not_called()
        mock_save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
