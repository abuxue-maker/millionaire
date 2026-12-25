#!/usr/bin/env python3
"""ドル円の日足終値を取得して usdjpy.csv に保存する（標準ライブラリのみ）。

取得元は上から順に試し、最初に成功したものだけを使う（複数の取得元は混ぜない）。
  1. Yahoo Finance（非公式API）  2. Stooq  3. FRED（FRB公表値。NY正午のレートで更新が遅い。高値・安値なし）
CSVの列は date,close,high,low（高値・安値がない日は空欄）。
全て失敗したときは、前回のCSVを残して終了する。
"""
import argparse
import csv
import datetime as dt
import io
import json
import os
import sys
import tempfile
import urllib.request

try:
    from zoneinfo import ZoneInfo
except ImportError:  # noqa: 古いPython
    ZoneInfo = None

UA = {"User-Agent": "Mozilla/5.0 (compatible; usdjpy-compass/1.0)"}
ROOT = os.path.dirname(os.path.abspath(__file__))
CSV_PATH = os.path.join(ROOT, "usdjpy.csv")
SRC_PATH = os.path.join(ROOT, "source.txt")
LIVE_PATH = os.path.join(ROOT, "live.json")
LIVE = {}      # Yahooから取れた「いまの値」（進行中の日足）。他の取得元のときは空

PAIRS = {
    "usdjpy": {"label": "ドル円",  "yahoo": "JPY=X",    "stooq": "usdjpy", "fred": "DEXJPUS",
               "csv": "usdjpy.csv", "src": "source.txt",        "live": "live.json",
               "hourly": "hourly_usdjpy.json", "bars": "bars1h_usdjpy.json",
               "max_range": 15.0, "neighbor_check": True},
    "eurjpy": {"label": "ユーロ円", "yahoo": "EURJPY=X", "stooq": "eurjpy", "fred": None,
               "csv": "eurjpy.csv", "src": "source_eurjpy.txt", "live": "live_eurjpy.json",
               "hourly": "hourly_eurjpy.json", "bars": "bars1h_eurjpy.json",
               "max_range": 20.0, "neighbor_check": True},
    "gbpjpy": {"label": "ポンド円", "yahoo": "GBPJPY=X", "stooq": "gbpjpy", "fred": None,
               "csv": "gbpjpy.csv", "src": "source_gbpjpy.txt", "live": "live_gbpjpy.json",
               "hourly": "hourly_gbpjpy.json", "bars": "bars1h_gbpjpy.json",
               "max_range": 30.0, "neighbor_check": True},
}

HOURLY_MIN_BARS = 12
YAHOO_HOURLY = "https://query1.finance.yahoo.com/v8/finance/chart/{yahoo}?interval=1h&range=730d"
YAHOO_LIVE = "https://query1.finance.yahoo.com/v8/finance/chart/{yahoo}?interval=5m&range=2d"


def http_get(url, timeout=30, tries=2):
    last = None
    for _ in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception as e:  # noqa: BLE001  通信の失敗は、もう1回だけ試す
            last = e
    raise last


YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/JPY=X?interval=1d&"


def _yahoo_base(pair="usdjpy"):
    return f"https://query1.finance.yahoo.com/v8/finance/chart/{PAIRS[pair]['yahoo']}?interval=1d&"


def yahoo_urls(now=None, pair="usdjpy"):
    """Yahooの取り方を、上から順に試す。range=max は、日足でなく粗い間隔で返ることがあるため、期間を日付で指定する。"""
    base = _yahoo_base(pair)
    now = int(now if now is not None else dt.datetime.now(dt.timezone.utc).timestamp())
    p1 = int(dt.datetime(2004, 1, 1, tzinfo=dt.timezone.utc).timestamp())
    return [base + f"period1={p1}&period2={now + 86400}", base + "range=max", base + "range=10y"]


def yahoo_chunks(now=None, pair="usdjpy"):
    """それでも足りないときは、4年ずつに分けて取り、つなぐ。"""
    base = _yahoo_base(pair)
    now = int(now if now is not None else dt.datetime.now(dt.timezone.utc).timestamp())
    out, y = [], 2004
    while True:
        a = int(dt.datetime(y, 1, 1, tzinfo=dt.timezone.utc).timestamp())
        if a > now:
            break
        b = min(int(dt.datetime(y + 4, 1, 1, tzinfo=dt.timezone.utc).timestamp()), now + 86400)
        out.append(base + f"period1={a}&period2={b}")
        y += 4
    return out


def from_yahoo(pair="usdjpy"):
    best = None
    urls = yahoo_urls() if pair == "usdjpy" else yahoo_urls(pair=pair)
    for url in urls:
        try:
            rows, name = _yahoo_one(url, pair=pair)
        except Exception as e:  # noqa: BLE001
            print(f"  Yahoo {url.split('?')[1][:60]} … 失敗: {e}", file=sys.stderr)
            continue
        print(f"  Yahoo {url.split('?')[1][:60]} … {len(rows)}日分", file=sys.stderr)
        if best is None or len(rows) > len(best[0]):
            best = (rows, name)
        if len(rows) >= 1000:
            return rows, name
    merged, live = {}, None
    chunks = yahoo_chunks() if pair == "usdjpy" else yahoo_chunks(pair=pair)
    for url in chunks:
        try:
            rows, _ = _yahoo_one(url, pair=pair)
            merged.update(rows)
            live = dict(LIVE) if LIVE else live
        except Exception as e:  # noqa: BLE001
            print(f"  Yahoo(分割) {url.split('?')[1][:60]} … 失敗: {e}", file=sys.stderr)
    print(f"  Yahoo(分割して結合) … {len(merged)}日分", file=sys.stderr)
    if len(merged) >= 1000:
        LIVE.clear()
        if live:
            LIVE.update(live)
        return merged, f"Yahoo Finance ({PAIRS[pair]['yahoo']} 日足終値・分割取得)"
    if best is None:
        raise ValueError("Yahooから取得できませんでした")
    return best


def local_day(t, tzname="Europe/London", off=0):
    """Yahooの日足の時刻を、取引所（ロンドン）の暦の日付に直す。
    夏時間の間は、日足が「前日の23:00（UTC）」で記録されるため、いまの時差（gmtoffset）を
    一律に足すだけだと、冬に実行したとき夏の日足が全部1日前（月曜→日曜など）にずれる。"""
    if ZoneInfo is not None:
        try:
            return dt.datetime.fromtimestamp(t, ZoneInfo(tzname)).date()
        except Exception:  # noqa: BLE001  時刻帯のデータがない環境
            pass
    return dt.datetime.fromtimestamp(t + off, dt.timezone.utc).date()


def london_today(now=None):
    """ロンドンの暦での「今日」（ISO文字列）。日足の区切りと合わせる。"""
    now = now or dt.datetime.now(dt.timezone.utc)
    return local_day(now.timestamp()).isoformat()


TIMING_WIN = 60     # 終値の時刻の判定に使う、前後の日数


def fix_close_timing(days, opens, closes, highs, lows, today=None):
    """Yahooのドル円の日足は、2011年ごろから「終値」が、その日の終わりではなく始まり（ロンドン0時、
    つまり前日の終わり）の値になっている（1時間足と突き合わせて確認。2004〜2009年は正しく終わりの値）。
    そのままだと、終値の系列が1日遅れになり、高値・安値とも食い違う。
    見分け方: 始まりの値なら、前日の高値〜安値の中に入る。終わりの値なら、翌日の高値〜安値の中に入る。
    前後 TIMING_WIN 日で、前日側に入る割合の方が高い日は「始まりの値」とみなし、
    その日の本当の終値を、翌日の値（翌日の「終値」= 翌日の始まり。翌日が進行中なら、その始値）で置き換える。
    置き換え先がない日は、None（使わない）にする。"""
    n = len(closes)

    def inside(c, j):
        if c is None or not (0 <= j < n) or highs[j] is None or lows[j] is None:
            return None
        return lows[j] - 0.005 <= c <= highs[j] + 0.005

    vote = [0] * n                      # +1: 前日の範囲だけに入る（始まりの値らしい） -1: 翌日の範囲だけに入る
    for i in range(n):
        a, b = inside(closes[i], i - 1), inside(closes[i], i + 1)
        if a is not None and b is not None and a != b:
            vote[i] = 1 if a else -1
    ps = [0]
    for v in vote:
        ps.append(ps[-1] + v)
    out = list(closes)
    for i in range(n):
        lo_, hi_ = max(0, i - TIMING_WIN), min(n, i + TIMING_WIN + 1)
        if ps[hi_] - ps[lo_] <= 0:
            continue                    # 終わりの値（または判定できない）→ そのまま
        if i + 1 >= n:
            out[i] = None
        elif today is not None and days[i + 1] >= today:
            out[i] = opens[i + 1]       # 翌日は進行中: 「終値」は今の値なので、始値を使う
        else:
            out[i] = closes[i + 1]
    return out


def _extract_live(d, max_range, rows=None):
    """Yahooのchart結果から進行中の日足（いまの値・ここまでの高値と安値）を作る。取れなければ空辞書。"""
    try:
        meta = d["meta"]
        off = meta.get("gmtoffset", 0)
        mt = int(meta["regularMarketTime"])
        day = dt.datetime.fromtimestamp(mt + off, dt.timezone.utc).date()
        start = dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc).timestamp()
        price = float(meta["regularMarketPrice"])
        hi_, lo_ = (rows or {}).get(day.isoformat(), (None, None, None, None))[1:3]
        hi_ = float(meta.get("regularMarketDayHigh") or hi_)
        lo_ = float(meta.get("regularMarketDayLow") or lo_)
        if 50 < price < 300 and 0 <= hi_ - lo_ <= max_range and lo_ - 1e-9 <= price <= hi_ + 1e-9:
            return {
                "ok": True,
                "date": day.isoformat(),
                "price": round(price, 4),
                "high": round(hi_, 4),
                "low": round(lo_, 4),
                "elapsed": round(min(1.0, max(0.0, (mt + off - start) / 86400)), 4),
                "time": dt.datetime.fromtimestamp(mt, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
    except (KeyError, TypeError, ValueError):
        pass
    return {}


def _yahoo_one(url, pair="usdjpy"):
    cfg = PAIRS[pair]
    d = json.loads(http_get(url))["chart"]["result"][0]
    off = d["meta"].get("gmtoffset", 0)
    tzname = d["meta"].get("exchangeTimezoneName") or "Europe/London"
    ts = d["timestamp"]
    q = d["indicators"]["quote"][0]
    raw_cl = q["close"]
    hi = q.get("high") or [None] * len(ts)
    lo = q.get("low") or [None] * len(ts)
    op = q.get("open") or [None] * len(ts)
    days = [local_day(t, tzname, off).isoformat() for t in ts]
    try:
        today = local_day(int(d["meta"]["regularMarketTime"]), tzname, off).isoformat()
    except (KeyError, TypeError, ValueError):
        today = None
    cl = fix_close_timing(days, op, raw_cl, hi, lo, today)
    rows = {}
    for day, c, h, l, rc in zip(days, cl, hi, lo, raw_cl):
        if c is None:
            continue
        # 4番目は補正前の生の終値（clean でその日の高値・安値の整合確認だけに使う）
        rows[day] = (float(c), h, l, None if rc is None else float(rc))
    # 進行中の日足（いまの値・ここまでの高値と安値）。取れなければ空のまま
    LIVE.clear()
    LIVE.update(_extract_live(d, cfg["max_range"], rows=rows))
    return rows, f"Yahoo Finance ({cfg['yahoo']} 日足終値)"


def _london_tz():
    if ZoneInfo is not None:
        try:
            return ZoneInfo("Europe/London")
        except Exception:  # noqa: BLE001
            pass
    return dt.timezone.utc


def _ny_tz():
    if ZoneInfo is not None:
        try:
            return ZoneInfo("America/New_York")
        except Exception:  # noqa: BLE001
            pass
    return dt.timezone(dt.timedelta(hours=-5))


def hourly_days(data, today):
    """Yahooの1時間足（chart JSON）から、ロンドン時間の1日ごとの [close, high, low] を作る。"""
    ts = data.get("timestamp") or []
    q = data["indicators"]["quote"][0]
    n = len(ts)
    op, cl, hi, lo = (q.get(k) or [None] * n for k in ("open", "close", "high", "low"))
    tz_lon = _london_tz()
    tz_ny = _ny_tz()
    by_day = {}
    first_bar = {}
    for t, o, c, h, l in zip(ts, op, cl, hi, lo):
        if t is None:
            continue
        if o is None and c is None and h is None and l is None:
            continue
        lon = dt.datetime.fromtimestamp(t, tz_lon)
        day = lon.date()
        dstr = day.isoformat()
        # 次の日の0時台の始値を借りるため、today や休場日も含めて各日の最初の足を控えておく
        if dstr not in first_bar or t < first_bar[dstr][0]:
            first_bar[dstr] = (t, lon.hour, o)
        if c is None or h is None or l is None:
            continue
        if day.weekday() >= 5 or (day.month, day.day) in ((12, 25), (1, 1)):
            continue
        if today is not None and dstr >= today:
            continue
        ny = dt.datetime.fromtimestamp(t, tz_ny)
        wd = ny.weekday()
        if (wd == 4 and ny.hour >= 17) or wd == 5 or (wd == 6 and ny.hour < 17):
            continue
        by_day.setdefault(dstr, []).append((t, float(c), float(h), float(l), lon.hour))
    out = {}
    for dstr in sorted(by_day):
        bars = by_day[dstr]
        if len(bars) < HOURLY_MIN_BARS:
            continue
        bars.sort(key=lambda b: b[0])
        close = bars[-1][1]
        high = max(b[2] for b in bars)
        low = min(b[3] for b in bars)
        # Yahooの1時間足は日の終わり（ロンドン22時・23時台）が遅れて入ることがあり、
        # そのままだと途中の足の終値がその日の終値になってしまう。
        # 月〜木で23時台の足がないときは、次の暦日の0時台の始値（その日の終わりとほぼ同じ値）を
        # 終値として借り、終値が外に出ないよう高値・安値にも含める。
        day = dt.date.fromisoformat(dstr)
        if day.weekday() < 4 and bars[-1][4] != 23:
            nxt = first_bar.get((day + dt.timedelta(days=1)).isoformat())
            if nxt is not None and nxt[1] == 0 and nxt[2] is not None:
                close = float(nxt[2])
                high = max(high, close)
                low = min(low, close)
        out[dstr] = [round(close, 4), round(high, 4), round(low, 4)]
    return out


def hourly_bars(data, now_ts, max_range):
    """Yahooの1時間足から、確定したバーだけを [時刻(UTC秒), 始値, 高値, 安値, 終値] で返す。
    週末（金曜NY17時〜日曜NY17時）、進行中のバー、ありえない値は除く。"""
    ts = data.get("timestamp") or []
    q = data["indicators"]["quote"][0]
    n = len(ts)
    op, hi, lo, cl = (q.get(k) or [None] * n for k in ("open", "high", "low", "close"))
    tz_ny = _ny_tz()
    out = []
    for t, o, h, l, c in zip(ts, op, hi, lo, cl):
        if None in (t, o, h, l, c) or t + 3600 > now_ts:
            continue
        o, h, l, c = float(o), float(h), float(l), float(c)
        if not (50 < l <= min(o, c) + 1e-9 and max(o, c) <= h + 1e-9 < 300) or h - l > max_range / 3:
            continue
        ny = dt.datetime.fromtimestamp(t, tz_ny)
        wd = ny.weekday()
        if (wd == 4 and ny.hour >= 17) or wd == 5 or (wd == 6 and ny.hour < 17):
            continue
        out.append([int(t) - int(t) % 3600, round(o, 4), round(h, 4), round(l, 4), round(c, 4)])
    return out


def merge_bars(saved, fresh):
    """保存済みの1時間足に、新しく取れた分を足す（同じ時刻は新しいほうで上書き）。"""
    by_t = {int(b[0]): b for b in saved if isinstance(b, list) and len(b) == 5}
    for b in fresh:
        by_t[int(b[0])] = b
    return [by_t[t] for t in sorted(by_t)]


def save_bars(path, bars):
    """1行に1本ずつ書く（毎時の更新で、差分が小さくなるように）。"""
    with open(path, "w", encoding="utf-8") as f:
        f.write("[\n" + ",\n".join(json.dumps(b, separators=(",", ":")) for b in bars) + "\n]\n")


LIVE_BAR_GAP = 2 * 3600     # 1時間足の最後がこれより古ければ、現在値の高値・安値の計算に使わない（秒）


def fix_live_range(live, data, max_range):
    """現在値の「ここまでの高値・安値」を、その日（ロンドンの1日）の足（1時間足・5分足）から計算し直す。
    Yahooの1日の高値・安値は、区切りがロンドンの1日と違う（日の終わりの1時間に数え直される。
    前日の最後の1時間や、週明け前の値が混ざる）。使える足がなければ、元の値のままにする。
    現在時刻と同じ1時間の足があれば、その1時間の値幅（現在値を含む）も live["hour_range"] に入れる。"""
    if not live.get("ok"):
        return
    q = data["indicators"]["quote"][0]
    now_ts = dt.datetime.strptime(live["time"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc).timestamp()
    bars = []
    for t, h, l in zip(data.get("timestamp") or [], q.get("high") or [], q.get("low") or []):
        if None in (t, h, l) or local_day(t).isoformat() != live["date"]:
            continue
        if 50 < l <= h < 300 and h - l <= max_range / 3:
            bars.append((t, float(h), float(l)))
    if not bars or now_ts - max(b[0] for b in bars) > LIVE_BAR_GAP:
        return
    live["high"] = round(max([live["price"]] + [b[1] for b in bars]), 4)
    live["low"] = round(min([live["price"]] + [b[2] for b in bars]), 4)
    cur_h = int(now_ts) // 3600
    hbars = [b for b in bars if int(b[0]) // 3600 == cur_h]
    if hbars:
        live["hour_range"] = round(
            max([live["price"]] + [b[1] for b in hbars]) - min([live["price"]] + [b[2] for b in hbars]),
            4,
        )


def from_yahoo_live(pair="usdjpy"):
    """Yahooの5分足（直近2日）から現在値を取り、ここまでの高値・安値をその日の分だけで直す。"""
    cfg = PAIRS[pair]
    url = YAHOO_LIVE.format(yahoo=cfg["yahoo"])
    res = json.loads(http_get(url, timeout=10, tries=2))["chart"]["result"][0]
    live = _extract_live(res, cfg["max_range"])
    if not live.get("ok"):
        raise ValueError("現在値のデータを作れませんでした")
    fix_live_range(live, res, cfg["max_range"])
    return live


def _write_live(live_path, data):
    """live ファイルを、同じフォルダの一時ファイルに書いてから置き換える（読込中に壊れないように）。"""
    folder = os.path.dirname(os.path.abspath(live_path))
    os.makedirs(folder, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=folder, prefix=".live_", suffix=".tmp", delete=False
        ) as f:
            tmp_path = f.name
            json.dump(data, f)
        os.replace(tmp_path, live_path)
    except Exception:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def from_yahoo_hourly(pair, today, now_ts=None):
    """(ロンドンの1日ごとの日足, 確定した1時間足の一覧) を返す。現在値の高値・安値（LIVE）も、1時間足で直す。"""
    url = YAHOO_HOURLY.format(yahoo=PAIRS[pair]["yahoo"])
    res = json.loads(http_get(url))["chart"]["result"][0]
    now_ts = now_ts if now_ts is not None else dt.datetime.now(dt.timezone.utc).timestamp()
    fix_live_range(LIVE, res, PAIRS[pair]["max_range"])
    return hourly_days(res, today), hourly_bars(res, now_ts, PAIRS[pair]["max_range"])


def from_stooq(pair="usdjpy"):
    sym = PAIRS[pair]["stooq"]
    txt = http_get(f"https://stooq.com/q/d/l/?s={sym}&i=d")
    if not txt.lstrip().lower().startswith("date"):
        raise ValueError("Stooqが表形式を返しませんでした")
    rows = {}
    for r in csv.DictReader(io.StringIO(txt)):
        try:
            rows[r["Date"]] = (float(r["Close"]), r.get("High"), r.get("Low"))
        except (KeyError, ValueError):
            continue
    return rows, f"Stooq ({sym.upper()} 日足終値)"


def from_fred(pair="usdjpy"):
    sid = PAIRS[pair]["fred"]
    if not sid:
        raise ValueError(f"{pair} には FRED の系列がありません")
    txt = http_get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}")
    rows = {}
    for r in csv.reader(io.StringIO(txt)):
        if len(r) < 2 or r[1] in (".", "", sid):
            continue
        try:
            rows[r[0]] = (float(r[1]), None, None)
        except ValueError:
            continue
    return rows, f"FRED {sid} (FRB公表・NY正午レート。更新は週1回程度)"


SPIKE_MIN = 2.0      # 円。これ以上跳ねて、翌日にほぼ元へ戻った終値は、配信の誤りとみなす
FLAT_MAX = 0.05     # 円。高値−安値がこれ未満の日は、休場日の板（元日など）とみなす


def clean(rows, today=None, max_range=15.0, neighbor_check=False):
    today = today or london_today()
    # 当日分は未確定なので除く。週末の日付と、異常値も除く。
    out = {}
    for d, row in rows.items():
        c, h, l = row[:3]
        ref = row[3] if len(row) > 3 and row[3] is not None else c
        if not (d < today and 50 < c < 300) or dt.date.fromisoformat(d).weekday() >= 5:
            continue
        try:
            h, l, ref = float(h), float(l), float(ref)
            # 高値・安値が基準値（Yahooでは補正前の終値）と補正後の終値のどちらもはさんでいない、または幅が大きすぎるものは捨てる
            in_hl = (l <= ref + 1e-9 and ref - 1e-9 <= h) or (l <= c + 1e-9 and c - 1e-9 <= h)
            if not (in_hl and 0 <= h - l <= max_range):
                h = l = None
        except (TypeError, ValueError):
            h = l = None
        out[d] = (c, h, l)
    return drop_bad(out, neighbor_check)


def drop_bad(rows, neighbor_check=False):
    """配信の誤りを除く。
    1. 1日だけ2円以上跳ねて、翌日にほぼ元へ戻る終値（例: 2008-12-08 の 109円。前後は 92円台）は、その日ごと除く。
    2. 高値・安値の片方だけが飛び出した日（例: 2024-12-25 の安値 146円。終値は 157円）は、高値・安値だけ消す。
    3. 高値と安値がほぼ同じ日（休場日の板）は、その日ごと除く。"""
    days = sorted(rows)
    bad = set()
    for i in range(1, len(days) - 1):
        prev_row, cur_row, next_row = rows[days[i - 1]], rows[days[i]], rows[days[i + 1]]
        a, b, c = prev_row[0], cur_row[0], next_row[0]
        up, back = b - a, c - b
        if abs(up) >= SPIKE_MIN and abs(back) >= SPIKE_MIN and up * back < 0 and abs(c - a) < 0.6 * min(abs(up), abs(back)):
            if neighbor_check:
                in_prev = prev_row[1] is not None and prev_row[2] is not None and prev_row[2] - 0.05 <= b <= prev_row[1] + 0.05
                in_next = next_row[1] is not None and next_row[2] is not None and next_row[2] - 0.05 <= b <= next_row[1] + 0.05
                if in_prev or in_next:
                    continue
            bad.add(days[i])
    out, ranges = {}, []
    for d in days:
        if d in bad:
            continue
        c, h, l = rows[d]
        if h is not None and l is not None:
            rg = h - l
            if rg < FLAT_MAX:
                continue
            med = sorted(ranges[-20:])[len(ranges[-20:]) // 2] if len(ranges) >= 5 else None
            prev = out[max(out)][0] if out else c
            if med and rg > 4.0 and rg > 7 * med and abs(c - prev) < 0.25 * rg:
                h = l = None
            else:
                ranges.append(rg)
        out[d] = (c, h, l)
    return out


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--pair", choices=list(PAIRS), default="usdjpy")
    p.add_argument("--live-only", action="store_true")
    args = p.parse_args(argv)
    pair = args.pair
    cfg = PAIRS[pair]
    live_path = os.path.join(ROOT, cfg["live"])
    if args.live_only:
        try:
            live = from_yahoo_live(pair=pair)
            _write_live(live_path, live)
            print(f"OK: {cfg['label']} 現在値 {live['price']} ({live['time']})")
            return 0
        except Exception as e:  # noqa: BLE001
            print(f"{cfg['label']}の現在値を取得できませんでした: {e}", file=sys.stderr)
            return 1
    csv_path = os.path.join(ROOT, cfg["csv"])
    src_path = os.path.join(ROOT, cfg["src"])
    hourly_path = os.path.join(ROOT, cfg["hourly"])
    sources = [from_yahoo, from_stooq]
    if cfg["fred"]:
        sources.append(from_fred)
    errors = []
    for fn in sources:
        try:
            rows, name = fn(pair=pair)
            today = london_today()
            if fn is from_yahoo:
                saved = {}
                if os.path.exists(hourly_path):
                    try:
                        with open(hourly_path, encoding="utf-8") as f:
                            loaded = json.load(f)
                        if isinstance(loaded, dict):
                            saved = loaded
                    except Exception:  # noqa: BLE001
                        saved = {}
                try:
                    fresh, bars = from_yahoo_hourly(pair, today)
                    saved.update(fresh)
                    bars_path = os.path.join(ROOT, cfg["bars"])
                    old = []
                    if os.path.exists(bars_path):
                        try:
                            with open(bars_path, encoding="utf-8") as f:
                                old = json.load(f)
                        except Exception:  # noqa: BLE001
                            old = []
                    if bars:
                        save_bars(bars_path, merge_bars(old if isinstance(old, list) else [], bars))
                    os.makedirs(os.path.dirname(hourly_path), exist_ok=True)
                    with open(hourly_path, "w", encoding="utf-8") as f:
                        json.dump(saved, f, sort_keys=True, separators=(",", ":"))
                except Exception as e:  # noqa: BLE001
                    print(f"  Yahoo 1時間足 … 失敗: {e}", file=sys.stderr)
                for d, vals in saved.items():
                    try:
                        if d < today and dt.date.fromisoformat(d).weekday() < 5:
                            c, h, l = float(vals[0]), float(vals[1]), float(vals[2])
                            rows[d] = (c, h, l, c)
                    except (TypeError, ValueError, IndexError):
                        continue
                if saved:
                    name += f" ＋1時間足で直近{len(saved)}日を補正"
            rows = clean(rows, today=today, max_range=cfg["max_range"], neighbor_check=cfg["neighbor_check"])
            if len(rows) < 1000:
                raise ValueError(f"件数が少なすぎます（{len(rows)}件）")
            os.makedirs(os.path.dirname(csv_path), exist_ok=True)
            with open(csv_path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["date", "close", "high", "low"])
                for d in sorted(rows):
                    c, h, l = rows[d]
                    w.writerow([d, f"{c:.4f}", "" if h is None else f"{h:.4f}", "" if l is None else f"{l:.4f}"])
            with open(src_path, "w", encoding="utf-8") as f:
                f.write(name)
            _write_live(live_path, dict(LIVE) if fn is from_yahoo and LIVE else {"ok": False})
            print(f"OK: {name} / {len(rows)}日分 / 最終 {max(rows)}")
            return 0
        except Exception as e:  # noqa: BLE001
            errors.append(f"{fn.__name__}: {e}")
    print("全ての取得元に失敗しました:\n  " + "\n  ".join(errors), file=sys.stderr)
    if os.path.exists(csv_path):
        print("前回のデータを残します。", file=sys.stderr)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
