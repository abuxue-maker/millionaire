"""現在値を使う予測（残り時間で計算する方式）。標準ライブラリのみ。

これまでの方式は、経過時間の割合で統計の確率と混ぜるため、進行中の確率が控えめすぎた。
また、高値・安値の予想も夕方まで1日分の幅のままだった。
このモジュールは、過去の1時間足から「残り時間ごとの、終値までのばらつきと高安の動き」を学び、
いまの値と残り時間から、当日の上下の確率と当日・翌日の高値・安値を計算する。

検証ルール:
  時間順に並べた日の前半で学び、後半で旧方式と比べる（学習に使った日は検証に使わない）。
  後半の誤差が旧方式より 0.1% 以上小さいときだけ、新方式を採用する。
"""
import bisect
import datetime as dt
import math
from statistics import NormalDist

import learn as LN
import timing as TM

MIN_DAYS = 200          # これ未満の日数では、現在値を使う新方式を使わない
MIN_BARS = 20           # 1日の1時間足がこれ未満の日は、学習・検証に使わない
MIN_N = 100             # 各時刻 h の表を作るのに必要な最小件数
MIN_EVAL = 100          # 新旧を比べる後半の最小日数
TRAIN_RATIO = 0.5       # 前半50%で学び、後半50%で新旧を比べる
K_GRID = (0.7, 0.75, 0.8, 0.85, 0.9, 0.95, 1.0, 1.05)   # 残り変動の倍率の候補
ADOPT_RATIO = 0.999     # 新方式の誤差が、旧方式のこれ未満のときだけ採用
PROB_LO, PROB_HI = 0.01, 0.99         # 返す確率の上下限
STAT_LO, STAT_HI = 0.02, 0.98         # 統計の確率を標準正規へ変換する前の上下限
LOSS_LO, LOSS_HI = 0.005, 0.995       # 対数誤差を計算する前の上下限
EVAL_HOURS = range(1, 23)             # 新旧の検証に使う経過時間（1〜22時）
CALIB_BINS = ((0.5, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 0.9), (0.9, 1.01))

_ND = NormalDist()


def _clip(x, lo, hi):
    return hi if x > hi else (lo if x < lo else x)


def _logloss(p, up):
    q = _clip(p, LOSS_LO, LOSS_HI)
    return -math.log(q) if up else -math.log(1.0 - q)


def _pinball_one(hi, lo, H, L):
    """1回分の高値・安値の予想と実際から、learn.pinball と同じ計算で誤差（円）を出す。"""
    tot = 0.0
    for pred, act in ((hi, H), (lo, L)):
        for tau, x in zip(LN.QS, pred):
            e = act - x
            tot += max(tau * e, (tau - 1.0) * e)
    return tot / 6.0


def _rnd(x, d):
    return None if x is None else round(x, d)


# ---------------------------------------------------------------- 1. 1時間足の集計
def collect(dates, closes, highs, lows, bars, scale):
    """各日の1時間足を、ロンドン時間の時刻 h=0..23 ごとにまとめ、1日1件の辞書の一覧を返す。"""
    if not dates or not bars or not scale:
        return []
    pos = {d: i for i, d in enumerate(dates)}
    tz = TM._london()
    n = len(dates)
    has_hl = highs is not None and lows is not None
    rows = []
    for d, bs in TM.group_days(bars):
        i = pos.get(d)
        if i is None or i < 1 or len(bs) < MIN_BARS:
            continue
        j = i - 1
        s = scale[j] if j < len(scale) else None
        if s is None or s <= 0:
            continue
        c0 = closes[j]
        # ロンドンの時（0..23）と時刻で並べる
        hb = sorted(((dt.datetime.fromtimestamp(b[0], tz).hour, b) for b in bs),
                    key=lambda x: (x[0], x[1][0]))
        H = max(b[2] for _, b in hb)
        L = min(b[3] for _, b in hb)
        if has_hl and i + 1 < n and highs[i + 1] is not None and lows[i + 1] is not None:
            H2, L2 = highs[i + 1], lows[i + 1]
        else:
            H2, L2 = None, None
        pts = {}
        for h in range(24):
            if h == 0:
                price = c0
                ob_h = None
                ob_l = None
                fut = [b for _, b in hb]
            else:
                past = [b for hr, b in hb if hr < h]
                fut = [b for hr, b in hb if hr >= h]
                if not past or not fut:
                    continue
                price = past[-1][4]
                ob_h = max(b[2] for b in past)
                ob_l = min(b[3] for b in past)
            rem = closes[i] - price
            up = max(b[2] for b in fut) - price
            dn = min(b[3] for b in fut) - price
            up2 = (H2 - price) if H2 is not None else None
            dn2 = (L2 - price) if L2 is not None else None
            pts[h] = {"price": price, "ob_h": ob_h, "ob_l": ob_l,
                      "rem": rem, "up": up, "dn": dn, "up2": up2, "dn2": dn2}
        rows.append({"date": d, "i": i, "j": j, "c0": c0, "s": s, "close": closes[i],
                     "up": closes[i] > c0, "H": H, "L": L, "H2": H2, "L2": L2, "pts": pts})
    return rows


# ---------------------------------------------------------------- 2. 学習（時刻ごとの表と倍率 k）
def fit(rows):
    """時刻 h ごとに残り変動の大きさ sg と高安の分位点（u, d, u2, d2）を学び、倍率 k を決める。"""
    if not rows:
        return None
    hours = {}
    for h in range(24):
        items = [(r["s"], r["pts"][h]) for r in rows if h in r["pts"]]
        if len(items) < MIN_N:
            continue
        sg = math.sqrt(sum((pt["rem"] / s) ** 2 for s, pt in items) / len(items))
        u = LN.wquant([(pt["up"] / s, 1.0) for s, pt in items], LN.QS)
        d = LN.wquant([(pt["dn"] / s, 1.0) for s, pt in items], LN.QS)
        items2 = [(s, pt) for s, pt in items if pt["up2"] is not None and pt["dn2"] is not None]
        if len(items2) >= MIN_N:
            u2 = LN.wquant([(pt["up2"] / s, 1.0) for s, pt in items2], LN.QS)
            d2 = LN.wquant([(pt["dn2"] / s, 1.0) for s, pt in items2], LN.QS)
        else:
            u2 = None
            d2 = None
        hours[h] = {"sg": sg, "u": u, "d": d, "u2": u2, "d2": d2}
    if not hours:
        return None
    # 倍率 k を、rows 全体の上下の対数誤差がいちばん小さいものに決める
    p0 = sum(1 for r in rows if r["up"]) / len(rows)
    z0 = _ND.inv_cdf(_clip(p0, STAT_LO, STAT_HI))
    z0_by_h = {h: z0 * math.sqrt(1.0 - min(h / 24.0, 1.0)) for h in hours}
    best_k, best_loss = 1.0, float("inf")
    for k in K_GRID:
        tot, cnt = 0.0, 0
        for r in rows:
            y = r["up"]
            c0, s = r["c0"], r["s"]
            for h in EVAL_HOURS:
                if h not in hours or h not in r["pts"]:
                    continue
                sg = hours[h]["sg"]
                denom = sg * s * k
                if denom <= 0:
                    p = p0
                else:
                    p = _clip(_ND.cdf((r["pts"][h]["price"] - c0) / denom + z0_by_h[h]), PROB_LO, PROB_HI)
                tot += _logloss(p, y)
                cnt += 1
        if cnt > 0:
            avg = tot / cnt
            if avg < best_loss:
                best_loss = avg
                best_k = k
    return {"hours": hours, "k": best_k}


# ---------------------------------------------------------------- 3. 補間・確率・高安
def params(table, x):
    """経過時間 x（0〜24の小数）の値を、前後の h の間で直線的に補間する。表の端より外は端の値。"""
    if not table:
        return None
    hours = table["hours"] if "hours" in table else table
    if not hours:
        return None
    if x in hours:
        return dict(hours[x])
    hs = sorted(hours)
    if x <= hs[0]:
        return dict(hours[hs[0]])
    if x >= hs[-1]:
        return dict(hours[hs[-1]])
    idx = bisect.bisect_right(hs, x) - 1
    h0, h1 = hs[idx], hs[idx + 1]
    t = (x - h0) / (h1 - h0)
    a, b = hours[h0], hours[h1]
    lerp3 = lambda va, vb: [va[m] + t * (vb[m] - va[m]) for m in range(3)]  # noqa: E731
    if a.get("u2") is not None and b.get("u2") is not None:
        u2 = lerp3(a["u2"], b["u2"])
        d2 = lerp3(a["d2"], b["d2"])
    else:
        u2 = a.get("u2") if a.get("u2") is not None else b.get("u2")
        d2 = a.get("d2") if a.get("d2") is not None else b.get("d2")
    return {"sg": a["sg"] + t * (b["sg"] - a["sg"]),
            "u": lerp3(a["u"], b["u"]), "d": lerp3(a["d"], b["d"]),
            "u2": u2, "d2": d2}


def prob_up(p_stat, price, c0, s, x, tab):
    """いまの値と残り時間から、前日終値より上で終わる確率を出す。"""
    if not tab or s is None or s <= 0:
        return p_stat
    p = params(tab, x)
    if p is None:
        return p_stat
    k = tab.get("k", 1.0)
    denom = p["sg"] * s * k
    if denom <= 0:
        return p_stat
    f = min(max(x / 24.0, 0.0), 1.0)
    z0 = _ND.inv_cdf(_clip(p_stat, STAT_LO, STAT_HI))
    return _clip(_ND.cdf((price - c0) / denom + z0 * math.sqrt(1.0 - f)), PROB_LO, PROB_HI)


def ranges(price, ob_h, ob_l, s, x, tab):
    """いまの値と残り時間から、当日と翌日の高値・安値（3点: 10%・中央・90%）を出す。"""
    if not tab or s is None or s <= 0:
        return None
    p = params(tab, x)
    if p is None:
        return None
    hi1 = [price + s * q for q in p["u"]]
    lo1 = [price + s * q for q in p["d"]]
    if ob_h is not None:
        hi1 = [max(ob_h, v) for v in hi1]
    if ob_l is not None:
        lo1 = [min(ob_l, v) for v in lo1]
    if p.get("u2") is not None and p.get("d2") is not None:
        d2 = {"hi": [price + s * q for q in p["u2"]],
              "lo": [price + s * q for q in p["d2"]]}
    else:
        d2 = None
    return {"d1": {"hi": hi1, "lo": lo1}, "d2": d2}


# ---------------------------------------------------------------- 4. 検証（前半で学び、後半で比べる）
def _strip_overlap_day2(train, first_test_i):
    """前半の末尾の「翌日の高安」が後半の初日を参照しないよう、該当する日の up2/dn2 を除く。"""
    out = []
    for r in train:
        if r["i"] + 1 >= first_test_i:
            nr = dict(r)
            nr["H2"] = nr["L2"] = None
            nr["pts"] = {h: {**pt, "up2": None, "dn2": None} for h, pt in r["pts"].items()}
            out.append(nr)
        else:
            out.append(r)
    return out


def evaluate(rows, p0, sigma_of, base1, base2):
    """時間順に並んだ rows の前半で学び、後半で新旧を比べる。"""
    import bigmove as BM

    # 続く割合 cont: rows 全部で、h ごとに (price - c0) と rem が同じ向きだった割合を数える
    cont = {}
    for h in range(1, 24):
        same = tot = 0
        for r in rows:
            pt = r["pts"].get(h)
            if pt is None:
                continue
            d_now = pt["price"] - r["c0"]
            rem = pt["rem"]
            if d_now == 0 or rem == 0:
                continue
            tot += 1
            if (d_now > 0 and rem > 0) or (d_now < 0 and rem < 0):
                same += 1
        if tot > 0:
            cont[h] = round(same / tot, 4)

    cut = int(len(rows) * TRAIN_RATIO)
    train = rows[:cut]
    test = rows[cut:]
    if test:
        train = _strip_overlap_day2(train, test[0]["i"])
    tab = fit(train)
    n_eval = len(test)
    if tab is None or n_eval == 0:
        return {"adopted_dir": False, "adopted_range": False, "n_eval": n_eval,
                "loss_dir_old": None, "loss_dir_new": None,
                "loss_r1_old": None, "loss_r1_new": None,
                "loss_r2_old": None, "loss_r2_new": None,
                "calib": [], "in80": None, "cont": cont, "tab": tab}

    base1 = base1 or {}
    base2 = base2 or {}
    dir_old = dir_new = 0.0
    n_dir = 0
    r1_old = r1_new = 0.0
    n_r1 = 0
    r1_days = set()
    r2_old = r2_new = 0.0
    n_r2 = 0
    r2_days = set()
    in80_sum = 0
    n_in80 = 0
    cal_pts = []

    for r in test:
        j, c0, s, y = r["j"], r["c0"], r["s"], r["up"]
        sig = sigma_of(j)
        b1 = base1.get(j)
        b2 = base2.get(j)
        for h in EVAL_HOURS:
            pt = r["pts"].get(h)
            if pt is None:
                continue
            price, ob_h, ob_l = pt["price"], pt["ob_h"], pt["ob_l"]
            # 上下の確率
            po = BM.live_probability(p0, price, c0, h / 24.0, sig)
            pn = prob_up(p0, price, c0, s, h, tab)
            dir_old += _logloss(po, y)
            dir_new += _logloss(pn, y)
            n_dir += 1
            cal_pts.append((max(pn, 1.0 - pn), 1 if (pn >= 0.5) == y else 0))

            # 高値・安値
            rg = ranges(price, ob_h, ob_l, s, h, tab)
            if rg is None:
                continue
            d1 = rg["d1"]
            in80_sum += (d1["hi"][0] <= r["H"] <= d1["hi"][2]) + (d1["lo"][0] <= r["L"] <= d1["lo"][2])
            n_in80 += 2
            if b1 is not None:
                ohi = [max(v, ob_h) for v in b1["hi"]] if ob_h is not None else b1["hi"]
                olo = [min(v, ob_l) for v in b1["lo"]] if ob_l is not None else b1["lo"]
                r1_old += _pinball_one(ohi, olo, r["H"], r["L"])
                r1_new += _pinball_one(d1["hi"], d1["lo"], r["H"], r["L"])
                n_r1 += 1
                r1_days.add(r["i"])
            if b2 is not None and rg["d2"] is not None and r["H2"] is not None and r["L2"] is not None:
                r2_old += _pinball_one(b2["hi"], b2["lo"], r["H2"], r["L2"])
                r2_new += _pinball_one(rg["d2"]["hi"], rg["d2"]["lo"], r["H2"], r["L2"])
                n_r2 += 1
                r2_days.add(r["i"])

    loss_dir_old = dir_old / n_dir if n_dir else None
    loss_dir_new = dir_new / n_dir if n_dir else None
    loss_r1_old = r1_old / n_r1 if n_r1 else None
    loss_r1_new = r1_new / n_r1 if n_r1 else None
    loss_r2_old = r2_old / n_r2 if n_r2 else None
    loss_r2_new = r2_new / n_r2 if n_r2 else None
    in80 = in80_sum / n_in80 if n_in80 else None

    calib = []
    for lo, hi in CALIB_BINS:
        pts = [(c, hit) for c, hit in cal_pts if lo <= c < hi]
        if pts:
            calib.append({"said": round(sum(c for c, _ in pts) / len(pts), 4),
                          "hit": round(sum(hit for _, hit in pts) / len(pts), 4),
                          "n": len(pts)})

    adopted_dir = (n_eval >= MIN_EVAL and loss_dir_old is not None and loss_dir_new is not None
                   and loss_dir_new < loss_dir_old * ADOPT_RATIO)
    adopted_range = (n_eval >= MIN_EVAL and len(r1_days) >= MIN_EVAL // 2 and len(r2_days) >= MIN_EVAL // 2
                     and loss_r1_old is not None and loss_r1_new is not None
                     and loss_r2_old is not None and loss_r2_new is not None
                     and (loss_r1_new + loss_r2_new) < (loss_r1_old + loss_r2_old) * ADOPT_RATIO)

    return {"adopted_dir": adopted_dir, "adopted_range": adopted_range, "n_eval": n_eval,
            "loss_dir_old": loss_dir_old, "loss_dir_new": loss_dir_new,
            "loss_r1_old": loss_r1_old, "loss_r1_new": loss_r1_new,
            "loss_r2_old": loss_r2_old, "loss_r2_new": loss_r2_new,
            "calib": calib, "in80": in80, "cont": cont, "tab": tab}


# ---------------------------------------------------------------- 5. まとめ
def build(dates, closes, highs, lows, bars, scale, p0, sigma_of, base1, base2):
    """収集・検証・全期間での学習をまとめて返す。日数が MIN_DAYS 未満なら使えないを返す。"""
    if not bars or not dates or not scale:
        return {"available": False, "n_days": 0, "reason": "1時間足または値幅の予想データがありません"}
    rows = collect(dates, closes, highs, lows, bars, scale)
    if len(rows) < MIN_DAYS:
        return {"available": False, "n_days": len(rows),
                "reason": f"1時間足の日数が足りません（{len(rows)}日分。{MIN_DAYS}日分から使います）"}
    ev = evaluate(rows, p0, sigma_of, base1, base2)
    tab = fit(rows)
    if tab is None:
        return {"available": False, "n_days": len(rows), "reason": "時刻ごとの件数が足りず、表を作れませんでした"}
    return {
        "available": True,
        "adopted_dir": ev["adopted_dir"],
        "adopted_range": ev["adopted_range"],
        "n_eval": ev["n_eval"],
        "n_days": len(rows),
        "loss_dir_old": _rnd(ev["loss_dir_old"], 5),
        "loss_dir_new": _rnd(ev["loss_dir_new"], 5),
        "loss_r1_old": _rnd(ev["loss_r1_old"], 5),
        "loss_r1_new": _rnd(ev["loss_r1_new"], 5),
        "loss_r2_old": _rnd(ev["loss_r2_old"], 5),
        "loss_r2_new": _rnd(ev["loss_r2_new"], 5),
        "calib": ev["calib"],
        "in80": _rnd(ev["in80"], 4),
        "k": tab["k"],
        "cont": ev["cont"],
        "tab": tab,
    }
