#!/usr/bin/env python3
"""手元の Mac だけで最新データを取得・分析し、画面を開くサーバー（標準ライブラリのみ）。

リポジトリのプログラムを local/ フォルダに写し、その中で取得と分析を行う。
Git で管理しているデータファイルは書き換えない。
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import errno
import fnmatch
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
import secrets
import shutil
import socket
import string
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser

try:
    from zoneinfo import ZoneInfo
except ImportError:  # noqa: 古いPython
    ZoneInfo = None

REPO = os.path.dirname(os.path.abspath(__file__))
WORK = os.path.join(REPO, "local")
PORT = 8765
PAIRS = ("usdjpy", "eurjpy", "gbpjpy")
STEP_TIMEOUT = 180

LIGHT_GAP = 20                     # 秒。この間に同じペアを取り直さない
FULL_EVERY = 30 * 60               # 秒。全部を取り直す間隔
FULL_RETRY = 60                    # 秒。全部の取り直しに失敗したとき、次に試すまで
REFRESH_LOCK_WAIT = 15             # 秒。自動更新で更新ロックが空くのを待つ上限
AUTO_CHOICES = (60, 180, 300, 600) # 自動更新の間隔の選択肢（秒）
AUTO_DEFAULT = 60                  # 自動更新の初期の間隔（秒）

PAIR_LABEL = {
    "usdjpy": "ドル円",
    "eurjpy": "ユーロ円",
    "gbpjpy": "ポンド円",
}

LIVE_FILES = {
    "usdjpy": "live.json",
    "eurjpy": "live_eurjpy.json",
    "gbpjpy": "live_gbpjpy.json",
}

PROGRAM_FILES = (
    "analyze.py",
    "bigmove.py",
    "entry.py",
    "events.py",
    "fetch.py",
    "learn.py",
    "majors.py",
    "realtime.py",
    "statements.py",
    "timing.py",
    "index.html",
)

DATA_PATTERNS = ("*.csv", "*.json", "source*.txt")

ANALYZE_ARGS = {
    "usdjpy": [],
    "eurjpy": [
        "--data", "eurjpy.csv",
        "--source", "source_eurjpy.txt",
        "--pred", "predictions_eurjpy.json",
        "--out", "data_eurjpy.json",
        "--big-log", "bigmoves_eurjpy.json",
        "--live", "live_eurjpy.json",
    ],
    "gbpjpy": [
        "--data", "gbpjpy.csv",
        "--source", "source_gbpjpy.txt",
        "--pred", "predictions_gbpjpy.json",
        "--out", "data_gbpjpy.json",
        "--big-log", "bigmoves_gbpjpy.json",
        "--live", "live_gbpjpy.json",
    ],
}

ALLOWED_JSON = {
    "/data.json": "data.json",
    "/data_eurjpy.json": "data_eurjpy.json",
    "/data_gbpjpy.json": "data_gbpjpy.json",
}

UPDATE_LOCK = threading.Lock()

KEY_FILE = "key.txt"
KEY_LEN = 16
KEY_CHARS = string.ascii_lowercase + string.digits
KEY_CHARSET = frozenset(KEY_CHARS)
IP_CACHE_TTL = 30.0
TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")

FORBIDDEN_MSG = "アドレスが正しくありません。Mac の画面に出ているアドレスを、もう一度開いてください"
LOCAL_ERR_MSG = "更新の窓が閉じています。『更新.command』をもう一度開いてください"
IPHONE_ERR_MSG = "Mac につながりません。Mac が起動していて（ふたを開けて）、iPhone の Tailscale がオンか確かめてください"

WIDGET_BASE_CSS = """
body{padding-bottom:calc(112px + env(safe-area-inset-bottom))}
#localUpdateWrap{position:fixed;right:14px;bottom:calc(14px + env(safe-area-inset-bottom));z-index:999;display:flex;flex-direction:column;align-items:flex-end;gap:6px;max-width:min(380px,calc(100vw - 28px))}
#localAutoStatus{margin:0;padding:2px 8px;border-radius:999px;background:var(--card);color:var(--sub);border:1px solid var(--line);font-size:11.5px;line-height:1.4;max-width:100%;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;box-shadow:0 2px 8px rgba(0,0,0,.12)}
#localAutoStatus:empty{display:none}
#localBtnRow{display:flex;flex-wrap:wrap;justify-content:flex-end;align-items:center;gap:8px}
#localAutoSelect{-webkit-appearance:none;appearance:none;margin:0;border:1px solid var(--line);border-radius:999px;background-color:var(--card);background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='10' height='6' viewBox='0 0 10 6'%3E%3Cpath fill='none' stroke='%23757f93' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round' d='M1 1l4 4 4-4'/%3E%3C/svg%3E");background-repeat:no-repeat;background-position:right 12px center;background-size:10px 6px;color:var(--text);font:inherit;font-size:16px;font-weight:700;line-height:1.2;padding:10px 32px 10px 14px;min-height:44px;cursor:pointer;box-shadow:0 4px 14px rgba(0,0,0,.18)}
#localUpdateBtn{appearance:none;border:1px solid var(--line);border-radius:999px;background:var(--accent);color:var(--card);font:inherit;font-size:14px;font-weight:700;padding:10px 14px;min-height:44px;white-space:nowrap;cursor:pointer;box-shadow:0 4px 14px rgba(0,0,0,.18)}
#localUpdateBtn:disabled{background:var(--sub);cursor:wait}
#localUpdateBox{display:none;background:var(--card);color:var(--text);border:1px solid var(--warnline);border-radius:12px;padding:10px 12px;font-size:12.5px;line-height:1.5;box-shadow:0 4px 14px rgba(0,0,0,.18);width:100%}
#localUpdateMsg{white-space:pre-line;margin:0;color:var(--text)}
#localReloadBtn{display:none;margin-top:8px;appearance:none;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--text);font:inherit;font-size:13px;font-weight:700;padding:8px 14px;min-height:44px;cursor:pointer}
"""

WIDGET_IPHONE_CSS = """
#localIphoneBtn{appearance:none;border:1px solid var(--line);border-radius:999px;background:var(--card);color:var(--text);font:inherit;font-size:14px;font-weight:700;padding:10px 16px;min-height:44px;cursor:pointer;box-shadow:0 4px 14px rgba(0,0,0,.18)}
#localIphonePanel{background:var(--card);color:var(--text);border:1px solid var(--line);border-radius:14px;padding:12px 14px;font-size:13px;line-height:1.5;box-shadow:0 6px 20px rgba(0,0,0,.22);width:100%;max-height:70vh;overflow-y:auto}
#localIphonePanel[hidden]{display:none}
.local-iphone-head{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px}
.local-iphone-label{margin:8px 0 4px;font-size:12px;font-weight:700;color:var(--sub)}
.local-iphone-url{margin:0;padding:8px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;word-break:break-all;user-select:all;-webkit-user-select:all}
.local-iphone-suburl{margin-top:6px}
.local-iphone-actions{display:flex;align-items:center;gap:10px;margin-top:8px}
#localCopyBtn,#localIphoneClose{appearance:none;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--text);font:inherit;font-size:13px;font-weight:700;padding:8px 14px;min-height:44px;cursor:pointer}
#localCopyBtn{background:var(--accent);color:var(--card)}
#localCopyMsg{font-size:12px;color:var(--sub)}
.local-iphone-steps{margin:10px 0 0;padding-top:8px;border-top:1px solid var(--line);font-size:12.5px}
.local-iphone-note{margin:8px 0 0;font-size:12px;color:var(--sub)}
"""

WIDGET_IPHONE_PANEL_HTML = """  <div id="localIphonePanel" hidden>
    <div class="local-iphone-head">
      <strong>iPhone で開く</strong>
      <button type="button" id="localIphoneClose" aria-label="閉じる">閉じる</button>
    </div>
    <p class="local-iphone-label" id="localIphonePrimaryLabel"></p>
    <p class="local-iphone-url" id="localIphonePrimaryUrl"></p>
    <div class="local-iphone-actions">
      <button type="button" id="localCopyBtn">コピー</button>
      <span id="localCopyMsg" role="status" aria-live="polite"></span>
    </div>
    <div id="localIphoneBackups" hidden>
      <p class="local-iphone-label" id="localIphoneBackupLabel"></p>
      <div id="localIphoneBackupList"></div>
    </div>
    <p class="local-iphone-steps" id="localIphoneSteps"></p>
    <p class="local-iphone-note" id="localIphoneNote" hidden></p>
  </div>
"""

WIDGET_IPHONE_BTN_HTML = """    <button type="button" id="localIphoneBtn" aria-expanded="false" aria-controls="localIphonePanel">iPhone で開く</button>
"""

WIDGET_BASE_JS = """(function(){
  "use strict";
  var cfgEl = document.getElementById("localWidgetCfg");
  var cfg = {};
  if (cfgEl && cfgEl.textContent) {
    try { cfg = JSON.parse(cfgEl.textContent); } catch (e) { cfg = {}; }
  }
  var btn = document.getElementById("localUpdateBtn");
  var box = document.getElementById("localUpdateBox");
  var msg = document.getElementById("localUpdateMsg");
  var reloadBtn = document.getElementById("localReloadBtn");
  var autoSel = document.getElementById("localAutoSelect");
  var autoStatus = document.getElementById("localAutoStatus");
  if (!btn || !box || !msg || !reloadBtn) return;
  reloadBtn.addEventListener("click", function(){ location.reload(); });
  // 更新中に別のアプリへ移ると、Mac 側で更新が終わっていても通信だけ切れることがある
  var wasHidden = false;
  var manualBusy = false;
  var stopped = false;
  var autoBusy = false;
  var timerId = null;
  var abortTimerId = null;
  var activeCtrl = null;
  var runSeq = 0;
  var lastStartAt = 0;
  var nextMinSec = 0;
  var AUTO_TIMEOUT_MS = 30000;
  var STALE_MS = 20 * 60 * 1000;
  var STORAGE_KEY = "localAutoInterval";

  var compass = window.compass;
  var hasCompass = !!(compass && compass.pair && compass.file && typeof compass.render === "function");
  var validSet = {"0": true};
  var choices = Array.isArray(cfg.autoChoices) ? cfg.autoChoices : [60, 180, 300, 600];
  for (var i = 0; i < choices.length; i++) validSet[String(choices[i])] = true;
  var defSec = (typeof cfg.autoDefault === "number") ? cfg.autoDefault : 60;
  var intervalSec = defSec;
  try {
    var saved = localStorage.getItem(STORAGE_KEY);
    if (saved !== null && validSet[saved]) intervalSec = Number(saved);
  } catch (e) {}
  if (autoSel) autoSel.value = String(intervalSec);

  function pad2(n){ return (n < 10 ? "0" : "") + n; }
  function formatHms(d){
    return pad2(d.getHours()) + ":" + pad2(d.getMinutes()) + ":" + pad2(d.getSeconds());
  }
  function formatMdHm(d){
    return pad2(d.getMonth() + 1) + "/" + pad2(d.getDate()) + " " + pad2(d.getHours()) + ":" + pad2(d.getMinutes());
  }
  function checkStale(priceTime){
    if (!priceTime) return null;
    var ts = Date.parse(priceTime);
    if (isNaN(ts)) return null;
    if (Date.now() - ts >= STALE_MS) return new Date(ts);
    return null;
  }
  function showError(text, canReload){
    msg.textContent = text;
    box.style.display = "block";
    reloadBtn.style.display = canReload ? "inline-block" : "none";
  }
  function setStatus(text){
    if (autoStatus) autoStatus.textContent = text || "";
  }
  function clearTimer(){
    if (timerId !== null) {
      clearTimeout(timerId);
      timerId = null;
    }
  }
  function clearAbortTimer(){
    if (abortTimerId !== null) {
      clearTimeout(abortTimerId);
      abortTimerId = null;
    }
  }
  function abortActiveRun(){
    clearAbortTimer();
    if (autoBusy) {
      runSeq++;
      var c = activeCtrl;
      activeCtrl = null;
      autoBusy = false;
      if (c) {
        try { c.abort(); } catch (e) {}
      }
    }
  }
  function effectiveIntervalMs(){
    if (intervalSec <= 0) return 0;
    return Math.max(intervalSec, nextMinSec) * 1000;
  }
  function stopAuto(){
    stopped = true;
    window.compassAuto = false;
    clearTimer();
    abortActiveRun();
    setStatus("");
  }
  function scheduleNext(){
    clearTimer();
    if (!hasCompass || stopped || intervalSec <= 0 || document.hidden || autoBusy) return;
    var iv = effectiveIntervalMs();
    if (iv <= 0) return;
    var elapsed = lastStartAt > 0 ? (Date.now() - lastStartAt) : iv;
    var delay = Math.max(0, iv - elapsed);
    timerId = setTimeout(function(){
      timerId = null;
      if (!hasCompass || stopped || intervalSec <= 0 || document.hidden || autoBusy) return;
      if (manualBusy) {
        timerId = setTimeout(scheduleNext, 1000);
        return;
      }
      runAutoRefresh();
    }, delay);
  }
  function finishAuto(text){
    clearAbortTimer();
    activeCtrl = null;
    autoBusy = false;
    setStatus(text);
    scheduleNext();
  }
  function runAutoRefresh(){
    if (!hasCompass || stopped || intervalSec <= 0 || document.hidden || autoBusy || manualBusy) return;
    clearTimer();
    autoBusy = true;
    lastStartAt = Date.now();
    var seq = ++runSeq;
    var ctrl = (typeof AbortController === "function") ? new AbortController() : null;
    activeCtrl = ctrl;
    setStatus("自動更新中…");
    clearAbortTimer();
    abortTimerId = setTimeout(function(){
      if (seq !== runSeq) return;
      abortActiveRun();
      setStatus("自動更新できませんでした（次にまた試します）");
      scheduleNext();
    }, AUTO_TIMEOUT_MS);

    var fetchOpts = {
      method: "POST",
      credentials: "same-origin",
      headers: {"X-Local-Update": "1"}
    };
    if (ctrl) fetchOpts.signal = ctrl.signal;

    fetch("/refresh?pair=" + encodeURIComponent(compass.pair), fetchOpts).then(function(r){
      return r.json().catch(function(){ return {}; }).then(function(d){
        return {status: r.status, data: d};
      });
    }).then(function(res){
      if (seq !== runSeq) return;
      if (res.status === 403) {
        stopAuto();
        showError(cfg.forbiddenMsg || "アドレスが正しくありません。", false);
        return;
      }
      if (res.status === 409 || res.status < 200 || res.status >= 300 || !res.data || !res.data.ok) {
        finishAuto("自動更新できませんでした（次にまた試します）");
        return;
      }
      var priceTime = res.data.price_time || null;
      var dataOpts = {credentials: "same-origin"};
      if (ctrl) dataOpts.signal = ctrl.signal;
      return fetch(compass.file + "?v=" + Date.now(), dataOpts).then(function(r2){
        if (r2.status === 403) return {forbidden: true};
        if (!r2.ok) throw new Error("status " + r2.status);
        return r2.json().then(function(json){ return {json: json}; });
      }).then(function(out){
        if (seq !== runSeq) return;
        if (out && out.forbidden) {
          stopAuto();
          showError(cfg.forbiddenMsg || "アドレスが正しくありません。", false);
          return;
        }
        compass.render(out.json);
        var staleDate = checkStale(priceTime);
        if (staleDate) {
          nextMinSec = 600;
          finishAuto("市場が止まっているようです（最後の価格 " + formatMdHm(staleDate) + "）");
        } else {
          nextMinSec = 0;
          finishAuto(formatHms(new Date()) + " に更新（自動）");
        }
      });
    }).catch(function(){
      if (seq !== runSeq) return;
      finishAuto("自動更新できませんでした（次にまた試します）");
    });
  }

  document.addEventListener("visibilitychange", function(){
    if (document.hidden) {
      wasHidden = true;
      clearTimer();
      return;
    }
    if (!hasCompass || stopped || intervalSec <= 0) return;
    if (autoBusy && lastStartAt > 0 && (Date.now() - lastStartAt) >= AUTO_TIMEOUT_MS) {
      abortActiveRun();
      setStatus("自動更新できませんでした（次にまた試します）");
    }
    if (!autoBusy && !manualBusy) {
      if (lastStartAt === 0 || (Date.now() - lastStartAt) >= effectiveIntervalMs()) {
        runAutoRefresh();
      } else {
        scheduleNext();
      }
    }
  });

  if (autoSel) {
    autoSel.addEventListener("change", function(){
      var v = Number(autoSel.value);
      if (!validSet[String(v)]) return;
      intervalSec = v;
      try { localStorage.setItem(STORAGE_KEY, String(intervalSec)); } catch (e) {}
      if (!hasCompass) {
        window.compassAuto = false;
        return;
      }
      if (intervalSec === 0) {
        window.compassAuto = false;
        clearTimer();
        abortActiveRun();
        setStatus("");
        return;
      }
      window.compassAuto = !stopped;
      if (!stopped && !document.hidden && !autoBusy && !manualBusy) {
        if (lastStartAt === 0 || (Date.now() - lastStartAt) >= effectiveIntervalMs()) {
          runAutoRefresh();
        } else {
          scheduleNext();
        }
      }
    });
  }

  if (hasCompass) {
    window.compassAuto = intervalSec > 0;
    if (intervalSec > 0 && !document.hidden) {
      runAutoRefresh();
    }
  } else {
    window.compassAuto = false;
  }

  btn.addEventListener("click", function(){
    manualBusy = true;
    clearTimer();
    btn.disabled = true;
    wasHidden = document.hidden;
    btn.textContent = "更新中…";
    box.style.display = "none";
    msg.textContent = "";
    reloadBtn.style.display = "none";
    fetch("/update", {
      method: "POST",
      credentials: "same-origin",
      headers: {"X-Local-Update": "1"}
    }).then(function(r){
      return r.json().catch(function(){ return {}; }).then(function(d){
        return {status: r.status, data: d};
      });
    }).then(function(res){
      var errs = (res.data && Array.isArray(res.data.errors)) ? res.data.errors : [];
      if (res.status >= 200 && res.status < 300 && errs.length === 0) {
        location.reload();
        return;
      }
      if (res.status === 403 && cfg.forbiddenMsg) {
        stopAuto();
        showError(cfg.forbiddenMsg, false);
      } else {
        showError(errs.length ? errs.join("\\n") : "更新できませんでした。", true);
      }
      manualBusy = false;
      btn.disabled = false;
      btn.textContent = "今すぐ更新";
      scheduleNext();
    }).catch(function(){
      if (wasHidden) showError("更新の途中で画面が閉じました。『画面を読み直す』を押してください", true);
      else showError(cfg.errMsg || "更新できませんでした。", false);
      manualBusy = false;
      btn.disabled = false;
      btn.textContent = "今すぐ更新";
      scheduleNext();
    });
  });
})();
"""

WIDGET_IPHONE_JS = """(function(){
  "use strict";
  var cfgEl = document.getElementById("localWidgetCfg");
  if (!cfgEl || !cfgEl.textContent) return;
  var cfg = {};
  try { cfg = JSON.parse(cfgEl.textContent); } catch (e) { return; }
  var info = cfg.iphone;
  if (!info) return;
  var toggleBtn = document.getElementById("localIphoneBtn");
  var panel = document.getElementById("localIphonePanel");
  var closeBtn = document.getElementById("localIphoneClose");
  var primaryLabel = document.getElementById("localIphonePrimaryLabel");
  var primaryUrl = document.getElementById("localIphonePrimaryUrl");
  var copyBtn = document.getElementById("localCopyBtn");
  var copyMsg = document.getElementById("localCopyMsg");
  var backupWrap = document.getElementById("localIphoneBackups");
  var backupLabel = document.getElementById("localIphoneBackupLabel");
  var backupList = document.getElementById("localIphoneBackupList");
  var stepsEl = document.getElementById("localIphoneSteps");
  var noteEl = document.getElementById("localIphoneNote");
  if (!toggleBtn || !panel) return;
  if (primaryLabel) primaryLabel.textContent = info.primary_label || "";
  if (primaryUrl) primaryUrl.textContent = info.primary_url || "アドレスを取得できませんでした";
  if (copyBtn && !info.primary_url) copyBtn.disabled = true;
  if (backupWrap && backupLabel && backupList && Array.isArray(info.backup_urls) && info.backup_urls.length > 0) {
    backupWrap.hidden = false;
    backupLabel.textContent = info.backup_label || "";
    for (var i = 0; i < info.backup_urls.length; i++) {
      var p = document.createElement("p");
      p.className = "local-iphone-url local-iphone-suburl";
      p.textContent = info.backup_urls[i];
      backupList.appendChild(p);
    }
  }
  if (stepsEl) stepsEl.textContent = info.steps || "";
  if (noteEl && info.note) {
    noteEl.textContent = info.note;
    noteEl.hidden = false;
  }
  function setOpen(open){
    panel.hidden = !open;
    toggleBtn.setAttribute("aria-expanded", open ? "true" : "false");
  }
  toggleBtn.addEventListener("click", function(){ setOpen(panel.hidden); });
  if (closeBtn) closeBtn.addEventListener("click", function(){ setOpen(false); });
  if (copyBtn) {
    copyBtn.addEventListener("click", function(){
      if (!info.primary_url) return;
      if (!navigator.clipboard || !navigator.clipboard.writeText) {
        if (copyMsg) copyMsg.textContent = "自動でコピーできませんでした。アドレスを選んでコピーしてください";
        return;
      }
      navigator.clipboard.writeText(info.primary_url).then(function(){
        if (copyMsg) {
          copyMsg.textContent = "コピーしました";
          setTimeout(function(){ copyMsg.textContent = ""; }, 2500);
        }
      }).catch(function(){
        if (copyMsg) copyMsg.textContent = "自動でコピーできませんでした。アドレスを選んでコピーしてください";
      });
    });
  }
})();
"""


def _read_generated(path):
    """data.json の meta.generated（"YYYY-MM-DD HH:MM UTC"）を読み取る。読めなければ None。"""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        val = data["meta"]["generated"]
        if not isinstance(val, str):
            return None
        return dt.datetime.strptime(val, "%Y-%m-%d %H:%M UTC")
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _is_data_file(name):
    return any(fnmatch.fnmatch(name, pat) for pat in DATA_PATTERNS)


def prepare(repo, work):
    """作業フォルダを用意し、プログラムを毎回写す。データは必要なときだけ写し、写したかを返す。"""
    repo_dir = os.fspath(repo)
    work_dir = os.fspath(work)
    os.makedirs(work_dir, exist_ok=True)

    # フォルダごと Git の対象外にする
    with open(os.path.join(work_dir, ".gitignore"), "w", encoding="utf-8") as f:
        f.write("*\n")

    # プログラムは毎回上書きで写す
    for name in PROGRAM_FILES:
        src = os.path.join(repo_dir, name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(work_dir, name))

    # データは、work の data.json がない・壊れているか、repo のほうが新しいときだけ全部写す
    work_gen = _read_generated(os.path.join(work_dir, "data.json"))
    repo_gen = _read_generated(os.path.join(repo_dir, "data.json"))
    should_copy = work_gen is None or (repo_gen is not None and repo_gen > work_gen)
    if not should_copy:
        return False

    for name in sorted(os.listdir(repo_dir)):
        if not _is_data_file(name):
            continue
        src = os.path.join(repo_dir, name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(work_dir, name))
    return True


def _make_runner(work_dir):
    def _run(name, args):
        cmd = [sys.executable, os.path.join(work_dir, name)] + list(args)
        try:
            proc = subprocess.run(
                cmd,
                cwd=work_dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=STEP_TIMEOUT,
            )
            return proc.returncode, proc.stdout or ""
        except subprocess.TimeoutExpired:
            return 1, f"{STEP_TIMEOUT}秒以内に終わりませんでした"
        except Exception as e:  # noqa: BLE001
            return 1, str(e)

    return _run


def _safe_run(runner, name, args):
    try:
        code, out = runner(name, list(args))
        return int(code), "" if out is None else str(out)
    except subprocess.TimeoutExpired:
        return 1, f"{STEP_TIMEOUT}秒以内に終わりませんでした"
    except Exception as e:  # noqa: BLE001
        return 1, str(e)


def _json_ok_is_false(path):
    """JSON が存在して ok が False（または壊れている）なら True。ファイルがないときは False。"""
    if not os.path.exists(path):
        return False
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return True
    return isinstance(data, dict) and data.get("ok") is False


def _now_str():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M")


def _london_today():
    """ロンドンの暦での今日（YYYY-MM-DD）。日足の区切りと合わせる。"""
    now = dt.datetime.now(dt.timezone.utc)
    if ZoneInfo is not None:
        try:
            return now.astimezone(ZoneInfo("Europe/London")).date().isoformat()
        except Exception:  # noqa: BLE001
            pass
    return now.date().isoformat()


def _read_live_time(work_dir, pair):
    """そのペアの live ファイルから time を読む。ok でない・なければ None。"""
    filename = LIVE_FILES.get(pair)
    if not filename:
        return None
    path = os.path.join(work_dir, filename)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("ok"):
        return None
    val = data.get("time")
    return val if isinstance(val, str) and val else None


class RefreshState:
    """自動更新の判断に使う記録（最後の全更新の時刻・ロンドンの日付・失敗時刻・各ペアの更新時刻）。"""

    def __init__(self):
        self.last_full_ok_at = None
        self.last_full_ok_day = None
        self.last_full_fail_at = None
        self.last_pair_at = {}

    def record_full(self, result, now, today):
        if result.get("ok"):
            self.last_full_ok_at = now
            self.last_full_ok_day = today
            self.last_full_fail_at = None
            for pair in PAIRS:
                self.last_pair_at[pair] = now
        else:
            self.last_full_fail_at = now

    def record_light_ok(self, pair, now):
        self.last_pair_at[pair] = now


def _run_update(work, run=None):
    work_dir = os.fspath(work)
    runner = run if run is not None else _make_runner(work_dir)
    ok = True
    errors = []

    # 1. 価格（3ペア）・発言・経済指標を並列で取得する
    stage1_tasks = [(("fetch", pair), "fetch.py", ["--pair", pair]) for pair in PAIRS]
    stage1_tasks.append((("statements", None), "statements.py", []))
    stage1_tasks.append((("events", None), "events.py", []))

    stage1_results = {}
    with ThreadPoolExecutor(max_workers=len(stage1_tasks)) as pool:
        futures = {key: pool.submit(_safe_run, runner, name, args) for key, name, args in stage1_tasks}
        for key, fut in futures.items():
            stage1_results[key] = fut.result()

    for pair in PAIRS:
        code, out = stage1_results[("fetch", pair)]
        if code != 0 or "全ての取得元に失敗しました" in out:
            ok = False
            errors.append(f"{PAIR_LABEL[pair]}の価格を取得できませんでした（前回のデータのままです）")

    st_code, _ = stage1_results[("statements", None)]
    if st_code != 0 or _json_ok_is_false(os.path.join(work_dir, "statements.json")):
        errors.append("財務大臣の発言を取得できませんでした（前回のデータのままです）")

    ev_code, _ = stage1_results[("events", None)]
    if ev_code != 0 or _json_ok_is_false(os.path.join(work_dir, "events.json")):
        errors.append("経済指標の予定を取得できませんでした（前回の予定のままです）")

    # 2. 3ペアの分析を並列で実行する
    stage2_results = {}
    with ThreadPoolExecutor(max_workers=len(PAIRS)) as pool:
        futures = {
            pair: pool.submit(_safe_run, runner, "analyze.py", ANALYZE_ARGS[pair])
            for pair in PAIRS
        }
        for pair, fut in futures.items():
            stage2_results[pair] = fut.result()

    for pair in PAIRS:
        code, _ = stage2_results[pair]
        if code != 0:
            ok = False
            errors.append(f"{PAIR_LABEL[pair]}の分析に失敗しました（前回の表示のままです）")

    return {"ok": ok, "errors": errors, "time": _now_str()}


def update(work, run=None, lock=None, state=None, clock=None, today=None):
    """データ取得と分析を順に実行する。同時に実行できるのは1つだけ。"""
    lk = UPDATE_LOCK if lock is None else lock
    if not lk.acquire(blocking=False):
        return {"ok": False, "errors": ["いま更新中です"], "time": _now_str()}
    try:
        cur_day = (_london_today if today is None else today)() if state is not None else None
        res = _run_update(work, run=run)
        if state is not None:
            now_fn = time.monotonic if clock is None else clock
            state.record_full(res, now_fn(), cur_day)
        return res
    finally:
        lk.release()


def refresh(
    work,
    pair,
    state=None,
    run=None,
    lock=None,
    clock=None,
    today=None,
    lock_timeout=None,
):
    """自動更新用。必要なら全部の更新、そうでなければそのペアだけの軽い更新を行う。"""
    if pair not in PAIRS:
        raise ValueError(f"不正な通貨ペアです: {pair}")
    work_dir = os.fspath(work)
    st = RefreshState() if state is None else state
    lk = UPDATE_LOCK if lock is None else lock
    now_fn = time.monotonic if clock is None else clock
    today_fn = _london_today if today is None else today
    wait = REFRESH_LOCK_WAIT if lock_timeout is None else lock_timeout

    if not lk.acquire(timeout=wait):
        return {"ok": False, "mode": "busy", "errors": ["いま更新中です"]}

    try:
        now = now_fn()
        cur_day = today_fn()

        # 1. 全部の更新が必要か判断する
        need_full = (
            st.last_full_ok_at is None
            or st.last_full_ok_day != cur_day
            or (now - st.last_full_ok_at) >= FULL_EVERY
        )
        if need_full:
            fail_recent = (
                st.last_full_fail_at is not None
                and (now - st.last_full_fail_at) < FULL_RETRY
            )
            if not fail_recent:
                res = _run_update(work_dir, run=run)
                st.record_full(res, now_fn(), cur_day)
                return {
                    "ok": res["ok"],
                    "mode": "full",
                    "errors": res["errors"],
                    "time": res["time"],
                    "price_time": _read_live_time(work_dir, pair),
                }
            # 前回の失敗から FULL_RETRY 未満。日付が変わっていれば軽い更新もしない
            if st.last_full_ok_day != cur_day:
                return {
                    "ok": False,
                    "mode": "wait",
                    "errors": ["新しい日のデータを取得できていません。少し待って取り直します"],
                    "time": _now_str(),
                    "price_time": _read_live_time(work_dir, pair),
                }

        # 2. そのペアを LIGHT_GAP 未満の前に更新していれば何もしない
        last_pair = st.last_pair_at.get(pair)
        if last_pair is not None and (now - last_pair) < LIGHT_GAP:
            return {
                "ok": True,
                "mode": "skip",
                "errors": [],
                "time": _now_str(),
                "price_time": _read_live_time(work_dir, pair),
            }

        # 3. 軽い更新: そのペアの現在値だけ取得し、成功したらそのペアだけ分析する
        runner = run if run is not None else _make_runner(work_dir)
        f_code, _ = _safe_run(runner, "fetch.py", ["--pair", pair, "--live-only"])
        if f_code != 0:
            return {
                "ok": False,
                "mode": "light",
                "errors": [f"{PAIR_LABEL[pair]}の現在値を取得できませんでした（前回のデータのままです）"],
                "time": _now_str(),
                "price_time": _read_live_time(work_dir, pair),
            }

        a_code, _ = _safe_run(runner, "analyze.py", ANALYZE_ARGS[pair])
        if a_code != 0:
            return {
                "ok": False,
                "mode": "light",
                "errors": [f"{PAIR_LABEL[pair]}の分析に失敗しました（前回の表示のままです）"],
                "time": _now_str(),
                "price_time": _read_live_time(work_dir, pair),
            }

        st.record_light_ok(pair, now_fn())
        return {
            "ok": True,
            "mode": "light",
            "errors": [],
            "time": _now_str(),
            "price_time": _read_live_time(work_dir, pair),
        }
    finally:
        lk.release()


def _is_valid_key(text):
    return isinstance(text, str) and len(text) == KEY_LEN and all(ch in KEY_CHARSET for ch in text)


def load_or_create_key(work):
    """iPhone 用の合言葉を読み込む。なければ作り、壊れている・短いときも作り直す（権限 0600）。"""
    work_dir = os.fspath(work)
    os.makedirs(work_dir, exist_ok=True)
    key_path = os.path.join(work_dir, KEY_FILE)
    try:
        with open(key_path, encoding="utf-8") as f:
            existing = f.read().strip()
        if _is_valid_key(existing):
            try:
                if (os.stat(key_path).st_mode & 0o777) != 0o600:
                    os.chmod(key_path, 0o600)
            except OSError:
                pass
            return existing
    except (OSError, UnicodeError):
        pass

    key = "".join(secrets.choice(KEY_CHARS) for _ in range(KEY_LEN))
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        f = os.fdopen(fd, "w", encoding="utf-8")
    except Exception:
        os.close(fd)
        raise
    with f:
        f.write(key + "\n")
    os.chmod(key_path, 0o600)
    return key


def _strip_local_suffix(name):
    s = (name or "").strip().rstrip(".")
    if s.lower().endswith(".local"):
        s = s[:-6]
    return s


def get_local_hostname():
    """この Mac の名前（.local を除いた部分）を返す。"""
    try:
        proc = subprocess.run(
            ["scutil", "--get", "LocalHostName"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2,
        )
        if proc.returncode == 0:
            name = _strip_local_suffix(proc.stdout)
            if name:
                return name
    except (OSError, subprocess.SubprocessError):
        pass
    name = _strip_local_suffix(socket.gethostname())
    return name or None


def _udp_source_ip(target_ip, port=9):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((target_ip, port))
        ip = sock.getsockname()[0]
        return ip or None
    except OSError:
        return None
    finally:
        sock.close()


def get_lan_ip(probe=None):
    """同じ Wi-Fi で使っている、この Mac の IP を返す。取れなければ None。"""
    ip = probe() if probe is not None else _udp_source_ip("192.0.2.1", 9)
    if not ip or ip == "0.0.0.0" or ip.startswith("127."):
        return None
    return ip


def _is_tailscale_ip(ip_str):
    if not isinstance(ip_str, str):
        return False
    try:
        addr = ipaddress.ip_address(ip_str.strip())
    except ValueError:
        return False
    return isinstance(addr, ipaddress.IPv4Address) and addr in TAILSCALE_NET


def get_tailscale_ip(probe=None):
    """Tailscale の IP（100.64.0.0/10）を返す。なければ None。"""
    ip = probe() if probe is not None else _udp_source_ip("100.100.100.100", 9)
    if not ip or not _is_tailscale_ip(ip):
        return None
    return ip.strip()


class HostInfoCache:
    """Mac の名前と IP（LAN・Tailscale）を調べる。IP は30秒間覚えておく。"""

    def __init__(
        self,
        get_hostname=None,
        get_lan_ip_fn=None,
        get_tailscale_ip_fn=None,
        clock=None,
        ttl=IP_CACHE_TTL,
    ):
        self._get_hostname = get_local_hostname if get_hostname is None else get_hostname
        self._get_lan_ip = get_lan_ip if get_lan_ip_fn is None else get_lan_ip_fn
        self._get_tailscale_ip = get_tailscale_ip if get_tailscale_ip_fn is None else get_tailscale_ip_fn
        self._clock = time.monotonic if clock is None else clock
        self._ttl = ttl
        self._lock = threading.Lock()
        self._hostname = None
        self._hostname_loaded = False
        self._lan_ip = None
        self._tailscale_ip = None
        self._ip_ts = None

    def snapshot(self):
        now = self._clock()
        with self._lock:
            if not self._hostname_loaded:
                self._hostname = self._get_hostname()
                self._hostname_loaded = True
            if self._ip_ts is None or (now - self._ip_ts) >= self._ttl:
                self._lan_ip = self._get_lan_ip()
                self._tailscale_ip = self._get_tailscale_ip()
                self._ip_ts = now
            return self._hostname, self._lan_ip, self._tailscale_ip


def build_lan_hosts(port, hostname=None, lan_ip=None, tailscale_ip=None):
    """--lan のときに通してよい Host（小文字の ホスト:ポート）の集合を作る。"""
    hosts = set()
    clean_name = _strip_local_suffix(hostname) if hostname else ""
    if clean_name:
        hosts.add(f"{clean_name.lower()}.local:{port}")
    if lan_ip:
        hosts.add(f"{lan_ip.strip().lower()}:{port}")
    if tailscale_ip:
        hosts.add(f"{tailscale_ip.strip().lower()}:{port}")
    return hosts


def _key_matches(candidate, expected):
    if not isinstance(candidate, str) or not isinstance(expected, str) or not expected:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


def _extract_query_key(raw_path):
    query = urllib.parse.urlsplit(raw_path or "").query
    if not query:
        return None
    params = urllib.parse.parse_qs(query, keep_blank_values=True)
    if "k" not in params:
        return None
    vals = params["k"]
    return vals[0] if vals else ""


def _extract_cookie_key(cookie_header):
    if not cookie_header:
        return None
    for part in cookie_header.split(";"):
        if "=" not in part:
            continue
        name, val = part.split("=", 1)
        if name.strip() == "k":
            val = val.strip()
            if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
                val = val[1:-1]
            return val
    return None


def authorize_request(
    client_ip,
    host,
    port,
    raw_path,
    cookie_header="",
    lan=False,
    key=None,
    allowed_lan_hosts=(),
):
    """リクエストを通してよいか判定する。

    戻り値は (種別, クエリで認証したか):
      ("local", False) : Mac 自身からのアクセス（合言葉不要）
      ("lan", True)    : --lan で ?k= により許可
      ("lan", False)   : --lan で Cookie の k により許可
      (None, False)    : 拒否（403）
    """
    host_clean = (host or "").strip().lower()
    if client_ip in ("127.0.0.1", "::1") and host_clean in (f"127.0.0.1:{port}", f"localhost:{port}"):
        return "local", False

    if not lan or not key:
        return None, False

    lan_hosts = {h.strip().lower() for h in allowed_lan_hosts if h}
    if host_clean not in lan_hosts:
        return None, False

    query_k = _extract_query_key(raw_path)
    if query_k is not None:
        if _key_matches(query_k, key):
            return "lan", True
        return None, False

    cookie_k = _extract_cookie_key(cookie_header)
    if cookie_k is not None and _key_matches(cookie_k, key):
        return "lan", False

    return None, False


def build_iphone_info(port, key, hostname=None, lan_ip=None, tailscale_ip=None):
    """iPhone で開くためのアドレスと手順をまとめる。"""
    clean_name = _strip_local_suffix(hostname) if hostname else ""
    local_url = f"http://{clean_name}.local:{port}/?k={key}" if clean_name else None
    ip_url = f"http://{lan_ip}:{port}/?k={key}" if lan_ip and lan_ip != tailscale_ip else None
    ts_url = f"http://{tailscale_ip}:{port}/?k={key}" if tailscale_ip else None

    if ts_url:
        backups = [u for u in (local_url, ip_url) if u]
        return {
            "has_tailscale": True,
            "primary_label": "家でも外出先でも使えるアドレス（おすすめ）",
            "primary_url": ts_url,
            "backup_label": "同じ Wi-Fi のときだけ使える予備",
            "backup_urls": backups,
            "steps": "iPhone の Tailscale をオンにする → Safari でアドレスを開く → 共有 → ホーム画面に追加",
            "note": "",
        }

    primary_url = local_url or ip_url or ""
    backups = [ip_url] if (local_url and ip_url) else []
    return {
        "has_tailscale": False,
        "primary_label": "同じ Wi-Fi の iPhone で開くアドレス",
        "primary_url": primary_url,
        "backup_label": "開けないときの予備",
        "backup_urls": backups,
        "steps": "iPhone を同じ Wi-Fi につなぐ → Safari で開く → 共有 → ホーム画面に追加",
        "note": "外出先で使うには、Mac と iPhone の両方で Tailscale をオンにしてください",
    }


def format_iphone_terminal_lines(info):
    """ターミナルに出す iPhone 用の案内行を作る。"""
    lines = []
    if info.get("primary_url"):
        lines.append(f"iPhone で開く（{info['primary_label']}）:")
        lines.append(f"  {info['primary_url']}")
    backups = info.get("backup_urls") or []
    if backups:
        lines.append(f"{info['backup_label']}:")
        for url in backups:
            lines.append(f"  {url}")
    if info.get("note"):
        lines.append(info["note"])
    return lines


def _safe_json_for_script(obj):
    return (
        json.dumps(obj, ensure_ascii=False)
        .replace("</", "<\\/")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _build_cookie_header(key):
    return f"k={key}; HttpOnly; SameSite=Strict; Path=/; Max-Age=31536000"


def _build_auto_select_html():
    options = []
    for sec in AUTO_CHOICES:
        label = f"{sec // 60}分ごと" if sec % 60 == 0 else f"{sec}秒ごと"
        sel = " selected" if sec == AUTO_DEFAULT else ""
        options.append(f'      <option value="{sec}"{sel}>{label}</option>')
    options.append('      <option value="0">自動更新なし</option>')
    return (
        '    <select id="localAutoSelect" aria-label="自動更新の間隔">\n'
        + "\n".join(options)
        + "\n    </select>\n"
    )


def _build_widget_html(is_remote=False, iphone_info=None):
    cfg = {
        "errMsg": IPHONE_ERR_MSG if is_remote else LOCAL_ERR_MSG,
        "forbiddenMsg": FORBIDDEN_MSG,
        "autoDefault": AUTO_DEFAULT,
        "autoChoices": list(AUTO_CHOICES),
    }
    css = WIDGET_BASE_CSS
    panel_html = ""
    iphone_btn_html = ""
    js = WIDGET_BASE_JS
    if iphone_info is not None:
        cfg["iphone"] = iphone_info
        css += WIDGET_IPHONE_CSS
        panel_html = WIDGET_IPHONE_PANEL_HTML
        iphone_btn_html = WIDGET_IPHONE_BTN_HTML
        js += WIDGET_IPHONE_JS
    cfg_json = _safe_json_for_script(cfg)
    return (
        "\n<style>"
        + css
        + "</style>\n"
        + '<div id="localUpdateWrap">\n'
        + panel_html
        + '  <div id="localUpdateBox" role="status" aria-live="polite">\n'
        + '    <p id="localUpdateMsg"></p>\n'
        + '    <button type="button" id="localReloadBtn">画面を読み直す</button>\n'
        + "  </div>\n"
        + '  <p id="localAutoStatus" role="status" aria-live="polite"></p>\n'
        + '  <div id="localBtnRow">\n'
        + iphone_btn_html
        + _build_auto_select_html()
        + '    <button type="button" id="localUpdateBtn">今すぐ更新</button>\n'
        + "  </div>\n"
        + "</div>\n"
        + '<script id="localWidgetCfg" type="application/json">'
        + cfg_json
        + "</script>\n"
        + "<script>\n"
        + js
        + "</script>\n"
    )


def inject_widget(html_text, is_remote=False, iphone_info=None):
    """index.html の </body> の直前に「今すぐ更新」ボタンなどを差し込む。"""
    widget = _build_widget_html(is_remote=is_remote, iphone_info=iphone_info)
    idx = html_text.lower().rfind("</body>")
    if idx == -1:
        return html_text + widget
    return html_text[:idx] + widget + html_text[idx:]


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        server_address,
        handler_cls,
        work,
        run=None,
        lock=None,
        lan=False,
        key=None,
        host_cache=None,
        refresh_state=None,
        initial_update=None,
        refresh_clock=None,
        refresh_today=None,
        refresh_lock_wait=None,
    ):
        self.work_dir = os.fspath(work)
        self.update_runner = run
        self.update_lock = UPDATE_LOCK if lock is None else lock
        self.lan = bool(lan)
        self.key = key
        self.host_cache = host_cache if host_cache is not None else (HostInfoCache() if self.lan else None)
        self.refresh_state = RefreshState() if refresh_state is None else refresh_state
        self.refresh_clock = time.monotonic if refresh_clock is None else refresh_clock
        self.refresh_today = _london_today if refresh_today is None else refresh_today
        self.refresh_lock_wait = refresh_lock_wait
        if initial_update is not None:
            self.record_full_update(initial_update)
        super().__init__(server_address, handler_cls)
        try:
            if self.lan and self.key is None:
                self.key = load_or_create_key(self.work_dir)
        except Exception:
            self.server_close()
            raise

    def record_full_update(self, result, now=None, today=None):
        """全部の更新の結果を記録に入れる（起動時の更新にも使う）。"""
        ts = self.refresh_clock() if now is None else now
        day = self.refresh_today() if today is None else today
        self.refresh_state.record_full(result, ts, day)

    def allowed_lan_hosts(self):
        if not self.lan or self.host_cache is None:
            return set()
        hostname, lan_ip, tailscale_ip = self.host_cache.snapshot()
        return build_lan_hosts(
            self.server_port,
            hostname=hostname,
            lan_ip=lan_ip,
            tailscale_ip=tailscale_ip,
        )

    def get_iphone_info(self):
        if not self.lan or self.host_cache is None or not self.key:
            return None
        hostname, lan_ip, tailscale_ip = self.host_cache.snapshot()
        return build_iphone_info(
            self.server_port,
            self.key,
            hostname=hostname,
            lan_ip=lan_ip,
            tailscale_ip=tailscale_ip,
        )


class LocalHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        return

    def _check_access(self):
        client_ip = self.client_address[0] if self.client_address else ""
        host = self.headers.get("Host") or ""
        port = self.server.server_port
        cookie_header = self.headers.get("Cookie") or ""
        allowed_lan_hosts = self.server.allowed_lan_hosts() if self.server.lan else ()
        return authorize_request(
            client_ip=client_ip,
            host=host,
            port=port,
            raw_path=self.path,
            cookie_header=cookie_header,
            lan=self.server.lan,
            key=self.server.key,
            allowed_lan_hosts=allowed_lan_hosts,
        )

    def _send(self, status, body, content_type="text/plain; charset=utf-8", extra_headers=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            for name, value in (extra_headers or ()):
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            return

    def _send_json(self, status, obj):
        body = json.dumps(obj, ensure_ascii=False)
        self._send(status, body, "application/json; charset=utf-8")

    def do_GET(self):  # noqa: N802
        mode, from_query = self._check_access()
        if mode is None:
            self._send(403, FORBIDDEN_MSG)
            return

        path = urllib.parse.urlsplit(self.path).path
        if path in ("/", "/index.html"):
            index_path = os.path.join(self.server.work_dir, "index.html")
            try:
                with open(index_path, encoding="utf-8") as f:
                    html_text = f.read()
            except OSError:
                self._send(404, "Not Found")
                return
            if mode == "local":
                iphone_info = self.server.get_iphone_info() if self.server.lan else None
                body = inject_widget(html_text, is_remote=False, iphone_info=iphone_info)
                extra_headers = None
            else:
                body = inject_widget(html_text, is_remote=True, iphone_info=None)
                extra_headers = (
                    [("Set-Cookie", _build_cookie_header(self.server.key))]
                    if from_query
                    else None
                )
            self._send(200, body, "text/html; charset=utf-8", extra_headers=extra_headers)
            return

        filename = ALLOWED_JSON.get(path)
        if filename is not None:
            file_path = os.path.join(self.server.work_dir, filename)
            try:
                with open(file_path, "rb") as f:
                    raw = f.read()
            except OSError:
                self._send(404, "Not Found")
                return
            self._send(200, raw, "application/json; charset=utf-8")
            return

        self._send(404, "Not Found")

    def do_POST(self):  # noqa: N802
        mode, _ = self._check_access()
        if mode is None:
            self._send(403, FORBIDDEN_MSG)
            return

        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if path not in ("/update", "/refresh"):
            self._send(404, "Not Found")
            return

        if (self.headers.get("X-Local-Update") or "").strip() != "1":
            self._send(403, "Forbidden")
            return

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 0:
            self.rfile.read(min(length, 65536))

        if path == "/refresh":
            params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            pair_vals = params.get("pair")
            pair = pair_vals[0] if pair_vals else ""
            if pair not in PAIRS:
                self._send_json(400, {"ok": False, "errors": ["通貨ペアが正しくありません"]})
                return
            result = refresh(
                self.server.work_dir,
                pair,
                state=self.server.refresh_state,
                run=self.server.update_runner,
                lock=self.server.update_lock,
                clock=self.server.refresh_clock,
                today=self.server.refresh_today,
                lock_timeout=self.server.refresh_lock_wait,
            )
            status = 409 if result.get("mode") == "busy" else 200
            self._send_json(status, result)
            return

        lk = self.server.update_lock
        if not lk.acquire(blocking=False):
            self._send_json(409, {"ok": False, "errors": ["いま更新中です"]})
            return

        try:
            cur_day = self.server.refresh_today()
            result = _run_update(self.server.work_dir, run=self.server.update_runner)
            self.server.record_full_update(result, today=cur_day)
        finally:
            lk.release()
        self._send_json(200, result)


def make_server(
    work,
    port=PORT,
    run=None,
    lock=None,
    lan=False,
    key=None,
    get_hostname=None,
    get_lan_ip_fn=None,
    get_tailscale_ip_fn=None,
    clock=None,
    refresh_state=None,
    initial_update=None,
    refresh_clock=None,
    refresh_today=None,
    refresh_lock_wait=None,
):
    """画面サーバーを作る。lan=False は 127.0.0.1 のみ、lan=True は 0.0.0.0 で待ち受ける。"""
    bind_host = "0.0.0.0" if lan else "127.0.0.1"
    host_cache = (
        HostInfoCache(
            get_hostname=get_hostname,
            get_lan_ip_fn=get_lan_ip_fn,
            get_tailscale_ip_fn=get_tailscale_ip_fn,
            clock=clock,
        )
        if lan
        else None
    )
    return LocalServer(
        (bind_host, port),
        LocalHandler,
        work=work,
        run=run,
        lock=lock,
        lan=lan,
        key=key,
        host_cache=host_cache,
        refresh_state=refresh_state,
        initial_update=initial_update,
        refresh_clock=refresh_clock,
        refresh_today=refresh_today,
        refresh_lock_wait=refresh_lock_wait,
    )


def main(argv=None):
    ap = argparse.ArgumentParser(description="手元の Mac だけで為替分析を更新して表示します。")
    ap.add_argument("--no-browser", action="store_true", help="ブラウザを自動で開かない")
    ap.add_argument("--port", type=int, default=PORT, help=f"待ち受けるポート番号（省略時は {PORT}）")
    ap.add_argument("--lan", action="store_true", help="同じ Wi-Fi や Tailscale の iPhone からも開けるようにする")
    args = ap.parse_args(argv)

    url = f"http://127.0.0.1:{args.port}/"
    try:
        server = make_server(WORK, port=args.port, lock=UPDATE_LOCK, lan=args.lan)
    except OSError as e:
        if e.errno != errno.EADDRINUSE:
            raise
        if not args.no_browser:
            webbrowser.open(url)
        print("すでに動いています。画面の『今すぐ更新』を押してください", flush=True)
        return 0

    url = f"http://127.0.0.1:{server.server_port}/"
    started = False
    try:
        prepare(REPO, WORK)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        started = True

        print("最新のデータを取得しています…", flush=True)
        res = update(WORK, lock=UPDATE_LOCK, state=server.refresh_state)
        if res["errors"]:
            if res["ok"]:
                print(f"更新しました（{res['time']}）。一部取得できなかったものがあります:", flush=True)
            else:
                print(f"一部の更新に失敗しました（{res['time']}）:", flush=True)
            for err in res["errors"]:
                print(f"  ・{err}", flush=True)
        else:
            print(f"最新のデータに更新しました（{res['time']}）", flush=True)

        if not args.no_browser:
            webbrowser.open(url)
        print(f"画面: {url}", flush=True)
        if args.lan:
            info = server.get_iphone_info()
            if info:
                for line in format_iphone_terminal_lines(info):
                    print(line, flush=True)
        print("この窓を閉じると終わります", flush=True)
        while thread.is_alive():
            thread.join(timeout=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        if started:
            server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
