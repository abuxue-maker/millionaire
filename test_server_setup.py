"""画面サーバー自動起動ツール（server_setup.py）のテスト。python3 -I test_server_setup.py"""
import contextlib
import io
import json
import os
import plistlib
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import local  # noqa: E402
import server_setup as SS  # noqa: E402


def _cp(returncode=0, stdout="", stderr=""):
    """subprocess.CompletedProcess のダミーを作る。"""
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class _DummyResponse:
    """urlopen の戻り値をまねるコンテキストマネージャ。"""

    def __init__(self, status=200):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class IsolatedEnvTestCase(unittest.TestCase):
    """ホームフォルダ・本物の launchd・リポジトリの local/ に触らないよう、毎回一時フォルダへ切り離す基底クラス。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo_dir = os.path.join(self._tmp.name, "repo")
        self.app_dir = os.path.join(self._tmp.name, "app")
        self.launch_dir = os.path.join(self._tmp.name, "launch")
        os.makedirs(self.repo_dir, exist_ok=True)
        self._populate_repo_programs()

        self._env_patcher = mock.patch.dict(
            os.environ,
            {
                SS.ENV_HOME: self.app_dir,
                SS.ENV_LAUNCH_DIR: self.launch_dir,
            },
        )
        self._env_patcher.start()
        self.addCleanup(self._env_patcher.stop)

        self._repo_patcher = mock.patch.object(SS, "REPO_DIR", self.repo_dir)
        self._repo_patcher.start()
        self.addCleanup(self._repo_patcher.stop)

    def _populate_repo_programs(self):
        for name in SS.get_program_files():
            with open(os.path.join(self.repo_dir, name), "w", encoding="utf-8") as f:
                f.write(f"# dummy {name}\n")

    def _write_repo_file(self, rel_path, content, mode=None):
        full = os.path.join(self.repo_dir, rel_path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(content)
        if mode is not None:
            os.chmod(full, mode)
        return full

    def _install_dummy_plist(self):
        os.makedirs(self.launch_dir, exist_ok=True)
        with open(SS.get_plist_path(), "w", encoding="utf-8") as f:
            f.write("<plist/>")


class ConfigTests(IsolatedEnvTestCase):
    def test_missing_config_returns_defaults(self):
        self.assertEqual(SS.load_config(), SS.DEFAULTS)

    def test_valid_config_and_boundary_values(self):
        os.makedirs(self.app_dir, exist_ok=True)
        for raw in (
            {"port": 1024, "retry_seconds": 10},
            {"port": 65535, "retry_seconds": 3600},
            {"port": 9000, "retry_seconds": 120},
        ):
            with open(SS.get_config_path(), "w", encoding="utf-8") as f:
                json.dump(raw, f)
            self.assertEqual(SS.load_config(), raw, raw)

    def test_broken_json_and_non_dict_return_defaults(self):
        os.makedirs(self.app_dir, exist_ok=True)
        for text in ("{broken json", "[]", '"hello"', "123", "null"):
            with open(SS.get_config_path(), "w", encoding="utf-8") as f:
                f.write(text)
            self.assertEqual(SS.load_config(), SS.DEFAULTS, text)

    def test_invalid_fields_fall_back_to_defaults_while_valid_one_remains(self):
        os.makedirs(self.app_dir, exist_ok=True)
        bad_ports = (True, False, 1023, 65536, 0, -1, "8765", 8765.0, None)
        for bad in bad_ports:
            with open(SS.get_config_path(), "w", encoding="utf-8") as f:
                json.dump({"port": bad, "retry_seconds": 90}, f)
            cfg = SS.load_config()
            self.assertEqual(cfg["port"], SS.DEFAULTS["port"], bad)
            self.assertEqual(cfg["retry_seconds"], 90, bad)

        bad_retries = (True, False, 9, 3601, 0, -5, "60", 60.5, None)
        for bad in bad_retries:
            with open(SS.get_config_path(), "w", encoding="utf-8") as f:
                json.dump({"port": 8888, "retry_seconds": bad}, f)
            cfg = SS.load_config()
            self.assertEqual(cfg["port"], 8888, bad)
            self.assertEqual(cfg["retry_seconds"], SS.DEFAULTS["retry_seconds"], bad)


class PlistTests(IsolatedEnvTestCase):
    def test_build_plist_contents_and_no_stdout_path(self):
        cfg = {"port": 9123, "retry_seconds": 45}
        plist = SS.build_plist(cfg, SS.get_installed_local_path(), self.app_dir)

        self.assertEqual(plist["Label"], "com.user.millionaire-server")
        self.assertEqual(
            plist["ProgramArguments"],
            [
                "/usr/bin/caffeinate",
                "-i",
                "/usr/bin/python3",
                os.path.abspath(SS.get_installed_local_path()),
                "--lan",
                "--no-browser",
                "--port",
                "9123",
            ],
        )
        self.assertIs(plist["RunAtLoad"], True)
        self.assertIs(plist["KeepAlive"], True)
        self.assertEqual(plist["ThrottleInterval"], 45)
        self.assertEqual(plist["WorkingDirectory"], os.path.abspath(self.app_dir))
        self.assertEqual(
            plist["EnvironmentVariables"],
            {
                "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                "PYTHONUNBUFFERED": "1",
            },
        )
        self.assertEqual(plist["StandardErrorPath"], os.path.join(os.path.abspath(self.app_dir), "error.log"))
        # 合言葉がログに書かれないよう StandardOutPath は絶対に設定しない
        self.assertNotIn("StandardOutPath", plist)

        # XML として正しく書き出せることも確認する
        raw_xml = plistlib.dumps(plist, fmt=plistlib.FMT_XML)
        parsed = plistlib.loads(raw_xml)
        self.assertNotIn("StandardOutPath", parsed)
        self.assertEqual(parsed, plist)


class SeedDataTests(IsolatedEnvTestCase):
    def test_seed_copies_repo_local_files_sets_permissions_and_skips_links_and_subdirs(self):
        self._write_repo_file("local/data.json", '{"meta":{"generated":"2026-01-01 00:00 UTC"}}\n')
        self._write_repo_file("local/bigmoves.json", '{"records":[1]}\n')
        self._write_repo_file("local/key.txt", "abcd1234efgh5678\n", mode=0o644)
        self._write_repo_file("local/nested/skip.txt", "nested")

        outside = os.path.join(self._tmp.name, "outside.txt")
        with open(outside, "w", encoding="utf-8") as f:
            f.write("secret-outside")
        os.symlink(outside, os.path.join(self.repo_dir, "local", "link_file.txt"))
        os.symlink(os.path.join(self._tmp.name, "missing_target"), os.path.join(self.repo_dir, "local", "broken_link.txt"))

        seeded = SS.seed_data()
        self.assertTrue(seeded)

        dst_local = SS.get_local_dir()
        self.assertTrue(os.path.isdir(dst_local))
        self.assertEqual(stat.S_IMODE(os.stat(self.app_dir).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(dst_local).st_mode), 0o700)

        with open(os.path.join(dst_local, "bigmoves.json"), encoding="utf-8") as f:
            self.assertEqual(f.read(), '{"records":[1]}\n')

        dst_key = os.path.join(dst_local, local.KEY_FILE)
        self.assertTrue(os.path.isfile(dst_key))
        self.assertEqual(stat.S_IMODE(os.stat(dst_key).st_mode), 0o600)
        with open(dst_key, encoding="utf-8") as f:
            self.assertEqual(f.read(), "abcd1234efgh5678\n")

        # シンボリックリンクとサブフォルダは写さない
        self.assertFalse(os.path.exists(os.path.join(dst_local, "link_file.txt")))
        self.assertFalse(os.path.islink(os.path.join(dst_local, "link_file.txt")))
        self.assertFalse(os.path.islink(os.path.join(dst_local, "broken_link.txt")))
        self.assertFalse(os.path.exists(os.path.join(dst_local, "nested")))

    def test_seed_does_not_overwrite_existing_local_on_second_run(self):
        self._write_repo_file("local/bigmoves.json", '{"ver":"old"}\n')
        self.assertTrue(SS.seed_data())

        dst_file = os.path.join(SS.get_local_dir(), "bigmoves.json")
        with open(dst_file, "w", encoding="utf-8") as f:
            f.write('{"ver":"updated-in-app"}\n')
        self._write_repo_file("local/bigmoves.json", '{"ver":"repo-changed"}\n')
        self._write_repo_file("local/new_from_repo.json", '{"new":true}\n')

        self.assertFalse(SS.seed_data())
        with open(dst_file, encoding="utf-8") as f:
            self.assertEqual(f.read(), '{"ver":"updated-in-app"}\n')
        self.assertFalse(os.path.exists(os.path.join(SS.get_local_dir(), "new_from_repo.json")))

    def test_seed_without_repo_local_copies_only_data_files_to_app_root(self):
        self._write_repo_file("usdjpy.csv", "date,close\n")
        self._write_repo_file("data.json", '{"ok":true}\n')
        self._write_repo_file("source.txt", "yahoo\n")
        self._write_repo_file("source_eurjpy.txt", "yahoo\n")
        self._write_repo_file("README.md", "# readme\n")
        self._write_repo_file("notes.txt", "not a data file\n")

        seeded = SS.seed_data()
        self.assertTrue(seeded)
        self.assertEqual(stat.S_IMODE(os.stat(self.app_dir).st_mode), 0o700)
        self.assertFalse(os.path.exists(SS.get_local_dir()))

        for name in ("usdjpy.csv", "data.json", "source.txt", "source_eurjpy.txt"):
            self.assertTrue(os.path.isfile(os.path.join(self.app_dir, name)), name)
        for name in ("README.md", "notes.txt", "local.py", "analyze.py"):
            self.assertFalse(os.path.exists(os.path.join(self.app_dir, name)), name)

    def test_seed_failure_midway_leaves_no_partial_local_or_temp_dir(self):
        self._write_repo_file("local/a.json", "{}\n")
        self._write_repo_file("local/b.json", "{}\n")

        real_copy = SS._copy_file_with_mode
        call_count = {"n": 0}

        def fail_on_second(src_path, dst_path, mode=0o644):
            call_count["n"] += 1
            if call_count["n"] == 2:
                raise OSError("disk full")
            return real_copy(src_path, dst_path, mode=mode)

        with mock.patch.object(SS, "_copy_file_with_mode", side_effect=fail_on_second):
            with self.assertRaises(OSError):
                SS.seed_data()

        self.assertFalse(os.path.exists(SS.get_local_dir()))
        leftovers = [n for n in os.listdir(self.app_dir) if n.startswith(".tmp_local_")]
        self.assertEqual(leftovers, [])


class SyncFilesTests(IsolatedEnvTestCase):
    def test_sync_files_copies_only_changed_programs(self):
        first = SS.sync_files()
        self.assertEqual(set(first), set(SS.get_program_files()))
        self.assertIn("local.py", first)
        for name in local.PROGRAM_FILES:
            self.assertIn(name, first)

        # 2回目は中身が同じなので何も写さない
        untouched_path = os.path.join(self.app_dir, "analyze.py")
        os.utime(untouched_path, (1700000000, 1700000000))
        second = SS.sync_files()
        self.assertEqual(second, [])
        self.assertEqual(int(os.stat(untouched_path).st_mtime), 1700000000)

        # 1ファイルだけ中身を変えると、その1つだけ写す
        self._write_repo_file("index.html", "<html>updated</html>\n")
        third = SS.sync_files()
        self.assertEqual(third, ["index.html"])
        self.assertEqual(int(os.stat(untouched_path).st_mtime), 1700000000)
        with open(os.path.join(self.app_dir, "index.html"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "<html>updated</html>\n")


class InstallSyncStopStatusTests(IsolatedEnvTestCase):
    def test_install_executes_in_order_ignores_bootout_failure_and_creates_files(self):
        self._write_repo_file("local/data.json", '{"meta":{"generated":"2026-01-01 00:00 UTC"}}\n')
        events = []

        real_ensure = SS.ensure_app_dir
        real_seed = SS.seed_data
        real_sync = SS.sync_files
        real_save = SS.save_config
        real_atomic = SS.SU._atomic_write_bytes

        def spy_ensure(*args, **kwargs):
            events.append("ensure")
            return real_ensure(*args, **kwargs)

        def spy_seed(*args, **kwargs):
            events.append("seed")
            return real_seed(*args, **kwargs)

        def spy_sync(*args, **kwargs):
            events.append("sync")
            return real_sync(*args, **kwargs)

        def spy_save(*args, **kwargs):
            events.append("save_config")
            return real_save(*args, **kwargs)

        def spy_atomic(path, data, mode=0o644):
            if os.path.abspath(path) == os.path.abspath(SS.get_plist_path()):
                events.append("write_plist")
            return real_atomic(path, data, mode=mode)

        def fake_run(cmd, **kwargs):
            events.append(tuple(cmd[:2]))
            if cmd[:2] == ["launchctl", "bootout"]:
                return _cp(3, stderr="not loaded")
            return _cp(0)

        out = io.StringIO()
        with mock.patch.object(SS, "ensure_app_dir", side_effect=spy_ensure), \
                mock.patch.object(SS, "seed_data", side_effect=spy_seed), \
                mock.patch.object(SS, "sync_files", side_effect=spy_sync), \
                mock.patch.object(SS, "save_config", side_effect=spy_save), \
                mock.patch.object(SS.SU, "_atomic_write_bytes", side_effect=spy_atomic), \
                mock.patch.object(SS.subprocess, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(out):
            code = SS.cmd_install()

        self.assertEqual(code, 0)
        # ensure は seed/sync/save 内からも呼ばれるので、主要ステップの初出順を確かめる
        expected_steps = [
            "ensure",
            "seed",
            "sync",
            "save_config",
            "write_plist",
            ("launchctl", "bootout"),
            ("launchctl", "bootstrap"),
        ]
        positions = [events.index(step) for step in expected_steps]
        self.assertEqual(positions, sorted(positions), events)

        self.assertTrue(os.path.isfile(SS.get_config_path()))
        self.assertTrue(os.path.isfile(SS.get_plist_path()))
        self.assertTrue(os.path.isfile(SS.get_installed_local_path()))
        self.assertIn(
            "ログインすると自動で動きます。いま『更新.command』の窓が開いているなら、閉じると約60秒以内に引き継ぎます",
            out.getvalue(),
        )

    def test_install_retries_bootstrap_and_succeeds_on_third_try(self):
        attempts = []

        def fake_run(cmd, **kwargs):
            if cmd[:2] == ["launchctl", "bootstrap"]:
                attempts.append(cmd)
                if len(attempts) < 3:
                    return _cp(5, stderr="Input/output error")
                return _cp(0)
            return _cp(0)

        out = io.StringIO()
        with mock.patch.object(SS.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(SS.time, "sleep") as mock_sleep, \
                contextlib.redirect_stdout(out):
            code = SS.cmd_install()

        self.assertEqual(code, 0)
        self.assertEqual(len(attempts), 3)
        self.assertEqual(mock_sleep.call_args_list, [mock.call(1), mock.call(1)])

    def test_install_returns_1_when_all_bootstrap_retries_fail(self):
        def fake_run(cmd, **kwargs):
            if cmd[:2] == ["launchctl", "bootstrap"]:
                return _cp(5, stderr="Bootstrap failed: 5")
            return _cp(0)

        out = io.StringIO()
        with mock.patch.object(SS.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(SS.time, "sleep") as mock_sleep, \
                contextlib.redirect_stdout(out):
            code = SS.cmd_install()

        self.assertEqual(code, 1)
        self.assertEqual(mock_sleep.call_count, 2)
        self.assertIn("失敗", out.getvalue())

    def test_sync_not_registered_exits_silently_with_0(self):
        out = io.StringIO()
        with mock.patch.object(SS, "sync_files") as mock_sync, \
                mock.patch.object(SS.subprocess, "run") as mock_run, \
                contextlib.redirect_stdout(out):
            code = SS.cmd_sync()

        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue(), "")
        mock_sync.assert_not_called()
        mock_run.assert_not_called()

    def test_sync_registered_no_changes_exits_silently_without_kickstart(self):
        self._install_dummy_plist()
        SS.sync_files()

        out = io.StringIO()
        with mock.patch.object(SS.subprocess, "run") as mock_run, \
                contextlib.redirect_stdout(out):
            code = SS.cmd_sync()

        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue(), "")
        mock_run.assert_not_called()

    def test_sync_registered_with_changes_restarts_and_prints_message(self):
        self._install_dummy_plist()
        SS.sync_files()
        self._write_repo_file("fetch.py", "# changed fetch\n")

        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return _cp(0)

        out = io.StringIO()
        with mock.patch.object(SS.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(SS, "check_server_alive", side_effect=[False, True]) as alive, \
                mock.patch.object(SS.time, "sleep"), \
                contextlib.redirect_stdout(out):
            code = SS.cmd_sync()

        self.assertEqual(code, 0)
        self.assertEqual(calls, [["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{SS.LABEL}"]])
        self.assertEqual(out.getvalue().strip(), "新しいプログラムに入れ替えました")
        self.assertEqual(alive.call_count, 2)       # 応答が戻るまで待つ

    def test_sync_failure_prints_single_line_and_returns_1(self):
        self._install_dummy_plist()
        SS.sync_files()
        self._write_repo_file("fetch.py", "# changed again\n")

        out = io.StringIO()
        with mock.patch.object(SS.subprocess, "run", return_value=_cp(1, stderr="line1\nline2")), \
                contextlib.redirect_stdout(out):
            code = SS.cmd_sync()

        self.assertEqual(code, 1)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("line1 line2", lines[0])

    def test_stop_removes_only_plist_and_keeps_data_and_config(self):
        self._write_repo_file("local/bigmoves.json", '{"keep":true}\n')
        self._write_repo_file("local/key.txt", "keepthiskey12345\n")
        SS.seed_data()
        SS.sync_files()
        SS.save_config(SS.DEFAULTS)
        self._install_dummy_plist()

        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return _cp(0)

        out = io.StringIO()
        with mock.patch.object(SS.subprocess, "run", side_effect=fake_run), \
                contextlib.redirect_stdout(out):
            code = SS.cmd_stop()

        self.assertEqual(code, 0)
        self.assertEqual(calls, [["launchctl", "bootout", f"gui/{os.getuid()}/{SS.LABEL}"]])
        self.assertFalse(os.path.exists(SS.get_plist_path()))
        self.assertTrue(os.path.isfile(SS.get_config_path()))
        self.assertTrue(os.path.isfile(os.path.join(SS.get_local_dir(), "bigmoves.json")))
        self.assertTrue(os.path.isfile(os.path.join(SS.get_local_dir(), local.KEY_FILE)))
        self.assertTrue(os.path.isfile(SS.get_installed_local_path()))

        # すでに止まっていて plist が無くても 0 で終わる
        out2 = io.StringIO()
        with mock.patch.object(SS.subprocess, "run", return_value=_cp(3, stderr="not loaded")), \
                contextlib.redirect_stdout(out2):
            code2 = SS.cmd_stop()
        self.assertEqual(code2, 0)

    def test_status_checks_registration_health_and_last_5_error_lines(self):
        self._install_dummy_plist()
        SS.save_config({"port": 8765, "retry_seconds": 60})
        with open(SS.get_error_log_path(), "w", encoding="utf-8") as f:
            for i in range(1, 8):
                f.write(f"err-{i}\n")

        seen_req = {}

        def fake_urlopen(req, timeout=None):
            seen_req["url"] = req.full_url
            seen_req["method"] = req.get_method()
            seen_req["timeout"] = timeout
            return _DummyResponse(200)

        out = io.StringIO()
        with mock.patch.object(SS.subprocess, "run", return_value=_cp(0)), \
                mock.patch.object(SS.urllib.request, "urlopen", side_effect=fake_urlopen), \
                contextlib.redirect_stdout(out):
            code = SS.cmd_status()

        text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertEqual(seen_req, {"url": "http://127.0.0.1:8765/", "method": "GET", "timeout": 3})
        self.assertIn("登録されています", text)
        self.assertIn("応答あり", text)
        self.assertNotIn("err-2", text)
        self.assertIn("err-3", text)
        self.assertIn("err-7", text)

    def test_status_omits_error_log_when_missing_and_handles_no_response(self):
        out = io.StringIO()
        with mock.patch.object(SS.subprocess, "run", return_value=_cp(1)), \
                mock.patch.object(SS.urllib.request, "urlopen", side_effect=urllib.error.URLError("refused")), \
                contextlib.redirect_stdout(out):
            code = SS.cmd_status()

        text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("登録されていません", text)
        self.assertIn("応答なし", text)
        self.assertNotIn("error.log", text)

    def test_secret_key_never_appears_in_any_output_or_saved_files(self):
        secret = "z9y8x7w6v5u4t3s2"
        self._write_repo_file("local/key.txt", secret + "\n")
        self._write_repo_file("local/data.json", '{"meta":{"generated":"2026-01-01 00:00 UTC"}}\n')

        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(SS.subprocess, "run", return_value=_cp(0)), \
                mock.patch.object(SS.urllib.request, "urlopen", return_value=_DummyResponse(200)), \
                mock.patch("builtins.input", side_effect=EOFError), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            self.assertEqual(SS.cmd_install(), 0)
            self._write_repo_file("fetch.py", "# changed for secret check\n")
            self.assertEqual(SS.cmd_sync(), 0)
            self.assertEqual(SS.cmd_status(), 0)
            self.assertEqual(SS.main([]), 0)
            self.assertEqual(SS.cmd_stop(), 0)

        combined = out.getvalue() + err.getvalue()
        self.assertNotIn(secret, combined)
        self.assertNotIn("?k=", combined)

        # plist と config.json にも合言葉は書かれない（再作成して確かめる）
        with mock.patch.object(SS.subprocess, "run", return_value=_cp(0)), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(SS.cmd_install(), 0)
        with open(SS.get_plist_path(), encoding="utf-8") as f:
            plist_text = f.read()
        with open(SS.get_config_path(), encoding="utf-8") as f:
            config_text = f.read()
        self.assertNotIn(secret, plist_text)
        self.assertNotIn("?k=", plist_text)
        self.assertNotIn("StandardOutPath", plist_text)
        self.assertNotIn(secret, config_text)

    def test_menu_exits_cleanly_on_eof_and_keyboard_interrupt(self):
        for exc in (EOFError, KeyboardInterrupt):
            out = io.StringIO()
            with mock.patch.object(SS.subprocess, "run", return_value=_cp(1)), \
                    mock.patch.object(SS.urllib.request, "urlopen", side_effect=urllib.error.URLError("down")), \
                    mock.patch("builtins.input", side_effect=exc), \
                    contextlib.redirect_stdout(out):
                code = SS.main([])
            self.assertEqual(code, 0, exc)
            self.assertIn("終了します", out.getvalue(), exc)


if __name__ == "__main__":
    unittest.main(verbosity=2)
