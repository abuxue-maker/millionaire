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
RECHECK_DAYS = 10    # 直近この営業日数の答え合わせは、毎回やり直す（値の確定が遅れることがあるため）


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


def cell_fn(closes):
    """日の番号 i → 状態（ボラ3段階 × 高値圏）。analyze_big と同じ区切り方。データ不足なら常に None。"""
    v5, _, zone = features(closes)
    valid = [i for i in range(len(closes)) if v5[i] is not None and zone[i] is not None]
    if len(valid) < 500:
        return lambda i: None
    cuts = cuts_from(v5, valid[0], valid[int(len(valid) * 0.7)])
    return lambda i: cell_of(i, v5, zone, cuts)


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


def analyze_big(dates, closes, highs, lows, stmt_level, log, live=None, bars=None, majors=None):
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
    hl = headline(closes, idx, cell, v5, zone, cuts, highs, lows,
                  live_usable(live, dates[-1], dt.datetime.now(dt.timezone.utc)), dates[-1],
                  dates=dates, bars=bars, majors=majors)
    return {"available": True, "headline": hl, "tier": tier, "label": TIER_LABEL[tier], "reasons": reasons,
            "level": stmt_level, "state": state, "defs": defs, "base": base_rates,
            "direction_note": direction_note(tier, stmt_level, bool(zone[cur])),
            "record": record_summary(log, base_rates)}


# ---------------------------------------------------------------- 記録（毎日の判定と答え合わせ）
def recheckable(i, n):
    """記録の日 i の翌日（i+1）が直近 RECHECK_DAYS 営業日以内なら、答え合わせをやり直す。"""
    return i + 1 < n and i + 1 >= n - RECHECK_DAYS


def update_log(log, dates, closes, highs, lows, big):
    """判定を記録し、結果が出たものに答え合わせを付ける。"""
    pos = {d: i for i, d in enumerate(dates)}
    n = len(dates)
    for e in log:
        i = pos.get(e["date"])
        if i is None:
            continue
        rc = recheckable(i, n)
        if i + 1 < n:
            if e.get("A") is None or rc:
                e["A"] = abs(closes[i + 1] - closes[i]) >= BIG - 1e-9
            h, l = highs[i + 1], lows[i + 1]
            if e.get("B") is None or rc:
                if h is not None and l is not None:
                    e["B"] = (h - l) >= BIG - 1e-9
                elif "B" not in e:
                    e["B"] = None
            if e.get("hl") and (e.get("hlr") is None or rc) and h is not None and l is not None:
                e["hlr"] = {"H": round(h, 3), "L": round(l, 3)}
            if e.get("hd") and (e.get("hres") is None or e.get("hdiff") is None or rc):
                diff = closes[i + 1] - closes[i]
                e["hdiff"] = round(diff, 3)
                e["hres"] = (diff > 0) == (e["hd"] == "U")
        if i + 3 < n and (e.get("C") is None or i + 3 >= n - RECHECK_DAYS):
            e["C"] = abs(closes[i + 3] - closes[i]) >= BIG - 1e-9
    if big.get("available"):
        last = dates[-1]
        cur = next((e for e in log if e["date"] == last), None)
        row = {"date": last, "tier": big["tier"], "level": big["level"],
               "vol": big["state"]["vol"], "zone": big["state"]["zone"],
               "hd": (big.get("headline") or {}).get("dir_stat") or (big.get("headline") or {}).get("dir"),
               "hp": (big.get("headline") or {}).get("p_up_stat") or (big.get("headline") or {}).get("p_up")}
        en = (big.get("entry") or {}).get("log_row")
        if en:
            row["en"] = en
        hs = (big.get("headline") or {}).get("hl1_stat")
        if hs:
            row["hl"] = {"h": [hs["high"]["lo"], hs["high"]["mid"], hs["high"]["hi"]],
                         "l": [hs["low"]["lo"], hs["low"]["mid"], hs["low"]["hi"]]}
        if cur is None:
            row.update({"A": None, "B": None, "C": None})
            log.append(row)
        elif cur.get("A") is None:       # 結果が出る前なら、新しい発言を反映して更新してよい
            if cur.get("en"):
                row.pop("en", None)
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


# ---------------------------------------------------------------- 結論（明日は上か下か、どのくらい動くか）
HEAD_K = (1, 2, 3, 4)
PRIOR_M = 100                                   # 件数が少ない並びを、全体の割合へ引き寄せる強さ
N_TESTS_HEAD = sum(2 ** k for k in HEAD_K)      # 並びの数（多重検定の補正に使う）
FAINT = 0.02                                    # 上の確率が50%から2pt未満なら「ほぼ五分」


def sign_states(closes):
    """state j は closes[j+1]-closes[j] の符号（上昇=U、それ以外=D）。"""
    return ["U" if closes[i] - closes[i - 1] > 0 else "D" for i in range(1, len(closes))]


def count_sign(s, k, lo, hi):
    c, up, tot = {}, 0, 0
    for i in range(max(k, lo), hi):
        a = c.setdefault("".join(s[i - k:i]), [0, 0])
        if s[i] == "U":
            a[0] += 1
            up += 1
        else:
            a[1] += 1
        tot += 1
    return c, up, tot


def ensemble(cnts, p0, tail):
    """1〜4日の並びそれぞれの「上の割合」を、全体の割合へ引き寄せて平均する。"""
    ps, comps = [], []
    for k in HEAD_K:
        pat = "".join(tail[-k:])
        a = cnts[k].get(pat, [0, 0])
        n = a[0] + a[1]
        pk = (a[0] + PRIOR_M * p0) / (n + PRIOR_M)
        ps.append(pk)
        comps.append({"k": k, "pattern": pat, "n": n, "raw": None if n == 0 else round(a[0] / n, 4),
                      "p": round(pk, 4)})
    return sum(ps) / len(ps), comps


def head_verdict(s, k, pattern, split):
    """前半で偏りを探し、後半で再現するかを確認する（上か下か）。"""
    tr, up_tr, n_tr_all = count_sign(s, k, 0, split)
    te, _, _ = count_sign(s, k, split, len(s))
    a, b = tr.get(pattern, [0, 0]), te.get(pattern, [0, 0])
    n_tr, n_te = sum(a), sum(b)
    if n_tr < MIN_N or n_te < MIN_TE or n_tr_all == 0:
        return {"code": "short"}
    p0 = up_tr / n_tr_all
    z = zscore(a[0] / n_tr, p0, n_tr)
    p_adj = min(1.0, 2 * p_one_sided(abs(z)) * N_TESTS_HEAD)
    z_te = zscore(b[0] / n_te, p0, n_te)
    sign = 1 if z > 0 else -1
    code = "edge" if (p_adj < 0.05 and sign * z_te >= 1.28) else "chance"
    return {"code": code, "lean": "U" if sign > 0 else "D", "p_adj": round(p_adj, 4)}


def head_walk(s, split):
    """各日、その日より前のデータだけで予測する。(予測の上の確率, 実際に上がったか) の一覧。"""
    cnts = {k: count_sign(s, k, 0, split)[0] for k in HEAD_K}
    _, up, tot = count_sign(s, 1, 0, split)
    rows = []
    for i in range(max(split, max(HEAD_K)), len(s)):
        p, _ = ensemble(cnts, up / tot, s[i - max(HEAD_K):i])
        rows.append((p, s[i] == "U"))
        for k in HEAD_K:
            a = cnts[k].setdefault("".join(s[i - k:i]), [0, 0])
            a[0 if s[i] == "U" else 1] += 1
        tot += 1
        up += s[i] == "U"
    return rows


def head_walk_summary(rows):
    n = len(rows)
    if n == 0:
        return {"n": 0}
    hit = sum((p >= 0.5) == u for p, u in rows)

    def bucket(sel):
        r = [u for p, u in rows if sel(p)]
        return {"n": len(r), "up": round(sum(r) / len(r), 4) if r else None}

    return {"n": n, "hit": round(hit / n, 4), "always_up": round(sum(u for _, u in rows) / n, 4),
            "lean_up": bucket(lambda p: p >= 0.5 + FAINT),
            "flat": bucket(lambda p: abs(p - 0.5) < FAINT),
            "lean_down": bucket(lambda p: p <= 0.5 - FAINT)}


def _pct(vals, q):
    v = sorted(vals)
    return v[min(len(v) - 1, int(q * len(v)))]


def magnitude(closes, members):
    """members: 今日が同じ状態だった日の番号。そのあとの動きの大きさ（円）の分布。"""
    n = len(closes)
    d1 = [abs(closes[i + 1] - closes[i]) for i in members if i + 1 < n]
    d3 = [abs(closes[i + 3] - closes[i]) for i in members if i + 3 < n]

    def blk(v):
        if len(v) < 30:
            return None
        return {"n": len(v), "median": round(_pct(v, 0.5), 3), "p90": round(_pct(v, 0.9), 3)}
    return {"next": blk(d1), "d3": blk(d3)}


def headline(closes, idx, cell, v5, zone, cuts, highs=None, lows=None, live=None, last_date=None, dates=None, bars=None, majors=None):
    s = sign_states(closes)
    split = int(len(s) * 0.7)
    cnts = {k: count_sign(s, k, 0, len(s))[0] for k in HEAD_K}
    _, up, tot = count_sign(s, 1, 0, len(s))
    p_up, comps = ensemble(cnts, up / tot, s)
    p_raw = p_up
    # 学習: 直近重視と、自信の補正（検証で旧方式より良いときだけ採用）
    learn_rep, lam = {}, 1.0
    try:
        import learn as LN
        ld = LN.learn_direction(s, ensemble, HEAD_K, p_up)
        learn_rep["dir"] = ld
        if ld["adopted"]:
            p_up, lam = ld["p_new"], ld["lambda"]
    except Exception as e:  # noqa: BLE001  学習に失敗しても、旧方式で続ける
        learn_rep["dir_error"] = str(e)[:120]
    edges = []
    for c in comps:
        v = head_verdict(s, c["k"], c["pattern"], split)
        c["verdict"] = v["code"]
        if v["code"] == "edge":
            edges.append(c["k"])
    if edges:
        strength, label = 2, "強"
    elif abs(p_up - 0.5) >= FAINT:
        strength, label = 1, "弱"
    else:
        strength, label = 0, "ほぼ五分"
    same = [i for i in idx if cell_of(i, v5, zone, cuts) == cell]
    basis = cell_name(cell)
    if len(same) < 100:
        same = [i for i in idx if cell_of(i, v5, zone, cuts) and cell_of(i, v5, zone, cuts)[0] == cell[0]]
        basis = f"ボラ{VOLS[cell[0]]}"
    c0 = closes[-1]
    out = {"dir": "U" if p_up >= 0.5 else "D", "p_up": round(p_up, 4), "p_down": round(1 - p_up, 4),
           "dir_stat": "U" if p_up >= 0.5 else "D", "p_up_stat": round(p_up, 4),
           "strength": strength, "strength_label": label, "edge_k": edges, "components": comps,
           "base_up": round(up / tot, 4), "mag": magnitude(closes, same), "mag_basis": basis,
           "walk": head_walk_summary(head_walk(s, split)), "c0": round(c0, 3), "live": None,
           "p_up_raw": round(p_raw, 4), "learn": learn_rep}
    # 現在値の反映（当日の上下）
    p1 = p_up
    if live:
        diffs = [closes[i + 1] - closes[i] for i in same if i + 1 < len(closes)]
        mean = sum(diffs) / len(diffs) if diffs else 0
        sigma1 = math.sqrt(sum((x - mean) ** 2 for x in diffs) / len(diffs)) if len(diffs) > 30 else 0
        p1 = live_probability(p_up, live["price"], c0, live["elapsed"], sigma1)
        out["live"] = {"date": live["date"], "price": live["price"], "high": live["high"], "low": live["low"],
                       "elapsed": live["elapsed"], "time": live["time"], "diff": round(live["price"] - c0, 3),
                       "p_up_live": round(p1, 4)}
        out.update({"dir": "U" if p1 >= 0.5 else "D", "p_up": round(p1, 4), "p_down": round(1 - p1, 4)})
    # 2日分（当日→翌日）
    cn = {k: count_sign(s, k, 0, len(s))[0] for k in HEAD_K}
    out["day2"] = two_day(cn, up / tot, s, p1, lam)
    # 高値・安値
    lr = None
    if highs is not None and any(h is not None for h in highs):
        obs = (live["high"], live["low"]) if live else None
        out["hl1"] = hl_block(hl_offsets(closes, highs, lows, same, 1), c0, obs)
        out["hl1_stat"] = hl_block(hl_offsets(closes, highs, lows, same, 1), c0)
        out["hl2"] = hl_block(hl_offsets(closes, highs, lows, same, 2), c0)
        out["cover"] = {"d1": hl_coverage(closes, highs, lows, idx, v5, zone, cuts, split_idx(idx), 1),
                        "d2": hl_coverage(closes, highs, lows, idx, v5, zone, cuts, split_idx(idx), 2)}
        try:
            import learn as LN
            lr = LN.learn_range(closes, highs, lows, lambda i: cell_of(i, v5, zone, cuts))
            fin = lr["finals"]
            learn_rep["range"] = {k: lr[k] for k in ("adopted", "half_life", "use_range", "loss_new", "loss_old",
                                                     "cov_before", "cov_after")}
            if fin.get(1):
                learn_rep["range"]["mult"] = {k: [round(x, 3) for x in v] for k, v in fin[1]["mult"].items()}
                learn_rep["range"]["cov_recent"] = fin[1]["cov_recent"]
            if lr["adopted"] and fin.get(1) and fin.get(2):
                def blk(f, obs_=None):
                    hi_, lo_ = list(f["hi"]), list(f["lo"])
                    note = "直近の外れ具合から、範囲を補正済みです"
                    if obs_ is not None:
                        hi_ = [max(v, obs_[0]) for v in hi_]
                        lo_ = [min(v, obs_[1]) for v in lo_]
                        note += "。ここまでの高値・安値より内側には出さないようにしています"
                    return {"n": f["n"], "note": note,
                            "high": {k: round(v, 3) for k, v in zip(("lo", "mid", "hi"), hi_)},
                            "low": {k: round(v, 3) for k, v in zip(("lo", "mid", "hi"), lo_)}}
                out["hl1"], out["hl1_stat"], out["hl2"] = blk(fin[1], obs), blk(fin[1]), blk(fin[2])
        except Exception as e:  # noqa: BLE001
            learn_rep["range_error"] = str(e)[:120]
    else:
        out["hl1"] = out["hl2"] = out["hl1_stat"] = out["cover"] = None
    # 現在値を使う新方式（残り時間で計算）の評価と反映
    if bars and dates:
        try:
            import realtime as RT
            rt_data = (lr or {}).get("_rt") if lr else None
            if not rt_data or not rt_data.get("scale"):
                out["rt"] = {"available": False, "reason": "値幅の予想データがありません"}
                if live:
                    out["live"]["cont"] = None
            else:
                sigma_cache = {}

                def sigma_of(j):
                    c = cell_of(j, v5, zone, cuts)
                    if c is None:
                        return 0.0
                    if c not in sigma_cache:
                        mem = [k for k in idx if cell_of(k, v5, zone, cuts) == c]
                        if len(mem) < 100:
                            mem = [k for k in idx if cell_of(k, v5, zone, cuts) and cell_of(k, v5, zone, cuts)[0] == c[0]]
                        ds = [closes[k + 1] - closes[k] for k in mem if k + 1 < len(closes)]
                        if len(ds) > 30:
                            m = sum(ds) / len(ds)
                            sigma_cache[c] = math.sqrt(sum((x - m) ** 2 for x in ds) / len(ds))
                        else:
                            sigma_cache[c] = 0.0
                    return sigma_cache[c]

                rt_res = RT.build(dates, closes, highs, lows, bars, rt_data["scale"],
                                  up / tot, sigma_of, rt_data["base1"], rt_data["base2"],
                                  r=rt_data.get("r"), majors=majors)
                if rt_res.get("available"):
                    rt_summary = {k: rt_res[k] for k in (
                        "available", "adopted_dir", "adopted_range", "adj_dir", "adj_range",
                        "n_eval", "n_days",
                        "loss_dir_old", "loss_dir_new", "loss_dir_plain", "loss_dir_adj",
                        "loss_r1_old", "loss_r1_new", "loss_r1_plain", "loss_r1_adj",
                        "loss_r2_old", "loss_r2_new", "loss_r2_plain", "loss_r2_adj",
                        "calib", "in80", "k")}
                    new_p1 = new_day2 = new_hl1 = new_hl2 = None
                    cont_val = None
                    if live:
                        x_now = live["elapsed"] * 24.0
                        cont_val = rt_res["cont"].get(round(x_now))
                        s_now = rt_data["scale"][-1]
                        if s_now is not None and s_now > 0:
                            import events as EV
                            import majors as MJ
                            next_day = EV.next_business_day(live["date"])
                            r_ser = rt_data.get("r")
                            r_last = r_ser[-1] if r_ser else None
                            ctx = RT.live_ctx(
                                bars, live["date"], next_day, x_now, r_last, s_now, majors,
                                cur=live.get("hour_range"),
                            )
                            if rt_res["adopted_dir"]:
                                new_p1 = RT.prob_up(p_up, live["price"], c0, s_now, x_now, rt_res["tab_dir"], ctx)
                                new_day2 = two_day(cn, up / tot, s, new_p1, lam)
                            if rt_res["adopted_range"]:
                                tab_r = rt_res["tab_range"]
                                rg = RT.ranges(live["price"], live["high"], live["low"], s_now, x_now, tab_r, ctx)
                                if rg is not None:
                                    note_rt = "いまの値と、残り時間のふだんの動きから計算しています"
                                    use_adj_r = bool(rt_res.get("adj_range"))
                                    maj1 = maj2 = None
                                    if use_adj_r:
                                        today_items = []
                                        for idx_k, kind in enumerate(MJ.KINDS):
                                            ev_h = ctx["ev"][idx_k]
                                            if ev_h >= 0 and (ev_h + 1.0 - x_now) > 0.0:
                                                today_items.append({
                                                    "k": kind, "ja": MJ.KIND_JA[kind],
                                                    "jst": MJ.jst_label(kind, live["date"]), "day": "today",
                                                })
                                        next_items = []
                                        for idx_k, kind in enumerate(MJ.KINDS):
                                            if ctx["ev2"][idx_k] > 0.0:
                                                next_items.append({
                                                    "k": kind, "ja": MJ.KIND_JA[kind],
                                                    "jst": MJ.jst_label(kind, next_day), "day": "next",
                                                })
                                        ctx_no = {**ctx, "ev": [-1] * len(MJ.KINDS), "ev2": [0.0] * len(MJ.KINDS)}
                                        if today_items:
                                            m1 = RT.mult(tab_r, ctx, x_now, 0) / RT.mult(tab_r, ctx_no, x_now, 0)
                                            maj1 = {"items": today_items, "mult": round(m1, 2)}
                                        items2 = today_items + next_items
                                        if items2:
                                            m2 = RT.mult(tab_r, ctx, x_now, 1) / RT.mult(tab_r, ctx_no, x_now, 1)
                                            maj2 = {"items": items2, "mult": round(m2, 2)}

                                    def rt_blk(r, maj=None):
                                        blk = {"n": rt_res["n_days"], "note": note_rt,
                                               "high": {k: round(v, 3) for k, v in zip(("lo", "mid", "hi"), r["hi"])},
                                               "low": {k: round(v, 3) for k, v in zip(("lo", "mid", "hi"), r["lo"])}}
                                        if use_adj_r:
                                            blk["majors"] = maj
                                        return blk

                                    new_hl1 = rt_blk(rg["d1"], maj1)
                                    if rg.get("d2") is not None:
                                        new_hl2 = rt_blk(rg["d2"], maj2)
                    out["rt"] = rt_summary
                    if live:
                        out["live"]["cont"] = cont_val
                        if new_p1 is not None:
                            out["live"]["p_up_old"] = round(p1, 4)
                            p1 = new_p1
                            out["live"]["p_up_live"] = round(p1, 4)
                            out.update({"dir": "U" if p1 >= 0.5 else "D",
                                        "p_up": round(p1, 4), "p_down": round(1 - p1, 4)})
                            out["day2"] = new_day2
                        if new_hl1 is not None:
                            out["hl1"] = new_hl1
                        if new_hl2 is not None:
                            out["hl2"] = new_hl2
                else:
                    out["rt"] = {k: rt_res[k] for k in ("available", "n_days", "reason") if k in rt_res}
                    if live:
                        out["live"]["cont"] = None
        except Exception as e:  # noqa: BLE001  新方式に失敗しても、今までの方式で続ける
            out["rt"] = {"available": False, "reason": str(e)[:120]}
    return out


def split_idx(idx):
    return idx[int(len(idx) * 0.7)]


def record_head(log):
    done = [e for e in log if e.get("hres") is not None]
    last = done[-30:]

    def agg(rows):
        return {"n": len(rows), "hit": sum(1 for e in rows if e["hres"]),
                "always_up": sum(1 for e in rows if e["hdiff"] > 0)}
    return {"all": agg(done), "last30": agg(last),
            "recent": [{"date": e["date"], "dir": e["hd"], "p": e["hp"], "diff": e["hdiff"], "hit": e["hres"]}
                       for e in done[-8:]][::-1]}


# ---------------------------------------------------------------- 当日・翌日の高値と安値、2日分の上下、現在値の反映
HL_MIN = 30
LIVE_MAX_AGE_H = 6


def phi(z):
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def _q(sorted_vals, q):
    return sorted_vals[min(len(sorted_vals) - 1, int(q * len(sorted_vals)))]


def hl_offsets(closes, highs, lows, members, h):
    """今日の終値から見た、h日後の (高値の差, 安値の差) の一覧（円）。"""
    n = len(closes)
    out = []
    for i in members:
        if i + h < n and highs[i + h] is not None and lows[i + h] is not None:
            out.append((highs[i + h] - closes[i], lows[i + h] - closes[i]))
    return out


def hl_block(pairs, c0, obs=None):
    """高値・安値の予想（価格）。obs=(ここまでの高値, 安値) があれば、それを超えた日だけを条件にする。"""
    note = ""
    if obs is not None:
        oh, ol = obs[0] - c0, obs[1] - c0
        cond = [(a, b) for a, b in pairs if a >= oh - 1e-9 and b <= ol + 1e-9]
        if len(cond) >= HL_MIN:
            pairs, note = cond, "ここまでの高値・安値を条件にしています"
        else:
            note = "ここまでの高値・安値より内側には出さないようにしています"
    if len(pairs) < HL_MIN:
        return None
    hs = sorted(a for a, _ in pairs)
    ls = sorted(b for _, b in pairs)
    hi = {k: c0 + _q(hs, q) for k, q in (("lo", 0.1), ("mid", 0.5), ("hi", 0.9))}
    lo = {k: c0 + _q(ls, q) for k, q in (("lo", 0.1), ("mid", 0.5), ("hi", 0.9))}
    if obs is not None:                       # 実際に起きた高値・安値より内側にはならない
        hi = {k: max(v, obs[0]) for k, v in hi.items()}
        lo = {k: min(v, obs[1]) for k, v in lo.items()}
    return {"n": len(pairs), "note": note,
            "high": {k: round(v, 3) for k, v in hi.items()},
            "low": {k: round(v, 3) for k, v in lo.items()}}


def hl_coverage(closes, highs, lows, idx, v5, zone, cuts, split, h):
    """前半の実績から作った範囲に、後半の実際の高値・安値が入った割合（8割の範囲なら、約80%が理想）。"""
    train = {}
    for i in idx:
        if i < split and i + h < len(closes) and highs[i + h] is not None and lows[i + h] is not None:
            train.setdefault(cell_of(i, v5, zone, cuts), []).append(
                (highs[i + h] - closes[i], lows[i + h] - closes[i]))
    qs = {}
    for c, pr in train.items():
        if len(pr) >= HL_MIN:
            hs, ls = sorted(a for a, _ in pr), sorted(b for _, b in pr)
            qs[c] = (_q(hs, 0.1), _q(hs, 0.5), _q(hs, 0.9), _q(ls, 0.1), _q(ls, 0.5), _q(ls, 0.9))
    n = hi80 = lo80 = hab = lbm = 0
    for i in idx:
        if i < split or i + h >= len(closes) or highs[i + h] is None or lows[i + h] is None:
            continue
        q = qs.get(cell_of(i, v5, zone, cuts))
        if q is None:
            continue
        a, b = highs[i + h] - closes[i], lows[i + h] - closes[i]
        n += 1
        hi80 += q[0] <= a <= q[2]
        lo80 += q[3] <= b <= q[5]
        hab += a > q[1]
        lbm += b < q[4]
    if n < 100:
        return None
    return {"n": n, "high_in80": round(hi80 / n, 4), "low_in80": round(lo80 / n, 4),
            "high_above_mid": round(hab / n, 4), "low_below_mid": round(lbm / n, 4)}


def live_probability(p_stat, price, c0, elapsed, sigma1):
    """進行中の日が、前日終値より上で終わる確率。ここまでの動きと、残りの時間の値動きの大きさから出す。

    ランダムウォークを仮定した近似。経過時間の割合 f で、統計の確率と混ぜる（f=0 なら統計のみ）。
    """
    f = min(1.0, max(0.0, elapsed))
    if sigma1 <= 0:
        return p_stat
    sd_rem = sigma1 * math.sqrt(max(1 - f, 0.05))
    p_live = phi((price - c0) / sd_rem)
    return min(0.98, max(0.02, f * p_live + (1 - f) * p_stat))


def two_day(cnts, p0, s, p1, lam=1.0):
    """当日の上下ごとに、翌日の上の確率を出し、4通りの経路の確率にする（lam: 自信の補正）。"""
    pu, _ = ensemble(cnts, p0, s + ["U"])
    pd, _ = ensemble(cnts, p0, s + ["D"])
    pu, pd = p0 + lam * (pu - p0), p0 + lam * (pd - p0)
    paths = [("UU", p1 * pu), ("UD", p1 * (1 - pu)), ("DU", (1 - p1) * pd), ("DD", (1 - p1) * (1 - pd))]
    return {"given_up": round(pu, 4), "given_down": round(pd, 4),
            "p_up": round(p1 * pu + (1 - p1) * pd, 4),
            "paths": [{"path": k, "p": round(v, 4)} for k, v in paths]}


def live_usable(live, last_date, now_utc):
    if not live or not live.get("ok") or live.get("date", "") <= last_date:
        return None
    try:
        age = (now_utc - dt.datetime.strptime(live["time"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)).total_seconds() / 3600
    except (KeyError, ValueError):
        return None
    return live if 0 <= age <= LIVE_MAX_AGE_H else None


def record_hl(log):
    """高値・安値の予想（当日分）の、答え合わせの集計。"""
    done = [e for e in log if e.get("hl") and e.get("hlr")]

    def agg(rows):
        if not rows:
            return {"n": 0}
        hin = sum(1 for e in rows if e["hl"]["h"][0] <= e["hlr"]["H"] <= e["hl"]["h"][2])
        lin = sum(1 for e in rows if e["hl"]["l"][0] <= e["hlr"]["L"] <= e["hl"]["l"][2])
        he = sum(abs(e["hlr"]["H"] - e["hl"]["h"][1]) for e in rows) / len(rows)
        le = sum(abs(e["hlr"]["L"] - e["hl"]["l"][1]) for e in rows) / len(rows)
        return {"n": len(rows), "high_in": hin, "low_in": lin, "high_err": round(he, 3), "low_err": round(le, 3)}
    return {"all": agg(done), "last30": agg(done[-30:])}
