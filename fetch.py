#!/usr/bin/env python3
"""ドル円の日足終値を取得して usdjpy.csv に保存する（標準ライブラリのみ）。

取得元は上から順に試し、最初に成功したものだけを使う（複数の取得元は混ぜない）。
  1. Yahoo Finance（非公式API）  2. Stooq  3. FRED（FRB公表値。NY正午のレートで更新が遅い。高値・安値なし）
CSVの列は date,close,high,low（高値・安値がない日は空欄）。
全て失敗したときは、前回のCSVを残して終了する。
"""
import csv
import datetime as dt
import io
import json
import os
import sys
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


def yahoo_urls(now=None):
    """Yahooの取り方を、上から順に試す。range=max は、日足でなく粗い間隔で返ることがあるため、期間を日付で指定する。"""
    now = int(now if now is not None else dt.datetime.now(dt.timezone.utc).timestamp())
    p1 = int(dt.datetime(2004, 1, 1, tzinfo=dt.timezone.utc).timestamp())
    return [YAHOO + f"period1={p1}&period2={now + 86400}", YAHOO + "range=max", YAHOO + "range=10y"]


def yahoo_chunks(now=None):
    """それでも足りないときは、4年ずつに分けて取り、つなぐ。"""
    now = int(now if now is not None else dt.datetime.now(dt.timezone.utc).timestamp())
    out, y = [], 2004
    while True:
        a = int(dt.datetime(y, 1, 1, tzinfo=dt.timezone.utc).timestamp())
        if a > now:
            break
        b = min(int(dt.datetime(y + 4, 1, 1, tzinfo=dt.timezone.utc).timestamp()), now + 86400)
        out.append(YAHOO + f"period1={a}&period2={b}")
        y += 4
    return out


def from_yahoo():
    best = None
    for url in yahoo_urls():
        try:
            rows, name = _yahoo_one(url)
        except Exception as e:  # noqa: BLE001
            print(f"  Yahoo {url.split('?')[1][:60]} … 失敗: {e}", file=sys.stderr)
            continue
        print(f"  Yahoo {url.split('?')[1][:60]} … {len(rows)}日分", file=sys.stderr)
        if best is None or len(rows) > len(best[0]):
            best = (rows, name)
        if len(rows) >= 1000:
            return rows, name
    merged, live = {}, None
    for url in yahoo_chunks():
        try:
            rows, _ = _yahoo_one(url)
            merged.update(rows)
            live = dict(LIVE) if LIVE else live
        except Exception as e:  # noqa: BLE001
            print(f"  Yahoo(分割) {url.split('?')[1][:60]} … 失敗: {e}", file=sys.stderr)
    print(f"  Yahoo(分割して結合) … {len(merged)}日分", file=sys.stderr)
    if len(merged) >= 1000:
        LIVE.clear()
        if live:
            LIVE.update(live)
        return merged, "Yahoo Finance (JPY=X 日足終値・分割取得)"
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


def _yahoo_one(url):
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
    try:
        meta = d["meta"]
        mt = int(meta["regularMarketTime"])
        day = dt.datetime.fromtimestamp(mt + off, dt.timezone.utc).date()
        start = dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc).timestamp()
        price = float(meta["regularMarketPrice"])
        hi_, lo_ = rows.get(day.isoformat(), (None, None, None, None))[1:3]
        hi_ = float(meta.get("regularMarketDayHigh") or hi_)
        lo_ = float(meta.get("regularMarketDayLow") or lo_)
        if 50 < price < 300 and 0 <= hi_ - lo_ <= 15 and lo_ - 1e-9 <= price <= hi_ + 1e-9:
            LIVE.update({"ok": True, "date": day.isoformat(), "price": round(price, 4),
                         "high": round(hi_, 4), "low": round(lo_, 4),
                         "elapsed": round(min(1.0, max(0.0, (mt + off - start) / 86400)), 4),
                         "time": dt.datetime.fromtimestamp(mt, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
    except (KeyError, TypeError, ValueError):
        LIVE.clear()
    return rows, "Yahoo Finance (JPY=X 日足終値)"


def from_stooq():
    txt = http_get("https://stooq.com/q/d/l/?s=usdjpy&i=d")
    if not txt.lstrip().lower().startswith("date"):
        raise ValueError("Stooqが表形式を返しませんでした")
    rows = {}
    for r in csv.DictReader(io.StringIO(txt)):
        try:
            rows[r["Date"]] = (float(r["Close"]), r.get("High"), r.get("Low"))
        except (KeyError, ValueError):
            continue
    return rows, "Stooq (USDJPY 日足終値)"


def from_fred():
    txt = http_get("https://fred.stlouisfed.org/graph/fredgraph.csv?id=DEXJPUS")
    rows = {}
    for r in csv.reader(io.StringIO(txt)):
        if len(r) < 2 or r[1] in (".", "", "DEXJPUS"):
            continue
        try:
            rows[r[0]] = (float(r[1]), None, None)
        except ValueError:
            continue
    return rows, "FRED DEXJPUS (FRB公表・NY正午レート。更新は週1回程度)"


SPIKE_MIN = 2.0      # 円。これ以上跳ねて、翌日にほぼ元へ戻った終値は、配信の誤りとみなす
FLAT_MAX = 0.05     # 円。高値−安値がこれ未満の日は、休場日の板（元日など）とみなす


def clean(rows, today=None):
    today = today or dt.datetime.now(dt.timezone.utc).date().isoformat()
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
            if not (in_hl and 0 <= h - l <= 15):
                h = l = None
        except (TypeError, ValueError):
            h = l = None
        out[d] = (c, h, l)
    return drop_bad(out)


def drop_bad(rows):
    """配信の誤りを除く。
    1. 1日だけ2円以上跳ねて、翌日にほぼ元へ戻る終値（例: 2008-12-08 の 109円。前後は 92円台）は、その日ごと除く。
    2. 高値・安値の片方だけが飛び出した日（例: 2024-12-25 の安値 146円。終値は 157円）は、高値・安値だけ消す。
    3. 高値と安値がほぼ同じ日（休場日の板）は、その日ごと除く。"""
    days = sorted(rows)
    bad = set()
    for i in range(1, len(days) - 1):
        a, b, c = rows[days[i - 1]][0], rows[days[i]][0], rows[days[i + 1]][0]
        up, back = b - a, c - b
        if abs(up) >= SPIKE_MIN and abs(back) >= SPIKE_MIN and up * back < 0 and abs(c - a) < 0.6 * min(abs(up), abs(back)):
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


def main():
    errors = []
    for fn in (from_yahoo, from_stooq, from_fred):
        try:
            rows, name = fn()
            rows = clean(rows)
            if len(rows) < 1000:
                raise ValueError(f"件数が少なすぎます（{len(rows)}件）")
            os.makedirs(os.path.dirname(CSV_PATH), exist_ok=True)
            with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["date", "close", "high", "low"])
                for d in sorted(rows):
                    c, h, l = rows[d]
                    w.writerow([d, f"{c:.4f}", "" if h is None else f"{h:.4f}", "" if l is None else f"{l:.4f}"])
            with open(SRC_PATH, "w", encoding="utf-8") as f:
                f.write(name)
            with open(LIVE_PATH, "w", encoding="utf-8") as f:
                json.dump(dict(LIVE) if fn is from_yahoo and LIVE else {"ok": False}, f)
            print(f"OK: {name} / {len(rows)}日分 / 最終 {max(rows)}")
            return 0
        except Exception as e:  # noqa: BLE001
            errors.append(f"{fn.__name__}: {e}")
    print("全ての取得元に失敗しました:\n  " + "\n  ".join(errors), file=sys.stderr)
    if os.path.exists(CSV_PATH):
        print("前回のデータを残します。", file=sys.stderr)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
