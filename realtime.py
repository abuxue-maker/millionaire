"""現在値を使う予測（残り時間で計算する方式）。標準ライブラリのみ。

これまでの方式は、経過時間の割合で統計の確率と混ぜるため、進行中の確率が控えめすぎた。
また、高値・安値の予想も夕方まで1日分の幅のままだった。
このモジュールは、過去の1時間足から「残り時間ごとの、終値までのばらつきと高安の動き」を学び、
いまの値と残り時間から、当日の上下の確率と当日・翌日の高値・安値を計算する。
さらに、その日のここまでの値幅・曜日・前日の値幅と、大きな経済指標の予定が残っているかで、
範囲と確率のばらつきを補正する方式もあわせて検証する。
学習と検証はロンドンの各正時（0〜23時）で行うが、実際の予測は時刻の途中でも計算する。
時刻の途中では、23時台は残り時間に合わせて幅を縮め、進行中の1時間の値幅があれば補正に取り入れ、
4時間ごとの係数の区切り付近では前後の係数をなめらかにつなぐ（正時ちょうどでは従来と同一）。

検証ルール:
  時間順に並べた日の前半で学び、後半で旧方式と比べる（学習に使った日は検証に使わない）。
  後半の誤差が旧方式より 0.1% 以上小さいときだけ、新方式を採用する。
  補正も同様に、後半の誤差が補正なしより 0.1% 以上小さいときだけ、上下と範囲を別々に採用する。
"""
import bisect
import datetime as dt
import math
from statistics import NormalDist

import learn as LN
import majors as MJ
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

# 今日の動きの大きさ・大きな経済指標による補正の設定
ADJ_BLOCK = 4                         # 何時間ごとに係数を分けるか
ADJ_RECENT = 3                        # 直近何時間の動きを見るか
ADJ_RIDGE = 0.01                      # 値幅・曜日などの係数を抑える強さ
ADJ_RIDGE_EVENT = 0.002               # 大きな経済指標の係数を抑える強さ
ADJ_CLIP = 1.2                        # 補正の対数の上限（約3.3倍まで）
ADJ_RATIO_LO, ADJ_RATIO_HI = 0.2, 5.0 # 値幅の比の上下限
ADJ_WEEKDAYS = (0, 2, 3, 4)           # 曜日（月・水・木・金。火曜が基準）

# ◯時ちょうど以外の時刻での調整
CUR_POW = 0.5                         # 進行中の1時間の「ふだんの値幅」を、経過した割合の何乗で見積もるか
CUR_MIN = 0.1                         # 進行中の1時間の経過がこの割合未満なら、その足は使わない
END_LEFT_MIN = 0.02                   # 23時台の残り時間の下限（時間）。0 で割らないため

_ND = NormalDist()
_SQRT2 = math.sqrt(2.0)


def _clip(x, lo, hi):
    return hi if x > hi else (lo if x < lo else x)


def _t4_cdf(z):
    """自由度4のt分布を分散1にそろえた累積分布関数（z→∞で1.0）。"""
    t = z * _SQRT2
    u = t / math.sqrt(4.0 + t * t)
    return 0.5 + 0.75 * (u - (u ** 3) / 3.0)


def _t4_inv(p):
    """_t4_cdf の逆関数。"""
    a = 4.0 * p * (1.0 - p)
    sa = math.sqrt(min(1.0, max(1e-12, a)))
    q = math.cos(math.acos(sa) / 3.0) / sa
    sign = 1.0 if p > 0.5 else (-1.0 if p < 0.5 else 0.0)
    t = sign * 2.0 * math.sqrt(max(q - 1.0, 0.0))
    return t / _SQRT2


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
def collect(dates, closes, highs, lows, bars, scale, r=None, majors=None):
    """各日の1時間足を、ロンドン時間の時刻 h=0..23 ごとにまとめ、1日1件の辞書の一覧を返す。"""
    if not dates or not bars or not scale:
        return []
    pos = {d: i for i, d in enumerate(dates)}
    tz = TM._london()
    n = len(dates)
    has_hl = highs is not None and lows is not None
    maj = majors or {}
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
        # 同じ時のバーが2本あれば（夏時間の切り替え日）後のものを使う
        hr_map = {}
        for hr, b in hb:
            hr_map[hr] = b[2] - b[3]
        rj = r[j] if (r is not None and j < len(r)) else None
        r1 = math.log(_clip(rj / s, ADJ_RATIO_LO, ADJ_RATIO_HI)) if (rj is not None and rj > 0) else 0.0
        wd = dt.date.fromisoformat(d).weekday()
        day_ev = maj.get(d) or {}
        ev = [day_ev.get(k, -1) for k in MJ.KINDS]
        if i + 1 < n:
            next_ev = maj.get(dates[i + 1]) or {}
            ev2 = [1.0 if k in next_ev else 0.0 for k in MJ.KINDS]
        else:
            ev2 = [0.0] * len(MJ.KINDS)
        ctx = {"s": s, "hr": hr_map, "r1": r1, "wd": wd, "ev": ev, "ev2": ev2}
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
                     "up": closes[i] > c0, "H": H, "L": L, "H2": H2, "L2": L2, "pts": pts,
                     "ctx": ctx})
    return rows


def live_ctx(bars, day, next_day, x, r_last, s, majors=None, cur=None):
    """進行中の日の状況（ctx）を作る。x 時以降のバーは使わない。cur は進行中の1時間の値幅（円）。"""
    tz = TM._london()
    f = int(x)
    hb = []
    for b in bars or ():
        t_lon = dt.datetime.fromtimestamp(b[0], tz)
        if t_lon.date().isoformat() == day and t_lon.hour < f:
            hb.append((t_lon.hour, b))
    hb.sort(key=lambda item: (item[0], item[1][0]))
    hr_map = {}
    for h, b in hb:
        hr_map[h] = b[2] - b[3]
    r1 = math.log(_clip(r_last / s, ADJ_RATIO_LO, ADJ_RATIO_HI)) if (
        r_last is not None and r_last > 0 and s is not None and s > 0) else 0.0
    wd = dt.date.fromisoformat(day).weekday()
    maj = majors or {}
    day_ev = maj.get(day) or {}
    ev = [day_ev.get(k, -1) for k in MJ.KINDS]
    next_ev = (maj.get(next_day) or {}) if next_day else {}
    ev2 = [1.0 if k in next_ev else 0.0 for k in MJ.KINDS]
    ctx = {"s": s, "hr": hr_map, "r1": r1, "wd": wd, "ev": ev, "ev2": ev2}
    if isinstance(cur, (int, float)) and not isinstance(cur, bool) and math.isfinite(cur) and cur >= 0.0:
        ctx["cur"] = float(cur)
    return ctx


# ---------------------------------------------------------------- 2. 補正の特徴量と倍率
def _ratio(ctx, pf, a, b, frac=0.0):
    """時刻 a 以上 b 未満で、ctx["hr"] にある時だけを足して、ふだんとの値幅の比の対数を返す。
    frac > 0 のときは、進行中の時刻 b の値幅（ctx["cur"]）も経過割合に応じて加える。"""
    s = ctx["s"]
    if s is None or s <= 0:
        return 0.0
    hr = ctx["hr"]
    num = 0.0
    den = 0.0
    for h in range(a, b):
        if h in hr:
            num += hr[h]
            den += pf[h]
    if frac > 0.0:
        num += ctx["cur"]
        den += pf[b] * (frac ** CUR_POW)
    denom = s * den
    if denom <= 0.0:
        return 0.0
    return math.log(_clip(num / denom, ADJ_RATIO_LO, ADJ_RATIO_HI))


def _feat(ctx, pf, x, two):
    """時刻 x までの状況から特徴量の並びを作る（x 時以降のバーは見ない）。"""
    f = int(x)
    t = x - f
    frac = t if (t >= CUR_MIN and 1 <= f <= 23 and "cur" in ctx) else 0.0
    wd = ctx["wd"]
    fv = [
        1.0,
        _ratio(ctx, pf, 0, f, frac),
        _ratio(ctx, pf, max(0, f - ADJ_RECENT), f, frac),
    ]
    for w in ADJ_WEEKDAYS:
        fv.append(1.0 if wd == w else 0.0)
    fv.append(ctx["r1"])
    for e in ctx["ev"]:
        fv.append(0.0 if e < 0 else _clip(e + 1.0 - x, 0.0, 1.0))
    if two:
        fv.extend(ctx["ev2"])
    return fv


def mult(tab, ctx, x, two=0):
    """補正の倍率を返す。補正なし・ctx なし・係数なしなら 1.0。
    4時間区切りの末尾の時間帯では、途中の時刻に応じて次の区切りの係数となめらかにつなぐ。"""
    if not tab or "b" not in tab or ctx is None:
        return 1.0
    f = int(x)
    t = x - f
    two_k = 1 if two else 0
    bi = min(max(f, 0), 23) // ADJ_BLOCK
    coef = tab["b"].get((two_k, bi))
    if not coef:
        return 1.0
    fv = _feat(ctx, tab["pf"], x, two)
    dot = sum(c * v for c, v in zip(coef, fv))
    if t > 0.0 and f % ADJ_BLOCK == ADJ_BLOCK - 1 and 0 <= f < 23:
        coef2 = tab["b"].get((two_k, bi + 1))
        if coef2:
            dot2 = sum(c * v for c, v in zip(coef2, fv))
            dot = (1.0 - t) * dot + t * dot2
    return math.exp(_clip(dot, -ADJ_CLIP, ADJ_CLIP))


# ---------------------------------------------------------------- 3. 学習（時刻ごとの表と倍率 k）
def _fit_hours(rows, scales0, scales1):
    """時刻 h ごとに、残り変動の大きさ sg と高安の分位点（u, d, u2, d2）を学ぶ。"""
    hours = {}
    for h in range(24):
        items = [(scales0[idx][h], r["pts"][h], idx) for idx, r in enumerate(rows) if h in r["pts"]]
        if len(items) < MIN_N:
            continue
        sg = math.sqrt(sum((pt["rem"] / sc) ** 2 for sc, pt, _ in items) / len(items))
        u = LN.wquant([(pt["up"] / sc, 1.0) for sc, pt, _ in items], LN.QS)
        d = LN.wquant([(pt["dn"] / sc, 1.0) for sc, pt, _ in items], LN.QS)
        items2 = [(scales1[idx][h], pt)
                  for _, pt, idx in items if pt["up2"] is not None and pt["dn2"] is not None]
        if len(items2) >= MIN_N:
            u2 = LN.wquant([(pt["up2"] / sc, 1.0) for sc, pt in items2], LN.QS)
            d2 = LN.wquant([(pt["dn2"] / sc, 1.0) for sc, pt in items2], LN.QS)
        else:
            u2 = None
            d2 = None
        hours[h] = {"sg": sg, "u": u, "d": d, "u2": u2, "d2": d2}
    return hours


def _choose_k(rows, hours, scales0, inv_fn, cdf_fn):
    """倍率 k を、rows 全体の上下の対数誤差がいちばん小さいものに決める。"""
    p0 = sum(1 for r in rows if r["up"]) / len(rows)
    z0 = inv_fn(_clip(p0, STAT_LO, STAT_HI))
    z0_by_h = {h: z0 * math.sqrt(1.0 - min(h / 24.0, 1.0)) for h in hours}
    best_k, best_loss = 1.0, float("inf")
    for k in K_GRID:
        tot, cnt = 0.0, 0
        for idx, r in enumerate(rows):
            y = r["up"]
            c0 = r["c0"]
            sc_row = scales0[idx]
            pts = r["pts"]
            for h in EVAL_HOURS:
                if h not in hours or h not in pts:
                    continue
                sg = hours[h]["sg"]
                denom = sg * sc_row[h] * k
                if denom <= 0:
                    p = p0
                else:
                    p = _clip(cdf_fn((pts[h]["price"] - c0) / denom + z0_by_h[h]), PROB_LO, PROB_HI)
                tot += _logloss(p, y)
                cnt += 1
        if cnt > 0:
            avg = tot / cnt
            if avg < best_loss:
                best_loss = avg
                best_k = k
    return best_k


def fit(rows):
    """時刻 h ごとに残り変動の大きさ sg と高安の分位点（u, d, u2, d2）を学び、倍率 k を決める。"""
    if not rows:
        return None
    scales = [{h: r["s"] for h in r["pts"]} for r in rows]
    hours = _fit_hours(rows, scales, scales)
    if not hours:
        return None
    best_k = _choose_k(rows, hours, scales, _ND.inv_cdf, _ND.cdf)
    return {"hours": hours, "k": best_k}


def fit_adj(rows):
    """今日の動きの大きさ・曜日・前日値幅・大きな指標の補正係数を学び、補正後の表と倍率 k を返す。"""
    if not rows:
        return None
    pf = []
    for h in range(24):
        vals = [r["ctx"]["hr"][h] / r["s"] for r in rows if h in r["ctx"]["hr"]]
        pf.append(sum(vals) / len(vals) if vals else 1e-6)

    n_blk = 24 // ADJ_BLOCK
    b_map = {}
    for two in (0, 1):
        p = 16 if two else 12
        for bi in range(n_blk):
            h_lo = bi * ADJ_BLOCK
            h_hi = min(24, h_lo + ADJ_BLOCK)
            samples = []
            by_h_sum = {}
            by_h_cnt = {}
            for h in range(h_lo, h_hi):
                for r in rows:
                    pt = r["pts"].get(h)
                    if pt is None:
                        continue
                    if two == 0:
                        v = pt["up"] - pt["dn"]
                    else:
                        if pt["up2"] is None or pt["dn2"] is None:
                            continue
                        v = max(pt["up2"], -pt["dn2"])
                    if v <= 1e-6:
                        continue
                    y = math.log(v / r["s"])
                    samples.append((h, r["ctx"], y))
                    by_h_sum[h] = by_h_sum.get(h, 0.0) + y
                    by_h_cnt[h] = by_h_cnt.get(h, 0) + 1
            m = len(samples)
            if m == 0:
                b_map[(two, bi)] = None
                continue
            mean_y = {h: by_h_sum[h] / by_h_cnt[h] for h in by_h_sum}
            A = [[0.0] * p for _ in range(p)]
            rhs = [0.0] * p
            for h, ctx, y in samples:
                yc = y - mean_y[h]
                fv = _feat(ctx, pf, h, two)
                nz = [(idx, val) for idx, val in enumerate(fv) if val != 0.0]
                for a_i, va in nz:
                    rhs[a_i] += va * yc
                    row_a = A[a_i]
                    for b_i, vb in nz:
                        if b_i >= a_i:
                            row_a[b_i] += va * vb
            for i in range(p):
                for j in range(i + 1, p):
                    A[j][i] = A[i][j]
            # 切片（0番目）以外の対角にリッジ項を足す
            for i in range(1, min(8, p)):
                A[i][i] += ADJ_RIDGE * m
            for i in range(8, p):
                A[i][i] += ADJ_RIDGE_EVENT * m
            b_map[(two, bi)] = LN.solve(A, rhs)

    stub = {"pf": pf, "b": b_map}
    scales0 = [{h: r["s"] * mult(stub, r["ctx"], h, 0) for h in r["pts"]} for r in rows]
    scales1 = [{h: r["s"] * mult(stub, r["ctx"], h, 1) for h in r["pts"]} for r in rows]
    hours = _fit_hours(rows, scales0, scales1)
    if not hours:
        return None
    best_k = _choose_k(rows, hours, scales0, _t4_inv, _t4_cdf)
    return {"hours": hours, "k": best_k, "pf": pf, "b": b_map}


# ---------------------------------------------------------------- 4. 補間・確率・高安
def params(table, x):
    """経過時間 x（0〜24の小数）の値を、前後の h の間で直線的に補間する。
    表の最後の時刻が 23 で x > 23 のときは、残り時間の平方根に合わせて sg・u・d を縮める
    （u2・d2 は 23時の値のまま）。それ以外の端より外は端の値。"""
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
        a = hours[hs[-1]]
        if hs[-1] == 23 and x > 23:
            g = math.sqrt(max(END_LEFT_MIN, 24.0 - min(x, 24.0)))
            return {
                "sg": a["sg"] * g,
                "u": [v * g for v in a["u"]],
                "d": [v * g for v in a["d"]],
                "u2": list(a["u2"]) if a.get("u2") is not None else None,
                "d2": list(a["d2"]) if a.get("d2") is not None else None,
            }
        return dict(a)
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


def prob_up(p_stat, price, c0, s, x, tab, ctx=None):
    """いまの値と残り時間から、前日終値より上で終わる確率を出す。"""
    if not tab or s is None or s <= 0:
        return p_stat
    p = params(tab, x)
    if p is None:
        return p_stat
    use_adj = ("b" in tab and ctx is not None)
    sc = s * mult(tab, ctx, x, 0) if use_adj else s
    k = tab.get("k", 1.0)
    denom = p["sg"] * sc * k
    if denom <= 0:
        return p_stat
    f = min(max(x / 24.0, 0.0), 1.0)
    ps = _clip(p_stat, STAT_LO, STAT_HI)
    if use_adj:
        z0 = _t4_inv(ps)
        return _clip(_t4_cdf((price - c0) / denom + z0 * math.sqrt(1.0 - f)), PROB_LO, PROB_HI)
    z0 = _ND.inv_cdf(ps)
    return _clip(_ND.cdf((price - c0) / denom + z0 * math.sqrt(1.0 - f)), PROB_LO, PROB_HI)


def ranges(price, ob_h, ob_l, s, x, tab, ctx=None):
    """いまの値と残り時間から、当日と翌日の高値・安値（3点: 10%・中央・90%）を出す。"""
    if not tab or s is None or s <= 0:
        return None
    p = params(tab, x)
    if p is None:
        return None
    use_adj = ("b" in tab and ctx is not None)
    s1 = s * mult(tab, ctx, x, 0) if use_adj else s
    hi1 = [price + s1 * q for q in p["u"]]
    lo1 = [price + s1 * q for q in p["d"]]
    if ob_h is not None:
        hi1 = [max(ob_h, v) for v in hi1]
    if ob_l is not None:
        lo1 = [min(ob_l, v) for v in lo1]
    if p.get("u2") is not None and p.get("d2") is not None:
        s2 = s * mult(tab, ctx, x, 1) if use_adj else s
        d2 = {"hi": [price + s2 * q for q in p["u2"]],
              "lo": [price + s2 * q for q in p["d2"]]}
    else:
        d2 = None
    return {"d1": {"hi": hi1, "lo": lo1}, "d2": d2}


# ---------------------------------------------------------------- 5. 検証（前半で学び、後半で比べる）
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
    """時間順に並んだ rows の前半で学び、後半で旧方式・補正なし・補正ありを比べる。"""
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
    try:
        tab_adj = fit_adj(train) if tab is not None else None
    except Exception:  # noqa: BLE001  補正の学習に失敗しても、補正なしで続ける
        tab_adj = None
    n_eval = len(test)
    if tab is None or n_eval == 0:
        return {"adopted_dir": False, "adopted_range": False,
                "adj_dir": False, "adj_range": False, "n_eval": n_eval,
                "loss_dir_old": None, "loss_dir_new": None,
                "loss_dir_plain": None, "loss_dir_adj": None,
                "loss_r1_old": None, "loss_r1_new": None,
                "loss_r1_plain": None, "loss_r1_adj": None,
                "loss_r2_old": None, "loss_r2_new": None,
                "loss_r2_plain": None, "loss_r2_adj": None,
                "calib": [], "in80": None, "cont": cont, "tab": tab, "tab_adj": tab_adj}

    base1 = base1 or {}
    base2 = base2 or {}
    dir_old = dir_plain = dir_adj = 0.0
    n_dir = 0
    r1_old = r1_plain = r1_adj = 0.0
    n_r1 = n_r1_adj = 0
    r1_days = set()
    r2_old = r2_plain = r2_adj = 0.0
    n_r2 = n_r2_adj = 0
    r2_days = set()
    in80_plain_sum = in80_adj_sum = 0
    n_in80 = n_in80_adj = 0
    cal_plain = []
    cal_adj = []

    for r in test:
        j, c0, s, y, ctx = r["j"], r["c0"], r["s"], r["up"], r["ctx"]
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
            dir_plain += _logloss(pn, y)
            n_dir += 1
            cal_plain.append((max(pn, 1.0 - pn), 1 if (pn >= 0.5) == y else 0))
            if tab_adj is not None:
                pa = prob_up(p0, price, c0, s, h, tab_adj, ctx)
                dir_adj += _logloss(pa, y)
                cal_adj.append((max(pa, 1.0 - pa), 1 if (pa >= 0.5) == y else 0))

            # 高値・安値
            rg = ranges(price, ob_h, ob_l, s, h, tab)
            if rg is None:
                continue
            rga = ranges(price, ob_h, ob_l, s, h, tab_adj, ctx) if tab_adj is not None else None
            d1 = rg["d1"]
            in80_plain_sum += (d1["hi"][0] <= r["H"] <= d1["hi"][2]) + (d1["lo"][0] <= r["L"] <= d1["lo"][2])
            n_in80 += 2
            if rga is not None:
                d1a = rga["d1"]
                in80_adj_sum += (d1a["hi"][0] <= r["H"] <= d1a["hi"][2]) + (d1a["lo"][0] <= r["L"] <= d1a["lo"][2])
                n_in80_adj += 2
            if b1 is not None:
                ohi = [max(v, ob_h) for v in b1["hi"]] if ob_h is not None else b1["hi"]
                olo = [min(v, ob_l) for v in b1["lo"]] if ob_l is not None else b1["lo"]
                r1_old += _pinball_one(ohi, olo, r["H"], r["L"])
                r1_plain += _pinball_one(d1["hi"], d1["lo"], r["H"], r["L"])
                n_r1 += 1
                r1_days.add(r["i"])
                if rga is not None:
                    r1_adj += _pinball_one(rga["d1"]["hi"], rga["d1"]["lo"], r["H"], r["L"])
                    n_r1_adj += 1
            if b2 is not None and rg["d2"] is not None and r["H2"] is not None and r["L2"] is not None:
                r2_old += _pinball_one(b2["hi"], b2["lo"], r["H2"], r["L2"])
                r2_plain += _pinball_one(rg["d2"]["hi"], rg["d2"]["lo"], r["H2"], r["L2"])
                n_r2 += 1
                r2_days.add(r["i"])
                if rga is not None and rga["d2"] is not None:
                    r2_adj += _pinball_one(rga["d2"]["hi"], rga["d2"]["lo"], r["H2"], r["L2"])
                    n_r2_adj += 1

    loss_dir_old = dir_old / n_dir if n_dir else None
    loss_dir_plain = dir_plain / n_dir if n_dir else None
    loss_dir_adj = dir_adj / n_dir if (tab_adj is not None and n_dir) else None
    loss_r1_old = r1_old / n_r1 if n_r1 else None
    loss_r1_plain = r1_plain / n_r1 if n_r1 else None
    loss_r1_adj = r1_adj / n_r1_adj if (tab_adj is not None and n_r1_adj == n_r1 and n_r1) else None
    loss_r2_old = r2_old / n_r2 if n_r2 else None
    loss_r2_plain = r2_plain / n_r2 if n_r2 else None
    loss_r2_adj = r2_adj / n_r2_adj if (tab_adj is not None and n_r2_adj == n_r2 and n_r2) else None

    adj_dir = (n_eval >= MIN_EVAL and loss_dir_plain is not None and loss_dir_adj is not None
               and loss_dir_adj < loss_dir_plain * ADOPT_RATIO)
    adj_range = (n_eval >= MIN_EVAL and len(r1_days) >= MIN_EVAL // 2 and len(r2_days) >= MIN_EVAL // 2
                 and loss_r1_plain is not None and loss_r1_adj is not None
                 and loss_r2_plain is not None and loss_r2_adj is not None
                 and (loss_r1_adj + loss_r2_adj) < (loss_r1_plain + loss_r2_plain) * ADOPT_RATIO)

    loss_dir_new = loss_dir_adj if adj_dir else loss_dir_plain
    loss_r1_new = loss_r1_adj if adj_range else loss_r1_plain
    loss_r2_new = loss_r2_adj if adj_range else loss_r2_plain
    in80 = (in80_adj_sum / n_in80_adj if n_in80_adj else None) if adj_range else (
        in80_plain_sum / n_in80 if n_in80 else None)
    cal_pts = cal_adj if adj_dir else cal_plain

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

    return {"adopted_dir": adopted_dir, "adopted_range": adopted_range,
            "adj_dir": adj_dir, "adj_range": adj_range, "n_eval": n_eval,
            "loss_dir_old": loss_dir_old, "loss_dir_new": loss_dir_new,
            "loss_dir_plain": loss_dir_plain, "loss_dir_adj": loss_dir_adj,
            "loss_r1_old": loss_r1_old, "loss_r1_new": loss_r1_new,
            "loss_r1_plain": loss_r1_plain, "loss_r1_adj": loss_r1_adj,
            "loss_r2_old": loss_r2_old, "loss_r2_new": loss_r2_new,
            "loss_r2_plain": loss_r2_plain, "loss_r2_adj": loss_r2_adj,
            "calib": calib, "in80": in80, "cont": cont, "tab": tab, "tab_adj": tab_adj}


# ---------------------------------------------------------------- 6. まとめ
def build(dates, closes, highs, lows, bars, scale, p0, sigma_of, base1, base2, r=None, majors=None):
    """収集・検証・全期間での学習をまとめて返す。日数が MIN_DAYS 未満なら使えないを返す。"""
    if not bars or not dates or not scale:
        return {"available": False, "n_days": 0, "reason": "1時間足または値幅の予想データがありません"}
    rows = collect(dates, closes, highs, lows, bars, scale, r=r, majors=majors)
    if len(rows) < MIN_DAYS:
        return {"available": False, "n_days": len(rows),
                "reason": f"1時間足の日数が足りません（{len(rows)}日分。{MIN_DAYS}日分から使います）"}
    ev = evaluate(rows, p0, sigma_of, base1, base2)
    tab = fit(rows)
    if tab is None:
        return {"available": False, "n_days": len(rows), "reason": "時刻ごとの件数が足りず、表を作れませんでした"}
    adj_dir = ev["adj_dir"]
    adj_range = ev["adj_range"]
    tab_adj = None
    if adj_dir or adj_range:
        try:
            tab_adj = fit_adj(rows)
        except Exception:  # noqa: BLE001  補正の学習に失敗しても、補正なしで続ける
            tab_adj = None
        if tab_adj is None:
            adj_dir = False
            adj_range = False
    tab_dir = tab_adj if adj_dir else tab
    tab_range = tab_adj if adj_range else tab
    return {
        "available": True,
        "adopted_dir": ev["adopted_dir"],
        "adopted_range": ev["adopted_range"],
        "adj_dir": adj_dir,
        "adj_range": adj_range,
        "n_eval": ev["n_eval"],
        "n_days": len(rows),
        "loss_dir_old": _rnd(ev["loss_dir_old"], 5),
        "loss_dir_new": _rnd(ev["loss_dir_new"], 5),
        "loss_dir_plain": _rnd(ev["loss_dir_plain"], 5),
        "loss_dir_adj": _rnd(ev["loss_dir_adj"], 5),
        "loss_r1_old": _rnd(ev["loss_r1_old"], 5),
        "loss_r1_new": _rnd(ev["loss_r1_new"], 5),
        "loss_r1_plain": _rnd(ev["loss_r1_plain"], 5),
        "loss_r1_adj": _rnd(ev["loss_r1_adj"], 5),
        "loss_r2_old": _rnd(ev["loss_r2_old"], 5),
        "loss_r2_new": _rnd(ev["loss_r2_new"], 5),
        "loss_r2_plain": _rnd(ev["loss_r2_plain"], 5),
        "loss_r2_adj": _rnd(ev["loss_r2_adj"], 5),
        "calib": ev["calib"],
        "in80": _rnd(ev["in80"], 4),
        "k": tab_dir["k"],
        "cont": ev["cont"],
        "tab": tab,
        "tab_dir": tab_dir,
        "tab_range": tab_range,
    }
