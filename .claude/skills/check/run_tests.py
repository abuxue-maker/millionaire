#!/usr/bin/env python3
"""リポジトリ直下の unittest ファイルを並列実行するテストランナー。"""

from __future__ import annotations

import argparse
from concurrent.futures import (
    Future,
    ThreadPoolExecutor,
    TimeoutError as FuturesTimeoutError,
)
from dataclasses import dataclass
import fnmatch
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time
from typing import Any, NoReturn

MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 86400

EXPECTED_CONFIG_KEYS = frozenset(
    {
        "pattern",
        "skip",
        "timeout_seconds",
        "max_parallel",
        "failure_lines",
        "review_min_changed_lines",
    }
)

RAN_TESTS_LINE_PATTERN = re.compile(
    r"^Ran (\d+) tests? in [0-9]+(?:\.[0-9]+)?s$"
)
UNITTEST_RESULT_LINE_PATTERN = re.compile(
    r"^(?:OK|FAILED|NO TESTS RAN)(?: \(.+\))?$"
)
OK_RESULT_LINE_PATTERN = re.compile(r"^OK(?: \(.+\))?$")


class ConfigError(Exception):
    """設定ファイルや実行条件の誤りを表す例外。"""


class JapaneseArgumentParser(argparse.ArgumentParser):
    """引数エラーを日本語で表示して終了コード 2 で終了するパーサー。"""

    def error(self, message: str) -> NoReturn:
        """エラーメッセージを標準エラー出力に表示して終了コード 2 を返す。"""
        print(f"引数エラー: {message}", file=sys.stderr)
        sys.exit(2)


@dataclass(frozen=True)
class Config:
    """config.json から読み込んだテスト実行設定。"""

    pattern: str
    skip: tuple[str, ...]
    timeout_seconds: int
    max_parallel: int
    failure_lines: int
    review_min_changed_lines: int


@dataclass(frozen=True)
class TestResult:
    """テスト1本分の実行結果。"""

    name: str
    status: str
    elapsed: float
    ran_tests: int | None
    returncode: int | None
    output: str
    reason: str


class ProcessRegistry:
    """実行中のプロセスグループ番号と停止状態をロック付きで管理する。"""

    def __init__(self) -> None:
        """空のプロセスグループ集合とロックを初期化する。"""
        self._lock = threading.Lock()
        self._active_pgids: set[int] = set()
        self._active_procs: dict[int, subprocess.Popen[str]] = {}
        self._stopping = False

    def start_process(
        self,
        command: list[str],
        cwd: Path,
    ) -> subprocess.Popen[str] | None:
        """停止中でなければプロセスを起動し、プロセスグループを登録する。"""
        with self._lock:
            if self._stopping:
                return None
            proc = subprocess.Popen(
                command,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                start_new_session=True,
            )
            pgid = proc.pid
            self._active_pgids.add(pgid)
            self._active_procs[pgid] = proc
            return proc

    def finish_process(self, proc: subprocess.Popen[str], pgid: int) -> None:
        """プロセスグループに残ったプロセスを SIGKILL で終了させてから登録を外す。"""
        if hasattr(os, "killpg"):
            _signal_process_group(pgid, signal.SIGKILL)
        else:
            try:
                proc.kill()
            except OSError:
                pass
        with self._lock:
            self._active_pgids.discard(pgid)
            self._active_procs.pop(pgid, None)

    def mark_stopping(self) -> None:
        """停止中の印を付けて新規プロセスの起動を防ぐ。"""
        with self._lock:
            self._stopping = True

    def kill_all_active(self) -> None:
        """登録中の全プロセスグループに SIGKILL を送る。"""
        with self._lock:
            pgids = list(self._active_pgids)
            procs = list(self._active_procs.values())
        if hasattr(os, "killpg"):
            for pgid in pgids:
                _signal_process_group(pgid, signal.SIGKILL)
        else:
            for proc in procs:
                try:
                    proc.kill()
                except OSError:
                    pass


def is_strict_int(value: Any) -> bool:
    """bool を除外して整数かどうかを判定する。"""
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_timeout_seconds(raw: str) -> int:
    """1〜86400 の整数引数（タイムアウト秒数）を解析する。"""
    try:
        value = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"{MIN_TIMEOUT_SECONDS}〜{MAX_TIMEOUT_SECONDS} の整数を指定してください: {raw!r}"
        ) from exc
    if not (MIN_TIMEOUT_SECONDS <= value <= MAX_TIMEOUT_SECONDS):
        raise argparse.ArgumentTypeError(
            f"{MIN_TIMEOUT_SECONDS}〜{MAX_TIMEOUT_SECONDS} の整数を指定してください: {value}"
        )
    return value


def _parse_non_negative_int(raw: str) -> int:
    """0 以上の整数引数を解析する。"""
    try:
        value = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"0 以上の整数を指定してください: {raw!r}"
        ) from exc
    if value < 0:
        raise argparse.ArgumentTypeError(
            f"0 以上の整数を指定してください: {value}"
        )
    return value


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """コマンドライン引数を解析する。"""
    parser = JapaneseArgumentParser(
        description="リポジトリ直下のテストを並列実行します。"
    )
    parser.add_argument(
        "--timeout",
        type=_parse_timeout_seconds,
        default=None,
        metavar="秒",
        help="テスト1本あたりの制限時間（1〜86400 秒）を一時的に上書きする。",
    )
    parser.add_argument(
        "--jobs",
        type=_parse_non_negative_int,
        default=None,
        metavar="数",
        help="同時実行数の上限を一時的に上書きする（0 で自動設定）。",
    )
    parser.add_argument(
        "--only",
        action="append",
        default=None,
        metavar="名前",
        help="実行するテストファイル名を指定する（複数回指定可）。",
    )
    return parser.parse_args(argv)


def _validate_non_empty_name(value: Any) -> bool:
    """パス区切りを含まない空でない名前かどうかを判定する。"""
    return (
        isinstance(value, str)
        and value.strip() != ""
        and "/" not in value
        and "\\" not in value
        and ".." not in value
    )


def load_config(config_path: Path) -> Config:
    """config.json を読み込み、項目・型・範囲を検証する。"""
    try:
        content = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(
            f"設定ファイルを読み込めません: {config_path} ({exc})"
        ) from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(
            f"設定ファイルの文字コードが UTF-8 ではありません: {config_path} ({exc})"
        ) from exc

    try:
        raw = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ConfigError(
            f"設定ファイルの JSON 形式が不正です: {config_path} ({exc})"
        ) from exc

    if not isinstance(raw, dict):
        raise ConfigError(
            "設定ファイルの最上位は JSON オブジェクトである必要があります。"
        )

    errors: list[str] = []
    unknown_keys = sorted(set(raw.keys()) - EXPECTED_CONFIG_KEYS)
    if unknown_keys:
        errors.append(
            f"設定ファイルに知らない項目があります: {', '.join(unknown_keys)}"
        )

    missing_keys = sorted(EXPECTED_CONFIG_KEYS - set(raw.keys()))
    if missing_keys:
        errors.append(
            f"設定ファイルに必須項目がありません: {', '.join(missing_keys)}"
        )

    if errors:
        raise ConfigError("\n".join(errors))

    pattern = raw["pattern"]
    if not _validate_non_empty_name(pattern):
        errors.append(
            "pattern はパス区切りや '..' を含まない空でない文字列で指定してください。"
        )

    skip_raw = raw["skip"]
    if not isinstance(skip_raw, list) or not all(
        _validate_non_empty_name(item) for item in skip_raw
    ):
        errors.append(
            "skip はパス区切りを含まない空でない文字列のリストで指定してください。"
        )

    timeout_seconds = raw["timeout_seconds"]
    if not is_strict_int(timeout_seconds) or not (
        MIN_TIMEOUT_SECONDS <= timeout_seconds <= MAX_TIMEOUT_SECONDS
    ):
        errors.append(
            f"timeout_seconds は {MIN_TIMEOUT_SECONDS}〜{MAX_TIMEOUT_SECONDS} の整数で指定してください（bool は不可）。"
        )

    max_parallel = raw["max_parallel"]
    if not is_strict_int(max_parallel) or max_parallel < 0:
        errors.append(
            "max_parallel は 0 以上の整数で指定してください（bool は不可）。"
        )

    failure_lines = raw["failure_lines"]
    if not is_strict_int(failure_lines) or failure_lines < 1:
        errors.append(
            "failure_lines は 1 以上の整数で指定してください（bool は不可）。"
        )

    review_min_changed_lines = raw["review_min_changed_lines"]
    if (
        not is_strict_int(review_min_changed_lines)
        or review_min_changed_lines < 0
    ):
        errors.append(
            "review_min_changed_lines は 0 以上の整数で指定してください（bool は不可）。"
        )

    if errors:
        raise ConfigError("\n".join(errors))

    return Config(
        pattern=pattern,
        skip=tuple(skip_raw),
        timeout_seconds=timeout_seconds,
        max_parallel=max_parallel,
        failure_lines=failure_lines,
        review_min_changed_lines=review_min_changed_lines,
    )


def discover_tests(repo_root: Path, pattern: str) -> list[str]:
    """リポジトリ直下から pattern に一致するテストを名前順に探す。"""
    try:
        entries = list(repo_root.iterdir())
    except OSError as exc:
        raise ConfigError(
            f"リポジトリ直下を読み込めません: {repo_root} ({exc})"
        ) from exc

    return sorted(
        entry.name
        for entry in entries
        if entry.is_file() and fnmatch.fnmatchcase(entry.name, pattern)
    )


def select_tests(
    all_tests: list[str],
    skip: tuple[str, ...],
    only: list[str] | None,
) -> tuple[list[str], list[str], list[str]]:
    """skip や --only を適用し、実行対象・除外対象・上書き対象を返す。"""
    all_tests_set = set(all_tests)
    skip_set = set(skip)

    if only is not None:
        missing = [name for name in only if name not in all_tests_set]
        if missing:
            raise ConfigError(
                f"--only で指定されたテストが見つかりません: {', '.join(missing)}"
            )
        only_set = set(only)
        selected = [name for name in all_tests if name in only_set]
        overridden_skip = [name for name in selected if name in skip_set]
        return selected, [], overridden_skip

    skipped = [name for name in all_tests if name in skip_set]
    selected = [name for name in all_tests if name not in skip_set]
    return selected, skipped, []


def resolve_max_parallel(max_parallel: int) -> int:
    """同時実行数の上限を計算する。"""
    if max_parallel > 0:
        return max_parallel
    cpu_count = os.cpu_count()
    if cpu_count is None:
        cpu_count = 2
    return max(1, cpu_count - 1)


def parse_unittest_summary(output: str) -> tuple[int | None, str | None]:
    """unittest の出力から最後の Ran N tests 件数と、それ以降の結果行を読み取る。"""
    lines = output.splitlines()
    last_ran_index: int | None = None
    ran_tests: int | None = None

    for idx, line in enumerate(lines):
        match = RAN_TESTS_LINE_PATTERN.match(line.rstrip())
        if match is not None:
            last_ran_index = idx
            ran_tests = int(match.group(1))

    if last_ran_index is None:
        return None, None

    last_result_line: str | None = None
    for line in lines[last_ran_index + 1 :]:
        stripped = line.rstrip()
        if UNITTEST_RESULT_LINE_PATTERN.match(stripped) is not None:
            last_result_line = stripped

    return ran_tests, last_result_line


def is_ok_result_line(result_line: str | None) -> bool:
    """unittest の結果行が OK または OK (...) かどうかを判定する。"""
    return (
        result_line is not None
        and OK_RESULT_LINE_PATTERN.match(result_line) is not None
    )


def _decode_output(data: str | bytes | None) -> str:
    """プロセス出力を安全に文字列へ変換する。"""
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return data


def _signal_process_group(pgid: int, sig: int) -> None:
    """プロセスグループへシグナルを送信する。"""
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def terminate_process_group(
    proc: subprocess.Popen[str],
    pgid: int,
) -> str:
    """時間切れのプロセスグループを終了させ、残りの出力を回収する。"""
    if hasattr(os, "killpg"):
        _signal_process_group(pgid, signal.SIGTERM)
        try:
            output, _ = proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            _signal_process_group(pgid, signal.SIGKILL)
            try:
                output, _ = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired as exc:
                output = _decode_output(exc.output)
                if proc.stdout is not None:
                    proc.stdout.close()
        else:
            _signal_process_group(pgid, signal.SIGKILL)
        return _decode_output(output)

    proc.terminate()
    try:
        output, _ = proc.communicate(timeout=3)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            output, _ = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired as exc:
            output = _decode_output(exc.output)
            if proc.stdout is not None:
                proc.stdout.close()
    return _decode_output(output)


def _raise_keyboard_interrupt(_signum: int, _frame: Any) -> None:
    """終了シグナルを受け取ったときに KeyboardInterrupt を発生させる。"""
    raise KeyboardInterrupt


def _install_signal_handlers() -> list[tuple[int, Any]]:
    """SIGTERM と SIGHUP を KeyboardInterrupt に変換するハンドラーを設定する。"""
    if threading.current_thread() is not threading.main_thread():
        return []
    previous: list[tuple[int, Any]] = []
    for sig_name in ("SIGTERM", "SIGHUP"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        prev = signal.signal(sig, _raise_keyboard_interrupt)
        previous.append((sig, prev))
    return previous


def _ignore_termination_signals() -> list[tuple[int, Any]]:
    """後始末の途中で中断されないよう終了系シグナルを一時的に無視する。"""
    if threading.current_thread() is not threading.main_thread():
        return []
    saved_by_sig: dict[int, Any] = {}
    for sig_name in ("SIGINT", "SIGTERM", "SIGHUP"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        while sig not in saved_by_sig:
            try:
                prev = signal.signal(sig, signal.SIG_IGN)
                saved_by_sig.setdefault(sig, prev)
            except KeyboardInterrupt:
                continue
    return list(saved_by_sig.items())


def _restore_signal_handlers(previous: list[tuple[int, Any]]) -> None:
    """変更したシグナルハンドラーを元に戻す。"""
    for sig, handler in reversed(previous):
        signal.signal(sig, handler)


def run_single_test(
    repo_root: Path,
    test_name: str,
    timeout_seconds: int,
    registry: ProcessRegistry,
) -> TestResult:
    """1本のテストを独立したプロセスとして実行する。"""
    start = time.monotonic()
    command = [sys.executable, "-I", "-B", test_name]
    try:
        proc = registry.start_process(command, repo_root)
    except OSError as exc:
        elapsed = time.monotonic() - start
        return TestResult(
            name=test_name,
            status="失敗",
            elapsed=elapsed,
            ran_tests=None,
            returncode=None,
            output=str(exc),
            reason=f"プロセスの起動に失敗しました: {exc}",
        )

    if proc is None:
        elapsed = time.monotonic() - start
        return TestResult(
            name=test_name,
            status="失敗",
            elapsed=elapsed,
            ran_tests=None,
            returncode=None,
            output="",
            reason="停止処理のため起動しませんでした",
        )

    pgid = proc.pid
    try:
        try:
            output, _ = proc.communicate(timeout=timeout_seconds)
            elapsed = time.monotonic() - start
            timed_out = False
        except subprocess.TimeoutExpired:
            output = terminate_process_group(proc, pgid)
            elapsed = time.monotonic() - start
            timed_out = True
    finally:
        registry.finish_process(proc, pgid)

    ran_tests, result_line = parse_unittest_summary(output)

    if timed_out:
        return TestResult(
            name=test_name,
            status="時間切れ",
            elapsed=elapsed,
            ran_tests=ran_tests,
            returncode=proc.returncode,
            output=output,
            reason=f"{timeout_seconds} 秒を超えて時間切れになりました",
        )

    if proc.returncode != 0:
        return TestResult(
            name=test_name,
            status="失敗",
            elapsed=elapsed,
            ran_tests=ran_tests,
            returncode=proc.returncode,
            output=output,
            reason=f"終了コード {proc.returncode}",
        )

    if ran_tests is None:
        return TestResult(
            name=test_name,
            status="失敗",
            elapsed=elapsed,
            ran_tests=None,
            returncode=proc.returncode,
            output=output,
            reason="unittest の Ran N tests が読み取れませんでした",
        )

    if ran_tests == 0:
        return TestResult(
            name=test_name,
            status="失敗",
            elapsed=elapsed,
            ran_tests=0,
            returncode=proc.returncode,
            output=output,
            reason="unittest の実行件数が 0 件でした",
        )

    if not is_ok_result_line(result_line):
        reason = (
            f"unittest の結果が OK ではありません: {result_line}"
            if result_line is not None
            else "unittest の結果行（OK）が見つかりませんでした"
        )
        return TestResult(
            name=test_name,
            status="失敗",
            elapsed=elapsed,
            ran_tests=ran_tests,
            returncode=proc.returncode,
            output=output,
            reason=reason,
        )

    return TestResult(
        name=test_name,
        status="OK",
        elapsed=elapsed,
        ran_tests=ran_tests,
        returncode=proc.returncode,
        output=output,
        reason="",
    )


def _wait_for_future(future: Future[TestResult]) -> TestResult:
    """シグナルに反応できるよう短い間隔で future の完了を待つ。"""
    while True:
        try:
            return future.result(timeout=0.2)
        except FuturesTimeoutError:
            continue


def _cleanup_on_abort(
    registry: ProcessRegistry,
    futures: list[Future[TestResult]],
    executor: ThreadPoolExecutor,
) -> None:
    """中断時に未開始タスクの取消しと全プロセスグループの強制終了を行う。"""
    saved_handlers = _ignore_termination_signals()
    try:
        registry.mark_stopping()
        for future in futures:
            future.cancel()
        registry.kill_all_active()
        executor.shutdown(wait=True)
    finally:
        _restore_signal_handlers(saved_handlers)


def run_all_tests(
    repo_root: Path,
    tests: list[str],
    timeout_seconds: int,
    max_parallel: int,
) -> tuple[list[TestResult], float]:
    """全テストを同時実行し、名前順の結果と全体の経過秒数を返す。"""
    overall_start = time.monotonic()
    workers = min(max_parallel, len(tests))
    registry = ProcessRegistry()
    executor = ThreadPoolExecutor(max_workers=workers)
    futures: list[Future[TestResult]] = []
    try:
        for test_name in tests:
            futures.append(
                executor.submit(
                    run_single_test,
                    repo_root,
                    test_name,
                    timeout_seconds,
                    registry,
                )
            )
        results = [_wait_for_future(future) for future in futures]
        executor.shutdown(wait=True)
    except BaseException:
        _cleanup_on_abort(registry, futures, executor)
        raise
    total_elapsed = time.monotonic() - overall_start
    results.sort(key=lambda item: item.name)
    return results, total_elapsed


def format_result_line(result: TestResult) -> str:
    """テスト1本分の結果行を整形する。"""
    count_text = (
        f"{result.ran_tests}件" if result.ran_tests is not None else "件数不明"
    )
    return f"{result.status}\t{result.name}\t{result.elapsed:.2f}秒\t{count_text}"


def print_report(
    results: list[TestResult],
    total_elapsed: float,
    failure_lines: int,
) -> int:
    """結果一覧・失敗時の末尾出力・まとめを表示し、終了コードを返す。"""
    for result in results:
        print(format_result_line(result))

    failed_results = [result for result in results if result.status != "OK"]
    for result in failed_results:
        print(f"\n--- {result.status}: {result.name} ({result.reason}) ---")
        lines = result.output.splitlines()
        if not lines:
            print("(出力なし)")
        else:
            print("\n".join(lines[-failure_lines:]))

    total_files = len(results)
    passed_files = sum(1 for result in results if result.status == "OK")
    total_cases = sum(
        result.ran_tests
        for result in results
        if result.ran_tests is not None
    )
    print(
        f"\n{total_files}本中{passed_files}本成功"
        f"（合計 {total_cases} 件、{total_elapsed:.1f} 秒）"
    )
    return 0 if passed_files == total_files else 1


def main(argv: list[str] | None = None) -> int:
    """設定を読み込み、テストを実行して終了コードを返す。"""
    previous_handlers = _install_signal_handlers()
    try:
        args = parse_args(argv)
        script_path = Path(__file__).resolve()
        config_path = script_path.parent / "config.json"
        repo_root = script_path.parents[3]

        try:
            config = load_config(config_path)
            timeout_seconds = (
                args.timeout if args.timeout is not None else config.timeout_seconds
            )
            max_parallel = (
                args.jobs if args.jobs is not None else config.max_parallel
            )
            all_tests = discover_tests(repo_root, config.pattern)
            if not all_tests:
                raise ConfigError(
                    f"パターン '{config.pattern}' に一致するテストが見つかりません: {repo_root}"
                )
            selected, skipped, overridden_skip = select_tests(
                all_tests, config.skip, args.only
            )
        except ConfigError as exc:
            print(f"設定エラー: {exc}", file=sys.stderr)
            return 2

        for name in skipped:
            print(f"スキップ: {name}")
        for name in overridden_skip:
            print(f"注意: --only 指定により skip 設定を上書きして実行します: {name}")

        if not selected:
            print(
                "設定エラー: 実行対象のテストが見つかりません（すべて skip で除外されました）。",
                file=sys.stderr,
            )
            return 2

        workers = resolve_max_parallel(max_parallel)
        results, total_elapsed = run_all_tests(
            repo_root, selected, timeout_seconds, workers
        )
        return print_report(results, total_elapsed, config.failure_lines)
    except KeyboardInterrupt:
        print("中断しました", file=sys.stderr)
        return 130
    finally:
        _restore_signal_handlers(previous_handlers)


if __name__ == "__main__":
    sys.exit(main())
