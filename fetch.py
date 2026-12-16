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


def exchange_tz(meta):
    """日足の区切りに使う時間帯。Yahooのドル円は、ロンドン時間の0時で1日を区切る。

    以前は「いまの」時差（gmtoffset。冬は0）を全期間に当てていたため、夏時間の期間
    （1年の約6割）の日足が、すべて1日前の日付になっていた（月曜の足が日曜の日付になるなど）。
    日ごとの夏時間を反映するため、取引所の時間帯名から時差を求める。
    """
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(meta.get("exchangeTimezoneName") or "Europe/London")
    except Exception:  # noqa: BLE001  時間帯の情報がない環境では、下の day_of で丸めて対応する
        return None


def day_of(t, tz):
    """取引所の時間帯での日付。時間帯が使えないときは、6時間足して丸める
    （足の時刻は、ロンドンの0時＝UTCの23時か0時のため、どちらも正しい日付になる）。"""
    if tz is not None:
        return dt.datetime.fromtimestamp(t, tz).date()
    return dt.datetime.fromtimestamp(t + 6 * 3600, dt.timezone.utc).date()


def _yahoo_one(url):
    d = json.loads(http_get(url))["chart"]["result"][0]
    tz = exchange_tz(d["meta"])
    ts = d["timestamp"]
    q = d["indicators"]["quote"][0]
    cl, hi, lo = q["close"], q.get("high") or [None] * len(ts), q.get("low") or [None] * len(ts)
    rows = {}
    for t, c, h, l in zip(ts, cl, hi, lo):
        if c is None:
            continue
        day = day_of(t, tz).isoformat()
        rows[day] = (float(c), h, l)
    # 進行中の日足（いまの値・ここまでの高値と安値）。取れなければ空のまま
    LIVE.clear()
    try:
        meta = d["meta"]
        mt = int(meta["regularMarketTime"])
        day = day_of(mt, tz)
        start = dt.datetime(day.year, day.month, day.day, tzinfo=tz or dt.timezone.utc).timestamp()
        off = 0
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


def scrub(rows):
    """明らかな誤りの値を取り除く。戻り値は（直したデータ, 直した内容の一覧）。

    1. 土日の日付の行は捨てる（為替の日足は平日だけ）。
    2. 動いていない足（高値と安値の差が0.05円未満。元日などに出る、取引のない足）は捨てる。
    3. 1日だけ飛び離れた足は捨てる。条件は、前日から大きく動き（1.5円以上）、翌日にほぼ元へ戻り、
       その日の高値〜安値が、前日とも翌日とも重ならないこと（高値・安値がない場合は、3円以上の往復）。
       例：2008-12-08 に 92円台の前後で 109円台が1日だけ出る、など。
    4. 高値・安値が、前日と当日の終値から大きく離れすぎているもの（6円以上、かつ直近20日の
       値幅の中央値の8倍以上）は、高値・安値だけを空欄にする（終値は残す）。
       例：2024-12-25 の安値 146円（終値は157円）。介入などの本当の急変は、この条件にかからない。
    """
    notes = []
    dates = sorted(rows)
    keep = []
    for d in dates:
        c, h, l = rows[d]
        if dt.date.fromisoformat(d).weekday() >= 5:
            notes.append(f"{d}: 土日の行を除外")
            continue
        if h is not None and l is not None and h - l < 0.05:
            notes.append(f"{d}: 動いていない足を除外（{c:.3f}、値幅 {h - l:.3f}円）")
            continue
        keep.append(d)

    def legs_ok(i):
        c0, c1, c2 = rows[keep[i - 1]][0], rows[keep[i]][0], rows[keep[i + 1]][0]
        a, b = c1 - c0, c2 - c1
        if a * b >= 0:
            return False
        m = min(abs(a), abs(b))
        hl = [rows[keep[j]][1:] for j in (i - 1, i, i + 1)]
        if all(x is not None for pair in hl for x in pair):
            (h0, l0), (h1, l1), (h2, l2) = hl
            apart = l1 > max(h0, h2) or h1 < min(l0, l2)
            return m >= 1.5 and abs(c2 - c0) <= 0.6 * m and apart
        return m >= 3.0 and abs(c2 - c0) <= 0.3 * m

    bad = set()
    for i in range(1, len(keep) - 1):
        if legs_ok(i):
            bad.add(keep[i])
    for d in sorted(bad):
        notes.append(f"{d}: 1日だけ飛び離れた値を除外（終値 {rows[d][0]:.3f}）")
    keep = [d for d in keep if d not in bad]

    out, ranges = {}, []
    prev_c = None
    for d in keep:
        c, h, l = rows[d]
        if h is not None and l is not None:
            med = sorted(ranges[-20:])[len(ranges[-20:]) // 2] if len(ranges) >= 5 else None
            if med is not None and prev_c is not None:
                lim = max(6.0, 8 * med)
                if h - max(c, prev_c) > lim or min(c, prev_c) - l > lim:
                    notes.append(f"{d}: 離れすぎた高値・安値を空欄に（高値 {h:.3f}、安値 {l:.3f}、終値 {c:.3f}）")
                    h = l = None
            if h is not None:
                ranges.append(h - l)
        out[d] = (c, h, l)
        prev_c = c
    return out, notes


def main():
    errors = []
    for fn in (from_yahoo, from_stooq, from_fred):
        try:
            rows, name = fn()
            rows = clean(rows)
            rows, notes = scrub(rows)
            for n in notes:
                print(f"  修正 {n}", file=sys.stderr)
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
