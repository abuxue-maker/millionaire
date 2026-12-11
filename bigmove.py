"""ビッグチャンス判定（1円=100pip以上の動き）。標準ライブラリのみ。

「大きく動く」の定義は3つを併用する。
  A: 翌営業日の終値が、前日比で±1円以上
  B: 翌営業日の日中の高値と安値の差が1円以上（高安データがある日のみ）
  C: 3営業日後の終値が、今日の終値から±1円以上
状態（ボラティリティ3段階 × 高値圏かどうか＝6通り）ごとに、各定義の起こりやすさを数え、
前半70%で見つけた偏りが後半30%で再現するかを検証する（検定数 6×3=18 で多重検定を補正）。
段階:
  0 通常 / 1 注意 / 2 警戒 / 3 ビッグチャンス
  注意  : いずれかの定義で、現在の状態が「優位性あり」（通常より大きく動きやすい）
  警戒  : 注意 かつ（大臣発言の警戒度3以上 または 高値圏）
  ビッグチャンス: 警戒 かつ ボラ高 かつ 直近ボラが上昇中
方向は、この判定では示さない（上にも下にも1円以上動きうる）。
"""
import datetime as dt
import math

BIG = 1.0            # 円（=100pip）
VOL_WIN, VOL_LONG = 5, 20
ZONE_WIN, ZONE_PCT = 250, 0.90
MIN_N, MIN_TE = 30, 10
DEFS = ("A", "B", "C")
DEF_LABEL = {"A": "翌日の終値が±1円以上", "B": "翌日の日中値幅が1円以上", "C": "3日後の終値が±1円以上"}
VOLS = ("低", "中", "高")
N_TESTS_BIG = len(VOLS) * 2 * len(DEFS)
TIER_LABEL = {0: "通常", 1: "注意", 2: "警戒", 3: "ビッグチャンス"}


def p_one_sided(z):
    return 0.5 * math.erfc(z / math.sqrt(2))


def zscore(p, p0, n):
    if n <= 0 or p0 <= 0 or p0 >= 1:
        return 0.0
    return (p - p0) / math.sqrt(p0 * (1 - p0) / n)


def features(closes):
    """各日 i の（その日までの情報だけで決まる）特徴量。"""
    n = len(closes)
    ad = [0.0] + [abs(closes[i] - closes[i - 1]) for i in range(1, n)]
    v5, v20, zone = [None] * n, [None] * n, [None] * n
    for i in range(n):
        if i >= VOL_LONG:
            v5[i] = sum(ad[i - VOL_WIN + 1:i + 1]) / VOL_WIN
            v20[i] = sum(ad[i - VOL_LONG + 1:i + 1]) / VOL_LONG
        if i >= ZONE_WIN - 1:
            w = closes[i - ZONE_WIN + 1:i + 1]
            rank = sum(1 for x in w if x <= closes[i]) / len(w)
            zone[i] = rank >= ZONE_PCT
    return v5, v20, zone


def events(closes, highs, lows):
    """各日 i について、定義A/B/Cの結果（True/False、判定不能は None）。"""
    n = len(closes)
    ev = {k: [None] * n for k in DEFS}
    for i in range(n):
        if i + 1 < n:
            ev["A"][i] = abs(closes[i + 1] - closes[i]) >= BIG - 1e-9
            h, l = highs[i + 1], lows[i + 1]
            if h is not None and l is not None:
                ev["B"][i] = (h - l) >= BIG - 1e-9
        if i + 3 < n:
            ev["C"][i] = abs(closes[i + 3] - closes[i]) >= BIG - 1e-9
    return ev


def cuts_from(v5, lo, hi):
    vals = sorted(x for x in v5[lo:hi] if x is not None)
    if len(vals) < 100:
        return None
    return vals[len(vals) // 3], vals[2 * len(vals) // 3]


def vol_class(x, cuts):
    if x is None or cuts is None:
        return None
    return 0 if x < cuts[0] else (1 if x < cuts[1] else 2)


def cell_of(i, v5, zone, cuts):
    vc = vol_class(v5[i], cuts)
    if vc is None or zone[i] is None:
        return None
    return (vc, bool(zone[i]))


def cell_name(cell):
    return f"ボラ{VOLS[cell[0]]}・{'高値圏' if cell[1] else '高値圏でない'}"


def verdict_cell(idx, cell, kind, v5, zone, ev, cuts, split):
    """idx: 特徴量が使える日の番号。前半(<split)で偏りを探し、後半で再現を確認する。"""
    tr = [i for i in idx if i < split and ev[kind][i] is not None]
    te = [i for i in idx if i >= split and ev[kind][i] is not None]
    if not tr:
        return {"code": "short", "label": "データ不足"}
    in_cell = lambda i: cell_of(i, v5, zone, cuts) == cell  # noqa: E731
    tr_c = [i for i in tr if in_cell(i)]
    te_c = [i for i in te if in_cell(i)]
    base_tr = sum(ev[kind][i] for i in tr) / len(tr)
    base_all = sum(ev[kind][i] for i in idx if ev[kind][i] is not None) / max(1, sum(1 for i in idx if ev[kind][i] is not None))
    cell_all = [i for i in idx if ev[kind][i] is not None and in_cell(i)]
    n_all = len(cell_all)
    p_all = sum(ev[kind][i] for i in cell_all) / n_all if n_all else None
    info = {"n": n_all, "p": None if p_all is None else round(p_all, 4), "base": round(base_all, 4),
            "ratio": None if not p_all or base_all == 0 else round(p_all / base_all, 2)}
    if len(tr_c) < MIN_N or len(te_c) < MIN_TE:
        return {"code": "short", "label": "データ不足", **info}
    p_tr = sum(ev[kind][i] for i in tr_c) / len(tr_c)
    p_te = sum(ev[kind][i] for i in te_c) / len(te_c)
    z_tr = zscore(p_tr, base_tr, len(tr_c))
    z_te = zscore(p_te, base_tr, len(te_c))
    p_adj = min(1.0, p_one_sided(z_tr) * N_TESTS_BIG)
    if z_tr > 0 and p_adj < 0.05 and z_te >= 1.28:
        return {"code": "edge", "label": "優位性あり", "train_p": round(p_tr, 4),
                "test_p": round(p_te, 4), "p_adj": round(p_adj, 4), **info}
    return {"code": "chance", "label": "偶然の範囲", "train_p": round(p_tr, 4),
            "test_p": round(p_te, 4), "p_adj": round(p_adj, 4), **info}


def tier_of(any_edge, level, zone_now, vol_now, rising):
    """段階を決める。理由の一覧も返す。"""
    reasons = []
    if not any_edge:
        return 0, ["いまの状態は、通常より大きく動きやすいとは検証されていません"]
    reasons.append("いまの状態は、通常より大きく動きやすいことが検証されています")
    tier = 1
    warn = []
    if level >= 3:
        warn.append(f"大臣発言の警戒度が{level}")
    if zone_now:
        warn.append("高値圏（直近1年の上位10%）")
    if warn:
        tier = 2
        reasons.append("警戒材料: " + "、".join(warn))
        if vol_now == 2 and rising:
            tier = 3
            reasons.append("ボラティリティが高く、直近の5日が20日平均より大きい")
    return tier, reasons


def direction_note(tier, level, zone_now):
    if tier == 0:
        return ""
    base = "この判定は、大きく動く可能性を示すもので、上下どちらに動くかは示していません。"
    if level >= 3 and zone_now:
        return base + "発言が強く、高値圏でもあるため、円高方向（急落）の動きが特に警戒されます。ただし、口先だけで終わることもあります。"
    if level >= 3:
        return base + "発言は強めですが、高値圏ではないため、介入による急落が起きやすい水準とは言えません。"
    if zone_now:
        return base + "高値圏のため、円高方向の急落には注意が必要ですが、上方向に伸びる可能性もあります。"
    return base


def analyze_big(dates, closes, highs, lows, stmt_level, log):
    n = len(closes)
    v5, v20, zone = features(closes)
    ev = events(closes, highs, lows)
    valid = [i for i in range(n) if v5[i] is not None and zone[i] is not None]
    if len(valid) < 500:
        return {"available": False, "reason": "データが少なく、判定できません"}
    split = valid[int(len(valid) * 0.7)]
    cuts = cuts_from(v5, valid[0], split)
    idx = [i for i in valid if cell_of(i, v5, zone, cuts) is not None]
    cur = n - 1
    cell = cell_of(cur, v5, zone, cuts)
    has_b = any(ev["B"][i] is not None for i in idx)
    defs, any_edge = {}, False
    for k in DEFS:
        if k == "B" and not has_b:
            defs[k] = {"label": DEF_LABEL[k], "available": False, "code": "none", "verdict_label": "高安データなし"}
            continue
        v = verdict_cell(idx, cell, k, v5, zone, ev, cuts, split)
        defs[k] = {"label": DEF_LABEL[k], "available": True, "code": v["code"], "verdict_label": v["label"],
                   "n": v.get("n"), "p": v.get("p"), "base": v.get("base"), "ratio": v.get("ratio")}
        any_edge = any_edge or v["code"] == "edge" and (v.get("ratio") or 0) > 1
    rising = v5[cur] > v20[cur] if v5[cur] is not None and v20[cur] is not None else False
    tier, reasons = tier_of(any_edge, stmt_level, bool(zone[cur]), cell[0], rising)
    state = {"vol": VOLS[cell[0]], "vol5": round(v5[cur], 3), "vol20": round(v20[cur], 3),
             "rising": rising, "zone": bool(zone[cur]), "cell": cell_name(cell),
             "cuts": [round(cuts[0], 3), round(cuts[1], 3)]}
    base_rates = {}
    for k in DEFS:
        vals = [ev[k][i] for i in idx if ev[k][i] is not None]
        base_rates[k] = round(sum(vals) / len(vals), 4) if vals else None
    return {"available": True, "tier": tier, "label": TIER_LABEL[tier], "reasons": reasons,
            "level": stmt_level, "state": state, "defs": defs, "base": base_rates,
            "direction_note": direction_note(tier, stmt_level, bool(zone[cur])),
            "record": record_summary(log, base_rates)}


# ---------------------------------------------------------------- 記録（毎日の判定と答え合わせ）
def update_log(log, dates, closes, highs, lows, big):
    """判定を記録し、結果が出たものに答え合わせを付ける。"""
    pos = {d: i for i, d in enumerate(dates)}
    for e in log:
        i = pos.get(e["date"])
        if i is None:
            continue
        if e.get("A") is None and i + 1 < len(dates):
            e["A"] = abs(closes[i + 1] - closes[i]) >= BIG - 1e-9
            h, l = highs[i + 1], lows[i + 1]
            e["B"] = None if h is None or l is None else (h - l) >= BIG - 1e-9
        if e.get("C") is None and i + 3 < len(dates):
            e["C"] = abs(closes[i + 3] - closes[i]) >= BIG - 1e-9
    if big.get("available"):
        last = dates[-1]
        cur = next((e for e in log if e["date"] == last), None)
        row = {"date": last, "tier": big["tier"], "level": big["level"],
               "vol": big["state"]["vol"], "zone": big["state"]["zone"]}
        if cur is None:
            row.update({"A": None, "B": None, "C": None})
            log.append(row)
        elif cur.get("A") is None:       # 結果が出る前なら、新しい発言を反映して更新してよい
            cur.update(row)
    return log


def record_summary(log, base_rates):
    out = {"base": base_rates, "tiers": {}}
    for t in (0, 1, 2, 3):
        rows = [e for e in log if e["tier"] == t]
        s = {"label": TIER_LABEL[t], "days": len(rows)}
        for k in DEFS:
            got = [e[k] for e in rows if e.get(k) is not None]
            s[k] = {"n": len(got), "hit": sum(got)}
        out["tiers"][str(t)] = s
    return out
