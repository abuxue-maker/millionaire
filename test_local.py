"""手元更新サーバー（local.py）のテスト。python -I test_local.py"""
import contextlib
import datetime as dt
import http.client
import io
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import fetch as F  # noqa: E402
import local as L  # noqa: E402


def _write(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _write_data_json(directory, generated):
    _write(
        os.path.join(directory, "data.json"),
        json.dumps({"meta": {"generated": generated}}, ensure_ascii=False),
    )


def _setup_repo(repo, generated="2026-12-24 01:00 UTC", csv_body="date,close\n2026-12-23,150.0\n", prog_ver="v1"):
    for name in L.PROGRAM_FILES:
        if name == "index.html":
            _write(os.path.join(repo, name), f"<!DOCTYPE html><html><body><h1>{prog_ver}</h1></body></html>")
        else:
            _write(os.path.join(repo, name), f"# {name} {prog_ver}\n")
    _write_data_json(repo, generated)
    _write(os.path.join(repo, "usdjpy.csv"), csv_body)
    _write(os.path.join(repo, "source.txt"), "Yahoo Finance")
    _write(os.path.join(repo, "notes.txt"), "not a data file")


def _request(port, method, path, host=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.putrequest(method, path, skip_host=True)
        conn.putheader("Host", host if host is not None else f"127.0.0.1:{port}")
        for k, v in (headers or {}).items():
            conn.putheader(k, v)
        conn.endheaders()
        res = conn.getresponse()
        body = res.read().decode("utf-8", errors="replace")
        hdrs = {k.lower(): v for k, v in res.getheaders()}
        return res.status, hdrs, body
    finally:
        conn.close()


class PrepareTests(unittest.TestCase):
    def test_first_time_copies_all_and_creates_gitignore(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            work = os.path.join(tmp, "local")
            os.makedirs(repo)
            _setup_repo(repo)

            copied = L.prepare(repo, work)

            self.assertTrue(copied)
            self.assertEqual(_read(os.path.join(work, ".gitignore")).strip(), "*")
            for name in L.PROGRAM_FILES:
                self.assertTrue(os.path.isfile(os.path.join(work, name)), name)
            self.assertEqual(_read(os.path.join(work, "usdjpy.csv")), "date,close\n2026-12-23,150.0\n")
            self.assertEqual(_read(os.path.join(work, "source.txt")), "Yahoo Finance")
            self.assertTrue(os.path.isfile(os.path.join(work, "data.json")))
            self.assertFalse(os.path.exists(os.path.join(work, "notes.txt")))

    def test_repo_newer_overwrites_work_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            work = os.path.join(tmp, "local")
            os.makedirs(repo)
            _setup_repo(repo, generated="2026-12-24 01:00 UTC", csv_body="old\n", prog_ver="v1")
            L.prepare(repo, work)

            _setup_repo(repo, generated="2026-12-24 02:00 UTC", csv_body="new\n", prog_ver="v2")
            copied = L.prepare(repo, work)

            self.assertTrue(copied)
            self.assertEqual(_read(os.path.join(work, "usdjpy.csv")), "new\n")
            self.assertIn("v2", _read(os.path.join(work, "fetch.py")))

    def test_work_newer_keeps_work_data_and_updates_programs(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            work = os.path.join(tmp, "local")
            os.makedirs(repo)
            _setup_repo(repo, generated="2026-12-24 01:00 UTC", csv_body="repo_v1\n", prog_ver="v1")
            L.prepare(repo, work)

            # work 側を新しくする
            _write_data_json(work, "2026-12-24 05:00 UTC")
            _write(os.path.join(work, "usdjpy.csv"), "work_local\n")
            # repo 側はプログラムだけ更新し、データは work より古いまま
            _setup_repo(repo, generated="2026-12-24 02:00 UTC", csv_body="repo_v2\n", prog_ver="v2")

            copied = L.prepare(repo, work)

            self.assertFalse(copied)
            self.assertEqual(_read(os.path.join(work, "usdjpy.csv")), "work_local\n")
            self.assertIn("v2", _read(os.path.join(work, "fetch.py")))
            self.assertIn("v2", _read(os.path.join(work, "index.html")))

    def test_broken_work_data_copies_from_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            work = os.path.join(tmp, "local")
            os.makedirs(repo)
            _setup_repo(repo, generated="2026-12-24 01:00 UTC", csv_body="repo_ok\n")
            L.prepare(repo, work)

            _write(os.path.join(work, "data.json"), "{broken")
            _write(os.path.join(work, "usdjpy.csv"), "work_old\n")

            copied = L.prepare(repo, work)

            self.assertTrue(copied)
            self.assertEqual(_read(os.path.join(work, "usdjpy.csv")), "repo_ok\n")


class UpdateTests(unittest.TestCase):
    def test_all_ok_and_analyze_args(self):
        with tempfile.TemporaryDirectory() as work:
            calls = []
            calls_lock = threading.Lock()
            stage1_done = set()
            stage2_saw_incomplete_stage1 = []

            def fake_run(name, args):
                with calls_lock:
                    calls.append((name, list(args)))
                    if name == "analyze.py" and len(stage1_done) < 5:
                        stage2_saw_incomplete_stage1.append(len(stage1_done))
                if name == "statements.py":
                    _write(os.path.join(work, "statements.json"), json.dumps({"ok": True}))
                elif name == "events.py":
                    _write(os.path.join(work, "events.json"), json.dumps({"ok": True}))
                if name != "analyze.py":
                    with calls_lock:
                        stage1_done.add((name, tuple(args)))
                return 0, "OK"

            res = L.update(work, run=fake_run, lock=threading.Lock())

            self.assertTrue(res["ok"])
            self.assertEqual(res["errors"], [])
            self.assertRegex(res["time"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")
            self.assertEqual(stage2_saw_incomplete_stage1, [])

            fetch_calls = {tuple(a) for n, a in calls if n == "fetch.py"}
            self.assertEqual(fetch_calls, {("--pair", "usdjpy"), ("--pair", "eurjpy"), ("--pair", "gbpjpy")})
            self.assertIn(("statements.py", []), calls)
            self.assertIn(("events.py", []), calls)

            analyze_calls = [a for n, a in calls if n == "analyze.py"]
            self.assertEqual(len(analyze_calls), 3)
            self.assertIn([], analyze_calls)
            self.assertIn(
                [
                    "--data", "eurjpy.csv",
                    "--source", "source_eurjpy.txt",
                    "--pred", "predictions_eurjpy.json",
                    "--out", "data_eurjpy.json",
                    "--big-log", "bigmoves_eurjpy.json",
                    "--live", "live_eurjpy.json",
                ],
                analyze_calls,
            )
            self.assertIn(
                [
                    "--data", "gbpjpy.csv",
                    "--source", "source_gbpjpy.txt",
                    "--pred", "predictions_gbpjpy.json",
                    "--out", "data_gbpjpy.json",
                    "--big-log", "bigmoves_gbpjpy.json",
                    "--live", "live_gbpjpy.json",
                ],
                analyze_calls,
            )

    def test_fetch_failure_message_with_zero_exit_sets_ok_false(self):
        with tempfile.TemporaryDirectory() as work:
            def fake_run(name, args):
                if name == "fetch.py" and args == ["--pair", "usdjpy"]:
                    return 0, "全ての取得元に失敗しました:\n  from_yahoo: down\n前回のデータを残します。"
                return 0, "OK"

            res = L.update(work, run=fake_run, lock=threading.Lock())

            self.assertFalse(res["ok"])
            self.assertEqual(len(res["errors"]), 1)
            self.assertIn("ドル円", res["errors"][0])

    def test_statements_or_events_only_fail_keeps_ok_true(self):
        with tempfile.TemporaryDirectory() as work:
            # 終了コード 0 でも statements.json の ok が False なら失敗とみなす
            def fake_run_json_false(name, args):
                if name == "statements.py":
                    _write(os.path.join(work, "statements.json"), json.dumps({"ok": False}))
                elif name == "events.py":
                    _write(os.path.join(work, "events.json"), json.dumps({"ok": True}))
                return 0, "OK"

            res = L.update(work, run=fake_run_json_false, lock=threading.Lock())

            self.assertTrue(res["ok"])
            self.assertEqual(len(res["errors"]), 1)
            self.assertIn("発言", res["errors"][0])

            # 終了コード 0 でも events.json の ok が False なら失敗とみなす
            def fake_run_events_false(name, args):
                if name == "statements.py":
                    _write(os.path.join(work, "statements.json"), json.dumps({"ok": True}))
                elif name == "events.py":
                    _write(os.path.join(work, "events.json"), json.dumps({"ok": False}))
                return 0, "OK"

            res2 = L.update(work, run=fake_run_events_false, lock=threading.Lock())

            self.assertTrue(res2["ok"])
            self.assertEqual(len(res2["errors"]), 1)
            self.assertIn("経済指標", res2["errors"][0])

    def test_analyze_failure_sets_ok_false(self):
        with tempfile.TemporaryDirectory() as work:
            def fake_run(name, args):
                if name == "analyze.py" and "--data" in args and "eurjpy.csv" in args:
                    return 1, "データが少なすぎます"
                return 0, "OK"

            res = L.update(work, run=fake_run, lock=threading.Lock())

            self.assertFalse(res["ok"])
            self.assertEqual(len(res["errors"]), 1)
            self.assertIn("ユーロ円", res["errors"][0])

    def test_exception_in_runner_does_not_crash(self):
        with tempfile.TemporaryDirectory() as work:
            def fake_run(name, args):
                if name == "fetch.py" and args == ["--pair", "gbpjpy"]:
                    raise RuntimeError("boom")
                return 0, "OK"

            res = L.update(work, run=fake_run, lock=threading.Lock())

            self.assertFalse(res["ok"])
            self.assertEqual(len(res["errors"]), 1)
            self.assertIn("ポンド円", res["errors"][0])

    def test_busy_lock_returns_immediately(self):
        with tempfile.TemporaryDirectory() as work:
            lk = threading.Lock()
            lk.acquire()
            called = []
            try:
                res = L.update(work, run=lambda n, a: called.append(n) or (0, ""), lock=lk)
            finally:
                lk.release()
            self.assertFalse(res["ok"])
            self.assertEqual(res["errors"], ["いま更新中です"])
            self.assertEqual(called, [])


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = self.tmp.name
        self.index_orig = "<!DOCTYPE html><html><body><main>hi</main></body></html>"
        _write(os.path.join(self.work, "index.html"), self.index_orig)
        _write(os.path.join(self.work, "data.json"), json.dumps({"meta": {"generated": "2026-12-24 01:00 UTC"}}))
        _write(os.path.join(self.work, "data_eurjpy.json"), json.dumps({"pair": "eurjpy"}))
        _write(os.path.join(self.work, "fetch.py"), "# secret\n")
        self.server = None
        self.thread = None

    def _start(self, run=None):
        self.server = L.make_server(self.work, port=0, run=run or (lambda n, a: (0, "OK")), lock=threading.Lock())
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        if self.thread is not None:
            self.thread.join(timeout=5)
        self.tmp.cleanup()

    def test_get_root_injects_button_and_keeps_index_file_intact(self):
        self._start()
        status, hdrs, body = _request(self.port, "GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(hdrs.get("cache-control"), "no-store")
        self.assertIn("今すぐ更新", body)
        self.assertIn("画面を読み直す", body)
        self.assertNotIn("innerHTML", body)
        self.assertEqual(_read(os.path.join(self.work, "index.html")), self.index_orig)

        status2, _, body2 = _request(self.port, "GET", "/index.html", host=f"localhost:{self.port}")
        self.assertEqual(status2, 200)
        self.assertIn("今すぐ更新", body2)

    def test_get_allowed_json_and_404_for_others(self):
        self._start()
        status, hdrs, body = _request(self.port, "GET", "/data.json?v=12345")
        self.assertEqual(status, 200)
        self.assertEqual(hdrs.get("cache-control"), "no-store")
        self.assertEqual(json.loads(body)["meta"]["generated"], "2026-12-24 01:00 UTC")

        status_eu, _, _ = _request(self.port, "GET", "/data_eurjpy.json")
        self.assertEqual(status_eu, 200)

        for bad in ("/fetch.py", "/../data.json", "/..", "/usdjpy.csv"):
            st, h, _ = _request(self.port, "GET", bad)
            self.assertEqual(st, 404, bad)
            self.assertEqual(h.get("cache-control"), "no-store", bad)

    def test_invalid_host_returns_403(self):
        self._start()
        for bad_host in (f"evil.example:{self.port}", "127.0.0.1:9999", "127.0.0.1"):
            st_g, h_g, _ = _request(self.port, "GET", "/", host=bad_host)
            self.assertEqual(st_g, 403, bad_host)
            self.assertEqual(h_g.get("cache-control"), "no-store", bad_host)

            st_p, h_p, _ = _request(
                self.port, "POST", "/update", host=bad_host, headers={"X-Local-Update": "1"}
            )
            self.assertEqual(st_p, 403, bad_host)
            self.assertEqual(h_p.get("cache-control"), "no-store", bad_host)

    def test_post_update_header_check_and_json_response(self):
        self._start()
        st_no_hdr, h1, _ = _request(self.port, "POST", "/update")
        self.assertEqual(st_no_hdr, 403)
        self.assertEqual(h1.get("cache-control"), "no-store")

        st_bad_hdr, _, _ = _request(self.port, "POST", "/update", headers={"X-Local-Update": "0"})
        self.assertEqual(st_bad_hdr, 403)

        st_ok, h_ok, body = _request(self.port, "POST", "/update", headers={"X-Local-Update": "1"})
        self.assertEqual(st_ok, 200)
        self.assertEqual(h_ok.get("cache-control"), "no-store")
        data = json.loads(body)
        self.assertTrue(data["ok"])
        self.assertEqual(data["errors"], [])
        self.assertIn("time", data)

    def test_post_update_while_busy_returns_409(self):
        entered = threading.Event()
        release = threading.Event()

        def slow_run(name, args):
            entered.set()
            release.wait(timeout=5)
            return 0, "OK"

        self._start(run=slow_run)
        first = {}

        def send_first():
            first["res"] = _request(self.port, "POST", "/update", headers={"X-Local-Update": "1"})

        t = threading.Thread(target=send_first)
        t.start()
        try:
            self.assertTrue(entered.wait(timeout=5))
            st2, h2, body2 = _request(self.port, "POST", "/update", headers={"X-Local-Update": "1"})
            self.assertEqual(st2, 409)
            self.assertEqual(h2.get("cache-control"), "no-store")
            self.assertEqual(json.loads(body2), {"ok": False, "errors": ["いま更新中です"]})
        finally:
            release.set()
            t.join(timeout=5)

        self.assertEqual(first["res"][0], 200)
        self.assertTrue(json.loads(first["res"][2])["ok"])


class KeyTests(unittest.TestCase):
    def test_key_persists_and_has_0600_permission(self):
        with tempfile.TemporaryDirectory() as work:
            k1 = L.load_or_create_key(work)
            self.assertRegex(k1, r"^[a-z0-9]{16}$")

            key_path = os.path.join(work, "key.txt")
            mode = os.stat(key_path).st_mode & 0o777
            self.assertEqual(mode, 0o600)

            k2 = L.load_or_create_key(work)
            self.assertEqual(k1, k2)

    def test_broken_or_short_key_is_recreated(self):
        with tempfile.TemporaryDirectory() as work:
            key_path = os.path.join(work, "key.txt")
            for bad in ("", "short123", "UPPERCASE1234567", "abc!2345def67890", "a" * 20):
                _write(key_path, bad)
                os.chmod(key_path, 0o644)
                k = L.load_or_create_key(work)
                self.assertRegex(k, r"^[a-z0-9]{16}$")
                self.assertNotEqual(k, bad)
                self.assertEqual(os.stat(key_path).st_mode & 0o777, 0o600)

            with open(key_path, "wb") as f:
                f.write(b"\xff\xfe\x00broken")
            os.chmod(key_path, 0o644)
            k_bin = L.load_or_create_key(work)
            self.assertRegex(k_bin, r"^[a-z0-9]{16}$")
            self.assertEqual(os.stat(key_path).st_mode & 0o777, 0o600)


class AuthAndTailscaleTests(unittest.TestCase):
    def test_remote_client_with_localhost_host_is_denied(self):
        key = "a1b2c3d4e5f6g7h8"
        lan_hosts = L.build_lan_hosts(8765, hostname="MyMac", lan_ip="192.168.1.10", tailscale_ip="100.64.1.2")

        # 接続元が 192.168.x.x で Host が localhost:PORT → 合言葉なしは 403
        self.assertEqual(
            L.authorize_request("192.168.1.50", "localhost:8765", 8765, "/", lan=True, key=key, allowed_lan_hosts=lan_hosts),
            (None, False),
        )
        # 合言葉が付いていても localhost:PORT は Mac 自身専用なので 403
        self.assertEqual(
            L.authorize_request(
                "192.168.1.50",
                "localhost:8765",
                8765,
                f"/?k={key}",
                lan=True,
                key=key,
                allowed_lan_hosts=lan_hosts,
            ),
            (None, False),
        )
        # Mac 自身（127.0.0.1 / ::1）で localhost:PORT なら合言葉なしで通る
        self.assertEqual(
            L.authorize_request("127.0.0.1", "localhost:8765", 8765, "/", lan=True, key=key, allowed_lan_hosts=lan_hosts),
            ("local", False),
        )
        self.assertEqual(
            L.authorize_request("::1", "LOCALHOST:8765", 8765, "/", lan=True, key=key, allowed_lan_hosts=lan_hosts),
            ("local", False),
        )

    def test_no_lan_rejects_remote_client_even_with_valid_key(self):
        key = "a1b2c3d4e5f6g7h8"
        lan_hosts = L.build_lan_hosts(8765, hostname="MyMac", lan_ip="192.168.1.10", tailscale_ip="100.64.1.2")
        for client_ip, host in (
            ("192.168.1.50", "mymac.local:8765"),
            ("192.168.1.50", "192.168.1.10:8765"),
            ("100.64.9.9", "100.64.1.2:8765"),
        ):
            self.assertEqual(
                L.authorize_request(
                    client_ip,
                    host,
                    8765,
                    f"/?k={key}",
                    cookie_header=f"k={key}",
                    lan=False,
                    key=key,
                    allowed_lan_hosts=lan_hosts,
                ),
                (None, False),
                host,
            )

    def test_tailscale_host_auth_and_case_insensitive_hostname(self):
        key = "a1b2c3d4e5f6g7h8"
        lan_hosts = L.build_lan_hosts(8765, hostname="MyMac", lan_ip="192.168.1.10", tailscale_ip="100.64.1.2")

        # Tailscale の IP は正しい合言葉で通る・合言葉なしは 403
        self.assertEqual(
            L.authorize_request("100.64.9.9", "100.64.1.2:8765", 8765, f"/?k={key}", lan=True, key=key, allowed_lan_hosts=lan_hosts),
            ("lan", True),
        )
        self.assertEqual(
            L.authorize_request("100.64.9.9", "100.64.1.2:8765", 8765, "/", lan=True, key=key, allowed_lan_hosts=lan_hosts),
            (None, False),
        )
        # Host の大文字・小文字は区別しない
        self.assertEqual(
            L.authorize_request("192.168.1.50", "MYMAC.LOCAL:8765", 8765, "/data.json?v=1", cookie_header=f"k={key}", lan=True, key=key, allowed_lan_hosts=lan_hosts),
            ("lan", False),
        )
        # 非 ASCII の合言葉でも落ちずに 403
        self.assertEqual(
            L.authorize_request("100.64.9.9", "100.64.1.2:8765", 8765, "/?k=%E3%81%82", lan=True, key=key, allowed_lan_hosts=lan_hosts),
            (None, False),
        )

    def test_tailscale_ip_range_100_64_0_0_10(self):
        for good in ("100.64.0.1", "100.100.10.20", "100.127.255.254"):
            self.assertEqual(L.get_tailscale_ip(probe=lambda v=good: v), good, good)
        for bad in ("100.63.255.255", "100.128.0.0", "192.168.1.10", "10.0.0.1", "127.0.0.1", "::1", "", None, "not-an-ip"):
            self.assertIsNone(L.get_tailscale_ip(probe=lambda v=bad: v), repr(bad))

    def test_iphone_info_primary_address_with_and_without_tailscale(self):
        key = "a1b2c3d4e5f6g7h8"
        with_ts = L.build_iphone_info(8765, key, hostname="MyMac", lan_ip="192.168.1.10", tailscale_ip="100.64.1.2")
        self.assertEqual(with_ts["primary_url"], f"http://100.64.1.2:8765/?k={key}")
        self.assertIn("おすすめ", with_ts["primary_label"])
        self.assertEqual(
            with_ts["backup_urls"],
            [f"http://MyMac.local:8765/?k={key}", f"http://192.168.1.10:8765/?k={key}"],
        )
        self.assertIn("Tailscale", with_ts["steps"])

        without_ts = L.build_iphone_info(8765, key, hostname="MyMac", lan_ip="192.168.1.10", tailscale_ip=None)
        self.assertEqual(without_ts["primary_url"], f"http://MyMac.local:8765/?k={key}")
        self.assertEqual(without_ts["backup_urls"], [f"http://192.168.1.10:8765/?k={key}"])
        self.assertIn("Tailscale をオンにしてください", without_ts["note"])
        self.assertIn("Wi-Fi", without_ts["steps"])

    def test_host_info_cache_ttl(self):
        now = [100.0]
        calls = {"lan": 0, "ts": 0}

        def fake_lan():
            calls["lan"] += 1
            return f"192.168.1.{calls['lan']}"

        def fake_ts():
            calls["ts"] += 1
            return f"100.64.0.{calls['ts']}"

        cache = L.HostInfoCache(
            get_hostname=lambda: "MyMac",
            get_lan_ip_fn=fake_lan,
            get_tailscale_ip_fn=fake_ts,
            clock=lambda: now[0],
            ttl=30.0,
        )
        self.assertEqual(cache.snapshot(), ("MyMac", "192.168.1.1", "100.64.0.1"))
        now[0] = 129.0
        self.assertEqual(cache.snapshot(), ("MyMac", "192.168.1.1", "100.64.0.1"))
        now[0] = 130.0
        self.assertEqual(cache.snapshot(), ("MyMac", "192.168.1.2", "100.64.0.2"))

    def test_safe_json_for_script_breaks_closing_tag(self):
        encoded = L._safe_json_for_script({"url": "http://x/</script><script>alert(1)</script>"})
        self.assertNotIn("</", encoded)
        self.assertEqual(json.loads(encoded)["url"], "http://x/</script><script>alert(1)</script>")


class LanServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = self.tmp.name
        _write(os.path.join(self.work, "index.html"), "<!DOCTYPE html><html><body><main>hi</main></body></html>")
        _write(os.path.join(self.work, "data.json"), json.dumps({"meta": {"generated": "2026-12-24 01:00 UTC"}}))
        self.server = None
        self.thread = None

    def _start(self, hostname="MyMac", lan_ip="192.168.1.10", tailscale_ip="100.64.1.2"):
        self.server = L.make_server(
            self.work,
            port=0,
            run=lambda n, a: (0, "OK"),
            lock=threading.Lock(),
            lan=True,
            get_hostname=lambda: hostname,
            get_lan_ip_fn=lambda: lan_ip,
            get_tailscale_ip_fn=lambda: tailscale_ip,
        )
        self.port = self.server.server_port
        self.key = self.server.key
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        if self.thread is not None:
            self.thread.join(timeout=5)
        self.tmp.cleanup()

    def _extract_cfg(self, html_body):
        m = re.search(r'<script id="localWidgetCfg" type="application/json">(.*?)</script>', html_body, re.S)
        self.assertIsNotNone(m)
        return json.loads(m.group(1))

    def test_lan_query_sets_cookie_and_cookie_allows_json_and_update(self):
        self._start()
        lan_host = f"MyMac.local:{self.port}"
        st, hdrs, body = _request(self.port, "GET", f"/?k={self.key}", host=lan_host)
        self.assertEqual(st, 200)
        self.assertEqual(
            hdrs.get("set-cookie"),
            f"k={self.key}; HttpOnly; SameSite=Strict; Path=/; Max-Age=31536000",
        )
        self.assertIn("今すぐ更新", body)

        cookie = {"Cookie": f"k={self.key}"}
        st_json, hdrs_json, body_json = _request(self.port, "GET", "/data.json?v=42", host=lan_host, headers=cookie)
        self.assertEqual(st_json, 200)
        self.assertIsNone(hdrs_json.get("set-cookie"))
        self.assertEqual(json.loads(body_json)["meta"]["generated"], "2026-12-24 01:00 UTC")

        st_upd, _, body_upd = _request(
            self.port,
            "POST",
            "/update",
            host=lan_host,
            headers={"Cookie": f"k={self.key}", "X-Local-Update": "1"},
        )
        self.assertEqual(st_upd, 200)
        self.assertTrue(json.loads(body_upd)["ok"])

    def test_lan_tailscale_host_allows_valid_key_and_rejects_missing_key(self):
        self._start(tailscale_ip="100.64.2.3")
        ts_host = f"100.64.2.3:{self.port}"

        st_ok, hdrs_ok, _ = _request(self.port, "GET", f"/?k={self.key}", host=ts_host)
        self.assertEqual(st_ok, 200)
        self.assertEqual(
            hdrs_ok.get("set-cookie"),
            f"k={self.key}; HttpOnly; SameSite=Strict; Path=/; Max-Age=31536000",
        )

        st_no, _, body_no = _request(self.port, "GET", "/", host=ts_host)
        self.assertEqual(st_no, 403)
        self.assertNotIn(self.key, body_no)

    def test_lan_403_cases_never_leak_key(self):
        self._start()
        lan_host = f"MyMac.local:{self.port}"
        cases = [
            ("GET", "/", lan_host, None),
            ("GET", "/?k=wrongkey00000000", lan_host, None),
            ("GET", "/data.json", lan_host, {"Cookie": "k=wrongkey00000000"}),
            ("POST", "/update", lan_host, {"X-Local-Update": "1"}),
            ("GET", f"/?k={self.key}", f"evil.example:{self.port}", None),
            ("POST", "/update", f"evil.example:{self.port}", {"Cookie": f"k={self.key}", "X-Local-Update": "1"}),
        ]
        for method, path, host, headers in cases:
            st, hdrs, body = _request(self.port, method, path, host=host, headers=headers)
            self.assertEqual(st, 403, (method, path, host))
            self.assertEqual(hdrs.get("cache-control"), "no-store")
            self.assertIn("アドレスが正しくありません", body)
            self.assertNotIn(self.key, body)

    def test_mac_html_has_iphone_info_and_iphone_html_hides_it(self):
        self._start(hostname="MyMac", lan_ip="192.168.1.10", tailscale_ip="100.64.1.2")

        st_mac, _, body_mac = _request(self.port, "GET", "/", host=f"127.0.0.1:{self.port}")
        self.assertEqual(st_mac, 200)
        self.assertIn("iPhone で開く", body_mac)
        self.assertIn(self.key, body_mac)
        self.assertIn(f"http://100.64.1.2:{self.port}/?k={self.key}", body_mac)
        self.assertIn(f"http://MyMac.local:{self.port}/?k={self.key}", body_mac)
        self.assertNotIn("innerHTML", body_mac)
        cfg_mac = self._extract_cfg(body_mac)
        self.assertEqual(cfg_mac["iphone"]["primary_url"], f"http://100.64.1.2:{self.port}/?k={self.key}")
        self.assertIn("更新の窓が閉じています", cfg_mac["errMsg"])

        st_ip, _, body_ip = _request(self.port, "GET", f"/?k={self.key}", host=f"100.64.1.2:{self.port}")
        self.assertEqual(st_ip, 200)
        self.assertNotIn("iPhone で開く", body_ip)
        self.assertNotIn(self.key, body_ip)
        self.assertNotIn("MyMac.local", body_ip)
        self.assertNotIn("100.64.1.2", body_ip)
        self.assertNotIn("192.168.1.10", body_ip)
        self.assertNotIn("innerHTML", body_ip)
        cfg_ip = self._extract_cfg(body_ip)
        self.assertNotIn("iphone", cfg_ip)
        self.assertEqual(cfg_ip["errMsg"], L.IPHONE_ERR_MSG)

    def test_mac_html_primary_url_falls_back_without_tailscale(self):
        self._start(hostname="MyMac", lan_ip="192.168.1.10", tailscale_ip=None)
        st, _, body = _request(self.port, "GET", "/", host=f"127.0.0.1:{self.port}")
        self.assertEqual(st, 200)
        cfg = self._extract_cfg(body)
        self.assertEqual(cfg["iphone"]["primary_url"], f"http://MyMac.local:{self.port}/?k={self.key}")
        self.assertIn("Tailscale をオンにしてください", cfg["iphone"]["note"])

    def test_mac_and_iphone_html_include_auto_select_with_default_60(self):
        self._start(hostname="MyMac", lan_ip="192.168.1.10", tailscale_ip="100.64.1.2")

        st_mac, _, body_mac = _request(self.port, "GET", "/", host=f"127.0.0.1:{self.port}")
        self.assertEqual(st_mac, 200)
        st_ip, _, body_ip = _request(self.port, "GET", f"/?k={self.key}", host=f"100.64.1.2:{self.port}")
        self.assertEqual(st_ip, 200)

        for label, body in (("mac", body_mac), ("iphone", body_ip)):
            self.assertIn('id="localAutoSelect"', body, label)
            self.assertIn('aria-label="自動更新の間隔"', body, label)
            self.assertIn('<option value="60" selected>1分ごと</option>', body, label)
            self.assertIn('<option value="180">3分ごと</option>', body, label)
            self.assertIn('<option value="300">5分ごと</option>', body, label)
            self.assertIn('<option value="600">10分ごと</option>', body, label)
            self.assertIn('<option value="0">自動更新なし</option>', body, label)
            self.assertIn('id="localAutoStatus"', body, label)
            self.assertNotIn("innerHTML", body, label)
            cfg = self._extract_cfg(body)
            self.assertEqual(cfg["autoDefault"], 60, label)

        self.assertNotIn(self.key, body_ip)


class RefreshTests(unittest.TestCase):
    def test_program_files_contains_realtime(self):
        self.assertIn("realtime.py", L.PROGRAM_FILES)
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            work = os.path.join(tmp, "local")
            os.makedirs(repo)
            _setup_repo(repo)
            os.remove(os.path.join(repo, "realtime.py"))
            L.prepare(repo, work)
            self.assertFalse(os.path.exists(os.path.join(work, "realtime.py")))

    def test_program_files_contains_majors(self):
        self.assertIn("majors.py", L.PROGRAM_FILES)

    def test_refresh_decisions_full_skip_light_date_and_interval(self):
        with tempfile.TemporaryDirectory() as work:
            now = [100.0]
            day = ["2026-12-25"]
            calls = []
            calls_lock = threading.Lock()
            state = L.RefreshState()
            lk = threading.Lock()

            def fake_run(name, args):
                with calls_lock:
                    calls.append((name, list(args)))
                if name == "fetch.py":
                    pair = args[args.index("--pair") + 1]
                    _write(
                        os.path.join(work, L.LIVE_FILES[pair]),
                        json.dumps({"ok": True, "time": "2026-12-25T06:00:00Z"}),
                    )
                return 0, "OK"

            # 初回は full
            res1 = L.refresh(work, "usdjpy", state=state, run=fake_run, lock=lk, clock=lambda: now[0], today=lambda: day[0])
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["mode"], "full")
            self.assertEqual(res1["errors"], [])
            self.assertEqual(res1["price_time"], "2026-12-25T06:00:00Z")
            self.assertIn(("statements.py", []), calls)
            self.assertIn(("events.py", []), calls)

            # 20秒以内は skip
            calls.clear()
            now[0] = 119.0
            res2 = L.refresh(work, "usdjpy", state=state, run=fake_run, lock=lk, clock=lambda: now[0], today=lambda: day[0])
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["mode"], "skip")
            self.assertEqual(calls, [])
            self.assertEqual(res2["price_time"], "2026-12-25T06:00:00Z")

            # 20秒以上たっていれば通常は light（fetch --live-only と そのペアの analyze のみ）
            calls.clear()
            now[0] = 120.0
            res3 = L.refresh(work, "eurjpy", state=state, run=fake_run, lock=lk, clock=lambda: now[0], today=lambda: day[0])
            self.assertTrue(res3["ok"])
            self.assertEqual(res3["mode"], "light")
            self.assertEqual(
                calls,
                [
                    ("fetch.py", ["--pair", "eurjpy", "--live-only"]),
                    ("analyze.py", L.ANALYZE_ARGS["eurjpy"]),
                ],
            )

            # 30分（FULL_EVERY）たったら full
            calls.clear()
            now[0] = 100.0 + L.FULL_EVERY
            res4 = L.refresh(work, "usdjpy", state=state, run=fake_run, lock=lk, clock=lambda: now[0], today=lambda: day[0])
            self.assertTrue(res4["ok"])
            self.assertEqual(res4["mode"], "full")
            self.assertIn(("statements.py", []), calls)

            # 日付が変わったら（20秒以内でも）full
            calls.clear()
            now[0] += 5.0
            day[0] = "2026-12-26"
            res5 = L.refresh(work, "usdjpy", state=state, run=fake_run, lock=lk, clock=lambda: now[0], today=lambda: day[0])
            self.assertTrue(res5["ok"])
            self.assertEqual(res5["mode"], "full")
            self.assertIn(("events.py", []), calls)

    def test_refresh_retry_cooldown_same_day_and_date_change(self):
        with tempfile.TemporaryDirectory() as work:
            now = [0.0]
            day = ["2026-12-25"]
            fail_full = [False]
            calls = []
            calls_lock = threading.Lock()
            state = L.RefreshState()
            lk = threading.Lock()

            def fake_run(name, args):
                with calls_lock:
                    calls.append((name, list(args)))
                if fail_full[0] and name == "fetch.py" and "--live-only" not in args:
                    return 1, "down"
                return 0, "OK"

            # 初回 full 成功
            r0 = L.refresh(work, "usdjpy", state=state, run=fake_run, lock=lk, clock=lambda: now[0], today=lambda: day[0])
            self.assertTrue(r0["ok"])
            self.assertEqual(r0["mode"], "full")
            self.assertIsNone(r0["price_time"])

            # 同じ日の30分後に full が失敗 → 60秒以内は再試行せず light へ進む
            now[0] = float(L.FULL_EVERY)
            fail_full[0] = True
            calls.clear()
            r1 = L.refresh(work, "usdjpy", state=state, run=fake_run, lock=lk, clock=lambda: now[0], today=lambda: day[0])
            self.assertFalse(r1["ok"])
            self.assertEqual(r1["mode"], "full")

            now[0] += 30.0
            calls.clear()
            r2 = L.refresh(work, "usdjpy", state=state, run=fake_run, lock=lk, clock=lambda: now[0], today=lambda: day[0])
            self.assertTrue(r2["ok"])
            self.assertEqual(r2["mode"], "light")
            self.assertEqual(
                calls,
                [
                    ("fetch.py", ["--pair", "usdjpy", "--live-only"]),
                    ("analyze.py", L.ANALYZE_ARGS["usdjpy"]),
                ],
            )

            # 60秒（FULL_RETRY）たったら再び full を試す
            now[0] += 30.0
            fail_full[0] = False
            calls.clear()
            r3 = L.refresh(work, "usdjpy", state=state, run=fake_run, lock=lk, clock=lambda: now[0], today=lambda: day[0])
            self.assertTrue(r3["ok"])
            self.assertEqual(r3["mode"], "full")

            # 日付が変わって full に失敗したら、60秒以内は軽い更新もせず wait を返す
            day[0] = "2026-12-26"
            now[0] += 100.0
            fail_full[0] = True
            calls.clear()
            r4 = L.refresh(work, "usdjpy", state=state, run=fake_run, lock=lk, clock=lambda: now[0], today=lambda: day[0])
            self.assertFalse(r4["ok"])
            self.assertEqual(r4["mode"], "full")

            now[0] += 30.0
            calls.clear()
            r5 = L.refresh(work, "usdjpy", state=state, run=fake_run, lock=lk, clock=lambda: now[0], today=lambda: day[0])
            self.assertFalse(r5["ok"])
            self.assertEqual(r5["mode"], "wait")
            self.assertEqual(r5["errors"], ["新しい日のデータを取得できていません。少し待って取り直します"])
            self.assertEqual(calls, [])

            # 60秒たてば日付が変わったあとの full を再試行する
            now[0] += 30.0
            fail_full[0] = False
            calls.clear()
            r6 = L.refresh(work, "usdjpy", state=state, run=fake_run, lock=lk, clock=lambda: now[0], today=lambda: day[0])
            self.assertTrue(r6["ok"])
            self.assertEqual(r6["mode"], "full")

    def test_refresh_light_fetch_failure_does_not_call_analyze(self):
        with tempfile.TemporaryDirectory() as work:
            now = [100.0]
            state = L.RefreshState()
            lk = threading.Lock()
            L.update(work, run=lambda n, a: (0, "OK"), lock=lk, state=state, clock=lambda: now[0], today=lambda: "2026-12-25")

            now[0] = 130.0
            calls = []

            def fail_live(name, args):
                calls.append((name, list(args)))
                if name == "fetch.py":
                    return 1, "network error"
                return 0, "OK"

            res = L.refresh(
                work,
                "gbpjpy",
                state=state,
                run=fail_live,
                lock=lk,
                clock=lambda: now[0],
                today=lambda: "2026-12-25",
            )
            self.assertFalse(res["ok"])
            self.assertEqual(res["mode"], "light")
            self.assertEqual(res["errors"], ["ポンド円の現在値を取得できませんでした（前回のデータのままです）"])
            self.assertEqual(calls, [("fetch.py", ["--pair", "gbpjpy", "--live-only"])])


class RefreshEndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = self.tmp.name
        _write(os.path.join(self.work, "index.html"), "<!DOCTYPE html><html><body><main>hi</main></body></html>")
        _write(os.path.join(self.work, "data.json"), json.dumps({"meta": {"generated": "2026-12-24 01:00 UTC"}}))
        _write(os.path.join(self.work, "live.json"), json.dumps({"ok": True, "time": "2026-12-25T06:00:00Z"}))
        self.server = None
        self.thread = None

    def _start(self, lan=True, run=None, lock=None, refresh_lock_wait=0.05):
        self.server = L.make_server(
            self.work,
            port=0,
            run=run or (lambda n, a: (0, "OK")),
            lock=lock or threading.Lock(),
            lan=lan,
            get_hostname=lambda: "MyMac",
            get_lan_ip_fn=lambda: "192.168.1.10",
            get_tailscale_ip_fn=lambda: "100.64.1.2",
            refresh_lock_wait=refresh_lock_wait,
        )
        self.port = self.server.server_port
        self.key = self.server.key
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        if self.thread is not None:
            self.thread.join(timeout=5)
        self.tmp.cleanup()

    def test_refresh_auth_headers_pair_validation_and_cookie(self):
        self._start(lan=True)
        lan_host = f"MyMac.local:{self.port}"
        cookie = {"Cookie": f"k={self.key}"}

        # 合言葉なしは 403
        st1, _, body1 = _request(self.port, "POST", "/refresh?pair=usdjpy", host=lan_host, headers={"X-Local-Update": "1"})
        self.assertEqual(st1, 403)
        self.assertNotIn(self.key, body1)

        # X-Local-Update なしは 403
        st2, _, _ = _request(self.port, "POST", "/refresh?pair=usdjpy", host=lan_host, headers=cookie)
        self.assertEqual(st2, 403)
        st2_local, _, _ = _request(self.port, "POST", "/refresh?pair=usdjpy")
        self.assertEqual(st2_local, 403)

        # pair 違い・欠落は 400
        for bad_path in ("/refresh?pair=audjpy", "/refresh"):
            st3, _, _ = _request(
                self.port,
                "POST",
                bad_path,
                host=lan_host,
                headers={"Cookie": f"k={self.key}", "X-Local-Update": "1"},
            )
            self.assertEqual(st3, 400, bad_path)

        # Cookie + X-Local-Update で通る
        st4, h4, body4 = _request(
            self.port,
            "POST",
            "/refresh?pair=usdjpy",
            host=lan_host,
            headers={"Cookie": f"k={self.key}", "X-Local-Update": "1"},
        )
        self.assertEqual(st4, 200)
        self.assertEqual(h4.get("cache-control"), "no-store")
        d4 = json.loads(body4)
        self.assertTrue(d4["ok"])
        self.assertEqual(d4["mode"], "full")
        self.assertEqual(d4["price_time"], "2026-12-25T06:00:00Z")

    def test_refresh_while_locked_returns_409(self):
        lk = threading.Lock()
        self._start(lan=False, lock=lk, refresh_lock_wait=0.05)
        lk.acquire()
        try:
            st, h, body = _request(self.port, "POST", "/refresh?pair=usdjpy", headers={"X-Local-Update": "1"})
        finally:
            lk.release()
        self.assertEqual(st, 409)
        self.assertEqual(h.get("cache-control"), "no-store")
        self.assertEqual(json.loads(body), {"ok": False, "mode": "busy", "errors": ["いま更新中です"]})


class FetchLiveOnlyTests(unittest.TestCase):
    def test_live_only_uses_today_bars_only(self):
        mt = int(dt.datetime(2026, 12, 25, 10, 0, tzinfo=dt.timezone.utc).timestamp())
        prev_bar = int(dt.datetime(2026, 12, 24, 23, 30, tzinfo=dt.timezone.utc).timestamp())
        bar1 = int(dt.datetime(2026, 12, 25, 9, 50, tzinfo=dt.timezone.utc).timestamp())
        bar2 = int(dt.datetime(2026, 12, 25, 9, 55, tzinfo=dt.timezone.utc).timestamp())
        payload = {
            "chart": {
                "result": [
                    {
                        "meta": {
                            "gmtoffset": 0,
                            "exchangeTimezoneName": "Europe/London",
                            "regularMarketTime": mt,
                            "regularMarketPrice": 156.5,
                            "regularMarketDayHigh": 159.0,
                            "regularMarketDayLow": 154.0,
                        },
                        "timestamp": [prev_bar, bar1, bar2],
                        "indicators": {
                            "quote": [
                                {
                                    "high": [159.0, 157.2, 157.0],
                                    "low": [154.0, 156.1, 156.3],
                                }
                            ]
                        },
                    }
                ]
            }
        }
        seen = {}

        def fake_get(url, timeout=30, tries=2):
            seen["url"] = url
            seen["timeout"] = timeout
            seen["tries"] = tries
            return json.dumps(payload)

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(F, "ROOT", tmp), mock.patch.object(F, "http_get", fake_get):
                code = F.main(["--pair", "usdjpy", "--live-only"])

            self.assertEqual(code, 0)
            self.assertEqual(
                seen["url"],
                "https://query1.finance.yahoo.com/v8/finance/chart/JPY=X?interval=5m&range=2d",
            )
            self.assertEqual(seen["timeout"], 10)
            self.assertEqual(seen["tries"], 2)

            live = json.loads(_read(os.path.join(tmp, "live.json")))
            self.assertTrue(live["ok"])
            self.assertEqual(live["date"], "2026-12-25")
            self.assertEqual(live["price"], 156.5)
            self.assertEqual(live["high"], 157.2)
            self.assertEqual(live["low"], 156.1)
            self.assertFalse(os.path.exists(os.path.join(tmp, "usdjpy.csv")))
            self.assertEqual(os.listdir(tmp), ["live.json"])

    def test_live_only_failure_keeps_previous_file_and_exits_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            live_path = os.path.join(tmp, "live.json")
            prev = json.dumps({"ok": True, "price": 155.0, "time": "2026-12-25T05:00:00Z"})
            _write(live_path, prev)

            def boom(url, timeout=30, tries=2):
                raise OSError("network down")

            err = io.StringIO()
            with mock.patch.object(F, "ROOT", tmp), mock.patch.object(F, "http_get", boom), contextlib.redirect_stderr(err):
                code = F.main(["--pair", "usdjpy", "--live-only"])

            self.assertEqual(code, 1)
            self.assertTrue(err.getvalue().strip())
            self.assertEqual(_read(live_path), prev)
            self.assertEqual(os.listdir(tmp), ["live.json"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
