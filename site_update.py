#!/usr/bin/env python3
"""Mac から GitHub Actions のサイト更新を定期的に依頼するツール（標準ライブラリのみ）。

launchd を使って一定間隔ごとに `gh workflow run` を呼び出します。
Documents フォルダは launchd から読めないことがあるため、
実行用の写し・設定・記録は Application Support フォルダに置きます。
"""
import datetime as dt
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo

DEFAULTS = {
    "interval_minutes": 30,
    "min_gap_minutes": 20,
    "skip_weekend": True,
    "repo": "abuxue-maker/millionaire",
    "workflow": "update.yml",
    "ref": "main",
}

LABEL = "com.user.millionaire-site-update"
ENV_HOME = "MILLIONAIRE_UPDATE_HOME"
ENV_LAUNCH_DIR = "MILLIONAIRE_LAUNCH_DIR"

INTERVAL_MIN = 10
INTERVAL_MAX = 720
GAP_MIN = 0
GAP_MAX = 720
RUNNING_HOLD_MINUTES = 60
MAX_LOG_LINES = 500
CMD_TIMEOUT = 60
BOOTSTRAP_TRIES = 3
BOOTSTRAP_WAIT = 1
LOG_ERROR_LIMIT = 200

NY_TZ = ZoneInfo("America/New_York")
JST_TZ = ZoneInfo("Asia/Tokyo")

GH_CANDIDATES = (
    "~/.local/bin/gh",
    "/opt/homebrew/bin/gh",
    "/usr/local/bin/gh",
)


def get_app_dir():
    """写し・設定・記録を置くフォルダを返す。"""
    env = os.environ.get(ENV_HOME, "").strip()
    if env:
        return os.path.abspath(os.path.expanduser(env))
    return os.path.expanduser("~/Library/Application Support/millionaire-site-update")


def get_launch_dir():
    """launchd の設定ファイル（plist）を置くフォルダを返す。"""
    env = os.environ.get(ENV_LAUNCH_DIR, "").strip()
    if env:
        return os.path.abspath(os.path.expanduser(env))
    return os.path.expanduser("~/Library/LaunchAgents")


def get_config_path():
    """設定ファイル（config.json）のパスを返す。"""
    return os.path.join(get_app_dir(), "config.json")


def get_log_path():
    """記録ファイル（log.txt）のパスを返す。"""
    return os.path.join(get_app_dir(), "log.txt")


def get_installed_script_path():
    """launchd から動かす写し（site_update.py）のパスを返す。"""
    return os.path.join(get_app_dir(), "site_update.py")


def get_plist_path():
    """plist ファイルのパスを返す。"""
    return os.path.join(get_launch_dir(), f"{LABEL}.plist")


def _atomic_write_bytes(path, data, mode=0o644):
    """一時ファイルに書いてから置き換える（途中で切れても壊れないように）。"""
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", dir=parent)
    closed = False
    try:
        with os.fdopen(fd, "wb") as f:
            closed = True
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except BaseException:
        if not closed:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _atomic_write_text(path, text, mode=0o644):
    """UTF-8 の文字を一時ファイル経由で安全に書き込む。"""
    _atomic_write_bytes(path, text.encode("utf-8"), mode=mode)


def _is_strict_int(value):
    """bool を除いた整数かどうかを返す。"""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_valid_text(value):
    """空でなく、改行やハイフン始まりでない文字列かを確かめる。"""
    if not isinstance(value, str):
        return False
    stripped = value.strip()
    if not stripped or stripped.startswith("-"):
        return False
    return "\n" not in value and "\r" not in value


def _sanitize_config(raw):
    """読み込んだ設定を DEFAULTS に重ね、壊れた項目だけ初期値に戻す。"""
    cfg = dict(DEFAULTS)
    if not isinstance(raw, dict):
        return cfg

    interval = raw.get("interval_minutes")
    if _is_strict_int(interval) and INTERVAL_MIN <= interval <= INTERVAL_MAX:
        cfg["interval_minutes"] = interval

    min_gap = raw.get("min_gap_minutes")
    if _is_strict_int(min_gap) and GAP_MIN <= min_gap <= GAP_MAX:
        cfg["min_gap_minutes"] = min_gap

    skip_weekend = raw.get("skip_weekend")
    if isinstance(skip_weekend, bool):
        cfg["skip_weekend"] = skip_weekend

    for key in ("repo", "workflow", "ref"):
        val = raw.get(key)
        if _is_valid_text(val):
            cfg[key] = val.strip()

    return cfg


def load_config(path=None):
    """config.json を読み込んで DEFAULTS に重ねて返す。"""
    cfg_path = get_config_path() if path is None else path
    try:
        with open(cfg_path, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return dict(DEFAULTS)
    return _sanitize_config(raw)


def save_config(cfg, path=None):
    """設定を config.json に保存する。"""
    cfg_path = get_config_path() if path is None else path
    clean = _sanitize_config(cfg)
    text = json.dumps(clean, ensure_ascii=False, indent=2) + "\n"
    _atomic_write_text(cfg_path, text)
    return clean


def _to_utc(when):
    """datetime を UTC にそろえる。"""
    if when.tzinfo is None:
        return when.replace(tzinfo=dt.timezone.utc)
    return when.astimezone(dt.timezone.utc)


def _parse_iso_utc(text):
    """ISO形式の日時文字列を UTC の datetime に直す。読めなければ None。"""
    if not isinstance(text, str) or not text.strip():
        return None
    s = text.strip()
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    return _to_utc(parsed)


def market_open(now_utc):
    """ニューヨーク時間で金曜20時〜日曜17時の休場中だけ False を返す。"""
    ny = _to_utc(now_utc).astimezone(NY_TZ)
    wd = ny.weekday()  # 月=0 ... 金=4, 土=5, 日=6
    if wd == 4 and ny.hour >= 20:
        return False
    if wd == 5:
        return False
    if wd == 6 and ny.hour < 17:
        return False
    return True


def find_gh():
    """gh コマンドの場所を探す。見つからなければ None。"""
    found = shutil.which("gh")
    if found:
        return os.path.abspath(found)
    for candidate in GH_CANDIDATES:
        path = os.path.expanduser(candidate)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return os.path.abspath(path)
    return None


def should_run(cfg, now_utc, last):
    """いま更新を依頼してよいか判定し、(実行するか, 理由の文) を返す純粋な関数。"""
    now = _to_utc(now_utc)

    if cfg.get("skip_weekend", DEFAULTS["skip_weekend"]) and not market_open(now):
        return False, "休場中（金曜20時〜日曜17時・NY時間）のため見送り"

    if not isinstance(last, dict):
        return True, "更新を依頼します"

    created_at = _parse_iso_utc(last.get("createdAt"))
    if created_at is None:
        return True, "更新を依頼します"

    elapsed_minutes = (now - created_at).total_seconds() / 60.0
    status = str(last.get("status") or "").strip().lower()

    if status != "completed" and elapsed_minutes <= RUNNING_HOLD_MINUTES:
        return False, "前回の更新が実行中のため見送り"

    min_gap = cfg.get("min_gap_minutes", DEFAULTS["min_gap_minutes"])
    # 間隔を短くしたときに毎回見送りにならないよう、間隔より5分短い値までにする
    min_gap = min(min_gap, max(0, cfg.get("interval_minutes", DEFAULTS["interval_minutes"]) - 5))
    if _is_strict_int(min_gap) and min_gap > 0 and elapsed_minutes < min_gap:
        return False, f"前回の更新から{min_gap}分たっていないため見送り"

    return True, "更新を依頼します"


def _one_line(text, limit=LOG_ERROR_LIMIT):
    """改行をスペースにして1行にまとめ、長すぎれば先頭だけ残す。"""
    if not text:
        return ""
    cleaned = " ".join(str(text).splitlines()).strip()
    if limit is not None and len(cleaned) > limit:
        return cleaned[:limit]
    return cleaned


def append_log(message, now_utc=None, path=None):
    """日本時間の日時と結果を log.txt に1行足し、最後の500行だけ残す。"""
    log_path = get_log_path() if path is None else path
    now = dt.datetime.now(dt.timezone.utc) if now_utc is None else _to_utc(now_utc)
    stamp = now.astimezone(JST_TZ).strftime("%Y-%m-%d %H:%M:%S JST")
    entry = f"{stamp} {_one_line(message, limit=None)}"

    lines = []
    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            lines = [ln.rstrip("\r\n") for ln in f.read().splitlines() if ln.strip()]
    except FileNotFoundError:
        lines = []
    except OSError:
        lines = []

    lines.append(entry)
    if len(lines) > MAX_LOG_LINES:
        lines = lines[-MAX_LOG_LINES:]

    _atomic_write_text(log_path, "\n".join(lines) + "\n")
    return entry


def read_last_logs(limit=5, path=None):
    """log.txt の最後の数行を返す。"""
    log_path = get_log_path() if path is None else path
    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            lines = [ln.rstrip("\r\n") for ln in f.read().splitlines() if ln.strip()]
    except OSError:
        return []
    return lines[-limit:]


def build_path_env(gh_path):
    """launchd 用の PATH（gh のあるフォルダ + /usr/bin:/bin）を作る。"""
    parts = []
    if gh_path:
        gh_dir = os.path.dirname(os.path.abspath(gh_path))
        if gh_dir:
            parts.append(gh_dir)
    for d in ("/usr/bin", "/bin"):
        if d not in parts:
            parts.append(d)
    return ":".join(parts)


def build_plist(cfg, script_path, gh_path):
    """launchd 用の plist 辞書を作る（HOME や秘密情報は書かない）。"""
    return {
        "Label": LABEL,
        "ProgramArguments": [
            "/usr/bin/python3",
            "-I",
            os.path.abspath(script_path),
            "run",
        ],
        "StartInterval": int(cfg["interval_minutes"]) * 60,
        "RunAtLoad": True,
        "ProcessType": "Background",
        "EnvironmentVariables": {
            "PATH": build_path_env(gh_path),
        },
    }


def _parse_interval(raw):
    """間隔の入力を 10〜720 の整数として読む。おかしいときは None。"""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        try:
            val = int(s)
        except ValueError:
            return None
    else:
        return None
    if INTERVAL_MIN <= val <= INTERVAL_MAX:
        return val
    return None


def _fetch_last_run(gh, cfg):
    """最近の実行1件を取得する。取れなければ None を返す。"""
    cmd = [
        gh, "run", "list",
        "-R", cfg["repo"],
        "-w", cfg["workflow"],
        "-L", "1",
        "--json", "createdAt,status",
    ]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=CMD_TIMEOUT,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if res.returncode != 0:
        return None
    try:
        items = json.loads(res.stdout or "[]")
    except ValueError:
        return None
    if isinstance(items, list) and items and isinstance(items[0], dict):
        return items[0]
    return None


def _check_gh_auth(gh):
    """gh のログイン状態を確かめる（gh の出力そのものは表示しない）。"""
    try:
        res = subprocess.run(
            [gh, "auth", "status"],
            capture_output=True,
            text=True,
            timeout=CMD_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, "GitHub のログイン確認が時間切れになりました。ネット接続を確かめてからもう一度お試しください。"
    except OSError:
        return False, "gh コマンドを実行できませんでした。gh が正しく入っているか確認してください。"
    if res.returncode != 0:
        return False, "GitHub（gh）にログインできていません。ターミナルで gh auth login を済ませてから、もう一度始めてください。"
    return True, ""


def is_running():
    """launchd に登録されて動いているかを確かめる。"""
    target = f"gui/{os.getuid()}/{LABEL}"
    try:
        res = subprocess.run(
            ["launchctl", "print", target],
            capture_output=True,
            text=True,
            timeout=CMD_TIMEOUT,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return res.returncode == 0


def _safe_log(message, now_utc=None):
    """記録の書き込みに失敗しても処理を落とさない。"""
    try:
        append_log(message, now_utc=now_utc)
    except Exception:
        pass


def cmd_run(now_utc=None, force=False):
    """GitHub へサイト更新を1回依頼する。"""
    now = dt.datetime.now(dt.timezone.utc) if now_utc is None else _to_utc(now_utc)
    try:
        cfg = load_config()

        # 休場中は gh を呼ばずに見送る（いますぐ実行のときは判定しない）
        if not force and cfg["skip_weekend"] and not market_open(now):
            reason = "休場中（金曜20時〜日曜17時・NY時間）のため見送り"
            append_log(f"見送り: {reason}", now_utc=now)
            print(reason)
            return 0

        gh = find_gh()
        if not gh:
            reason = _one_line("gh コマンドが見つかりません", LOG_ERROR_LIMIT)
            append_log(f"失敗: {reason}", now_utc=now)
            print(f"失敗: {reason}")
            return 1

        if not force:
            last = _fetch_last_run(gh, cfg)
            ok, reason = should_run(cfg, now, last)
            if not ok:
                append_log(f"見送り: {_one_line(reason, LOG_ERROR_LIMIT)}", now_utc=now)
                print(reason)
                return 0

        cmd = [
            gh, "workflow", "run",
            cfg["workflow"],
            "-R", cfg["repo"],
            "--ref", cfg["ref"],
        ]
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=CMD_TIMEOUT,
                check=False,
            )
        except subprocess.TimeoutExpired:
            reason = _one_line("gh workflow run が時間切れになりました（60秒）", LOG_ERROR_LIMIT)
            append_log(f"失敗: {reason}", now_utc=now)
            print(f"失敗: {reason}")
            return 1
        except OSError as e:
            reason = _one_line(f"gh コマンドの実行に失敗しました: {e}", LOG_ERROR_LIMIT)
            append_log(f"失敗: {reason}", now_utc=now)
            print(f"失敗: {reason}")
            return 1

        if res.returncode != 0:
            raw_err = res.stderr or res.stdout or f"終了コード {res.returncode}"
            reason = _one_line(raw_err, LOG_ERROR_LIMIT)
            append_log(f"失敗: {reason}", now_utc=now)
            print(f"更新の依頼に失敗しました: {reason}")
            return 1

        msg = "更新を依頼しました（いますぐ実行）" if force else "更新を依頼しました"
        append_log(msg, now_utc=now)
        print(msg)
        return 0
    except Exception as e:
        reason = _one_line(f"予期しないエラー: {e}", LOG_ERROR_LIMIT)
        _safe_log(f"失敗: {reason}", now_utc=now)
        print(f"エラーが起きました: {reason}")
        return 1


def cmd_install(interval_arg=None):
    """写し・設定・plist を作り、launchd で自動更新を始める。"""
    try:
        minutes = None
        if interval_arg is not None:
            minutes = _parse_interval(interval_arg)
            if minutes is None:
                print(f"間隔は {INTERVAL_MIN}〜{INTERVAL_MAX} 分の整数で指定してください。設定は変えていません。")
                return 2

        gh = find_gh()
        if not gh:
            print("GitHub CLI（gh）が見つかりませんでした。")
            print("gh を入れて、ターミナルで gh auth login を済ませてから、もう一度始めてください。")
            return 1

        auth_ok, auth_msg = _check_gh_auth(gh)
        if not auth_ok:
            print(auth_msg)
            return 1

        cfg = load_config()
        if minutes is not None:
            cfg["interval_minutes"] = minutes
        cfg = save_config(cfg)

        # launchd から確実に読める場所へ自分自身を写す
        src_path = os.path.abspath(__file__)
        dst_script = get_installed_script_path()
        with open(src_path, "rb") as f:
            script_bytes = f.read()
        _atomic_write_bytes(dst_script, script_bytes, mode=0o644)

        plist_data = build_plist(cfg, dst_script, gh)
        plist_bytes = plistlib.dumps(plist_data, fmt=plistlib.FMT_XML)
        plist_path = get_plist_path()
        _atomic_write_bytes(plist_path, plist_bytes, mode=0o644)

        uid = os.getuid()
        domain = f"gui/{uid}"
        service = f"{domain}/{LABEL}"

        # すでに登録されている場合を一度外す（動いていないときの失敗は無視する）
        try:
            subprocess.run(
                ["launchctl", "bootout", service],
                capture_output=True,
                text=True,
                timeout=CMD_TIMEOUT,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError):
            pass

        # bootout の直後は bootstrap が失敗することがあるので、1秒待って3回まで試す
        ok = False
        last_reason = ""
        for attempt in range(BOOTSTRAP_TRIES):
            try:
                res = subprocess.run(
                    ["launchctl", "bootstrap", domain, plist_path],
                    capture_output=True,
                    text=True,
                    timeout=CMD_TIMEOUT,
                    check=False,
                )
                if res.returncode == 0:
                    ok = True
                    break
                raw_err = res.stderr or res.stdout or f"終了コード {res.returncode}"
                last_reason = _one_line(raw_err, LOG_ERROR_LIMIT)
            except subprocess.TimeoutExpired:
                last_reason = "時間切れ（60秒）"
            except OSError as e:
                last_reason = _one_line(str(e), LOG_ERROR_LIMIT)

            if attempt + 1 < BOOTSTRAP_TRIES:
                time.sleep(BOOTSTRAP_WAIT)

        if not ok:
            print("Mac への自動更新の登録（launchctl bootstrap）に失敗しました。")
            if last_reason:
                print(f"理由: {last_reason}")
            print("Mac にログインした状態で、もう一度お試しください。")
            return 1

        print(f"自動更新を始めました（{cfg['interval_minutes']}分ごと）。")
        print(f"設定と記録の場所: {get_app_dir()}")
        return 0
    except Exception as e:
        print(f"自動更新の登録中にエラーが起きました: {_one_line(str(e), LOG_ERROR_LIMIT)}")
        return 1


def cmd_stop():
    """自動更新を止め、plist だけ消す（設定と記録は残す）。"""
    try:
        target = f"gui/{os.getuid()}/{LABEL}"
        try:
            subprocess.run(
                ["launchctl", "bootout", target],
                capture_output=True,
                text=True,
                timeout=CMD_TIMEOUT,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError):
            pass

        plist_path = get_plist_path()
        try:
            os.remove(plist_path)
        except FileNotFoundError:
            pass

        print("自動更新を止めました（設定と記録は残っています）。")
        return 0
    except Exception as e:
        print(f"自動更新を止めるときにエラーが起きました: {_one_line(str(e), LOG_ERROR_LIMIT)}")
        return 1


def cmd_status():
    """いまの状態・更新間隔・最近の記録（最後の5行）を表示する。"""
    try:
        running = is_running()
        cfg = load_config()
        logs = read_last_logs(5)

        print("=== サイト自動更新の状態 ===")
        print(f"状態: {'動いています' if running else '止まっています'}")
        print(f"更新の間隔: {cfg['interval_minutes']}分ごと")
        print(f"記録の場所: {get_log_path()}")
        print("最近の記録（最後の5行）:")
        if logs:
            for line in logs:
                print(f"  {line}")
        else:
            print("  （まだ記録はありません）")
        return 0
    except Exception as e:
        print(f"状態の確認中にエラーが起きました: {_one_line(str(e), LOG_ERROR_LIMIT)}")
        return 1


def cmd_menu():
    """対話メニューで始める・間隔を変える・止める・いますぐ更新を選べるようにする。"""
    while True:
        print("")
        cmd_status()
        print("")
        print("操作を番号で選んでください:")
        print("  1: 始める")
        print("  2: 間隔を変える")
        print("  3: 止める")
        print("  4: いますぐ1回更新")
        print("  0: 終わる")
        try:
            choice = input("番号> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("")
            print("終了します。")
            return 0

        print("")
        if choice == "0":
            print("終了します。")
            return 0
        if choice == "1":
            cmd_install()
        elif choice == "2":
            try:
                raw = input(f"新しい間隔（{INTERVAL_MIN}〜{INTERVAL_MAX}分、空欄でキャンセル）> ").strip()
            except (EOFError, KeyboardInterrupt):
                print("")
                print("終了します。")
                return 0
            if not raw:
                print("キャンセルしました。")
            else:
                cmd_install(raw)
        elif choice == "3":
            cmd_stop()
        elif choice == "4":
            cmd_run(force=True)
        else:
            print("0〜4 の番号を入力してください。")


def _print_usage():
    """使い方を表示する。"""
    print("使い方: python3 site_update.py [コマンド]")
    print("  （引数なし）     : メニューを開く")
    print("  install [分]    : 自動更新を始める（間隔は 10〜720 分）")
    print("  stop            : 自動更新を止める")
    print("  status          : いまの状態と最近の記録を見る")
    print("  run             : 条件を確かめて1回更新を依頼する")


def main(argv=None):
    """コマンドラインの入り口。"""
    args = sys.argv[1:] if argv is None else list(argv)
    try:
        if not args or args == ["menu"]:
            return cmd_menu()
        cmd = args[0]
        if cmd in ("-h", "--help", "help"):
            _print_usage()
            return 0
        if cmd == "run":
            if len(args) == 1:
                return cmd_run(force=False)
            if args == ["run", "--force"]:
                return cmd_run(force=True)
            _print_usage()
            return 2
        if cmd == "install":
            if len(args) == 1:
                return cmd_install(None)
            if len(args) == 2:
                return cmd_install(args[1])
            _print_usage()
            return 2
        if cmd == "stop" and len(args) == 1:
            return cmd_stop()
        if cmd == "status" and len(args) == 1:
            return cmd_status()
        _print_usage()
        return 2
    except KeyboardInterrupt:
        print("")
        print("終了します。")
        return 0
    except Exception as e:
        print(f"エラーが起きました: {_one_line(str(e), LOG_ERROR_LIMIT)}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
