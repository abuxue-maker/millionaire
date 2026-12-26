#!/usr/bin/env python3
"""Mac にログインしたとき、画面のサーバー（local.py --lan）を窓なしで自動起動するツール（標準ライブラリのみ）。

launchd から動くプログラムは Documents フォルダを読めないことがあるため、
プログラムとデータの写しを Application Support フォルダに置いて動かします。
"""
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

REPO_DIR = os.path.dirname(os.path.abspath(__file__))
if REPO_DIR not in sys.path:
    sys.path.insert(0, REPO_DIR)

import local  # noqa: E402
import site_update as SU  # noqa: E402

DEFAULTS = {
    "port": 8765,
    "retry_seconds": 60,
}

LABEL = "com.user.millionaire-server"
ENV_HOME = "MILLIONAIRE_SERVER_HOME"
ENV_LAUNCH_DIR = SU.ENV_LAUNCH_DIR

PORT_MIN = 1024
PORT_MAX = 65535
RETRY_MIN = 10
RETRY_MAX = 3600
HEALTH_TIMEOUT = 3
ERROR_LOG_TAIL = 5
RESTART_TRIES = 20       # 入れ替えたあと、応答が戻るのを待つ回数（1秒ごと）


def get_repo_dir():
    """元のプログラムやデータがあるリポジトリのフォルダを返す。"""
    return os.path.abspath(REPO_DIR)


def get_app_dir():
    """写し・データ・設定を置くフォルダを返す。"""
    env = os.environ.get(ENV_HOME, "").strip()
    if env:
        return os.path.abspath(os.path.expanduser(env))
    return os.path.expanduser("~/Library/Application Support/millionaire-server")


def get_launch_dir():
    """launchd の設定ファイル（plist）を置くフォルダを返す。"""
    return SU.get_launch_dir()


def get_config_path():
    """設定ファイル（config.json）のパスを返す。"""
    return os.path.join(get_app_dir(), "config.json")


def get_local_dir():
    """写し先の作業フォルダ（local/）のパスを返す。"""
    return os.path.join(get_app_dir(), "local")


def get_installed_local_path():
    """launchd から動かす写し（local.py）のパスを返す。"""
    return os.path.join(get_app_dir(), "local.py")


def get_error_log_path():
    """エラー記録（error.log）のパスを返す。"""
    return os.path.join(get_app_dir(), "error.log")


def get_plist_path():
    """plist ファイルのパスを返す。"""
    return os.path.join(get_launch_dir(), f"{LABEL}.plist")


def get_program_files():
    """写すプログラムの一覧（local.PROGRAM_FILES と local.py）を返す。"""
    files = list(local.PROGRAM_FILES)
    if "local.py" not in files:
        files.append("local.py")
    return tuple(files)


def ensure_app_dir(app_dir=None):
    """置き場所のフォルダを権限 0700 で用意する。"""
    dst_dir = get_app_dir() if app_dir is None else os.path.abspath(app_dir)
    os.makedirs(dst_dir, mode=0o700, exist_ok=True)
    os.chmod(dst_dir, 0o700)
    return dst_dir


def _sanitize_config(raw):
    """読み込んだ設定を DEFAULTS に重ね、壊れた項目だけ初期値に戻す。"""
    cfg = dict(DEFAULTS)
    if not isinstance(raw, dict):
        return cfg

    port = raw.get("port")
    if SU._is_strict_int(port) and PORT_MIN <= port <= PORT_MAX:
        cfg["port"] = port

    retry = raw.get("retry_seconds")
    if SU._is_strict_int(retry) and RETRY_MIN <= retry <= RETRY_MAX:
        cfg["retry_seconds"] = retry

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
    if path is None:
        ensure_app_dir()
    clean = _sanitize_config(cfg)
    text = json.dumps(clean, ensure_ascii=False, indent=2) + "\n"
    SU._atomic_write_text(cfg_path, text)
    return clean


def build_plist(cfg, local_script_path=None, app_dir=None):
    """launchd 用の plist 辞書を作る。"""
    dst_dir = get_app_dir() if app_dir is None else os.path.abspath(app_dir)
    script_path = (
        os.path.join(dst_dir, "local.py")
        if local_script_path is None
        else os.path.abspath(local_script_path)
    )
    # local.py は合言葉入りのアドレスを標準出力に出すため、
    # ログに合言葉が残らないよう StandardOutPath は絶対に設定しない。
    return {
        "Label": LABEL,
        "ProgramArguments": [
            "/usr/bin/caffeinate",
            "-i",
            "/usr/bin/python3",
            script_path,
            "--lan",
            "--no-browser",
            "--port",
            str(int(cfg["port"])),
        ],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": int(cfg["retry_seconds"]),
        "WorkingDirectory": dst_dir,
        "EnvironmentVariables": {
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "PYTHONUNBUFFERED": "1",
        },
        "StandardErrorPath": os.path.join(dst_dir, "error.log"),
    }


def _copy_file_with_mode(src_path, dst_path, mode=0o644):
    """ファイルの中身を指定の権限で写す。"""
    with open(src_path, "rb") as rf:
        fd = os.open(dst_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        closed = False
        try:
            with os.fdopen(fd, "wb") as wf:
                closed = True
                shutil.copyfileobj(rf, wf)
                wf.flush()
                os.fsync(wf.fileno())
        except BaseException:
            if not closed:
                try:
                    os.close(fd)
                except OSError:
                    pass
            raise
    os.chmod(dst_path, mode)


def sync_files(repo_dir=None, app_dir=None):
    """中身が違うプログラムだけを一時ファイル＋os.replace で写し、写したファイル名の一覧を返す。"""
    src_dir = get_repo_dir() if repo_dir is None else os.path.abspath(repo_dir)
    dst_dir = ensure_app_dir(app_dir)
    updated = []

    for name in get_program_files():
        src_path = os.path.join(src_dir, name)
        if not os.path.isfile(src_path):
            if name == "local.py":
                raise FileNotFoundError(f"必要なファイルが見つかりません: {name}")
            continue

        with open(src_path, "rb") as f:
            src_bytes = f.read()

        dst_path = os.path.join(dst_dir, name)
        same = False
        if os.path.isfile(dst_path) and not os.path.islink(dst_path):
            try:
                with open(dst_path, "rb") as f:
                    same = f.read() == src_bytes
            except OSError:
                same = False

        if same:
            continue

        SU._atomic_write_bytes(dst_path, src_bytes, mode=0o644)
        updated.append(name)

    return updated


def seed_data(repo_dir=None, app_dir=None):
    """置き場所に local/ がまだないときだけ、リポジトリから最初のデータを写す。"""
    src_dir = get_repo_dir() if repo_dir is None else os.path.abspath(repo_dir)
    dst_dir = ensure_app_dir(app_dir)
    dst_local = os.path.join(dst_dir, "local")

    # すでに local/ があれば、記録を上書きしないよう何も触らない
    if os.path.exists(dst_local) or os.path.islink(dst_local):
        return False

    src_local = os.path.join(src_dir, "local")
    if os.path.isdir(src_local) and not os.path.islink(src_local):
        # 途中で切れても半端な local/ が残らないよう、一時フォルダへ写してから名前を変える
        tmp_dir = tempfile.mkdtemp(prefix=".tmp_local_", dir=dst_dir)
        try:
            os.chmod(tmp_dir, 0o700)
            for name in sorted(os.listdir(src_local)):
                src_path = os.path.join(src_local, name)
                # 1階層の通常ファイルだけ対象にする（シンボリックリンクやサブフォルダは除く）
                if os.path.islink(src_path) or not os.path.isfile(src_path):
                    continue
                mode = 0o600 if name == local.KEY_FILE else 0o644
                _copy_file_with_mode(src_path, os.path.join(tmp_dir, name), mode=mode)
            os.chmod(tmp_dir, 0o700)
            os.rename(tmp_dir, dst_local)
        except BaseException:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise
        return True

    # リポジトリに local/ がなければ、データファイルを置き場所の直下に写す
    for name in sorted(os.listdir(src_dir)):
        if not local._is_data_file(name):
            continue
        src_path = os.path.join(src_dir, name)
        if os.path.islink(src_path) or not os.path.isfile(src_path):
            continue
        with open(src_path, "rb") as f:
            data = f.read()
        SU._atomic_write_bytes(os.path.join(dst_dir, name), data, mode=0o644)
    return True


def is_registered():
    """launchd に登録されているかを確かめる。"""
    if not os.path.isfile(get_plist_path()):
        return False
    target = f"gui/{os.getuid()}/{LABEL}"
    try:
        res = subprocess.run(
            ["launchctl", "print", target],
            capture_output=True,
            text=True,
            timeout=SU.CMD_TIMEOUT,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return res.returncode == 0


def check_server_alive(port, timeout=HEALTH_TIMEOUT):
    """http://127.0.0.1:<port>/ へ GET して 200 が返るかを確かめる。"""
    url = f"http://127.0.0.1:{int(port)}/"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None)
            if status is None and hasattr(resp, "getcode"):
                status = resp.getcode()
            return status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def read_last_errors(limit=ERROR_LOG_TAIL, path=None):
    """error.log の最後の数行を返す。なければ空のリスト。"""
    err_path = get_error_log_path() if path is None else path
    try:
        with open(err_path, encoding="utf-8", errors="replace") as f:
            lines = [ln.rstrip("\r\n") for ln in f.read().splitlines() if ln.strip()]
    except OSError:
        return []
    return lines[-limit:]


def cmd_install():
    """フォルダ用意・初期データ・写し・設定・plist を作り、launchd で自動起動を登録する。"""
    try:
        app_dir = ensure_app_dir()
        seed_data()
        sync_files()
        cfg = save_config(load_config())

        plist_data = build_plist(cfg, get_installed_local_path(), app_dir)
        plist_bytes = plistlib.dumps(plist_data, fmt=plistlib.FMT_XML)
        plist_path = get_plist_path()
        SU._atomic_write_bytes(plist_path, plist_bytes, mode=0o644)

        uid = os.getuid()
        domain = f"gui/{uid}"
        service = f"{domain}/{LABEL}"

        # すでに登録されている場合を一度外す（動いていないときの失敗は無視する）
        try:
            subprocess.run(
                ["launchctl", "bootout", service],
                capture_output=True,
                text=True,
                timeout=SU.CMD_TIMEOUT,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError):
            pass

        # bootout の直後は bootstrap が失敗することがあるので、1秒待って3回まで試す
        ok = False
        last_reason = ""
        for attempt in range(SU.BOOTSTRAP_TRIES):
            try:
                res = subprocess.run(
                    ["launchctl", "bootstrap", domain, plist_path],
                    capture_output=True,
                    text=True,
                    timeout=SU.CMD_TIMEOUT,
                    check=False,
                )
                if res.returncode == 0:
                    ok = True
                    break
                raw_err = res.stderr or res.stdout or f"終了コード {res.returncode}"
                last_reason = SU._one_line(raw_err, SU.LOG_ERROR_LIMIT)
            except subprocess.TimeoutExpired:
                last_reason = f"時間切れ（{SU.CMD_TIMEOUT}秒）"
            except OSError as e:
                last_reason = SU._one_line(str(e), SU.LOG_ERROR_LIMIT)

            if attempt + 1 < SU.BOOTSTRAP_TRIES:
                time.sleep(SU.BOOTSTRAP_WAIT)

        if not ok:
            print("Mac への自動起動の登録（launchctl bootstrap）に失敗しました。")
            if last_reason:
                print(f"理由: {last_reason}")
            print("Mac にログインした状態で、もう一度お試しください。")
            return 1

        print(
            f"ログインすると自動で動きます。"
            f"いま『更新.command』の窓が開いているなら、"
            f"閉じると約{cfg['retry_seconds']}秒以内に引き継ぎます"
        )
        return 0
    except Exception as e:
        print(f"自動起動の登録中にエラーが起きました: {SU._one_line(str(e), SU.LOG_ERROR_LIMIT)}")
        return 1


def cmd_sync():
    """登録済みのときだけプログラムを写し、変わったものがあれば動かし直す。"""
    try:
        if not os.path.isfile(get_plist_path()):
            return 0

        updated = sync_files()
        if not updated:
            return 0

        target = f"gui/{os.getuid()}/{LABEL}"
        try:
            res = subprocess.run(
                ["launchctl", "kickstart", "-k", target],
                capture_output=True,
                text=True,
                timeout=SU.CMD_TIMEOUT,
                check=False,
            )
        except subprocess.TimeoutExpired:
            print(f"新しいプログラムへの入れ替えが時間切れになりました（{SU.CMD_TIMEOUT}秒）")
            return 1
        except OSError as e:
            print(f"新しいプログラムへの入れ替えに失敗しました: {SU._one_line(str(e), SU.LOG_ERROR_LIMIT)}")
            return 1

        if res.returncode != 0:
            raw_err = res.stderr or res.stdout or f"終了コード {res.returncode}"
            reason = SU._one_line(raw_err, SU.LOG_ERROR_LIMIT)
            print(f"新しいプログラムへの入れ替えに失敗しました: {reason}")
            return 1

        # 応答が戻るまで待つ（待たないと、続けて動く『更新.command』の窓が先にポートを取ってしまう）
        port = load_config()["port"]
        for _ in range(RESTART_TRIES):
            if check_server_alive(port):
                break
            time.sleep(1)
        print("新しいプログラムに入れ替えました")
        return 0
    except Exception as e:
        print(f"新しいプログラムへの入れ替えに失敗しました: {SU._one_line(str(e), SU.LOG_ERROR_LIMIT)}")
        return 1


def cmd_stop():
    """自動起動を止め、plist だけ消す（データ・記録・設定は残す）。"""
    try:
        target = f"gui/{os.getuid()}/{LABEL}"
        try:
            subprocess.run(
                ["launchctl", "bootout", target],
                capture_output=True,
                text=True,
                timeout=SU.CMD_TIMEOUT,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError):
            pass

        plist_path = get_plist_path()
        try:
            os.remove(plist_path)
        except FileNotFoundError:
            pass

        print("画面の自動起動を止めました（データ・記録・設定は残っています）。")
        return 0
    except Exception as e:
        print(f"自動起動を止めるときにエラーが起きました: {SU._one_line(str(e), SU.LOG_ERROR_LIMIT)}")
        return 1


def cmd_status():
    """登録されているか、ポートで応答があるか、error.log の最後の5行（あれば）を表示する。"""
    try:
        registered = is_registered()
        cfg = load_config()
        alive = check_server_alive(cfg["port"])
        errors = read_last_errors(ERROR_LOG_TAIL)

        print("=== 画面サーバー自動起動の状態 ===")
        print(f"自動起動: {'登録されています' if registered else '登録されていません'}")
        print(f"画面サーバー（127.0.0.1:{cfg['port']}）: {'応答あり' if alive else '応答なし'}")
        print(f"置き場所: {get_app_dir()}")
        if errors:
            print(f"最近のエラー（error.log の最後の{ERROR_LOG_TAIL}行）:")
            for line in errors:
                print(f"  {line}")
        return 0
    except Exception as e:
        print(f"状態の確認中にエラーが起きました: {SU._one_line(str(e), SU.LOG_ERROR_LIMIT)}")
        return 1


def cmd_menu():
    """対話メニューで自動起動の登録と停止を選べるようにする。"""
    while True:
        print("")
        cmd_status()
        print("")
        print("操作を番号で選んでください:")
        print("  1: 自動で動くようにする")
        print("  2: 止める")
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
            cmd_stop()
        else:
            print("0〜2 の番号を入力してください。")


def _print_usage():
    """使い方を表示する。"""
    print("使い方: python3 server_setup.py [コマンド]")
    print("  （引数なし） : メニューを開く")
    print("  install      : ログイン時の自動起動を登録する")
    print("  sync         : 登録済みのとき、新しいプログラムがあれば入れ替える")
    print("  stop         : 自動起動を止める")
    print("  status       : いまの状態を確認する")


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
        if cmd == "install" and len(args) == 1:
            return cmd_install()
        if cmd == "sync" and len(args) == 1:
            return cmd_sync()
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
        print(f"エラーが起きました: {SU._one_line(str(e), SU.LOG_ERROR_LIMIT)}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
