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

UA = {"User-Agent": "Mozilla/5.0 (compatible; usdjpy-compass/1.0)"}
ROOT = os.path.dirname(os.path.abspath(__file__))
CSV_PATH = os.path.join(ROOT, "usdjpy.csv")
SRC_PATH = os.path.join(ROOT, "source.txt")
LIVE_PATH = os.path.join(ROOT, "live.json")
LIVE = {}      # Yahooから取れた「いまの値」（進行中の日足）。他の取得元のときは空


def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


def from_yahoo():
    url = "https://query1.finance.yahoo.com/v8/finance/chart/JPY=X?range=max&interval=1d"
    d = json.loads(http_get(url))["chart"]["result"][0]
    off = d["meta"].get("gmtoffset", 0)
    ts = d["timestamp"]
    q = d["indicators"]["quote"][0]
    cl, hi, lo = q["close"], q.get("high") or [None] * len(ts), q.get("low") or [None] * len(ts)
    rows = {}
    for t, c, h, l in zip(ts, cl, hi, lo):
        if c is None:
            continue
        day = (dt.datetime.fromtimestamp(t + off, dt.timezone.utc)).date().isoformat()
        rows[day] = (float(c), h, l)
    # 進行中の日足（いまの値・ここまでの高値と安値）。取れなければ空のまま
    LIVE.clear()
    try:
        meta = d["meta"]
        mt = int(meta["regularMarketTime"])
        day = dt.datetime.fromtimestamp(mt + off, dt.timezone.utc).date()
        start = dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc).timestamp()
        price = float(meta["regularMarketPrice"])
        hi_, lo_ = rows.get(day.isoformat(), (None, None, None))[1:]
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


def clean(rows):
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    # 当日分は未確定なので除く。異常値も除く。
    out = {}
    for d, (c, h, l) in rows.items():
        if not (d < today and 50 < c < 300):
            continue
        try:
            h, l = float(h), float(l)
            # 高値・安値が終値をはさんでいない、または幅が大きすぎるものは、誤りとして捨てる
            if not (l <= c + 1e-9 and c - 1e-9 <= h and 0 <= h - l <= 15):
                h = l = None
        except (TypeError, ValueError):
            h = l = None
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
