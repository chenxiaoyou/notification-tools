"""统一任务运行器、doctor、schedule 与配置清单测试。"""
from __future__ import annotations

import contextlib
import datetime
import io
import json
import os
import plistlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from notifier import doctor, runner, schedule
from notifier.config import ENV_SPECS, PROJECT_ROOT

FIXED_NOW = datetime.datetime(2026, 12, 24, 12, 0)


@contextlib.contextmanager
def fake_state(store):
    def load():
        return json.loads(json.dumps(store))

    def save(data):
        store.clear()
        store.update(json.loads(json.dumps(data)))

    with patch.object(runner.state, "locked", side_effect=lambda: contextlib.nullcontext()), \
         patch.object(runner.state, "load", side_effect=load), \
         patch.object(runner.state, "save", side_effect=save), \
         patch.object(runner, "now_beijing", return_value=FIXED_NOW):
        yield


class TestRunner(unittest.TestCase):
    def test_records_success(self):
        store = {}
        with fake_state(store):
            rc = runner.run("byr", lambda args, dry: 0)
        self.assertEqual(rc, 0)
        info = store["tasks"]["byr"]
        self.assertTrue(info["last_ok"])
        self.assertEqual(info["fail_count"], 0)

    def test_dry_run_does_not_touch_state_or_record(self):
        store = {}
        seen = []
        with fake_state(store):
            rc = runner.run("byr", lambda args, dry: seen.append(dry) or 0, dry_run=True)
        self.assertEqual(rc, 0)
        self.assertEqual(seen, [True])
        self.assertEqual(store, {})

    def test_exception_records_failure_and_alerts_after_two(self):
        store = {}
        alerts = []
        def boom(args, dry):
            raise RuntimeError("boom")
        with fake_state(store), patch.object(runner.feishu, "send_text", side_effect=alerts.append):
            with self.assertRaises(RuntimeError):
                runner.run("codex", boom)
            self.assertEqual(alerts, [])
            with self.assertRaises(RuntimeError):
                runner.run("codex", boom)
            self.assertEqual(len(alerts), 1)
            self.assertIn("连续失败 2 次", alerts[0])
            # 同一天继续失败不重复轰炸
            with self.assertRaises(RuntimeError):
                runner.run("codex", boom)
            self.assertEqual(len(alerts), 1)
        self.assertEqual(store["tasks"]["codex"]["fail_count"], 3)

    def test_own_alert_task_does_not_double_alert(self):
        store = {}
        alerts = []
        def boom(args, dry):
            raise RuntimeError("boom")
        with fake_state(store), patch.object(runner.feishu, "send_text", side_effect=alerts.append):
            for _ in range(3):
                with self.assertRaises(RuntimeError):
                    runner.run("groupdigest", boom, own_alert=True)
        self.assertEqual(alerts, [])
        self.assertEqual(store["tasks"]["groupdigest"]["fail_count"], 3)

    def test_alert_on_exception_can_be_enabled_for_own_alert_task(self):
        store = {}
        alerts = []
        def boom(args, dry):
            raise RuntimeError("boom")
        with fake_state(store), patch.object(runner.feishu, "send_text", side_effect=alerts.append):
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    runner.run("grouphealth", boom, own_alert=True, alert_on_exception=True)
        self.assertEqual(len(alerts), 1)
        self.assertIn("grouphealth", alerts[0])

    def test_success_clears_alert_marker_for_new_incident_same_day(self):
        store = {}
        alerts = []
        def boom(args, dry):
            raise RuntimeError("boom")
        with fake_state(store), patch.object(runner.feishu, "send_text", side_effect=alerts.append):
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    runner.run("codex", boom)
            self.assertEqual(len(alerts), 1)
            runner.run("codex", lambda args, dry: 0)
            self.assertNotIn("last_alert_date", store["tasks"]["codex"])
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    runner.run("codex", boom)
            self.assertEqual(len(alerts), 2)

    def test_record_false_does_not_touch_state(self):
        store = {}
        with fake_state(store):
            rc = runner.run("test", lambda args, dry: 0, record=False)
        self.assertEqual(rc, 0)
        self.assertEqual(store, {})

    def test_nonzero_exit_is_recorded_as_failure(self):
        store = {}
        with fake_state(store):
            rc = runner.run("groupwatch", lambda args, dry: 1)
        self.assertEqual(rc, 1)
        self.assertFalse(store["tasks"]["groupwatch"]["last_ok"])
        self.assertEqual(store["tasks"]["groupwatch"]["fail_count"], 1)


class TestSchedule(unittest.TestCase):
    def test_cron_to_calendar_expands_lists_and_ranges(self):
        self.assertEqual(
            [(c["Hour"], c["Minute"]) for c in schedule.cron_to_calendar("0 8-10 * * *")],
            [(8, 0), (9, 0), (10, 0)],
        )
        self.assertEqual(
            [(c["Hour"], c["Minute"]) for c in schedule.cron_to_calendar("30 9,21 * * *")],
            [(9, 30), (21, 30)],
        )
        self.assertEqual(schedule.cron_to_calendar("0 10 * * 6"), [{"Minute": 0, "Hour": 10, "Weekday": 6}])
        with self.assertRaises(ValueError):
            schedule.cron_to_calendar("0 10 * *")

    def test_render_crontab_and_plist_from_manifest(self):
        root = Path("/tmp/project")
        text = schedule.render_crontab(root)
        for entry in schedule.SCHEDULE:
            self.assertIn("%s %s/run.sh --cron %s" % (entry.cron, root, " ".join(entry.args)), text)
        self.assertIn("30 9,21 * * *", text)
        plist = plistlib.loads(schedule.build_plist(schedule.SCHEDULE[0], root))
        self.assertEqual(plist["Label"], "com.notification-tools.byr")
        self.assertEqual(plist["ProgramArguments"][0], "/bin/bash")
        self.assertEqual(plist["ProgramArguments"][1], "/tmp/project/run.sh")
        self.assertEqual(plist["StartCalendarInterval"], [{"Minute": 0, "Hour": 11}])


    def test_write_crontab_timeout_reports_clear_error(self):
        with patch.object(schedule.subprocess, "run",
                          side_effect=subprocess.TimeoutExpired("crontab", 10)):
            with self.assertRaises(RuntimeError) as ctx:
                schedule._write_crontab(["0 1 * * * /bin/true"])
        self.assertIn("写入 crontab 超时", str(ctx.exception))

    def test_install_cron_backs_up_and_replaces_run_sh_lines(self):
        root = Path(tempfile.mkdtemp())
        current = ["MAILTO=me", "0 1 * * * %s/run.sh --cron byr" % root, "0 2 * * * /other/job"]
        written = {}
        with patch.object(schedule, "_crontab_lines", return_value=current), \
             patch.object(schedule, "_write_crontab", side_effect=lambda lines: written.setdefault("lines", lines)), \
             contextlib.redirect_stdout(io.StringIO()):
            rc = schedule.install_cron(root=root)
        self.assertEqual(rc, 0)
        self.assertIn("MAILTO=me", written["lines"])
        self.assertIn("0 2 * * * /other/job", written["lines"])
        self.assertTrue(any("--cron grouphealth" in line for line in written["lines"]))
        self.assertFalse(any(line.startswith("0 1 * * * %s/run.sh" % root) for line in written["lines"]))
        self.assertTrue(list((root / "logs").glob("crontab.backup.*")))

    def test_install_cron_drops_stale_generated_blocks(self):
        root = Path(tempfile.mkdtemp())
        # 旧安装残留：表头 + 已下线任务的注释（任务行早已被按路径清掉）
        stale = list(schedule.CRONTAB_HEADER) + ["# 7:30 跑步提醒", ""]
        current = (["# 我自己的注释", ""] + stale + stale
                   + schedule.render_crontab(root).splitlines()
                   + ["0 3 * * * /other/job"])
        written = {}
        with patch.object(schedule, "_crontab_lines", return_value=current), \
             patch.object(schedule, "_write_crontab", side_effect=lambda lines: written.setdefault("lines", lines)), \
             contextlib.redirect_stdout(io.StringIO()):
            rc = schedule.install_cron(root=root)
        self.assertEqual(rc, 0)
        block = schedule.render_crontab(root).splitlines()
        self.assertEqual(written["lines"], ["# 我自己的注释", "", "0 3 * * * /other/job", ""] + block)
        self.assertEqual(written["lines"].count(schedule.CRONTAB_HEADER[0]), 1)

    def test_install_cron_keeps_user_comment_right_after_generated_block(self):
        root = Path(tempfile.mkdtemp())
        current = (schedule.render_crontab(root).splitlines()
                   + ["# 我的备份", "0 2 * * * /Users/me/backup.sh"])
        written = {}
        with patch.object(schedule, "_crontab_lines", return_value=current), \
             patch.object(schedule, "_write_crontab", side_effect=lambda lines: written.setdefault("lines", lines)), \
             contextlib.redirect_stdout(io.StringIO()):
            rc = schedule.install_cron(root=root)
        self.assertEqual(rc, 0)
        block = schedule.render_crontab(root).splitlines()
        self.assertEqual(written["lines"], ["# 我的备份", "0 2 * * * /Users/me/backup.sh", ""] + block)

    def test_install_launchd_restores_cron_when_bootstrap_fails(self):
        root = Path(tempfile.mkdtemp())
        (root / "logs").mkdir()
        home = Path(tempfile.mkdtemp())
        current = ["0 1 * * * %s/run.sh --cron byr" % root]
        writes = []
        class Proc:
            returncode = 0
            stderr = ""
            stdout = ""
        def fake_run(cmd, **kwargs):
            proc = Proc()
            if cmd[0] == "launchctl" and cmd[1] == "bootstrap":
                proc.returncode = 1
                proc.stderr = "boom"
            return proc
        with patch.object(schedule, "_crontab_lines", return_value=current), \
             patch.object(schedule, "_write_crontab", side_effect=writes.append), \
             patch.object(schedule.subprocess, "run", side_effect=fake_run), \
             patch.object(Path, "home", return_value=home), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = schedule.install_launchd(root=root, remove_cron=True)
        self.assertEqual(rc, 1)
        self.assertEqual(writes[0], [])
        self.assertEqual(writes[1], current)


class TestDoctor(unittest.TestCase):
    def test_push_target_requires_webhook_or_chat_id(self):
        with patch.dict(os.environ, {"FEISHU_WEBHOOK": "https://open.feishu.cn/x", "DIGEST_PUSH_CHAT_ID": ""}, clear=False):
            ok, _detail, _fix = doctor.check_push_target()
            self.assertTrue(ok)
        with patch.dict(os.environ, {"FEISHU_WEBHOOK": "", "DIGEST_PUSH_CHAT_ID": "oc_x"}, clear=False):
            ok, detail, _fix = doctor.check_push_target()
            self.assertFalse(ok)
            self.assertIn("FEISHU_WEBHOOK", detail)
        with patch.dict(os.environ, {"FEISHU_WEBHOOK": "", "DIGEST_PUSH_CHAT_ID": ""}, clear=False):
            ok, _detail, _fix = doctor.check_push_target()
            self.assertFalse(ok)

    def test_schedule_check_reports_missing_entries(self):
        lines = "\n".join(
            "%s /proj/run.sh --cron %s" % (entry.cron, " ".join(entry.args))
            for entry in schedule.SCHEDULE if entry.name != "grouphealth"
        )
        with patch.object(doctor, "_crontab_text", return_value=lines), \
             patch.object(doctor, "PROJECT_ROOT", Path("/proj")), \
             patch.object(Path, "home", return_value=Path(tempfile.mkdtemp())):
            ok, detail, _fix = doctor.check_schedule()
        self.assertFalse(ok)
        self.assertIn("grouphealth", detail)

    def test_run_returns_nonzero_when_any_check_fails(self):
        checks = [("ok", lambda: (True, "fine", "")), ("bad", lambda: (False, "broken", "fix it"))]
        with patch.object(doctor, "CHECKS", checks), contextlib.redirect_stdout(io.StringIO()) as out:
            rc = doctor.run()
        self.assertEqual(rc, 1)
        self.assertIn("broken", out.getvalue())
        self.assertIn("fix it", out.getvalue())

    def test_schedule_check_does_not_match_partial_cron_fields(self):
        lines = "\n".join(
            "%s /proj/run.sh --cron %s" % (entry.cron, " ".join(entry.args))
            for entry in schedule.SCHEDULE if entry.name != "byr"
        )
        lines += "\n30 11 * * * /proj/run.sh --cron byr"
        with patch.object(doctor, "_crontab_text", return_value=lines), \
             patch.object(doctor, "PROJECT_ROOT", Path("/proj")), \
             patch.object(Path, "home", return_value=Path(tempfile.mkdtemp())):
            ok, detail, _fix = doctor.check_schedule()
        self.assertFalse(ok)
        self.assertIn("byr", detail)

    def test_permissions_check_flags_group_readable_files(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / ".env").write_text("x")
        (tmp / ".state.json").write_text("{}")
        (tmp / ".env").chmod(0o644)
        (tmp / ".state.json").chmod(0o600)
        with patch.object(doctor, "PROJECT_ROOT", tmp):
            ok, detail, fix = doctor.check_permissions()
        self.assertFalse(ok)
        self.assertIn(".env", detail)
        self.assertIn("chmod 600", fix)
        (tmp / ".env").chmod(0o600)
        with patch.object(doctor, "PROJECT_ROOT", tmp):
            ok, _detail, _fix = doctor.check_permissions()
        self.assertTrue(ok)

    def test_network_check_ok_and_failure(self):
        class Conn:
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False
        env = {"FEISHU_WEBHOOK": "https://open.feishu.cn/x",
               "DIGEST_LLM_BASE_URL": "https://llm.example.com/v1", "X_PROXY": ""}
        with patch.dict(os.environ, env, clear=False), \
             patch.object(doctor.socket, "create_connection", return_value=Conn()) as conn:
            ok, detail, _fix = doctor.check_network()
        self.assertTrue(ok)
        self.assertIn("FEISHU_WEBHOOK", detail)
        self.assertIn("DIGEST_LLM_BASE_URL", detail)
        self.assertEqual(conn.call_count, 2)
        with patch.dict(os.environ, env, clear=False), \
             patch.object(doctor.socket, "create_connection", side_effect=OSError("timed out")):
            ok, detail, _fix = doctor.check_network()
        self.assertFalse(ok)
        self.assertIn("无法连接", detail)

    def test_task_state_check_flags_consecutive_failures(self):
        data = {"tasks": {
            "byr": {"last_ok": True, "last_success": "2026-12-24T11:00:00+08:00"},
            "codex": {"last_ok": False, "fail_count": 2, "last_error": "HTTP 404"},
        }}
        with patch.object(doctor.state, "load", return_value=data):
            ok, detail, _fix = doctor.check_task_state()
        self.assertFalse(ok)
        self.assertIn("codex", detail)
        self.assertIn("HTTP 404", detail)


class TestStatePermissions(unittest.TestCase):
    def test_state_save_keeps_private_permissions(self):
        from notifier import state as st
        path = Path(tempfile.mkdtemp()) / "state.json"
        with patch.object(st, "STATE_FILE", path):
            st.save({"a": 1})
            st.save({"a": 2})  # 第二次覆盖后仍需保持 600
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"a": 2})


class TestCliParser(unittest.TestCase):
    def test_new_flags_parse(self):
        from notify import build_parser
        parser = build_parser()
        self.assertTrue(parser.parse_args(["groupdigest", "--sync-groups"]).sync_groups)
        self.assertTrue(parser.parse_args(["doctor", "--network"]).network)
        self.assertTrue(parser.parse_args(["groupdigest", "--check-config"]).check_config)
        self.assertFalse(parser.parse_args(["doctor"]).network)

    def test_groupwatch_command_is_disabled_by_default(self):
        import notify as app
        with patch.dict(os.environ, {"GROUPWATCH_ENABLED": "0"}, clear=False), \
             patch.object(app.watch_task, "run") as run, \
             contextlib.redirect_stdout(io.StringIO()) as out:
            rc = app.main(["groupwatch"])
        self.assertEqual(rc, 0)
        run.assert_not_called()
        self.assertIn("已停用", out.getvalue())


class TestEnvSpecs(unittest.TestCase):
    def test_env_example_documents_every_env_spec(self):
        text = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
        for name, _default, _desc in ENV_SPECS:
            self.assertIn(name, text)

    def test_no_duplicate_env_spec_names(self):
        names = [name for name, _default, _desc in ENV_SPECS]
        self.assertEqual(len(names), len(set(names)))


if __name__ == "__main__":
    unittest.main()
