#!/usr/bin/env python3
"""ドル円「並び」分析（標準ライブラリのみ）。

毎日の終値の前日比を「上(U)・小(S)・下(D)」に分類し、直近k日(1〜4)の並びごとに
翌日の結果を集計する。結果は2つの別の問いに分けて判定する。

  方向  : 動いた日(上か下)のうち、上の割合は通常と違うか   （売買の向きの手がかり）
  荒れ度: 「小動き」で済む割合は通常と違うか                （向きではなく、動く大きさ）

偶然との区別のため、前半70%で見つけた偏りが後半30%でも再現するかを検証して判定する。
予測の履歴(predictions.json)を毎日記録し、翌日に答え合わせする。
"""
import argparse
import bisect
import csv
import datetime as dt
import json
import math
import os
import sys

THRESHOLDS = [0.3, 0.5, 1.0]   # 円
KMAX = 4                        # 並びの最大の長さ（日）
MIN_N = 30                      # これ未満の件数は「データ不足」
TRAIN_RATIO = 0.7               # 前半70%で発見、後半30%で検証
OUTCOMES = "USD"                # 上・小・下
IDX = {"U": 0, "S": 1, "D": 2}
N_TESTS = sum(3 ** j for j in range(1, KMAX + 1))   # 多重検定の補正に使う検定数（並びの数）
LABEL = {"U": "上", "S": "小", "D": "下"}
CONF_MARGIN = 0.05              # 5pt以上の偏りがあるときだけ「確度あり」とする
KINDS = ("dir", "vol")


# ---------------------------------------------------------------- データ読込
def load_closes(path):
    rows = {}
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        next(reader, None)
        for row in reader:
            if len(row) < 2:
                continue
            try:
                rows[row[0]] = float(row[1])
            except ValueError:
                continue
    dates = sorted(rows)
    return dates, [rows[d] for d in dates]


def load_ohlc(path):
    """date,close[,high,low]。高値・安値がない日は None。"""
    rows = {}
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        next(reader, None)
        for row in reader:
            if len(row) < 2:
                continue

            def num(x):
                try:
                    return float(x)
                except (ValueError, TypeError):
                    return None
            c = num(row[1])
            if c is None:
                continue
            rows[row[0]] = (c, num(row[2]) if len(row) > 2 else None, num(row[3]) if len(row) > 3 else None)
    dates = sorted(rows)
    return dates, [rows[d][0] for d in dates], [rows[d][1] for d in dates], [rows[d][2] for d in dates]


def statements_info(path, last_date):
    """statements.json から、いまの警戒度と直近の発言を取り出す。"""
    info = {"ok": False, "updated": None, "error": "未取得", "level": 0, "items": []}
    try:
        with open(path, encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, ValueError):
        return info
    since = (dt.date.fromisoformat(last_date) - dt.timedelta(days=2)).isoformat()
    recent = [it for it in s.get("items", []) if it["date"] >= since]
    info.update({"ok": bool(s.get("ok")), "updated": s.get("updated"), "error": s.get("error", ""),
                 "level": max([it["level"] for it in recent], default=0),
                 "items": [{k: it[k] for k in ("date", "title", "url", "level", "hits")}
                           for it in s.get("items", [])[:8]]})
    return info


# ---------------------------------------------------------------- 分類と集計
def classify(diff, thr):
    if diff >= thr - 1e-9:
        return "U"
    if diff <= -thr + 1e-9:
        return "D"
    return "S"


def make_states(closes, thr):
    """states[j] は closes[j+1]-closes[j] の分類（日付は dates[j+1]）。"""
    return [classify(closes[i] - closes[i - 1], thr) for i in range(1, len(closes))]


def count_patterns(s, k, lo, hi):
    """i in [max(k,lo), hi) について、直前k日の並び→s[i]（翌日）を数える。"""
    counts = {}
    base = [0, 0, 0]
    for i in range(max(k, lo), hi):
        pat = "".join(s[i - k:i])
        c = counts.get(pat)
        if c is None:
            c = counts[pat] = [0, 0, 0]
        c[IDX[s[i]]] += 1
        base[IDX[s[i]]] += 1
    return counts, base


def wilson(x, n, z=1.96):
    if n == 0:
        return 0.0, 1.0
    p = x / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def p_two_sided(z):
    return math.erfc(abs(z) / math.sqrt(2))


def zscore(p, p0, n):
    if n <= 0 or p0 <= 0 or p0 >= 1:
        return 0.0
    return (p - p0) / math.sqrt(p0 * (1 - p0) / n)


def xn(c, kind):
    """方向: (上の日数, 動いた日数)。荒れ度: (小の日数, 全日数)。"""
    if not c:
        return 0, 0
    return (c[0], c[0] + c[2]) if kind == "dir" else (c[1], sum(c))


def stat_block(c, base):
    n = sum(c) if c else 0
    nb = sum(base)
    out = {"n": n}
    for o in OUTCOMES:
        x = c[IDX[o]] if c else 0
        lo, hi = wilson(x, n)
        out[o] = {
            "p": round(x / n, 4) if n else None,
            "lo": round(lo, 4) if n else None,
            "hi": round(hi, 4) if n else None,
            "base": round(base[IDX[o]] / nb, 4) if nb else None,
        }
    return out


def bin_block(c, base, kind):
    x, n = xn(c, kind)
    bx, bn = xn(base, kind)
    lo, hi = wilson(x, n)
    return {
        "n": n,
        "p": round(x / n, 4) if n else None,
        "lo": round(lo, 4) if n else None,
        "hi": round(hi, 4) if n else None,
        "base": round(bx / bn, 4) if bn else None,
    }


# ---------------------------------------------------------------- 判定
def verdict(s, k, split, pattern, kind):
    """前半で偏りを探し、後半で再現するかで判定する（並びの数で多重検定を補正）。"""
    tr_counts, tr_base = count_patterns(s, k, 0, split)
    te_counts, _ = count_patterns(s, k, split, len(s))
    x_tr, n_tr = xn(tr_counts.get(pattern), kind)
    x_te, n_te = xn(te_counts.get(pattern), kind)
    bx, bn = xn(tr_base, kind)
    if n_tr < MIN_N or bn == 0:
        return {"label": "データ不足", "code": "short",
                "detail": f"この並びの件数が{MIN_N}件未満のため、判定できません（前半の件数 {n_tr}）。"}
    p0 = bx / bn
    p = x_tr / n_tr
    z = zscore(p, p0, n_tr)
    p_adj = min(1.0, p_two_sided(z) * N_TESTS)
    if n_te < 10:
        return {"label": "データ不足", "code": "short",
                "detail": f"検証用の後半の件数が少なく（{n_te}件）、再現を確認できません。"}
    p_te = x_te / n_te
    z_te = zscore(p_te, p0, n_te)
    sign = 1 if z > 0 else -1
    reproduced = sign * z_te >= 1.28
    info = {"train_p": round(p, 4), "base_p": round(p0, 4), "train_n": n_tr,
            "p_adj": round(p_adj, 4), "test_p": round(p_te, 4), "test_n": n_te}
    if p_adj < 0.05 and reproduced:
        what = "上" if kind == "dir" else "小動き"
        lean = ""
        if kind == "dir":
            lean = "上寄り" if sign > 0 else "下寄り"
        diff = abs(p - p0) * 100
        if kind == "dir":
            text = (f"動いた日のうち「上」の割合が、通常{p0 * 100:.1f}%に対して前半{p * 100:.1f}%、"
                    f"後半{p_te * 100:.1f}%でした（{diff:.1f}pt差）。コストと今後の変化に注意してください。")
        else:
            text = (f"「小動き」の割合が通常より{diff:.1f}pt{'高く' if sign > 0 else '低く'}、"
                    "後半でも再現しました。向きではなく、動く大きさの目安です。")
        return {"label": "優位性あり", "code": "edge", "lean": lean, "what": what, **info, "detail": text}
    if p_adj < 0.05:
        return {"label": "偶然の範囲", "code": "chance", **info,
                "detail": "前半で偏りが見えましたが、後半で再現せず、過去に合わせた偶然の可能性が高いです。"}
    return {"label": "偶然の範囲", "code": "chance", **info,
            "detail": "通常との差は、偶然で説明できる範囲です（検証済みの偏りはありません）。"}


# ---------------------------------------------------------------- 予測（方向・荒れ度）
def predict(c, base):
    """並びの集計cと全体の集計baseから、方向と荒れ度の予測を出す。"""
    ub, sb, db = base
    nb = sum(base)
    dir_base = "U" if ub >= db else "D"
    vol_base = "S" if sb * 2 >= nb else "M"
    r = {"dir_pred": dir_base, "dir_conf": False, "dir_base": dir_base, "share": None,
         "vol_pred": vol_base, "vol_conf": False, "vol_base": vol_base, "ps": None}
    if c:
        m = c[0] + c[2]
        n = sum(c)
        if m >= MIN_N:
            share = c[0] / m
            r["share"] = round(share, 4)
            if share != 0.5:
                r["dir_pred"] = "U" if share > 0.5 else "D"
            r["dir_conf"] = abs(share - 0.5) >= CONF_MARGIN
        if n >= MIN_N and nb:
            ps = c[1] / n
            r["ps"] = round(ps, 4)
            r["vol_pred"] = "S" if ps > 0.5 else "M"
            r["vol_conf"] = abs(ps - sb / nb) >= CONF_MARGIN
    return r


def walk_preds(s, k, split):
    """各日、その日より前のデータだけで予測する。"""
    counts, base = count_patterns(s, k, 0, split)
    base = list(base)
    out = []
    for i in range(max(k, split), len(s)):
        pat = "".join(s[i - k:i])
        p = predict(counts.get(pat), base)
        p["i"] = i
        p["actual"] = s[i]
        out.append(p)
        cc = counts.get(pat)
        if cc is None:
            cc = counts[pat] = [0, 0, 0]
        cc[IDX[s[i]]] += 1
        base[IDX[s[i]]] += 1
    return out


def _agg(rows, pred_key, conf_key, base_key, actual_of):
    n = len(rows)
    if n == 0:
        return {"n": 0}
    hit_m = sum(r[pred_key] == actual_of(r) for r in rows)
    hit_b = sum(r[base_key] == actual_of(r) for r in rows)
    cf = [r for r in rows if r[conf_key]]
    return {
        "n": n,
        "model": round(hit_m / n, 4),
        "base": round(hit_b / n, 4),
        "n_conf": len(cf),
        "conf": round(sum(r[pred_key] == actual_of(r) for r in cf) / len(cf), 4) if cf else None,
        "base_on_conf": round(sum(r[base_key] == actual_of(r) for r in cf) / len(cf), 4) if cf else None,
    }


def walk_summary(preds):
    moved = [p for p in preds if p["actual"] != "S"]
    return {
        "dir": _agg(moved, "dir_pred", "dir_conf", "dir_base", lambda r: r["actual"]),
        "vol": _agg(preds, "vol_pred", "vol_conf", "vol_base",
                    lambda r: "S" if r["actual"] == "S" else "M"),
    }


# ---------------------------------------------------------------- 予測の記録
def live_predict(s, k, counts, base):
    pat = "".join(s[-k:])
    c = counts.get(pat)
    r = predict(c, base)
    r["pattern"] = pat
    r["n"] = sum(c) if c else 0
    r["m"] = (c[0] + c[2]) if c else 0
    return r


def resolve_log(log, dates, closes):
    root = os.path.dirname(os.path.abspath(__file__))
    if root not in sys.path:
        sys.path.insert(0, root)
    import bigmove as B
    pos = {d: i for i, d in enumerate(dates)}
    n = len(dates)
    for e in log:
        j = pos.get(e["date"])
        if j is None or j + 1 >= n:
            continue
        if e.get("actual") is not None and not B.recheckable(j, n):
            continue
        diff = closes[j + 1] - closes[j]
        a = classify(diff, e["thr"])
        e["actual"] = a
        e["target_date"] = dates[j + 1]
        e["diff"] = round(diff, 3)
        va = "S" if a == "S" else "M"
        e["dir_hit"] = None if a == "S" else (e["dir_pred"] == a)
        e["dir_base_hit"] = None if a == "S" else (e["dir_base"] == a)
        e["vol_hit"] = e["vol_pred"] == va
        e["vol_base_hit"] = e["vol_base"] == va
    return log


def add_today(log, dates, closes):
    last = dates[-1]
    have = {(e["date"], e["thr"], e["k"]) for e in log}
    for thr in THRESHOLDS:
        s = make_states(closes, thr)
        for k in range(1, KMAX + 1):
            if (last, thr, k) in have or len(s) < k + 1:
                continue
            counts, base = count_patterns(s, k, 0, len(s))
            e = {"date": last, "thr": thr, "k": k, "actual": None}
            e.update(live_predict(s, k, counts, base))
            log.append(e)
    return log


def live_summary(log, thr, k):
    ent = [e for e in log if e["thr"] == thr and e["k"] == k and e.get("actual") is not None]
    ent.sort(key=lambda e: e["date"])

    def agg(items, kind):
        if kind == "dir":
            items = [e for e in items if e["dir_hit"] is not None]
            cf = [e for e in items if e["dir_conf"]]
            return {"n": len(items), "hit": sum(e["dir_hit"] for e in items),
                    "base_hit": sum(e["dir_base_hit"] for e in items),
                    "n_conf": len(cf), "hit_conf": sum(e["dir_hit"] for e in cf)}
        cf = [e for e in items if e["vol_conf"]]
        return {"n": len(items), "hit": sum(e["vol_hit"] for e in items),
                "base_hit": sum(e["vol_base_hit"] for e in items),
                "n_conf": len(cf), "hit_conf": sum(e["vol_hit"] for e in cf)}

    return {
        "dir": {"last30": agg(ent[-30:], "dir"), "all": agg(ent, "dir")},
        "vol": {"last30": agg(ent[-30:], "vol"), "all": agg(ent, "vol")},
        "recent": [{"date": e["date"], "to": e["target_date"], "pattern": e["pattern"],
                    "dir_pred": e["dir_pred"], "dir_conf": e["dir_conf"], "dir_hit": e["dir_hit"],
                    "vol_pred": e["vol_pred"], "vol_conf": e["vol_conf"], "vol_hit": e["vol_hit"],
                    "actual": e["actual"], "diff": e["diff"]} for e in ent[-10:]][::-1],
    }


# ---------------------------------------------------------------- 全体
def analyze(dates, closes, log, source, is_sample, big=None):
    last_date = dates[-1]
    cutoff = (dt.date.fromisoformat(last_date) - dt.timedelta(days=365 * 5)).isoformat()
    state_dates = dates[1:]          # state j の日付は dates[j+1]
    lo5 = bisect.bisect_left(state_dates, cutoff)
    out_thr = {}
    for thr in THRESHOLDS:
        s = make_states(closes, thr)
        m = len(s)
        split = int(m * TRAIN_RATIO)
        now, walk, table = {}, {}, {}
        _, b1 = count_patterns(s, 1, 0, m)
        _, b1y = count_patterns(s, 1, lo5, m)
        base_blk = {"all": stat_block(None, b1), "y5": stat_block(None, b1y)}
        for k in range(1, KMAX + 1):
            pat = "".join(s[-k:])
            c_all, b_all = count_patterns(s, k, 0, m)
            c_y5, b_y5 = count_patterns(s, k, lo5, m)
            blk = {
                "pattern": pat,
                "all": stat_block(c_all.get(pat), b_all),
                "y5": stat_block(c_y5.get(pat), b_y5),
            }
            for kind in KINDS:
                blk[kind] = {
                    "all": bin_block(c_all.get(pat), b_all, kind),
                    "y5": bin_block(c_y5.get(pat), b_y5, kind),
                    "verdict": verdict(s, k, split, pat, kind),
                }
            now[str(k)] = blk
            walk[str(k)] = walk_summary(walk_preds(s, k, split))
            if k <= 3:
                rows = []
                for p in sorted(c_all):
                    d = bin_block(c_all[p], b_all, "dir")
                    v = bin_block(c_all[p], b_all, "vol")
                    rows.append({"p": p, "n": sum(c_all[p]), "dn": d["n"], "dir": d["p"], "vol": v["p"]})
                table[str(k)] = {"rows": rows,
                                 "base": {"dir": bin_block(None, b_all, "dir")["base"],
                                          "vol": bin_block(None, b_all, "vol")["base"]}}
        recent = []
        for j in range(max(0, m - 8), m):
            recent.append({"date": dates[j + 1], "close": round(closes[j + 1], 3),
                           "diff": round(closes[j + 1] - closes[j], 3), "state": s[j]})
        out_thr[f"{thr:.1f}"] = {
            "base": base_blk, "recent": recent, "now": now, "walk": walk, "table": table,
            "live": {str(k): live_summary(log, thr, k) for k in range(1, KMAX + 1)},
            "split_date": state_dates[split] if split < len(state_dates) else last_date,
        }
    return {
        "meta": {
            "generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "source": source, "is_sample": is_sample,
            "first_date": dates[0], "last_date": last_date,
            "last_close": round(closes[-1], 3), "n_days": len(dates),
            "thresholds": [f"{t:.1f}" for t in THRESHOLDS], "kmax": KMAX, "min_n": MIN_N,
            "n_tests": N_TESTS, "y5_from": cutoff,
        },
        "thr": out_thr,
        "big": big if big is not None else {"available": False, "reason": "未計算"},
    }


def write_json(path, obj):
    """同じフォルダの一時ファイルに書いてから置き換える（読み取り中に途中が見えないように）。"""
    abs_path = os.path.abspath(path)
    parent = os.path.dirname(abs_path)
    os.makedirs(parent, exist_ok=True)
    tmp = os.path.join(parent, f".{os.path.basename(abs_path)}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, abs_path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def pair_of(path):
    """データのファイル名から通貨ペアを判断する（eurjpy.csv → eurjpy）。分からなければドル円。"""
    name = os.path.basename(path).lower()
    for p in ("eurjpy", "gbpjpy"):
        if name.startswith(p):
            return p
    return "usdjpy"


def main():
    root = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(root, "usdjpy.csv"))
    ap.add_argument("--source", default=os.path.join(root, "source.txt"))
    ap.add_argument("--pred", default=os.path.join(root, "predictions.json"))
    ap.add_argument("--out", default=os.path.join(root, "data.json"))
    ap.add_argument("--stmt", default=os.path.join(root, "statements.json"))
    ap.add_argument("--big-log", default=os.path.join(root, "bigmoves.json"))
    ap.add_argument("--live", default=os.path.join(root, "live.json"))
    ap.add_argument("--events", default=None, help="経済指標の予定（省略時は events.json）")
    ap.add_argument("--bars", default=None, help="1時間足のファイル（省略時は bars1h_ペア.json）")
    ap.add_argument("--pair", default=None, help="usdjpy / eurjpy / gbpjpy（省略時はデータのファイル名から判断）")
    ap.add_argument("--no-log", action="store_true", help="予測の記録を更新しない")
    a = ap.parse_args()

    if not os.path.exists(a.data):
        print("データがありません。先に fetch.py を実行してください。", file=sys.stderr)
        return 1
    dates, closes, highs, lows = load_ohlc(a.data)
    if len(dates) < 500:
        print(f"データが少なすぎます（{len(dates)}件）。", file=sys.stderr)
        return 1
    source = open(a.source, encoding="utf-8").read().strip() if os.path.exists(a.source) else "不明"
    is_sample = source == "sample"

    log = []
    if os.path.exists(a.pred):
        with open(a.pred, encoding="utf-8") as f:
            log = json.load(f)
    if not a.no_log:
        log = resolve_log(log, dates, closes)
        log = add_today(log, dates, closes)
        write_json(a.pred, log)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import bigmove  # noqa: E402
    import timing  # noqa: E402

    stmt = statements_info(a.stmt, dates[-1])
    blog = []
    if os.path.exists(a.big_log):
        with open(a.big_log, encoding="utf-8") as f:
            blog = json.load(f)
    live = None
    if os.path.exists(a.live):
        try:
            with open(a.live, encoding="utf-8") as f:
                live = json.load(f)
        except ValueError:
            live = None
    pair = a.pair or pair_of(a.data)
    bars_path = a.bars or os.path.join(os.path.dirname(os.path.abspath(a.data)), f"bars1h_{pair}.json")
    bars = timing.load_bars(bars_path)
    ev_path = a.events or os.path.join(os.path.dirname(os.path.abspath(a.data)), "events.json")
    ev_data = None
    major_tab = None
    try:
        import events as EV  # noqa: E402
        ev_data = EV.load(ev_path)
        import majors as MJ  # noqa: E402
        major_tab = MJ.table(ev_data.get("major"))
    except Exception:  # noqa: BLE001  読めない・失敗しても、指標の表なしで続ける
        major_tab = None
    big = bigmove.analyze_big(dates, closes, highs, lows, stmt["level"], blog, live, bars=bars, majors=major_tab)
    import entry  # noqa: E402
    if big.get("available"):
        try:
            big["entry"] = entry.build(dates, closes, highs, lows, big, stmt["level"], pair,
                                       bigmove.live_usable(live, dates[-1], dt.datetime.now(dt.timezone.utc)), bars)
        except Exception as e:  # noqa: BLE001  エントリー判断に失敗しても、ほかの表示は続ける
            big["entry"] = {"available": False, "reason": "エントリー判断の計算に失敗しました（" + str(e)[:120] + "）"}
        try:
            en = big.get("entry") or {}
            big["timing"] = timing.analyze_timing(bars, en.get("side"),
                                                  (en.get("plan") or {}).get("method"),
                                                  entry.COSTS.get(pair, entry.COSTS["usdjpy"]))
            entry.add_timing(en, big["timing"], bigmove.live_usable(live, dates[-1], dt.datetime.now(dt.timezone.utc)))
        except Exception as e:  # noqa: BLE001
            big["timing"] = {"available": False, "reason": "時間帯の分析に失敗しました（" + str(e)[:120] + "）"}
        try:
            import events as EV  # noqa: E402
            lv = bigmove.live_usable(live, dates[-1], dt.datetime.now(dt.timezone.utc))
            day = lv["date"] if lv else EV.next_business_day(dates[-1])
            ev_loaded = ev_data if ev_data is not None else EV.load(ev_path)
            entry.add_events(big.get("entry"), EV.day_check(ev_loaded, pair, day, live=bool(lv)))
        except Exception as e:  # noqa: BLE001
            en = big.get("entry") or {}
            if en.get("available"):
                en["checks"].append(["info", "指標：予定の判定に失敗しました（" + str(e)[:80] + "）。"])
    if not a.no_log:
        blog = bigmove.update_log(blog, dates, closes, highs, lows, big)
        blog = entry.resolve_log(blog, dates, closes, highs, lows, entry.COSTS.get(pair, entry.COSTS["usdjpy"]),
                                 hourly=dict(timing.group_days(bars)))
        write_json(a.big_log, blog)
        if big.get("available"):
            big["record"] = bigmove.record_summary(blog, big["base"])
            big["headline"]["record"] = bigmove.record_head(blog)
            big["headline"]["record_hl"] = bigmove.record_hl(blog)
            if (big.get("entry") or {}).get("available"):
                big["entry"]["record"] = entry.record(blog)
    big["stmt"] = stmt
    result = analyze(dates, closes, log, source, is_sample, big)
    write_json(a.out, result)
    print(f"OK: {len(dates)}日分 / 最終 {dates[-1]} / 出力 {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
