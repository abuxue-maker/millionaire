#!/usr/bin/env python3
"""経済指標の予定（標準ライブラリのみ）。

取得: ForexFactory の週間カレンダー（公開されているJSON）を、3時間に1回まで取りに行き、events.json に保存する。
      取れなかったときは、前回の予定を残す（画面には「取得できていない」と出す）。
判定: その日（ロンドンの1日＝日本時間 9時〜翌9時、夏時間は8時〜）に、通貨ペアの2つの通貨の重要指標（★3）があるか。
  - 発表30分前〜発表15分後の間は、新規は見送り
  - 保有中（終値まで）に重要指標が残っていれば、数量を半分にするか、発表の30分前に手じまいする
"""
import datetime as dt
import json
import os
import sys
import urllib.request

import majors as MJ

try:
    from zoneinfo import ZoneInfo
except ImportError:  # noqa: 古いPython
    ZoneInfo = None

ROOT = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(ROOT, "events.json")
URLS = ["https://nfs.faireconomy.media/ff_calendar_thisweek.json"]
UA = {"User-Agent": "Mozilla/5.0 (compatible; fx-compass/1.0)"}
REFRESH_H = 3            # これより新しければ、取りに行かない
KEEP_DAYS = 60
STALE_H = 24 * 4         # これより古い予定しかなければ「取得できていない」とする
BEFORE_MIN, AFTER_MIN = 30, 15
IMPACT = {"high": 3, "medium": 2, "low": 1, "holiday": 0, "non-economic": 0}
PAIR_CUR = {"usdjpy": ("USD", "JPY"), "eurjpy": ("EUR", "JPY"), "gbpjpy": ("GBP", "JPY")}
CUR_JA = {"USD": "米", "JPY": "日", "EUR": "欧", "GBP": "英"}
HOLIDAY_ALWAYS = ("USD", "GBP")   # どの通貨ペアでも、休みなら取引が薄くなる市場
HOLIDAY_TZ = {
    "USD": "America/New_York",
    "GBP": "Europe/London",
    "EUR": "Europe/Berlin",
    "JPY": "Asia/Tokyo",
}
HOLIDAY_ORDER = ("米国", "英国", "日本", "ドイツ", "フランス", "イタリア", "スペイン", "ユーロ圏")
EUR_HOLIDAY_COUNTRY = (
    ("German", "ドイツ"),
    ("French", "フランス"),
    ("Italian", "イタリア"),
    ("Spanish", "スペイン"),
)
# 英語の指標名を、よく使う日本語の呼び方にする（含まれる語で判断。上から順に見る。長い語を先に置く）
TITLE_JA = [
    ("Non-Farm Employment Change", "雇用統計（非農業部門雇用者数）"), ("Unemployment Rate", "失業率"),
    ("Average Hourly Earnings", "平均時給"),
    ("Tokyo Core CPI", "東京都区部CPI（コア）"), ("National Core CPI", "全国消費者物価指数（コア）"),
    ("BOJ Core CPI", "日銀版の消費者物価指数（コア）"), ("Core CPI", "消費者物価指数（コア）"), ("CPI", "消費者物価指数"),
    ("Core PCE", "PCEデフレーター（コア）"), ("Core PPI", "生産者物価指数（コア）"), ("PPI", "生産者物価指数"),
    ("Core Retail Sales", "小売売上高（自動車除くコア）"), ("Retail Sales", "小売売上高"),
    ("FOMC Statement", "FOMC声明"), ("FOMC Press Conference", "FOMC議長会見"), ("FOMC Meeting Minutes", "FOMC議事録"),
    ("Federal Funds Rate", "米政策金利（FOMC）"), ("BOJ Policy Rate", "日銀政策金利"), ("Monetary Policy Statement", "金融政策声明"),
    ("BOJ Press Conference", "日銀総裁会見"), ("Main Refinancing Rate", "ECB政策金利"), ("ECB Press Conference", "ECB総裁会見"),
    ("Official Bank Rate", "英中銀政策金利"), ("Fed Chair", "FRB議長発言"), ("BOJ Gov", "日銀総裁発言"),
    ("GDP Price Index", "GDPデフレーター"),
    ("Advance GDP", "GDP（速報）"), ("Prelim GDP", "GDP（改定）"), ("Final GDP", "GDP（確定）"), ("GDP", "GDP"),
    ("ISM Manufacturing PMI", "ISM製造業景況指数"), ("ISM Services PMI", "ISM非製造業景況指数"),
    ("Flash Manufacturing PMI", "製造業PMI（速報）"), ("Flash Services PMI", "サービス業PMI（速報）"),
    ("JOLTS Job Openings", "JOLTS求人件数"), ("ADP Non-Farm Employment Change", "ADP雇用統計"),
    ("Unemployment Claims", "新規失業保険申請件数"), ("Capacity Utilization Rate", "設備稼働率"),
    ("Industrial Production", "鉱工業生産"), ("Durable Goods Orders", "耐久財受注"),
    ("Tankan", "日銀短観"), ("Consumer Confidence", "消費者信頼感指数"), ("Prelim UoM Consumer Sentiment", "ミシガン大消費者信頼感（速報）"),
]


def title_ja(title):
    if "ADP" in title:
        return "ADP雇用統計"
    for key, ja in TITLE_JA:
        if key in title:
            return ja + (" 前月比" if "m/m" in title else " 前年比" if "y/y" in title else " 前期比" if "q/q" in title else "")
    return title


# ---------------------------------------------------------------- 取得
def parse(raw):
    """ForexFactory のJSON（リスト）を、[{t(UTC), cur, title, ja, impact(0〜3), forecast, previous}] にする。"""
    out = []
    for it in raw if isinstance(raw, list) else []:
        try:
            when = dt.datetime.fromisoformat(str(it["date"]))
        except (KeyError, ValueError, TypeError):
            continue
        if when.tzinfo is None:
            continue
        title = str(it.get("title", "")).strip()
        out.append({"t": when.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "cur": str(it.get("country", "")).upper(), "title": title, "ja": title_ja(title),
                    "impact": IMPACT.get(str(it.get("impact", "")).strip().lower(), 0),
                    "forecast": str(it.get("forecast") or ""), "previous": str(it.get("previous") or "")})
    return out


def merge(old, new, now):
    """同じ時刻・通貨・指標名は新しいほうで上書きし、古すぎる予定は捨てる。"""
    keep = (now - dt.timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    by = {(e["t"], e["cur"], e["title"]): e for e in old if e.get("t", "") >= keep}
    for e in new:
        by[(e["t"], e["cur"], e["title"])] = e
    return sorted(by.values(), key=lambda e: (e["t"], -e["impact"], e["cur"]))


def merge_major(old_major, items):
    """大きな指標（NFP/CPI/FOMC/BOJ）の日付を貯める（KEEP_DAYS で消さない）。"""
    seen = set()
    if isinstance(old_major, list):
        for m in old_major:
            if isinstance(m, dict) and m.get("k") in MJ.RELEASE and isinstance(m.get("d"), str):
                seen.add((m["d"], m["k"]))
    for e in items:
        if e.get("impact") != 3:
            continue
        k = MJ.kind_of(e.get("cur"), e.get("title"))
        if k is None:
            continue
        try:
            d = MJ.local_date(k, _utc(e["t"]))
        except (KeyError, ValueError, TypeError):
            continue
        seen.add((d, k))
    return [{"k": k, "d": d} for d, k in sorted(seen)]


def load(path=PATH):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def main(now=None, path=PATH, getter=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    cur = load(path)
    try:
        last = dt.datetime.strptime(cur.get("fetched", ""), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
        if cur.get("ok") and (now - last).total_seconds() < REFRESH_H * 3600:
            print(f"指標の予定: 前回の取得から{REFRESH_H}時間たっていないので、取りに行きません")
            return 0
    except ValueError:
        pass
    getter = getter or (lambda u: urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=30).read().decode("utf-8"))
    items, err = [], ""
    for url in URLS:
        try:
            items = parse(json.loads(getter(url)))
            if items:
                break
            err = "予定が0件でした"
        except Exception as e:  # noqa: BLE001  取れなければ、前回の予定を残す
            err = str(e)[:160]
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    merged = merge(cur.get("items", []), items, now)
    out = {"ok": bool(items), "error": "" if items else err, "source": "ForexFactory（週間カレンダー）",
           "fetched": stamp if items else cur.get("fetched", ""), "tried": stamp,
           "items": merged, "major": merge_major(cur.get("major", []), merged)}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"指標の予定: {'OK ' + str(len(items)) + '件' if items else '失敗（' + err + '）'} / 保存 {len(out['items'])}件")
    return 0


# ---------------------------------------------------------------- 判定
def _utc(s):
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


def london_window(day):
    """ロンドンの1日（0時〜24時）の、始まりと終わり（UTC）。"""
    d = dt.date.fromisoformat(day)
    tz = ZoneInfo("Europe/London") if ZoneInfo is not None else dt.timezone.utc
    a = dt.datetime(d.year, d.month, d.day, tzinfo=tz).astimezone(dt.timezone.utc)
    nd = d + dt.timedelta(days=1)
    b = dt.datetime(nd.year, nd.month, nd.day, tzinfo=tz).astimezone(dt.timezone.utc)
    return a, b


def next_business_day(day):
    d = dt.date.fromisoformat(day) + dt.timedelta(days=1)
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return d.isoformat()


def jst(s):
    t = _utc(s) + dt.timedelta(hours=9)
    return f"{t.month}/{t.day} {t.hour}:{t.minute:02d}"


def _holiday_country(cur, title):
    if cur == "USD":
        return "米国"
    if cur == "GBP":
        return "英国"
    if cur == "JPY":
        return "日本"
    if cur == "EUR":
        for key, name in EUR_HOLIDAY_COUNTRY:
            if key in title:
                return name
        return "ユーロ圏"
    return None


def holidays(items, pair, day):
    """通貨ペアの2通貨と主要市場（米国・英国）について、現地の日付が day の休場国を返す。"""
    if not isinstance(items, (list, tuple)):
        return []
    curs = set(PAIR_CUR.get(pair, PAIR_CUR["usdjpy"])) | set(HOLIDAY_ALWAYS)
    found = set()
    for e in items:
        if not isinstance(e, dict):
            continue
        cur, title, t_str = e.get("cur"), e.get("title"), e.get("t")
        if not (isinstance(cur, str) and isinstance(title, str) and isinstance(t_str, str)):
            continue
        cur = cur.strip().upper()
        if cur not in curs or "Bank Holiday" not in title:
            continue
        try:
            t_utc = _utc(t_str)
        except (ValueError, TypeError):
            continue
        tz_name = HOLIDAY_TZ.get(cur)
        if tz_name and ZoneInfo is not None:
            local_day = t_utc.astimezone(ZoneInfo(tz_name)).date().isoformat()
        else:
            local_day = t_utc.date().isoformat()
        if local_day != day:
            continue
        name = _holiday_country(cur, title)
        if name:
            found.add(name)
    return [name for name in HOLIDAY_ORDER if name in found]


def day_check(ev, pair, day, now=None, live=False):
    """その日（ロンドンの1日）の、通貨ペアに関わる指標と、判定に使う情報。"""
    now = now or dt.datetime.now(dt.timezone.utc)
    curs = PAIR_CUR.get(pair, PAIR_CUR["usdjpy"])
    a, b = london_window(day)
    res = {"day": day, "currencies": list(curs), "start": a.strftime("%Y-%m-%dT%H:%M:%SZ"),
           "end": b.strftime("%Y-%m-%dT%H:%M:%SZ"), "items": [], "holidays": [], "ok": False, "state": "unknown"}
    items = ev.get("items") or []
    try:
        fetched = _utc(ev.get("fetched", ""))
    except ValueError:
        fetched = None
    covered = any(_utc(e["t"]) >= a for e in items)            # その日以降の予定を一度でも取れているか
    if fetched is None or (now - fetched).total_seconds() > STALE_H * 3600 or not covered:
        res["reason"] = ev.get("error") or "予定を取得できていません"
        return res
    res["ok"] = True
    res["holidays"] = holidays(items, pair, day)
    day_items = [e for e in items if a <= _utc(e["t"]) < b and e["cur"] in curs and e["impact"] >= 2]
    for e in day_items:
        t = _utc(e["t"])
        st = "done" if live and now > t + dt.timedelta(minutes=AFTER_MIN) else \
             "now" if live and t - dt.timedelta(minutes=BEFORE_MIN) <= now else "ahead"
        res["items"].append({**e, "jst": jst(e["t"]), "state": st})
    high = [e for e in res["items"] if e["impact"] >= 3]
    if any(e["state"] == "now" for e in high):
        res["state"] = "blackout"
    elif any(e["state"] == "ahead" for e in high):
        res["state"] = "ahead"
    else:
        res["state"] = "clear"
    return res


def describe(e):
    return f"{e['jst']} {CUR_JA.get(e['cur'], e['cur'])} {e['ja']}"


if __name__ == "__main__":
    sys.exit(main())
