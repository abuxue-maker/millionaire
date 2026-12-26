"""サイト自動更新ツール（site_update.py）のテスト。python3 -I test_site_update.py"""
import contextlib
import datetime as dt
import io
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import site_update as SU  # noqa: E402


def _cp(returncode=0, stdout="", stderr=""):
    """subprocess.CompletedProcess のダミーを作る。"""
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class IsolatedEnvTestCase(unittest.TestCase):
    """ホームフォルダや本物の launchd に触らないよう、毎回一時フォルダへ切り離す基底クラス。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.app_dir = os.path.join(self._tmp.name, "app")
        self.launch_dir = os.path.join(self._tmp.name, "launch")
        self._env_patcher = mock.patch.dict(
            os.environ,
            {
                SU.ENV_HOME: self.app_dir,
                SU.ENV_LAUNCH_DIR: self.launch_dir,
            },
        )
        self._env_patcher.start()
        self.addCleanup(self._env_patcher.stop)


class ConfigTests(IsolatedEnvTestCase):
    def test_missing_config_returns_defaults(self):
        cfg = SU.load_config()
        self.assertEqual(cfg, SU.DEFAULTS)

    def test_valid_config_and_boundary_values(self):
        os.makedirs(self.app_dir, exist_ok=True)
        raw = {
            "interval_minutes": 10,
            "min_gap_minutes": 0,
            "skip_weekend": False,
            "repo": "example/site",
            "workflow": "deploy.yml",
            "ref": "release",
        }
        with open(SU.get_config_path(), "w", encoding="utf-8") as f:
            json.dump(raw, f)
        self.assertEqual(SU.load_config(), raw)

        raw["interval_minutes"] = 720
        raw["min_gap_minutes"] = 720
        with open(SU.get_config_path(), "w", encoding="utf-8") as f:
            json.dump(raw, f)
        self.assertEqual(SU.load_config(), raw)

    def test_broken_json_and_non_dict_return_defaults(self):
        os.makedirs(self.app_dir, exist_ok=True)
        for text in ("{broken json", "[]", '"hello"', "123", "null"):
            with open(SU.get_config_path(), "w", encoding="utf-8") as f:
                f.write(text)
            self.assertEqual(SU.load_config(), SU.DEFAULTS, text)

    def test_invalid_fields_fall_back_to_defaults_while_valid_ones_remain(self):
        os.makedirs(self.app_dir, exist_ok=True)
        cases = [
            # bool は整数として認めない
            {"interval_minutes": True, "min_gap_minutes": False, "repo": "ok/repo"},
            # 範囲外
            {"interval_minutes": 9, "min_gap_minutes": -1, "repo": "ok/repo"},
            {"interval_minutes": 721, "min_gap_minutes": 721, "repo": "ok/repo"},
            # 型違い
            {"interval_minutes": "30", "min_gap_minutes": 15.5, "skip_weekend": 1, "repo": "ok/repo"},
            {"interval_minutes": None, "min_gap_minutes": None, "skip_weekend": "true", "repo": "ok/repo"},
        ]
        for data in cases:
            with open(SU.get_config_path(), "w", encoding="utf-8") as f:
                json.dump(data, f)
            cfg = SU.load_config()
            self.assertEqual(cfg["interval_minutes"], SU.DEFAULTS["interval_minutes"], data)
            self.assertEqual(cfg["min_gap_minutes"], SU.DEFAULTS["min_gap_minutes"], data)
            self.assertEqual(cfg["skip_weekend"], SU.DEFAULTS["skip_weekend"], data)
            self.assertEqual(cfg["repo"], "ok/repo", data)

    def test_invalid_text_fields_fall_back_to_defaults(self):
        os.makedirs(self.app_dir, exist_ok=True)
        data = {
            "interval_minutes": 45,
            "repo": "   ",
            "workflow": "",
            "ref": "-bad-flag",
        }
        with open(SU.get_config_path(), "w", encoding="utf-8") as f:
            json.dump(data, f)
        cfg = SU.load_config()
        self.assertEqual(cfg["interval_minutes"], 45)
        self.assertEqual(cfg["repo"], SU.DEFAULTS["repo"])
        self.assertEqual(cfg["workflow"], SU.DEFAULTS["workflow"])
        self.assertEqual(cfg["ref"], SU.DEFAULTS["ref"])


class MarketOpenTests(unittest.TestCase):
    def test_winter_boundaries_est_utc_minus_5(self):
        # 2026-01-16 は金曜（冬時間 EST = UTC-5）
        # 金曜 19:59 NY = 2026-01-17 00:59 UTC -> 開場
        self.assertTrue(SU.market_open(dt.datetime(2026, 1, 17, 0, 59, tzinfo=dt.timezone.utc)))
        # 金曜 20:00 NY = 2026-01-17 01:00 UTC -> 休場
        self.assertFalse(SU.market_open(dt.datetime(2026, 1, 17, 1, 0, tzinfo=dt.timezone.utc)))
        # 土曜 12:00 NY = 2026-01-17 17:00 UTC -> 休場
        self.assertFalse(SU.market_open(dt.datetime(2026, 1, 17, 17, 0, tzinfo=dt.timezone.utc)))
        # 日曜 16:59 NY = 2026-01-18 21:59 UTC -> 休場
        self.assertFalse(SU.market_open(dt.datetime(2026, 1, 18, 21, 59, tzinfo=dt.timezone.utc)))
        # 日曜 17:00 NY = 2026-01-18 22:00 UTC -> 開場
        self.assertTrue(SU.market_open(dt.datetime(2026, 1, 18, 22, 0, tzinfo=dt.timezone.utc)))

    def test_summer_boundaries_edt_utc_minus_4(self):
        # 2026-07-10 は金曜（夏時間 EDT = UTC-4）
        # 金曜 19:59 NY = 2026-07-10 23:59 UTC -> 開場
        self.assertTrue(SU.market_open(dt.datetime(2026, 7, 10, 23, 59, tzinfo=dt.timezone.utc)))
        # 金曜 20:00 NY = 2026-07-11 00:00 UTC -> 休場
        self.assertFalse(SU.market_open(dt.datetime(2026, 7, 11, 0, 0, tzinfo=dt.timezone.utc)))
        # 土曜 12:00 NY = 2026-07-11 16:00 UTC -> 休場
        self.assertFalse(SU.market_open(dt.datetime(2026, 7, 11, 16, 0, tzinfo=dt.timezone.utc)))
        # 日曜 16:59 NY = 2026-07-12 20:59 UTC -> 休場
        self.assertFalse(SU.market_open(dt.datetime(2026, 7, 12, 20, 59, tzinfo=dt.timezone.utc)))
        # 日曜 17:00 NY = 2026-07-12 21:00 UTC -> 開場
        self.assertTrue(SU.market_open(dt.datetime(2026, 7, 12, 21, 0, tzinfo=dt.timezone.utc)))

    def test_weekday_is_open(self):
        # 2026-01-14 水曜 12:00 UTC
        self.assertTrue(SU.market_open(dt.datetime(2026, 1, 14, 12, 0, tzinfo=dt.timezone.utc)))


class ShouldRunTests(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(SU.DEFAULTS)
        self.weekday = dt.datetime(2026, 1, 14, 12, 0, tzinfo=dt.timezone.utc)
        self.weekend = dt.datetime(2026, 1, 17, 12, 0, tzinfo=dt.timezone.utc)  # 土曜

    def test_weekend_skipped_when_enabled(self):
        ok, reason = SU.should_run(self.cfg, self.weekend, None)
        self.assertFalse(ok)
        self.assertIn("休場", reason)

    def test_weekend_allowed_when_skip_weekend_false(self):
        cfg = dict(self.cfg, skip_weekend=False)
        ok, _ = SU.should_run(cfg, self.weekend, None)
        self.assertTrue(ok)

    def test_none_last_runs_on_weekday(self):
        ok, _ = SU.should_run(self.cfg, self.weekday, None)
        self.assertTrue(ok)

    def test_in_progress_within_60_minutes_is_skipped(self):
        # 30分前に開始してまだ実行中
        last_30 = {"createdAt": "2026-01-14T11:30:00Z", "status": "in_progress"}
        ok, reason = SU.should_run(self.cfg, self.weekday, last_30)
        self.assertFalse(ok)
        self.assertIn("実行中", reason)

        # ちょうど60分前の queued も見送り
        last_60 = {"createdAt": "2026-01-14T11:00:00Z", "status": "queued"}
        ok, _ = SU.should_run(self.cfg, self.weekday, last_60)
        self.assertFalse(ok)

    def test_in_progress_over_60_minutes_is_allowed(self):
        # 61分前なら固まったとみなして再実行を許す
        last_61 = {"createdAt": "2026-01-14T10:59:00Z", "status": "in_progress"}
        ok, _ = SU.should_run(self.cfg, self.weekday, last_61)
        self.assertTrue(ok)

    def test_completed_within_min_gap_is_skipped(self):
        # 19分前（min_gap_minutes=20 未満）
        last_19 = {"createdAt": "2026-01-14T11:41:00Z", "status": "completed"}
        ok, reason = SU.should_run(self.cfg, self.weekday, last_19)
        self.assertFalse(ok)
        self.assertIn("20分", reason)

    def test_completed_at_or_after_min_gap_runs(self):
        # ちょうど20分前
        last_20 = {"createdAt": "2026-01-14T11:40:00Z", "status": "completed"}
        ok, _ = SU.should_run(self.cfg, self.weekday, last_20)
        self.assertTrue(ok)

    def test_min_gap_zero_allows_immediate_completed_rerun(self):
        cfg = dict(self.cfg, min_gap_minutes=0)
        last_1 = {"createdAt": "2026-01-14T11:59:00Z", "status": "completed"}
        ok, _ = SU.should_run(cfg, self.weekday, last_1)
        self.assertTrue(ok)

    def test_short_interval_is_not_blocked_by_min_gap(self):
        cfg = dict(self.cfg, interval_minutes=10)
        last_10 = {"createdAt": "2026-01-14T11:50:00Z", "status": "completed"}
        self.assertTrue(SU.should_run(cfg, self.weekday, last_10)[0])
        last_4 = {"createdAt": "2026-01-14T11:56:00Z", "status": "completed"}
        self.assertFalse(SU.should_run(cfg, self.weekday, last_4)[0])


class RunAndLogTests(IsolatedEnvTestCase):
    def setUp(self):
        super().setUp()
        self.weekday = dt.datetime(2026, 1, 14, 12, 0, tzinfo=dt.timezone.utc)
        self.weekend = dt.datetime(2026, 1, 17, 12, 0, tzinfo=dt.timezone.utc)

    def test_run_calls_gh_with_expected_args_and_logs(self):
        old_run = json.dumps([{"createdAt": "2026-01-14T11:00:00Z", "status": "completed"}])
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs))
            if "list" in cmd:
                return _cp(0, stdout=old_run)
            return _cp(0)

        out = io.StringIO()
        with mock.patch.object(SU, "find_gh", return_value="/opt/homebrew/bin/gh"), \
                mock.patch.object(SU.subprocess, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(out):
            code = SU.cmd_run(now_utc=self.weekday)

        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 2)
        self.assertEqual(
            calls[0][0],
            [
                "/opt/homebrew/bin/gh", "run", "list",
                "-R", "abuxue-maker/millionaire",
                "-w", "update.yml",
                "-L", "1",
                "--json", "createdAt,status",
            ],
        )
        self.assertEqual(
            calls[1][0],
            [
                "/opt/homebrew/bin/gh", "workflow", "run",
                "update.yml",
                "-R", "abuxue-maker/millionaire",
                "--ref", "main",
            ],
        )
        for _, kwargs in calls:
            self.assertFalse(kwargs.get("shell", False))
            self.assertEqual(kwargs.get("timeout"), 60)

        with open(SU.get_log_path(), encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("2026-01-14 21:00:00 JST", lines[0])
        self.assertIn("依頼しました", lines[0])

    def test_run_proceeds_when_run_list_fails(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if "list" in cmd:
                return _cp(1, stderr="temporary error")
            return _cp(0)

        out = io.StringIO()
        with mock.patch.object(SU, "find_gh", return_value="/usr/local/bin/gh"), \
                mock.patch.object(SU.subprocess, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(out):
            code = SU.cmd_run(now_utc=self.weekday)

        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1][1:3], ["workflow", "run"])

    def test_run_does_not_call_gh_when_market_closed(self):
        out = io.StringIO()
        with mock.patch.object(SU.subprocess, "run") as mock_run, \
                contextlib.redirect_stdout(out):
            code = SU.cmd_run(now_utc=self.weekend)

        self.assertEqual(code, 0)
        mock_run.assert_not_called()
        with open(SU.get_log_path(), encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("休場", lines[0])

    def test_run_failure_logs_single_line_truncated_to_200_and_returns_1(self):
        long_err = ("line1\nline2 " + "X" * 300)

        def fake_run(cmd, **kwargs):
            if "list" in cmd:
                return _cp(0, stdout="[]")
            return _cp(1, stderr=long_err)

        out = io.StringIO()
        with mock.patch.object(SU, "find_gh", return_value="/opt/homebrew/bin/gh"), \
                mock.patch.object(SU.subprocess, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(out):
            code = SU.cmd_run(now_utc=self.weekday)

        self.assertEqual(code, 1)
        with open(SU.get_log_path(), encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("失敗: ", lines[0])
        reason_part = lines[0].split("失敗: ", 1)[1]
        self.assertEqual(len(reason_part), 200)
        self.assertNotIn("\n", lines[0])

    def test_run_catches_unexpected_exception_without_traceback(self):
        out = io.StringIO()
        with mock.patch.object(SU, "find_gh", side_effect=RuntimeError("unexpected crash")), \
                contextlib.redirect_stdout(out):
            code = SU.cmd_run(now_utc=self.weekday)

        self.assertEqual(code, 1)
        with open(SU.get_log_path(), encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("unexpected crash", lines[0])

    def test_run_force_ignores_weekend_and_skips_list(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return _cp(0)

        out = io.StringIO()
        with mock.patch.object(SU, "find_gh", return_value="/opt/homebrew/bin/gh"), \
                mock.patch.object(SU.subprocess, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(out):
            code = SU.cmd_run(now_utc=self.weekend, force=True)

        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1:3], ["workflow", "run"])

    def test_log_keeps_only_last_500_lines(self):
        os.makedirs(self.app_dir, exist_ok=True)
        seed = [f"2026-01-01 00:00:00 JST entry-{i}" for i in range(1, 501)]
        with open(SU.get_log_path(), "w", encoding="utf-8") as f:
            f.write("\n".join(seed) + "\n")

        for i in range(501, 506):
            SU.append_log(f"entry-{i}", now_utc=self.weekday)

        with open(SU.get_log_path(), encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(len(lines), 500)
        self.assertTrue(lines[0].endswith("entry-6"))
        self.assertTrue(lines[-1].endswith("entry-505"))


class InstallStopStatusTests(IsolatedEnvTestCase):
    def test_install_creates_copy_config_and_valid_plist(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if cmd[:2] == ["launchctl", "bootout"]:
                return _cp(3, stderr="not loaded")  # 失敗は無視される
            return _cp(0)

        out = io.StringIO()
        with mock.patch.object(SU, "find_gh", return_value="/opt/homebrew/bin/gh"), \
                mock.patch.object(SU.subprocess, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(out):
            code = SU.cmd_install("45")

        self.assertEqual(code, 0)
        self.assertEqual(SU.load_config()["interval_minutes"], 45)
        self.assertTrue(os.path.isfile(SU.get_installed_script_path()))
        self.assertTrue(os.path.isfile(SU.get_plist_path()))

        with open(SU.get_plist_path(), "rb") as f:
            plist = plistlib.loads(f.read())

        self.assertEqual(plist["Label"], SU.LABEL)
        self.assertEqual(
            plist["ProgramArguments"],
            ["/usr/bin/python3", "-I", os.path.abspath(SU.get_installed_script_path()), "run"],
        )
        self.assertEqual(plist["StartInterval"], 45 * 60)
        self.assertIs(plist["RunAtLoad"], True)
        self.assertEqual(plist["ProcessType"], "Background")
        self.assertEqual(plist["EnvironmentVariables"], {"PATH": "/opt/homebrew/bin:/usr/bin:/bin"})
        self.assertNotIn("HOME", plist["EnvironmentVariables"])

        uid = os.getuid()
        self.assertEqual(calls[0], ["/opt/homebrew/bin/gh", "auth", "status"])
        self.assertEqual(calls[1], ["launchctl", "bootout", f"gui/{uid}/{SU.LABEL}"])
        self.assertEqual(calls[2], ["launchctl", "bootstrap", f"gui/{uid}", SU.get_plist_path()])

    def test_install_rejects_out_of_range_interval_without_changing_anything(self):
        for bad in ("5", "9", "721", "abc", "", "30.5"):
            out = io.StringIO()
            with mock.patch.object(SU.subprocess, "run") as mock_run, \
                    contextlib.redirect_stdout(out):
                code = SU.cmd_install(bad)
            self.assertEqual(code, 2, bad)
            mock_run.assert_not_called()
            self.assertFalse(os.path.exists(SU.get_config_path()), bad)
            self.assertFalse(os.path.exists(SU.get_plist_path()), bad)
            self.assertFalse(os.path.exists(SU.get_installed_script_path()), bad)

    def test_install_retries_bootstrap_and_succeeds_on_third_try(self):
        bootstrap_attempts = []

        def fake_run(cmd, **kwargs):
            if cmd[:2] == ["launchctl", "bootstrap"]:
                bootstrap_attempts.append(cmd)
                if len(bootstrap_attempts) < 3:
                    return _cp(5, stderr="Input/output error")
                return _cp(0)
            return _cp(0)

        out = io.StringIO()
        with mock.patch.object(SU, "find_gh", return_value="/opt/homebrew/bin/gh"), \
                mock.patch.object(SU.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(SU.time, "sleep") as mock_sleep, \
                contextlib.redirect_stdout(out):
            code = SU.cmd_install()

        self.assertEqual(code, 0)
        self.assertEqual(len(bootstrap_attempts), 3)
        self.assertEqual(mock_sleep.call_args_list, [mock.call(1), mock.call(1)])

    def test_install_returns_1_when_all_bootstrap_retries_fail(self):
        def fake_run(cmd, **kwargs):
            if cmd[:2] == ["launchctl", "bootstrap"]:
                return _cp(5, stderr="Bootstrap failed: 5")
            return _cp(0)

        out = io.StringIO()
        with mock.patch.object(SU, "find_gh", return_value="/opt/homebrew/bin/gh"), \
                mock.patch.object(SU.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(SU.time, "sleep") as mock_sleep, \
                contextlib.redirect_stdout(out):
            code = SU.cmd_install()

        self.assertEqual(code, 1)
        self.assertEqual(mock_sleep.call_count, 2)
        self.assertIn("失敗", out.getvalue())

    def test_install_refuses_when_gh_missing_or_auth_failed_and_hides_gh_output(self):
        out = io.StringIO()
        with mock.patch.object(SU, "find_gh", return_value=None), \
                mock.patch.object(SU.subprocess, "run") as mock_run, \
                contextlib.redirect_stdout(out):
            code = SU.cmd_install()
        self.assertEqual(code, 1)
        mock_run.assert_not_called()
        self.assertFalse(os.path.exists(SU.get_plist_path()))

        out = io.StringIO()
        secret_like = "SECRET_TOKEN_SHOULD_NOT_APPEAR"
        with mock.patch.object(SU, "find_gh", return_value="/opt/homebrew/bin/gh"), \
                mock.patch.object(SU.subprocess, "run", return_value=_cp(1, stdout=secret_like, stderr=secret_like)), \
                contextlib.redirect_stdout(out):
            code = SU.cmd_install()
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists(SU.get_plist_path()))
        self.assertNotIn(secret_like, out.getvalue())
        self.assertIn("ログイン", out.getvalue())

    def test_stop_removes_only_plist_and_keeps_config_and_log(self):
        SU.save_config(dict(SU.DEFAULTS, interval_minutes=60))
        SU.append_log("更新を依頼しました")
        os.makedirs(self.launch_dir, exist_ok=True)
        with open(SU.get_plist_path(), "w", encoding="utf-8") as f:
            f.write("<plist/>")

        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return _cp(0)

        out = io.StringIO()
        with mock.patch.object(SU.subprocess, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(out):
            code = SU.cmd_stop()

        self.assertEqual(code, 0)
        self.assertEqual(calls, [["launchctl", "bootout", f"gui/{os.getuid()}/{SU.LABEL}"]])
        self.assertFalse(os.path.exists(SU.get_plist_path()))
        self.assertTrue(os.path.isfile(SU.get_config_path()))
        self.assertTrue(os.path.isfile(SU.get_log_path()))

        # すでに止まっていて plist が無くてもエラーにならない
        out2 = io.StringIO()
        with mock.patch.object(SU.subprocess, "run", return_value=_cp(3, stderr="not loaded")), \
                contextlib.redirect_stdout(out2):
            code2 = SU.cmd_stop()
        self.assertEqual(code2, 0)

    def test_status_shows_running_state_interval_and_last_5_logs(self):
        SU.save_config(dict(SU.DEFAULTS, interval_minutes=25))
        for i in range(1, 8):
            SU.append_log(f"msg-{i}")

        out = io.StringIO()
        with mock.patch.object(SU.subprocess, "run", return_value=_cp(0)), \
                contextlib.redirect_stdout(out):
            code = SU.cmd_status()

        text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("動いています", text)
        self.assertIn("25分ごと", text)
        self.assertNotIn("msg-2", text)
        self.assertIn("msg-3", text)
        self.assertIn("msg-7", text)

    def test_find_gh_checks_which_then_fallback_paths(self):
        with mock.patch.object(SU.shutil, "which", return_value="/custom/bin/gh"):
            self.assertEqual(SU.find_gh(), "/custom/bin/gh")

        expected = os.path.expanduser("/opt/homebrew/bin/gh")
        with mock.patch.object(SU.shutil, "which", return_value=None), \
                mock.patch.object(SU.os.path, "isfile", side_effect=lambda p: p == expected), \
                mock.patch.object(SU.os, "access", return_value=True):
            self.assertEqual(SU.find_gh(), expected)

    def test_menu_exits_cleanly_on_eof(self):
        out = io.StringIO()
        with mock.patch.object(SU.subprocess, "run", return_value=_cp(1)), \
                mock.patch("builtins.input", side_effect=EOFError), \
                contextlib.redirect_stdout(out):
            code = SU.main([])
        self.assertEqual(code, 0)
        self.assertIn("終了します", out.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
